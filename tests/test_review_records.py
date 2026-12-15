"""Review records bench (plan_governance.md M1: signed portable records).

A review case is a private, hash-chained record — not a chat message.
The bench drives the hub's JSON API directly (no RNS mesh), like the
voice-room bench:

  - a case opens with a chain event, and the chain verifies;
  - a case is confidential: a stranger cannot read it, the opener, the
    subject, an assessor and the moderators can;
  - evidence attaches with its own digest;
  - assessments are moderator-only, with a bounded verdict set;
  - dissent is preserved: two assessors keep both positions, and a
    revised assessment replaces the projection but leaves the earlier
    event in the history;
  - the participant can answer; nobody else can speak for them;
  - closing is moderator-only, needs a valid outcome, and freezes the
    record (no further evidence) while keeping it readable;
  - a rewritten event breaks the chain and the break is located;
  - the bounds hold (title/summary/body sizes, bad subject hash, rate
    limit) and every privileged action is audited.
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


base = tempfile.mkdtemp(prefix="shades_review_test_")
sHades.STORAGE = base


def mkid():
    i = RNS.Identity()
    return i, sHades.hexstr(RNS.Destination(
        i, RNS.Destination.OUT, RNS.Destination.SINGLE,
        "lxmf", "delivery").hash)


alice_i, ALICE = mkid()
bob_i, BOB = mkid()            # the subject of the case
carol_i, CAROL = mkid()        # a moderator
dave_i, DAVE = mkid()          # promoted to moderator later in the bench
erin_i, ERIN = mkid()          # a stranger, always

sHades.db = sqlite3.connect(os.path.join(base, "sHades.db"))
sHades.db.row_factory = sqlite3.Row
sHades.db.executescript(sHades.SCHEMA)
sHades._migrate_schema(sHades.db)
sHades.db.commit()
for uh, name in ((ALICE, "alice"), (BOB, "bob"), (CAROL, "carol"),
                 (DAVE, "dave"), (ERIN, "erin")):
    sHades.db.execute("INSERT INTO users (dest_hash, username, registered_at) "
                      "VALUES (?, ?, ?)", (uh, name, sHades.now()))
sHades.db.commit()
sHades.load_role_seeds(base)
everyone_role = sHades._ensure_role("everyone", sHades.PERMS["VIEW"])
mods_role = sHades._ensure_role("mods", sHades.PERMS["MANAGE_MESSAGES"])
for uh in (ALICE, BOB, CAROL, DAVE, ERIN):
    sHades._assign_role(uh, everyone_role)
sHades._assign_role(CAROL, mods_role)
sHades.DEBUG = False


def call(path, data=None, ident=None):
    ident = ident or alice_i
    payload = sHades.json.dumps(data if data is not None else {}).encode("utf-8")
    raw = sHades.API_ROUTES[path]("/api/v1/x", payload, "req-1", "L1",
                                  ident, sHades.now())
    return sHades.json.loads(raw.decode("utf-8"))


def audit_rows(action):
    return [r for r in sHades.store.list_audit(sHades.db, sHades.db_lock, 500)
            if r["action"] == action]


# ---- open a case -----------------------------------------------------------
r = call("/api/v1/review/case/create",
         {"title": "spam in #general", "summary": "repeated link posts",
          "subject": BOB})
check("a case opens", r.get("ok") == 1 and r.get("case_id"), r)
case = r.get("case_id")
check("the case carries a chain head", bool(r.get("head")), r)

bad = call("/api/v1/review/case/create", {"title": "", "summary": "x"})
check("an empty title is refused", bad.get("code") == 400, bad)
bad = call("/api/v1/review/case/create",
           {"title": "t" * 200, "summary": "x"})
check("an oversized title is refused", bad.get("code") == 400, bad)
bad = call("/api/v1/review/case/create",
           {"title": "t", "summary": "s" * 5000})
check("an oversized summary is refused", bad.get("code") == 400, bad)
bad = call("/api/v1/review/case/create",
           {"title": "t", "summary": "s", "subject": "not-a-hash"})
check("a malformed subject hash is refused", bad.get("code") == 400, bad)

# ---- confidentiality --------------------------------------------------------
seen = call("/api/v1/review/case/get", {"case_id": case}, ident=alice_i)
check("the opener reads the case", seen.get("ok") == 1, seen)
check("the chain verifies", seen.get("chain_ok") == 1 and
      seen.get("chain_broken_at") == -1, seen.get("chain_ok"))
check("the opening is the first event",
      len(seen.get("events", [])) == 1 and
      seen["events"][0]["type"] == "case.opened", seen.get("events"))
stranger = call("/api/v1/review/case/get", {"case_id": case}, ident=erin_i)
check("a stranger cannot read the case", stranger.get("code") == 403, stranger)
subject = call("/api/v1/review/case/get", {"case_id": case}, ident=bob_i)
check("the subject reads the case", subject.get("ok") == 1, subject)
mod = call("/api/v1/review/case/get", {"case_id": case}, ident=carol_i)
check("a moderator reads the case", mod.get("ok") == 1, mod)

# ---- evidence ----------------------------------------------------------------
ev = call("/api/v1/review/evidence/add",
          {"case_id": case, "kind": "screenshot",
           "body": "three identical posts at 10:02, 10:05, 10:09"},
          ident=alice_i)
check("evidence attaches", ev.get("ok") == 1 and ev.get("digest"), ev)
bad = call("/api/v1/review/evidence/add",
           {"case_id": case, "body": ""}, ident=alice_i)
check("empty evidence is refused", bad.get("code") == 400, bad)
bad = call("/api/v1/review/evidence/add",
           {"case_id": case, "body": "x" * 5000}, ident=alice_i)
check("oversized evidence is refused", bad.get("code") == 400, bad)
bad = call("/api/v1/review/evidence/add",
           {"case_id": case, "body": "sneaky"}, ident=erin_i)
check("a stranger cannot attach evidence", bad.get("code") == 403, bad)

# ---- assessments and dissent --------------------------------------------------
bad = call("/api/v1/review/assessment/add",
           {"case_id": case, "verdict": "uphold"}, ident=alice_i)
check("a non-moderator cannot assess", bad.get("code") == 403, bad)
bad = call("/api/v1/review/assessment/add",
           {"case_id": case, "verdict": "maybe"}, ident=carol_i)
check("an unknown verdict is refused", bad.get("code") == 400, bad)
a1 = call("/api/v1/review/assessment/add",
          {"case_id": case, "verdict": "uphold",
           "rationale": "the pattern is established"}, ident=carol_i)
check("a moderator assesses", a1.get("ok") == 1, a1)
a2 = call("/api/v1/review/assessment/add",
          {"case_id": case, "verdict": "escalate",
           "rationale": "the pattern repeats elsewhere"}, ident=carol_i)
check("a revised assessment is accepted", a2.get("ok") == 1, a2)

case_now = call("/api/v1/review/case/get", {"case_id": case}, ident=carol_i)
assessments = case_now.get("assessments", [])
check("the projection holds the current assessment",
      len(assessments) == 1 and assessments[0]["verdict"] == "escalate",
      assessments)
evs = case_now.get("events", [])
check("the history keeps both assessments",
      len([e for e in evs if e["type"] == "assessment.added"]) == 2,
      [e["type"] for e in evs])
check("the chain still verifies after the revision",
      case_now.get("chain_ok") == 1, case_now.get("chain_ok"))

# a second reviewer keeping a different position (dissent preserved)
sHades._assign_role(DAVE, mods_role)
dissent = call("/api/v1/review/assessment/add",
               {"case_id": case, "verdict": "reject",
                "rationale": "single account, no pattern"}, ident=dave_i)
check("a second reviewer may dissent", dissent.get("ok") == 1, dissent)
case_now = call("/api/v1/review/case/get", {"case_id": case}, ident=carol_i)
check("both reviewers' positions are kept",
      len(case_now.get("assessments", [])) == 2,
      case_now.get("assessments"))

# ---- the participant's response -------------------------------------------------
st = call("/api/v1/review/statement/add",
          {"case_id": case, "body": "the posts were mine, I am sorry"},
          ident=bob_i)
check("the subject can answer", st.get("ok") == 1, st)
bad = call("/api/v1/review/statement/add",
           {"case_id": case, "body": "they said it was fine"}, ident=erin_i)
check("a stranger cannot add a statement", bad.get("code") == 403, bad)
own = call("/api/v1/review/statement/add",
           {"case_id": case, "body": "I filed the report, with the logs"},
           ident=alice_i)
check("the opener may file their own statement", own.get("ok") == 1, own)
stmts = call("/api/v1/review/case/get",
             {"case_id": case}, ident=carol_i).get("statements", [])
check("each statement is attributed to its author",
      sorted(s["participant"] for s in stmts) == sorted([ALICE, BOB]),
      [s["participant"] for s in stmts])

# ---- closing ---------------------------------------------------------------------
bad = call("/api/v1/review/case/close",
           {"case_id": case, "outcome": "upheld"}, ident=alice_i)
check("a non-moderator cannot close", bad.get("code") == 403, bad)
bad = call("/api/v1/review/case/close",
           {"case_id": case, "outcome": "whatever"}, ident=carol_i)
check("an unknown outcome is refused", bad.get("code") == 400, bad)
cl = call("/api/v1/review/case/close",
          {"case_id": case, "outcome": "upheld"}, ident=carol_i)
check("a moderator closes the case", cl.get("ok") == 1, cl)
after = call("/api/v1/review/case/get", {"case_id": case}, ident=carol_i)
check("the closed case is still readable", after.get("ok") == 1, after)
check("the close is in the chain",
      after["events"][-1]["type"] == "case.closed",
      [e["type"] for e in after["events"]])
frozen = call("/api/v1/review/evidence/add",
              {"case_id": case, "body": "late evidence"}, ident=alice_i)
check("a closed case takes no more evidence", frozen.get("code") == 409, frozen)
frozen = call("/api/v1/review/assessment/add",
              {"case_id": case, "verdict": "uphold"}, ident=carol_i)
check("a closed case takes no more assessments", frozen.get("code") == 409, frozen)

# ---- the chain detects a rewritten history ---------------------------------------
tampered = call("/api/v1/review/case/create",
                {"title": "a second case", "summary": "s"}, ident=alice_i)
tcase = tampered["case_id"]
call("/api/v1/review/evidence/add", {"case_id": tcase, "body": "first"},
     ident=alice_i)
call("/api/v1/review/assessment/add", {"case_id": tcase, "verdict": "uphold"},
     ident=carol_i)
sHades.db.execute("UPDATE review_events SET payload=? WHERE case_id=? AND seq=1",
                  ('{"verdict":"reject"}', tcase))
sHades.db.commit()
tview = call("/api/v1/review/case/get", {"case_id": tcase}, ident=carol_i)
check("a rewritten event breaks the chain", tview.get("chain_ok") == 0, tview)
check("the break is located", tview.get("chain_broken_at") == 1,
      tview.get("chain_broken_at"))

# ---- the case list is per-viewer ---------------------------------------------------
lst = call("/api/v1/review/case/list", {}, ident=erin_i)
check("a stranger's case list is empty", lst.get("cases") == [], lst)
lst = call("/api/v1/review/case/list", {}, ident=carol_i)
check("a moderator sees the cases they may read", len(lst.get("cases", [])) >= 2,
      lst)

# ---- audit --------------------------------------------------------------------------
check("the case creation is audited", len(audit_rows("review.case.create")) == 2,
      audit_rows("review.case.create"))
check("the assessment is audited", len(audit_rows("review.assessment.add")) >= 1,
      audit_rows("review.assessment.add"))
check("the close is audited", len(audit_rows("review.case.close")) == 1,
      audit_rows("review.case.close"))

# ---- rate limit ------------------------------------------------------------------------
last = None
for _ in range(40):
    last = call("/api/v1/review/case/create",
                {"title": "spam", "summary": "s"}, ident=erin_i)
    if last.get("code") == 429:
        break
check("the case-opening rate limit bites", last.get("code") == 429, last)

print("RESULT: %d pass, %d fail" % (len(PASS), len(FAIL)))
sys.exit(1 if FAIL else 0)
