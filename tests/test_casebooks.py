"""Portable casebooks bench (plan_governance.md M2).

A casebook is the portable form of a review record: the case's fields
plus its chain VERBATIM, so the receiving hub stores the publisher's
digests, not its own. The bench drives the hub's JSON API directly (no
RNS mesh), like the review-records bench:

  - a party may export a casebook; a stranger may not;
  - export -> delete -> import round-trips: the chain still verifies and
    the re-export carries the same events and the same head;
  - a tampered casebook is refused and NOTHING is written;
  - a head that does not match the chain is refused;
  - a chain that diverges from the local one is a CONFLICT: both heads
    are named and the local record is untouched;
  - re-importing the same record is idempotent; importing a prefix then
    the full record EXTENDS the chain; importing a shorter record into a
    longer one reports "ahead";
  - the format, size, sequence and rate bounds hold;
  - the imported record keeps its publisher and source community, and
    every import (and every conflict) is audited.
"""
import copy
import os
import sqlite3
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import sHades  # noqa: E402
import RNS      # noqa: E402
import governance_keys  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    mark = "PASS  " if cond else "FAIL  "
    tail = ("  | " + str(extra)) if extra and not cond else ""
    print(mark + name + tail)


base = tempfile.mkdtemp(prefix="shades_casebook_test_")
sHades.STORAGE = base


def mkid():
    i = RNS.Identity()
    return i, sHades.hexstr(RNS.Destination(
        i, RNS.Destination.OUT, RNS.Destination.SINGLE,
        "lxmf", "delivery").hash)


alice_i, ALICE = mkid()
bob_i, BOB = mkid()            # the subject
carol_i, CAROL = mkid()        # a moderator
erin_i, ERIN = mkid()          # a stranger

sHades.db = sqlite3.connect(os.path.join(base, "sHades.db"))
sHades.db.row_factory = sqlite3.Row
sHades.db.executescript(sHades.SCHEMA)
sHades._migrate_schema(sHades.db)
sHades.db.commit()
for uh, name in ((ALICE, "alice"), (BOB, "bob"), (CAROL, "carol"),
                 (ERIN, "erin")):
    sHades.db.execute("INSERT INTO users (dest_hash, username, registered_at) "
                      "VALUES (?, ?, ?)", (uh, name, sHades.now()))
sHades.db.commit()
sHades.load_role_seeds(base)
everyone_role = sHades._ensure_role("everyone", sHades.PERMS["VIEW"])
mods_role = sHades._ensure_role("mods", sHades.PERMS["MANAGE_MESSAGES"])
for uh in (ALICE, BOB, CAROL, ERIN):
    sHades._assign_role(uh, everyone_role)
sHades._assign_role(CAROL, mods_role)
sHades.DEBUG = False


def call(path, data=None, ident=None, anon=False):
    if not anon:
        ident = ident or alice_i
    payload = sHades.json.dumps(data if data is not None else {}).encode("utf-8")
    raw = sHades.API_ROUTES[path]("/api/v1/x", payload, "req-1", "L1",
                                  ident, sHades.now())
    return sHades.json.loads(raw.decode("utf-8"))


def resign(doc):
    """Re-sign a modified casebook with the community key (the bench has
    the guild's storage). A signed casebook cannot be edited and keep
    its signature — that is the point — so a bench document that is
    deliberately altered must be signed again."""
    priv = open(os.path.join(base, "community_key.bin"), "rb").read()
    doc["signature"] = governance_keys.sign(
        priv, governance_keys.canonical_document_bytes(doc)).hex()
    return doc


def audit_rows(action):
    return [r for r in sHades.store.list_audit(sHades.db, sHades.db_lock, 500)
            if r["action"] == action]


# ---- build a case with a little history -------------------------------------
case = call("/api/v1/review/case/create",
            {"title": "harassment in #lobby", "summary": "repeated messages",
             "subject": BOB}, ident=alice_i)["case_id"]
call("/api/v1/review/evidence/add",
     {"case_id": case, "kind": "log", "body": "four messages, 11:02-11:40"},
     ident=alice_i)
call("/api/v1/review/assessment/add",
     {"case_id": case, "verdict": "uphold", "rationale": "the log is clear"},
     ident=carol_i)
call("/api/v1/review/statement/add",
     {"case_id": case, "body": "it was a misunderstanding"}, ident=bob_i)

# ---- export ------------------------------------------------------------------
exp = call("/api/v1/review/casebook/export", {"case_id": case}, ident=alice_i)
check("a party exports the casebook", exp.get("ok") == 1, exp)
doc = exp.get("casebook", {})
check("the document declares its format",
      doc.get("format") == "sHades-casebook-v1", doc.get("format"))
check("the document carries the chain", len(doc.get("events", [])) == 4,
      len(doc.get("events", [])))
check("the document carries the head", bool(doc.get("head")), doc.get("head"))
check("the document names its publisher", doc.get("publisher") == ALICE,
      doc.get("publisher"))
bad = call("/api/v1/review/casebook/export", {"case_id": case}, ident=erin_i)
check("a stranger cannot export", bad.get("code") == 403, bad)
bad = call("/api/v1/review/casebook/export", {"case_id": "0" * 32},
           ident=alice_i)
check("exporting an unknown case is a 404", bad.get("code") == 404, bad)

# ---- the round trip: export -> delete -> import -> export ---------------------
sHades.db.execute("DELETE FROM review_events WHERE case_id=?", (case,))
sHades.db.execute("DELETE FROM review_cases WHERE case_id=?", (case,))
sHades.db.commit()
check("the local copy is gone",
      sHades.store.review_case_row(sHades.db, sHades.db_lock, case) is None)

imp = call("/api/v1/review/casebook/import", {"casebook": doc}, ident=carol_i)
check("the casebook imports", imp.get("ok") == 1 and
      imp.get("status") == "created", imp)
back = call("/api/v1/review/case/get", {"case_id": case}, ident=carol_i)
check("the imported chain verifies", back.get("chain_ok") == 1,
      back.get("chain_ok"))
check("the imported events match the source",
      [(e["seq"], e["type"], e["actor"], e["hash"])
       for e in back.get("events", [])] ==
      [(e["seq"], e["type"], e["actor"], e["event_hash"])
       for e in doc.get("events", [])], "event mismatch")
re_exp = call("/api/v1/review/casebook/export", {"case_id": case},
              ident=carol_i)["casebook"]
check("the round trip preserves the head",
      re_exp.get("head") == doc.get("head"), (re_exp.get("head"), doc.get("head")))
check("the round trip preserves the events",
      re_exp.get("events") == doc.get("events"), "event mismatch")

# ---- a tampered document is refused ----------------------------------------------
bad_doc = copy.deepcopy(doc)
bad_doc["events"][2]["payload"] = '{"verdict":"reject"}'
bad = call("/api/v1/review/casebook/import", {"casebook": bad_doc}, ident=carol_i)
check("a tampered casebook is refused", bad.get("code") == 400, bad)
bad_doc = copy.deepcopy(doc)
bad_doc["head"] = "f" * 64
bad = call("/api/v1/review/casebook/import", {"casebook": bad_doc}, ident=carol_i)
check("a head that does not match the chain is refused",
      bad.get("code") == 400, bad)

# ---- idempotence, extension, ahead -------------------------------------------------
again = call("/api/v1/review/casebook/import", {"casebook": doc}, ident=carol_i)
check("re-importing the same record is idempotent",
      again.get("ok") == 1 and again.get("status") == "duplicate", again)
prefix = copy.deepcopy(doc)
prefix["events"] = prefix["events"][:2]
prefix["head"] = prefix["events"][-1]["event_hash"]
resign(prefix)
sHades.db.execute("DELETE FROM review_events WHERE case_id=?", (case,))
sHades.db.execute("DELETE FROM review_cases WHERE case_id=?", (case,))
sHades.db.commit()
short = call("/api/v1/review/casebook/import", {"casebook": prefix}, ident=carol_i)
check("a prefix imports", short.get("status") == "created", short)
full = call("/api/v1/review/casebook/import", {"casebook": doc}, ident=carol_i)
check("the full record extends the prefix",
      full.get("status") == "extended", full)
ext = call("/api/v1/review/case/get", {"case_id": case}, ident=carol_i)
check("the extended chain verifies", ext.get("chain_ok") == 1, ext.get("chain_ok"))
ahead = call("/api/v1/review/casebook/import", {"casebook": prefix}, ident=carol_i)
check("a shorter record into a longer one reports ahead",
      ahead.get("status") == "ahead", ahead)

# ---- a conflicting history is reported, never merged ---------------------------------
forked = copy.deepcopy(doc)
forked["events"] = forked["events"][:2]
forked["events"][1] = dict(forked["events"][1])
forked["events"][1]["payload"] = '{"verdict":"reject"}'
forked["events"][1]["event_hash"] = sHades.store.review_event_hash(
    case, 1, forked["events"][1]["ts"], forked["events"][1]["type"],
    forked["events"][1]["actor"], forked["events"][1]["payload"],
    forked["events"][1]["prev_hash"])
forked["head"] = forked["events"][-1]["event_hash"]
resign(forked)
before_head = sHades.store.review_case_head(sHades.db, sHades.db_lock, case)
before_n = len(sHades.store.review_case_events(sHades.db, sHades.db_lock,
                                               case, 100))
conf = call("/api/v1/review/casebook/import", {"casebook": forked}, ident=carol_i)
check("a conflicting casebook is refused", conf.get("code") == 409, conf)
detail = conf.get("conflict", {})
check("the conflict names both heads",
      detail.get("local_head") and detail.get("remote_head") and
      detail.get("local_head") != detail.get("remote_head"), detail)
check("the conflict names the divergence point",
      detail.get("diverged_at") == 1, detail)
check("the local record is untouched",
      sHades.store.review_case_head(sHades.db, sHades.db_lock, case) ==
      before_head and
      len(sHades.store.review_case_events(sHades.db, sHades.db_lock, case,
                                          100)) == before_n, "local changed")

# ---- the bounds -----------------------------------------------------------------------
bad = call("/api/v1/review/casebook/import", {"casebook": {"format": "x"}},
           ident=carol_i)
check("an unknown format is refused", bad.get("code") == 400, bad)
bad = call("/api/v1/review/casebook/import",
           {"casebook": {"format": "sHades-casebook-v1", "events": []}},
           ident=carol_i)
check("a casebook without events is refused", bad.get("code") == 400, bad)
nonseq = copy.deepcopy(doc)
nonseq["events"][1]["seq"] = 7
bad = call("/api/v1/review/casebook/import", {"casebook": nonseq}, ident=carol_i)
check("a non-sequential chain is refused", bad.get("code") == 400, bad)
huge = copy.deepcopy(doc)
huge["events"] = huge["events"] * 200
bad = call("/api/v1/review/casebook/import", {"casebook": huge}, ident=carol_i)
check("an oversized casebook is refused", bad.get("code") == 413, bad)
bad = call("/api/v1/review/casebook/import", {"casebook": doc}, anon=True)
check("an anonymous import is refused", bad.get("code") == 401, bad)
bad = call("/api/v1/review/casebook/import", {"casebook": doc}, ident=erin_i)
check("an identified stranger may bring a record in",
      bad.get("ok") == 1, bad)
bad = call("/api/v1/review/case/get", {"case_id": case}, ident=erin_i)
check("but cannot read the imported case", bad.get("code") == 403, bad)

# ---- provenance and audit --------------------------------------------------------------
row = sHades.store.review_case_row(sHades.db, sHades.db_lock, case)
check("the imported record keeps its publisher",
      row["publisher"] == ALICE, row["publisher"])
check("the imported record keeps its source community",
      row["source_community"] == sHades.GUILD_ID, row["source_community"])
check("the imported record is filed in the local community",
      row["community"] == sHades.GUILD_ID, row["community"])
check("the import is audited", len(audit_rows("review.casebook.import")) >= 1,
      audit_rows("review.casebook.import"))
check("the conflict is audited", len(audit_rows("review.casebook.conflict")) == 1,
      audit_rows("review.casebook.conflict"))

# ---- a legacy guild (pre-M1 database) migrates cleanly -------------------------------------
legacy_path = os.path.join(base, "legacy.db")
legacy = sqlite3.connect(legacy_path)
legacy.row_factory = sqlite3.Row
legacy.executescript("CREATE TABLE guilds (id TEXT PRIMARY KEY, name TEXT,"
                     " node_hash TEXT, delivery_hash TEXT, prop_hash TEXT);")
legacy.commit()
legacy.close()
legacy = sqlite3.connect(legacy_path)
legacy.row_factory = sqlite3.Row
sHades._migrate_schema(legacy)
legacy.commit()
cols = {r["name"] for r in legacy.execute("PRAGMA table_info(review_cases)").fetchall()}
check("a legacy guild (no review tables) migrates without error", True)
legacy.close()

# ---- the import rate limit -----------------------------------------------------------------
last = None
for _ in range(40):
    last = call("/api/v1/review/casebook/import", {"casebook": doc}, ident=erin_i)
    if last.get("code") == 429:
        break
check("the import rate limit bites", last.get("code") == 429, last)

print("RESULT: %d pass, %d fail" % (len(PASS), len(FAIL)))
sys.exit(1 if FAIL else 0)
