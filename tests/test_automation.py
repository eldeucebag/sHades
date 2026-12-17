"""Attributed automation bench (plan_governance.md M11).

Automation may ASSIST a review; it never decides one (MODERATION.md
§12, §4.4; SECURITY.md §16 Automation). The bench drives the hub's
JSON API directly (no RNS mesh), like the other governance benches:

  - a suggestion requires a valid hub-signed grant, and it names both
    the automation and the grant it acted under;
  - an automation is REFUSED where a human decision is recorded — it
    cannot open a case, set a verdict, or close a case;
  - a suggestion is stored APART from the assessments: it can never be
    mistaken for a verdict, and the human's assessment is stored
    separately;
  - every automated action is recorded in the attribution log with its
    grant;
  - a forged or absent grant is refused;
  - the action is audited.
"""
import os
import sqlite3
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import sHades         # noqa: E402
import RNS            # noqa: E402
import applet_grants  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    mark = "PASS  " if cond else "FAIL  "
    tail = ("  | " + str(extra)) if extra and not cond else ""
    print(mark + name + tail)


base = tempfile.mkdtemp(prefix="shades_automation_test_")
sHades.STORAGE = base


def mkid():
    i = RNS.Identity()
    return i, sHades.hexstr(RNS.Destination(
        i, RNS.Destination.OUT, RNS.Destination.SINGLE,
        "lxmf", "delivery").hash)


alice_i, ALICE = mkid()      # the admin (a human reviewer)
bob_i, BOB = mkid()          # the automation's owner identity

sHades.db = sqlite3.connect(os.path.join(base, "sHades.db"))
sHades.db.row_factory = sqlite3.Row
sHades.db.executescript(sHades.SCHEMA)
sHades._migrate_schema(sHades.db)
sHades.db.commit()
for uh, name in ((ALICE, "alice"), (BOB, "bob")):
    sHades.db.execute("INSERT INTO users (dest_hash, username, registered_at) "
                      "VALUES (?, ?, ?)", (uh, name, sHades.now()))
sHades.db.commit()
sHades.load_role_seeds(base)
everyone_role = sHades._ensure_role("everyone", sHades.PERMS["VIEW"])
admin_role = sHades._ensure_role("admin", sHades.PERMS["ADMIN"])
sHades._assign_role(ALICE, everyone_role)
sHades._assign_role(ALICE, admin_role)
sHades._assign_role(BOB, everyone_role)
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


# the hub's grant secret (the same one the applet endpoints use)
secret = applet_grants.ensure_secret(sHades._cfg_get, sHades._cfg_set)
key = applet_grants.public_key(secret)
grant = applet_grants.issue_grant(secret, "review", BOB,
                                  ["review_suggest"], ttl_s=600)

# ---- a human opens a case ------------------------------------------------------
case = call("/api/v1/review/case/create",
            {"title": "a case", "summary": "s", "subject": BOB},
            ident=alice_i)
check("a human opens a case", case.get("ok") == 1, case)
case_id = case["case_id"]

# ---- a suggestion needs a valid grant ---------------------------------------------
bad = call("/api/v1/review/suggestion/add",
           {"case_id": case_id, "kind": "similarity",
            "body": "three earlier cases look alike"}, ident=bob_i)
check("a suggestion without a grant is refused", bad.get("code") == 403, bad)
bad = call("/api/v1/review/suggestion/add",
           {"case_id": case_id, "body": "x", "grant": "not-a-grant"},
           ident=bob_i)
check("a forged grant is refused", bad.get("code") == 403, bad)
bad = call("/api/v1/review/suggestion/add",
           {"case_id": case_id, "body": "x", "grant": grant}, ident=alice_i)
check("a grant issued to another viewer is refused", bad.get("code") == 403, bad)

sug = call("/api/v1/review/suggestion/add",
           {"case_id": case_id, "kind": "similarity",
            "body": "three earlier cases look alike",
            "automation_name": "case-similarity",
            "grant": grant, "page": "review"}, ident=bob_i)
check("an automation under a valid grant contributes a suggestion",
      sug.get("ok") == 1, sug)

view = call("/api/v1/review/case/get", {"case_id": case_id}, ident=alice_i)
check("the case view lists the suggestion apart from the assessments",
      len(view.get("suggestions", [])) == 1 and
      view.get("assessments") == [], view.get("suggestions"))
one = view["suggestions"][0]
check("the suggestion names its automation", one["automation"] == BOB, one)
check("the suggestion names the grant it acted under",
      one["grant"] and one["capability"] == "review_suggest", one)
check("the suggestion is not a verdict",
      all("verdict" not in s for s in view["suggestions"]), view["suggestions"])

# ---- the attribution log ---------------------------------------------------------
rows = sHades.store.automation_actions_for(
    sHades.db, sHades.db_lock, case_id, 10)
check("the automated action is recorded with its grant",
      len(rows) == 1 and rows[0]["automation_hash"] == BOB
      and rows[0]["grant_fingerprint"]
      and rows[0]["capability"] == "review_suggest", rows)

# ---- automation cannot decide ------------------------------------------------------
bad = call("/api/v1/review/assessment/add",
           {"case_id": case_id, "verdict": "uphold", "grant": grant,
            "page": "review"}, ident=bob_i)
check("an automation cannot set a verdict", bad.get("code") == 403 and
      bad.get("automation") is True, bad)
bad = call("/api/v1/review/case/close",
           {"case_id": case_id, "outcome": "upheld", "grant": grant,
            "page": "review"}, ident=bob_i)
check("an automation cannot close a case", bad.get("code") == 403 and
      bad.get("automation") is True, bad)
bad = call("/api/v1/review/case/create",
           {"title": "t", "summary": "s", "grant": grant,
            "page": "review"},
           ident=bob_i)
check("an automation cannot open a case", bad.get("code") == 403 and
      bad.get("automation") is True, bad)

# ---- the human's decision stands separately ------------------------------------------
payload = {"case_id": case_id, "verdict": "uphold",
           "rationale": "the pattern is established"}
human = call("/api/v1/review/assessment/add", payload, ident=alice_i)
check("the human assesses the case", human.get("ok") == 1, human)
view = call("/api/v1/review/case/get", {"case_id": case_id}, ident=alice_i)
check("the assessment and the suggestion are stored apart",
      len(view.get("assessments", [])) == 1 and
      len(view.get("suggestions", [])) == 1, view)
check("the assessment is the human's",
      view["assessments"][0]["reviewer"] == ALICE, view.get("assessments"))

# ---- the audit ---------------------------------------------------------------------
check("the suggestion is audited", len(audit_rows("review.suggestion.add")) == 1,
      audit_rows("review.suggestion.add"))

print("RESULT: %d pass, %d fail" % (len(PASS), len(FAIL)))
sys.exit(1 if FAIL else 0)
