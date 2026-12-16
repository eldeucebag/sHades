"""Defensive exclusion bench (plan_governance.md M8).

APPLICATION exclusion (the community's ban/mute) and TRANSPORT exclusion
(this operator's decision about traffic at its own infrastructure) are
different things, and the hub never converts one into the other
(MODERATION.md §8.1-8.4, §15). The bench drives the hub's JSON API
directly (no RNS mesh), like the other governance benches:

  - a community BAN creates no transport exclusion and changes no
    transport state — the boundary holds in the data, not just in prose;
  - a transport exclusion is an OPERATOR statement: it is labelled as
    one, never as a community decision, and it says what this operator
    does;
  - exclusion is scoped (a peer and a scope), attributable (who issued
    it), signed, and revocable — and the revocation is in its history;
  - the cryptographic alternative is offered alongside it: the operator
    can rotate its community key, which excludes nobody;
  - a rewritten exclusion event breaks its chain;
  - only an admin issues or revokes; the acts are audited.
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


base = tempfile.mkdtemp(prefix="shades_exclusion_test_")
sHades.STORAGE = base


def mkid():
    i = RNS.Identity()
    return i, sHades.hexstr(RNS.Destination(
        i, RNS.Destination.OUT, RNS.Destination.SINGLE,
        "lxmf", "delivery").hash)


alice_i, ALICE = mkid()      # the admin
bob_i, BOB = mkid()          # a member to be banned
carol_i, CAROL = mkid()      # a peer to be excluded at the transport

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


# ---- the boundary before anything happens ----------------------------------------
b = call("/api/v1/exclusion/boundary", {}, ident=alice_i)
check("the boundary endpoint answers", b.get("ok") == 1, b)
check("the boundary names application exclusion",
      b["application_exclusion"]["mechanisms"] == ["ban", "mute"],
      b.get("application_exclusion"))
check("the boundary names transport exclusion as an operator statement",
      b["transport_exclusion"]["kind"] == "operator.transport_exclusion" and
      b["transport_exclusion"]["community_decision"] is False,
      b.get("transport_exclusion"))
check("the boundary states that a ban never becomes a blackhole",
      b["automatic_conversion"]["community_ban_to_transport_blackhole"]
      is False, b.get("automatic_conversion"))
check("the boundary offers the cryptographic alternative",
      b["cryptographic_alternative"]["community_key"] and
      b["cryptographic_alternative"]["endpoint"] ==
      "/api/v1/governance/key/rotate", b.get("cryptographic_alternative"))

# ---- a community ban changes NO transport state ------------------------------------
before_transport = sHades.store.transport_exclusion_count(
    sHades.db, sHades.db_lock)
before_rows = len(sHades.store.transport_exclusion_list(
    sHades.db, sHades.db_lock, 64))
ban = call("/api/v1/mod/ban", {"user": BOB, "reason": "spam"}, ident=alice_i)
check("the community bans a participant", ban.get("ok") == 1, ban)
check("the ban is an APPLICATION exclusion",
      sHades.store.is_banned(sHades.db, sHades.db_lock, BOB), "not banned")
check("the ban created NO transport exclusion",
      sHades.store.transport_exclusion_count(
          sHades.db, sHades.db_lock) == before_transport,
      "a transport exclusion appeared")
check("the transport exclusion list is unchanged",
      len(sHades.store.transport_exclusion_list(
          sHades.db, sHades.db_lock, 64)) == before_rows,
      "the list changed")
check("the boundary still reports no automatic conversion",
      call("/api/v1/exclusion/boundary", {},
           ident=alice_i)["automatic_conversion"][
               "community_ban_to_transport_blackhole"] is False,
      "the conversion flag changed")
check("the two counts are tracked separately",
      call("/api/v1/exclusion/boundary", {}, ident=alice_i)["counts"] ==
      {"application_bans": 1, "transport_exclusions": 0},
      call("/api/v1/exclusion/boundary", {}, ident=alice_i)["counts"])

# ---- an operator's transport exclusion -----------------------------------------------
bad = call("/api/v1/exclusion/transport", {"peer": CAROL}, ident=bob_i)
check("a member cannot issue a transport exclusion", bad.get("code") == 403, bad)
bad = call("/api/v1/exclusion/transport", {"peer": "nope"}, ident=alice_i)
check("a malformed peer hash is refused", bad.get("code") == 400, bad)
bad = call("/api/v1/exclusion/transport", {"peer": CAROL}, anon=True)
check("an anonymous exclusion is refused", bad.get("code") == 401, bad)
ex = call("/api/v1/exclusion/transport",
          {"peer": CAROL, "scope": "transport", "reason": "abuse"},
          ident=alice_i)
check("an admin issues a transport exclusion", ex.get("ok") == 1, ex)
exclusion_id = ex.get("exclusion_id")
check("the exclusion is labelled an operator statement",
      ex.get("kind") == "operator.transport_exclusion" and
      ex.get("community_decision") is False, ex)
check("the exclusion offers the renewal alternative",
      ex.get("renewal_alternative", {}).get("community_key") and
      ex["renewal_alternative"]["note"], ex.get("renewal_alternative"))
row = sHades.store.transport_exclusion_row(
    sHades.db, sHades.db_lock, exclusion_id)
check("the exclusion names its issuer", row["issued_by"] == ALICE, row)
check("the exclusion is scoped to a peer and a scope",
      row["peer_hash"] == CAROL and row["scope"] == "transport", row)
check("the exclusion is signed", bool(row["signature"]), row)
check("the exclusion's chain verifies",
      sHades.store.transport_exclusion_verify(sHades.db, sHades.db_lock,
                                              exclusion_id)[0] is True,
      exclusion_id)
lst = call("/api/v1/exclusion/transport/list", {}, ident=bob_i)
check("the list labels every exclusion as an operator statement",
      lst.get("kind") == "operator.transport_exclusion" and
      lst.get("community_decision") is False and
      all(e["community_decision"] is False and
          e["kind"] == "operator.transport_exclusion"
          for e in lst.get("exclusions", [])), lst)

# ---- revocation ------------------------------------------------------------------------
bad = call("/api/v1/exclusion/transport/revoke",
           {"exclusion_id": exclusion_id}, ident=bob_i)
check("a member cannot revoke an exclusion", bad.get("code") == 403, bad)
rv = call("/api/v1/exclusion/transport/revoke",
          {"exclusion_id": exclusion_id, "reason": "resolved"}, ident=alice_i)
check("an admin revokes the exclusion", rv.get("ok") == 1, rv)
events = sHades.store.transport_exclusion_events(
    sHades.db, sHades.db_lock, exclusion_id)
check("the revocation is in the exclusion's history",
      len(events) == 2 and events[1]["type"] == "transport.revoked", events)
check("the exclusion's history still verifies",
      sHades.store.transport_exclusion_verify(sHades.db, sHades.db_lock,
                                              exclusion_id)[0] is True,
      exclusion_id)
bad = call("/api/v1/exclusion/transport/revoke",
           {"exclusion_id": exclusion_id}, ident=alice_i)
check("revoking twice is refused", bad.get("code") == 409, bad)

# ---- tamper detection ---------------------------------------------------------------------
call("/api/v1/exclusion/transport", {"peer": BOB, "reason": "to rewrite"},
     ident=alice_i)
target = sHades.store.transport_exclusion_list(
    sHades.db, sHades.db_lock, 64)[0]["exclusion_id"]
sHades.db.execute("UPDATE transport_exclusion_events SET payload=? WHERE"
                  " exclusion_id=? AND seq=0",
                  ('{"peer":"forged"}', target))
sHades.db.commit()
ok, broken = sHades.store.transport_exclusion_verify(
    sHades.db, sHades.db_lock, target)
check("a rewritten exclusion event breaks its chain", ok is False and broken == 0,
      (ok, broken))

# ---- the audit ------------------------------------------------------------------------------
check("the exclusions are audited", len(audit_rows("exclusion.transport")) == 2,
      audit_rows("exclusion.transport"))
check("the revocations are audited",
      len(audit_rows("exclusion.transport.revoke")) == 1,
      audit_rows("exclusion.transport.revoke"))

print("RESULT: %d pass, %d fail" % (len(PASS), len(FAIL)))
sys.exit(1 if FAIL else 0)
