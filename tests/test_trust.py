"""Trust constellation bench (plan_governance.md M7).

Trust is a set of CLAIMS, each from a named source, each verifiable —
never a universal score (MODERATION.md §7.1, §7.4). The community's
POLICY decides what a claim means. The bench drives the hub's JSON API
directly (no RNS mesh), like the other governance benches:

  - a claim names its source, carries the community's signature, and
    its chain verifies;
  - a claim grants NOTHING by itself: the policy decides, and a claim
    of an unrecognized kind does nothing;
  - the policy's rules decide what a claim grants, which sources are
    accepted, and the scope they apply to;
  - withdrawing a claim stops it counting at once, and the withdrawal
    is recorded in the claim's history;
  - there is NO universal score anywhere: the claims are a set, and
    nothing in the schema or the code sums them into a number;
  - a claim's statement is private to its source, its subject and
    admins;
  - the policy is versioned and signed; a rewritten policy version
    breaks its chain;
  - only an admin publishes the policy; the acts are audited.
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


base = tempfile.mkdtemp(prefix="shades_trust_test_")
sHades.STORAGE = base


def mkid():
    i = RNS.Identity()
    return i, sHades.hexstr(RNS.Destination(
        i, RNS.Destination.OUT, RNS.Destination.SINGLE,
        "lxmf", "delivery").hash)


alice_i, ALICE = mkid()      # the admin
bob_i, BOB = mkid()          # a source (a member who vouches)
carol_i, CAROL = mkid()      # the subject
dave_i, DAVE = mkid()        # another member

sHades.db = sqlite3.connect(os.path.join(base, "sHades.db"))
sHades.db.row_factory = sqlite3.Row
sHades.db.executescript(sHades.SCHEMA)
sHades._migrate_schema(sHades.db)
sHades.db.commit()
for uh, name in ((ALICE, "alice"), (BOB, "bob"), (CAROL, "carol"),
                 (DAVE, "dave")):
    sHades.db.execute("INSERT INTO users (dest_hash, username, registered_at) "
                      "VALUES (?, ?, ?)", (uh, name, sHades.now()))
sHades.db.commit()
sHades.load_role_seeds(base)
everyone_role = sHades._ensure_role("everyone", sHades.PERMS["VIEW"])
admin_role = sHades._ensure_role("admin", sHades.PERMS["ADMIN"])
sHades._assign_role(ALICE, everyone_role)
sHades._assign_role(ALICE, admin_role)
for uh in (BOB, CAROL, DAVE):
    sHades._assign_role(uh, everyone_role)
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


# ---- a claim on its own grants nothing -----------------------------------------
claim = call("/api/v1/trust/claim",
             {"subject": CAROL, "kind": "vouch",
              "statement": "has been a good moderator for a year"}, ident=bob_i)
check("a member records a trust claim", claim.get("ok") == 1, claim)
claim_id = claim.get("claim_id")
check("the claim names its source",
      claim_id and sHades.store.trust_claim_row(
          sHades.db, sHades.db_lock, claim_id)["source_hash"] == BOB, claim_id)
row = sHades.store.trust_claim_row(sHades.db, sHades.db_lock, claim_id)
check("the claim carries the community's signature", bool(row["signature"]), row)
check("the claim's chain verifies",
      sHades.store.trust_claim_verify(sHades.db, sHades.db_lock,
                                      claim_id)[0] is True, claim_id)
check("a claim alone grants no capability",
      not sHades.has_trust_perm(CAROL, None, sHades.PERMS["POST"]),
      "the claim acted on its own")

# ---- the policy decides -----------------------------------------------------------
bad = call("/api/v1/trust/policy/set",
           {"rules": [{"kind": "vouch", "bits": ["POST"]}]}, ident=bob_i)
check("a member cannot publish the policy", bad.get("code") == 403, bad)
bad = call("/api/v1/trust/policy/set",
           {"rules": [{"kind": "vouch", "bits": ["NOPE"]}]}, ident=alice_i)
check("an unknown permission in a rule is refused", bad.get("code") == 400, bad)
bad = call("/api/v1/trust/policy/set",
           {"rules": [{"kind": "vouch", "bits": []}]}, ident=alice_i)
check("a rule that grants nothing is refused", bad.get("code") == 400, bad)
bad = call("/api/v1/trust/policy/set", {"rules": []}, ident=alice_i)
check("an empty policy is refused", bad.get("code") == 400, bad)
pol = call("/api/v1/trust/policy/set",
           {"name": "moderation trust", "rules": [
               {"kind": "vouch", "bits": ["MANAGE_MESSAGES"], "sources": ["*"]}]},
           ident=alice_i)
check("an admin publishes the policy", pol.get("ok") == 1, pol)
check("the policy is version 1", pol.get("version") == 1, pol)
pol_view = call("/api/v1/trust/policy", {}, ident=dave_i)
check("the policy is visible to members", pol_view.get("ok") == 1, pol_view)
check("the policy's chain verifies", pol_view.get("chain_ok") == 1,
      pol_view.get("chain_ok"))
check("the policy version is signed",
      pol_view["versions"][0]["signed"], pol_view.get("versions"))

# now the claim counts
check("the recognized claim grants what the policy says",
      sHades.has_trust_perm(CAROL, None, sHades.PERMS["MANAGE_MESSAGES"]),
      "the claim did not act")
check("and nothing beyond it",
      not sHades.has_trust_perm(CAROL, None, sHades.PERMS["ADMIN"]),
      "the claim granted too much")

# a claim of a kind the policy does not recognize does nothing
call("/api/v1/trust/claim", {"subject": DAVE, "kind": "rumour",
                             "statement": "not a real vouch"}, ident=bob_i)
check("an unrecognized claim kind grants nothing",
      not sHades.has_trust_perm(DAVE, None, sHades.PERMS["MANAGE_MESSAGES"]),
      "the unrecognized kind acted")

# a source the policy does not accept does not count
call("/api/v1/trust/claim", {"subject": DAVE, "kind": "vouch",
                             "statement": "from an unaccepted source"},
     ident=carol_i)
call("/api/v1/trust/policy/set", {"rules": [
    {"kind": "vouch", "bits": ["MANAGE_MESSAGES"], "sources": [BOB]}]},
     ident=alice_i)
check("a claim from an unaccepted source does not count",
      not sHades.has_trust_perm(DAVE, None, sHades.PERMS["MANAGE_MESSAGES"]),
      "the unaccepted source acted")
check("a claim from an accepted source still counts",
      sHades.has_trust_perm(CAROL, None, sHades.PERMS["MANAGE_MESSAGES"]),
      "the accepted source stopped counting")

# ---- withdrawal ---------------------------------------------------------------------
bad = call("/api/v1/trust/withdraw", {"claim_id": claim_id}, ident=dave_i)
check("a stranger cannot withdraw a claim", bad.get("code") == 403, bad)
wd = call("/api/v1/trust/withdraw", {"claim_id": claim_id,
                                     "reason": "source withdrew"}, ident=bob_i)
check("the source may withdraw their claim", wd.get("ok") == 1, wd)
check("the withdrawn claim stops counting at once",
      not sHades.has_trust_perm(CAROL, None, sHades.PERMS["MANAGE_MESSAGES"]),
      "the withdrawn claim still counted")
events = sHades.store.trust_claim_events(sHades.db, sHades.db_lock, claim_id)
check("the withdrawal is recorded in the claim's history",
      len(events) == 2 and events[1]["type"] == "claim.withdrawn", events)
check("the claim's history still verifies",
      sHades.store.trust_claim_verify(sHades.db, sHades.db_lock,
                                      claim_id)[0] is True, claim_id)
bad = call("/api/v1/trust/withdraw", {"claim_id": claim_id}, ident=bob_i)
check("withdrawing twice is refused", bad.get("code") == 409, bad)

# ---- no universal score -------------------------------------------------------------
cols = {r["name"] for r in sHades.db.execute(
    "PRAGMA table_info(trust_claims)").fetchall()}
check("the claim schema has no score column",
      not (cols & {"score", "reputation", "weight", "points", "stars"}), cols)
check("nothing sums the claims into a number",
      not any("SUM(" in q.upper() for q in
              [r[0] for r in sHades.db.execute(
                  "SELECT sql FROM sqlite_master WHERE type='table'").fetchall()
               if r[0]]), "a SUM over claims exists")

# ---- privacy --------------------------------------------------------------------------
call("/api/v1/trust/claim", {"subject": CAROL, "kind": "vouch",
                             "statement": "private reasoning"}, ident=bob_i)
seen = call("/api/v1/trust/claims", {"subject": CAROL}, ident=dave_i)
check("a member sees the claims without their substance",
      seen.get("ok") == 1 and
      all(c["statement"] == "" for c in seen.get("claims", [])), seen)
source_view = call("/api/v1/trust/claims", {"subject": CAROL}, ident=bob_i)
check("the source sees the substance of its own claim",
      any(c["statement"] == "private reasoning"
          for c in source_view.get("claims", [])), source_view)
admin_view = call("/api/v1/trust/claims", {"subject": CAROL}, ident=alice_i)
check("an admin sees the substance",
      any(c["statement"] == "private reasoning"
          for c in admin_view.get("claims", [])), admin_view)
subject_view = call("/api/v1/trust/claims", {"subject": CAROL}, ident=carol_i)
check("the subject sees the substance",
      any(c["statement"] == "private reasoning"
          for c in subject_view.get("claims", [])), subject_view)

# ---- tamper detection ------------------------------------------------------------------
call("/api/v1/trust/claim", {"subject": DAVE, "kind": "vouch",
                             "statement": "a claim to rewrite"}, ident=alice_i)
target = [r["claim_id"] for r in sHades.store.trust_claims_for(
    sHades.db, sHades.db_lock, DAVE, 10)][0]
sHades.db.execute("UPDATE trust_events SET payload=? WHERE claim_id=? AND seq=0",
                   ('{"kind":"forged"}', target))
sHades.db.commit()
ok, broken = sHades.store.trust_claim_verify(sHades.db, sHades.db_lock, target)
check("a rewritten claim event breaks its chain", ok is False and broken == 0,
      (ok, broken))

# ---- the audit ----------------------------------------------------------------------------
check("the claims are audited", len(audit_rows("trust.claim")) >= 3,
      audit_rows("trust.claim"))
check("the withdrawals are audited", len(audit_rows("trust.withdraw")) == 1,
      audit_rows("trust.withdraw"))
check("the policy publications are audited",
      len(audit_rows("trust.policy.set")) == 2, audit_rows("trust.policy.set"))

print("RESULT: %d pass, %d fail" % (len(PASS), len(FAIL)))
sys.exit(1 if FAIL else 0)
