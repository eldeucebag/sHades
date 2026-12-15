"""Delegation and stewardship bench (plan_governance.md M4).

A delegation certificate is explicit (delegator, delegate, scope, bits,
expiry), it never confers more than the delegator holds, and it stops
conferring the moment it is revoked, lapses, or the delegator loses the
underlying authority (MODERATION.md §4.3, §15). The bench drives the
hub's JSON API directly (no RNS mesh), like the other governance
benches:

  - a member cannot delegate what they do not hold;
  - a certificate grants the delegate the capability, and the delegate
    can act with it (a real moderator action, not a flag);
  - the certificate is visible to the delegate;
  - revocation stops the capability IMMEDIATELY (the delegate is refused
    the same action again);
  - a lapsed certificate confers nothing (expiry is checked at use
    time, not only at issue time);
  - a delegator who loses the authority stops conferring it;
  - a delegate cannot re-delegate what they were given;
  - only the delegator, an admin, or the delegate may revoke;
  - the certificate's chain is verifiable and a rewritten event breaks
    it;
  - the bounds hold and every act is audited;
  - a stewardship declaration is visible, grants nothing, and can be
    withdrawn by the steward or an admin.
"""
import os
import sqlite3
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import sHades  # noqa: E402
import RNS      # noqa: E402

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    mark = "PASS  " if cond else "FAIL  "
    tail = ("  | " + str(extra)) if extra and not cond else ""
    print(mark + name + tail)


base = tempfile.mkdtemp(prefix="shades_delegation_test_")
sHades.STORAGE = base


def mkid():
    i = RNS.Identity()
    return i, sHades.hexstr(RNS.Destination(
        i, RNS.Destination.OUT, RNS.Destination.SINGLE,
        "lxmf", "delivery").hash)


alice_i, ALICE = mkid()      # admin + moderator (the delegator)
bob_i, BOB = mkid()          # the delegate
carol_i, CAROL = mkid()      # a plain member
dave_i, DAVE = mkid()        # another plain member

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
mod_role = sHades._ensure_role("mods", sHades.PERMS["MANAGE_MESSAGES"])
admin_role = sHades._ensure_role("admin", sHades.PERMS["ADMIN"])
sHades._assign_role(ALICE, everyone_role)
sHades._assign_role(ALICE, mod_role)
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


# ---- before any delegation ----------------------------------------------------
before = call("/api/v1/mod/ban", {"user": CAROL, "reason": "nope"}, ident=bob_i)
check("the delegate cannot moderate before the certificate",
      before.get("code") == 403, before)

# ---- the delegator cannot give away what they do not hold ----------------------
bad = call("/api/v1/delegation/issue",
           {"delegate": DAVE, "permissions": ["ADMIN"]}, ident=bob_i)
check("a member cannot delegate ADMIN", bad.get("code") == 403, bad)
bad = call("/api/v1/delegation/issue",
           {"delegate": BOB, "permissions": ["NOPE"]}, ident=alice_i)
check("an unknown permission is refused", bad.get("code") == 400, bad)
bad = call("/api/v1/delegation/issue",
           {"delegate": "not-a-hash", "permissions": ["MANAGE_MESSAGES"]},
           ident=alice_i)
check("a malformed delegate hash is refused", bad.get("code") == 400, bad)
bad = call("/api/v1/delegation/issue",
           {"delegate": ALICE, "permissions": ["MANAGE_MESSAGES"]},
           ident=alice_i)
check("delegating to yourself is refused", bad.get("code") == 400, bad)
bad = call("/api/v1/delegation/issue",
           {"delegate": BOB, "permissions": ["MANAGE_MESSAGES"],
            "scope": "not-a-channel"}, ident=alice_i)
check("a malformed scope is refused", bad.get("code") == 400, bad)

# ---- issue the certificate -------------------------------------------------------
iss = call("/api/v1/delegation/issue",
           {"delegate": BOB, "permissions": ["MANAGE_MESSAGES"],
            "note": "covering the holidays"}, ident=alice_i)
check("the delegator issues the certificate", iss.get("ok") == 1, iss)
cert = iss.get("cert_id")
check("the certificate names its permissions",
      iss.get("permissions") == ["MANAGE_MESSAGES"], iss.get("permissions"))

# ---- the delegate sees it and can act with it -------------------------------------
seen = call("/api/v1/delegation/list", {}, ident=bob_i)
check("the delegate sees the certificate",
      len(seen.get("delegations", [])) == 1 and
      seen["delegations"][0]["cert_id"] == cert, seen)
check("the certificate is live and its chain verifies",
      seen["delegations"][0]["active"] == 1 and
      seen["delegations"][0]["chain_ok"] == 1, seen["delegations"][0])
act = call("/api/v1/mod/ban", {"user": CAROL, "reason": "spam"}, ident=bob_i)
check("the delegate can now moderate", act.get("ok") == 1, act)
other = call("/api/v1/mod/mute", {"user": DAVE, "reason": "quiet"},
             ident=bob_i)
check("the delegate can use the other moderator verbs too",
      other.get("ok") == 1, other)

# ---- revocation stops it at once --------------------------------------------------
bad = call("/api/v1/delegation/revoke", {"cert_id": cert}, ident=carol_i)
check("a stranger cannot revoke the certificate", bad.get("code") == 403, bad)
rev = call("/api/v1/delegation/revoke",
           {"cert_id": cert, "reason": "cover over"}, ident=alice_i)
check("the delegator revokes the certificate", rev.get("ok") == 1, rev)
after = call("/api/v1/mod/ban", {"user": DAVE, "reason": "again"}, ident=bob_i)
check("the capability stops IMMEDIATELY after revocation",
      after.get("code") == 403, after)
seen = call("/api/v1/delegation/list", {}, ident=bob_i)
check("the revoked certificate reads as inactive",
      seen["delegations"][0]["active"] == 0 and
      seen["delegations"][0]["state"] == "revoked", seen["delegations"][0])
bad = call("/api/v1/delegation/revoke", {"cert_id": cert}, ident=alice_i)
check("revoking twice is refused", bad.get("code") == 409, bad)

# ---- a delegate may renounce ---------------------------------------------------------
iss2 = call("/api/v1/delegation/issue",
            {"delegate": CAROL, "permissions": ["MANAGE_MESSAGES"]},
            ident=alice_i)
ren = call("/api/v1/delegation/revoke", {"cert_id": iss2["cert_id"]},
           ident=carol_i)
check("the delegate may renounce", ren.get("ok") == 1, ren)

# ---- expiry is checked at USE time ----------------------------------------------------
iss3 = call("/api/v1/delegation/issue",
            {"delegate": DAVE, "permissions": ["MANAGE_MESSAGES"],
             "expires_in": 1}, ident=alice_i)
ok_now = call("/api/v1/mod/ban", {"user": BOB, "reason": "inside the window"},
              ident=dave_i)
check("the certificate works inside its window", ok_now.get("ok") == 1, ok_now)
time.sleep(1.2)
late = call("/api/v1/mod/ban", {"user": BOB, "reason": "after the window"},
            ident=dave_i)
check("a lapsed certificate confers nothing", late.get("code") == 403, late)

# ---- the delegator losing the authority stops conferring it ----------------------------
iss4 = call("/api/v1/delegation/issue",
            {"delegate": BOB, "permissions": ["MANAGE_MESSAGES"]},
            ident=alice_i)
works = call("/api/v1/mod/ban", {"user": CAROL, "reason": "still delegated"},
             ident=bob_i)
check("the certificate works while the delegator holds the authority",
      works.get("ok") == 1, works)
# the delegator loses EVERY role that carried the delegated authority
# (the seeded "Admin" role carries all the manage bits)
sHades.store.unassign_role(sHades.db, sHades.db_lock, ALICE, mod_role)
sHades.store.unassign_role(sHades.db, sHades.db_lock, ALICE, admin_role)
lost = call("/api/v1/mod/ban", {"user": DAVE, "reason": "delegator lost it"},
            ident=bob_i)
check("a delegator who loses the authority stops conferring it",
      lost.get("code") == 403, lost)
sHades._assign_role(ALICE, mod_role)

# ---- a delegate cannot re-delegate --------------------------------------------------------
iss5 = call("/api/v1/delegation/issue",
            {"delegate": BOB, "permissions": ["MANAGE_MESSAGES"]},
            ident=alice_i)
chain = call("/api/v1/delegation/issue",
             {"delegate": CAROL, "permissions": ["MANAGE_MESSAGES"]},
             ident=bob_i)
check("a delegate cannot re-delegate what they were given",
      chain.get("code") == 403, chain)

# ---- the certificate's chain ---------------------------------------------------------------
seen = call("/api/v1/delegation/list", {}, ident=alice_i)
bad = None
for c in seen.get("delegations", []):
    if c["cert_id"] == iss5["cert_id"]:
        bad = c
check("the certificate's chain verifies", bad and bad["chain_ok"] == 1, bad)
sHades.db.execute("UPDATE delegation_events SET payload=? WHERE cert_id=?"
                  " AND seq=0", ('{"delegate":"forged"}', iss5["cert_id"]))
sHades.db.commit()
seen = call("/api/v1/delegation/list", {}, ident=alice_i)
broken = None
for c in seen.get("delegations", []):
    if c["cert_id"] == iss5["cert_id"]:
        broken = c
check("a rewritten event breaks the certificate's chain",
      broken and broken["chain_ok"] == 0 and broken["chain_broken_at"] == 0,
      broken)

# ---- the bounds and the audit ---------------------------------------------------------------
bad = call("/api/v1/delegation/issue",
           {"delegate": BOB, "permissions": ["MANAGE_MESSAGES"],
            "expires_in": -5}, ident=alice_i)
check("a negative expiry is refused", bad.get("code") == 400, bad)
bad = call("/api/v1/delegation/issue",
           {"delegate": BOB, "permissions": ["MANAGE_MESSAGES"],
            "expires_in": 10 ** 9}, ident=alice_i)
check("an absurd expiry is refused", bad.get("code") == 400, bad)
bad = call("/api/v1/delegation/issue",
           {"delegate": BOB, "permissions": ["MANAGE_MESSAGES"]}, anon=True)
check("an anonymous issue is refused", bad.get("code") == 401, bad)
check("the issues are audited", len(audit_rows("delegation.issue")) >= 4,
      len(audit_rows("delegation.issue")))
check("the revocations are audited", len(audit_rows("delegation.revoke")) >= 2,
      len(audit_rows("delegation.revoke")))

# ---- stewardship ------------------------------------------------------------------------------
dec = call("/api/v1/stewardship/declare", {"scope": "onboarding",
                                           "note": "new members"}, ident=bob_i)
check("a member declares stewardship", dec.get("ok") == 1, dec)
lst = call("/api/v1/stewardship/list", {}, ident=carol_i)
check("the declaration is visible",
      any(s["steward_id"] == BOB and s["scope"] == "onboarding"
          for s in lst.get("stewardships", [])), lst)
bad = call("/api/v1/stewardship/revoke", {"steward_id": BOB}, ident=carol_i)
check("a stranger cannot withdraw a declaration", bad.get("code") == 403, bad)
wd = call("/api/v1/stewardship/revoke", {"steward_id": BOB}, ident=bob_i)
check("the steward may withdraw their own declaration", wd.get("ok") == 1, wd)
lst = call("/api/v1/stewardship/list", {}, ident=carol_i)
check("the withdrawn declaration reads as revoked",
      any(s["steward_id"] == BOB and s["state"] == "revoked"
          for s in lst.get("stewardships", [])), lst)
check("the stewardship acts are audited",
      len(audit_rows("stewardship.declare")) == 1 and
      len(audit_rows("stewardship.revoke")) == 1,
      (len(audit_rows("stewardship.declare")),
       len(audit_rows("stewardship.revoke"))))

print("RESULT: %d pass, %d fail" % (len(PASS), len(FAIL)))
sys.exit(1 if FAIL else 0)
