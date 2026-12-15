"""Community charter bench (plan_governance.md M3).

A charter is the community's published governance document: a chain of
versions plus the explicit set of members who accepted each version
(MODERATION.md §3.2). The bench drives the hub's JSON API directly (no
RNS mesh), like the review-record benches:

  - an admin publishes the charter; version 0 exists with a head and
    the chain verifies;
  - an amendment appends a version and the chain still verifies;
  - a superseded version stays retrievable (the charter is a history,
    not a mutable document);
  - the accepted-by set is explicit, one row per member per version,
    and accepting again is idempotent;
  - publishing and amending need ADMIN; accepting is open to members;
  - **a charter grants no authority**: publishing a charter that says
    everyone may moderate changes nothing — a plain member still cannot
    close a review case or use a moderator endpoint;
  - a rewritten version breaks the chain and the break is located;
  - the title/text bounds and the rate limits hold;
  - publication, amendment and acceptance are audited.
"""
import os
import sqlite3
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import sHades  # noqa: E402
import RNS      # noqa: E402

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    mark = "PASS  " if cond else "FAIL  "
    tail = ("  | " + str(extra)) if extra and not cond else ""
    print(mark + name + tail)


base = tempfile.mkdtemp(prefix="shades_charter_test_")
sHades.STORAGE = base


def mkid():
    i = RNS.Identity()
    return i, sHades.hexstr(RNS.Destination(
        i, RNS.Destination.OUT, RNS.Destination.SINGLE,
        "lxmf", "delivery").hash)


alice_i, ALICE = mkid()      # the admin (founder)
bob_i, BOB = mkid()          # a plain member
carol_i, CAROL = mkid()      # another plain member

sHades.db = sqlite3.connect(os.path.join(base, "sHades.db"))
sHades.db.row_factory = sqlite3.Row
sHades.db.executescript(sHades.SCHEMA)
sHades._migrate_schema(sHades.db)
sHades.db.commit()
for uh, name in ((ALICE, "alice"), (BOB, "bob"), (CAROL, "carol")):
    sHades.db.execute("INSERT INTO users (dest_hash, username, registered_at) "
                      "VALUES (?, ?, ?)", (uh, name, sHades.now()))
sHades.db.commit()
sHades.load_role_seeds(base)
everyone_role = sHades._ensure_role("everyone", sHades.PERMS["VIEW"])
admin_role = sHades._ensure_role("admin", sHades.PERMS["ADMIN"])
sHades._assign_role(ALICE, everyone_role)
sHades._assign_role(ALICE, admin_role)
sHades._assign_role(BOB, everyone_role)
sHades._assign_role(CAROL, everyone_role)
sHades.DEBUG = False


def call(path, data=None, ident=None, anon=False):
    if not anon:
        ident = ident or alice_i
    payload = sHades.json.dumps(data if data is not None else {}).encode("utf-8")
    raw = sHades.API_ROUTES[path]("/api/v1/x", payload, "req-1", "L1",
                                  ident, sHades.now())
    return sHades.json.loads(raw.decode("utf-8"))


def audit_rows(action):
    return [r for r in sHades.store.list_audit(sHades.db, sHades.db_lock, 500)
            if r["action"] == action]


# ---- publication -------------------------------------------------------------
bad = call("/api/v1/charter/publish", {"title": "t", "text": "x"},
           ident=bob_i)
check("a plain member cannot publish the charter", bad.get("code") == 403, bad)
bad = call("/api/v1/charter/publish", {"title": "", "text": "x"}, ident=alice_i)
check("an empty title is refused", bad.get("code") == 400, bad)
bad = call("/api/v1/charter/publish", {"title": "t", "text": ""}, ident=alice_i)
check("empty text is refused", bad.get("code") == 400, bad)
bad = call("/api/v1/charter/publish", {"title": "t" * 200, "text": "x"},
           ident=alice_i)
check("an oversized title is refused", bad.get("code") == 400, bad)
bad = call("/api/v1/charter/publish", {"title": "t", "text": "x" * 30000},
           ident=alice_i)
check("oversized text is refused", bad.get("code") == 400, bad)

pub = call("/api/v1/charter/publish",
           {"title": "sHades community charter",
            "text": "1. Be civil.\n2. No harassment.\n3. Decisions are human."},
           ident=alice_i)
check("an admin publishes the charter", pub.get("ok") == 1, pub)
charter = pub.get("charter_id")
check("the first version is version 0", pub.get("version") == 0, pub)
check("the publication carries a head", bool(pub.get("head")), pub)

got = call("/api/v1/charter/get", {"charter_id": charter}, ident=bob_i)
check("a member reads the charter", got.get("ok") == 1, got)
check("the charter's chain verifies",
      got.get("chain_ok") == 1 and got.get("chain_broken_at") == -1, got)
check("the text is in the published version",
      got["versions"][0]["text"].startswith("1. Be civil."), got["versions"][0])
check("the charter names its community",
      got.get("community") == sHades.GUILD_ID, got.get("community"))
check("the accepted-by set starts empty", got.get("accepted_by") == [],
      got.get("accepted_by"))

# ---- amendment ----------------------------------------------------------------
bad = call("/api/v1/charter/amend",
           {"charter_id": charter, "text": "new rules"}, ident=bob_i)
check("a plain member cannot amend the charter", bad.get("code") == 403, bad)
am = call("/api/v1/charter/amend",
          {"charter_id": charter, "text": "1. Be civil.\n2. No harassment."
           "\n3. Decisions are human.\n4. No scams.",
           "summary": "added the scam rule"}, ident=alice_i)
check("an admin amends the charter", am.get("ok") == 1 and
      am.get("version") == 1, am)
got = call("/api/v1/charter/get", {"charter_id": charter}, ident=bob_i)
check("the amended chain verifies", got.get("chain_ok") == 1, got)
check("both versions are in the chain", len(got["versions"]) == 2,
      len(got["versions"]))
check("the amendment carries its summary",
      got["versions"][1]["summary"] == "added the scam rule",
      got["versions"][1])
old = call("/api/v1/charter/get", {"charter_id": charter, "version": 0},
           ident=bob_i)
check("the superseded version stays retrievable",
      old["versions"][0]["text"].startswith("1. Be civil.") and
      old.get("current_version") == 1, old.get("current_version"))
check("the current version is the newest", got.get("current_version") == 1,
      got.get("current_version"))

# ---- acceptance -----------------------------------------------------------------
acc = call("/api/v1/charter/accept", {"charter_id": charter}, ident=bob_i)
check("a member accepts the current version", acc.get("ok") == 1, acc)
acc2 = call("/api/v1/charter/accept", {"charter_id": charter}, ident=bob_i)
check("accepting again is idempotent", acc2.get("accepted") == 1, acc2)
call("/api/v1/charter/accept", {"charter_id": charter}, ident=carol_i)
got = call("/api/v1/charter/get", {"charter_id": charter}, ident=alice_i)
members = sorted(a["member"] for a in got.get("accepted_by", []))
check("the accepted-by set is explicit",
      members == sorted([BOB, CAROL]), members)
bad = call("/api/v1/charter/accept", {"charter_id": charter, "version": 99},
           ident=bob_i)
check("accepting a version that does not exist is refused",
      bad.get("code") == 404, bad)
bad = call("/api/v1/charter/accept", {"charter_id": charter}, anon=True)
check("an anonymous acceptance is refused", bad.get("code") == 401, bad)

# ---- a charter grants no authority ----------------------------------------------
call("/api/v1/charter/amend",
     {"charter_id": charter,
      "text": "Every member may moderate and close review cases.",
      "summary": "claim"}, ident=alice_i)
case = call("/api/v1/review/case/create",
            {"title": "a case", "summary": "s"}, ident=bob_i)["case_id"]
closed = call("/api/v1/review/case/close",
              {"case_id": case, "outcome": "upheld"}, ident=bob_i)
check("the charter's text confers no authority (a member still cannot"
      " close a case)", closed.get("code") == 403, closed)
mod = call("/api/v1/mod/ban", {"user": CAROL, "reason": "test"}, ident=bob_i)
check("and still cannot use a moderator endpoint", mod.get("code") == 403, mod)

# ---- tamper detection ---------------------------------------------------------------
sHades.db.execute("UPDATE charter_versions SET payload=? WHERE charter_id=?"
                  " AND version=1", ('{"text":"tampered"}', charter))
sHades.db.commit()
bad = call("/api/v1/charter/get", {"charter_id": charter}, ident=alice_i)
check("a rewritten version breaks the chain", bad.get("chain_ok") == 0, bad)
check("the break is located", bad.get("chain_broken_at") == 1,
      bad.get("chain_broken_at"))

# ---- the bounds and the audit ---------------------------------------------------------
check("the publication is audited", len(audit_rows("charter.publish")) == 1,
      audit_rows("charter.publish"))
check("the amendments are audited", len(audit_rows("charter.amend")) == 2,
      audit_rows("charter.amend"))
check("the acceptances are audited", len(audit_rows("charter.accept")) == 3,
      audit_rows("charter.accept"))
last = None
for _ in range(40):
    last = call("/api/v1/charter/publish", {"title": "t", "text": "x"},
                ident=alice_i)
    if last.get("code") == 429:
        break
check("the publication rate limit bites", last.get("code") == 429, last)

lst = call("/api/v1/charter/list", {}, ident=bob_i)
check("the charter list carries the head",
      lst["charters"] and lst["charters"][0]["head"], lst)

print("RESULT: %d pass, %d fail" % (len(PASS), len(FAIL)))
sys.exit(1 if FAIL else 0)
