"""Observatory bench (plan_governance.md M10).

The administrative observatory OBSERVES (MODERATION.md §10): the
community's identity, the network's shape, its stewardship, the human
review records, its trust policy, its cryptographic state and its
resource economics. It is read-only by default, and it exposes no
capability the operator does not already hold.

The bench drives the hub's JSON API directly (no RNS mesh), like the
other governance benches:

  - every section of MODERATION.md §10 is present;
  - it is READ-ONLY: calling it changes no row in the guild's database
    and writes no audit row;
  - a member sees no audit log and no other identity's budget — the
    observatory exposes nothing the reader could not already see;
  - an admin sees the audit log;
  - it reports the state honestly: the chain verdicts travel with it,
    and a broken chain is reported as broken.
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


base = tempfile.mkdtemp(prefix="shades_observatory_test_")
sHades.STORAGE = base


def mkid():
    i = RNS.Identity()
    return i, sHades.hexstr(RNS.Destination(
        i, RNS.Destination.OUT, RNS.Destination.SINGLE,
        "lxmf", "delivery").hash)


alice_i, ALICE = mkid()      # the admin
bob_i, BOB = mkid()          # a plain member

sHades.db = sqlite3.connect(os.path.join(base, "sHades.db"))
sHades.db.row_factory = sqlite3.Row
sHades.db.executescript(sHades.SCHEMA)
sHades._migrate_schema(sHades.db)
sHades.db.commit()
for uh, name in ((ALICE, "alice"), (BOB, "bob")):
    sHades.db.execute("INSERT INTO users (dest_hash, username, registered_at) "
                      "VALUES (?, ?, ?)", (uh, name, sHades.now()))
sHades.db.commit()
sHades.db.execute(
    "INSERT INTO guilds (id, name, node_hash, delivery_hash, prop_hash)"
    " VALUES (?, ?, ?, ?, ?)",
    ("main_guild", "sHades Hub", "node", "delivery", "prop"))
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


def row_counts():
    """Every table's row count — the read-only proof."""
    counts = {}
    with sHades.db_lock:
        for r in sHades.db.execute("SELECT name FROM sqlite_master WHERE"
                                   " type='table'").fetchall():
            try:
                counts[r["name"]] = sHades.db.execute(
                    "SELECT COUNT(*) c FROM %s" % r["name"]).fetchone()["c"]
            except Exception:
                pass
    return counts


# the community's key exists before we observe it (the observatory is
# read-only: it observes the state, it does not create it)
call("/api/v1/governance/key/status", {}, ident=alice_i)

# ---- the sections ------------------------------------------------------------------
obs = call("/api/v1/governance/observatory", {}, ident=alice_i)
check("the observatory answers", obs.get("ok") == 1, obs)
check("it declares itself read-only", obs.get("read_only") is True, obs)
for section in ("community_identity", "network", "stewardship", "human_review",
                "trust", "cryptographic_state", "resource_economics", "logs"):
    check("the %s section is present" % section,
          section in obs and obs[section] is not None, section)
check("the community identity names the guild",
      obs["community_identity"]["guild_id"] == "main_guild" and
      obs["community_identity"]["node_hash"] == "node",
      obs.get("community_identity"))
check("the network section reports its transport state",
      "transport" in obs["network"], obs.get("network"))
check("the cryptographic state names the community key",
      obs["cryptographic_state"]["community_key"],
      obs.get("cryptographic_state"))
check("the chain verdicts travel with the observation",
      obs["cryptographic_state"]["transition_chain_ok"] == 1 and
      obs["trust"]["policy_chain_ok"] == 1, obs.get("cryptographic_state"))
check("the resource economics show the budget policy",
      obs["resource_economics"]["policy"]["review"]["capacity"] ==
      sHades.BUDGETS["review"][0], obs.get("resource_economics"))

# ---- it is read-only ------------------------------------------------------------------
before = row_counts()
audit_before = len(sHades.store.list_audit(sHades.db, sHades.db_lock, 500))
for _ in range(3):
    call("/api/v1/governance/observatory", {}, ident=alice_i)
after = row_counts()
check("the observatory changed no row in the guild's database",
      before == after,
      {k: (before.get(k), after.get(k)) for k in set(before) | set(after)
       if before.get(k) != after.get(k)})
check("the observatory wrote no audit row",
      len(sHades.store.list_audit(sHades.db, sHades.db_lock, 500)) ==
      audit_before, "the audit log grew")

# ---- it exposes nothing the reader could not already see ------------------------------
member = call("/api/v1/governance/observatory", {}, ident=bob_i)
check("a member may observe", member.get("ok") == 1, member)
check("a member sees no audit log", "audit_log" not in member["logs"],
      member["logs"].keys())
check("a member sees the moderation log",
      "moderation_log" in member["logs"], member["logs"].keys())
admin = call("/api/v1/governance/observatory", {}, ident=alice_i)
check("an admin sees the audit log", "audit_log" in admin["logs"],
      admin["logs"].keys())
check("the observatory exposes no budget of another identity",
      "identity" not in obs["resource_economics"]["your_budget"] and
      obs["resource_economics"]["your_budget"]["bucket"] == "review",
      obs.get("resource_economics"))
bad = call("/api/v1/governance/observatory", {}, anon=True)
check("an anonymous observer is refused", bad.get("code") == 401, bad)

# ---- it reports a broken chain honestly ---------------------------------------------------
sHades.db.execute("UPDATE key_transitions SET payload=? WHERE community=? AND"
                  " seq=0", ('{"forged":true}', sHades.GUILD_ID))
sHades.db.commit()
broken = call("/api/v1/governance/observatory", {}, ident=alice_i)
check("a broken chain is reported as broken",
      broken["cryptographic_state"]["transition_chain_ok"] == 0 and
      broken["cryptographic_state"]["transition_chain_broken_at"] == 0,
      broken.get("cryptographic_state"))

print("RESULT: %d pass, %d fail" % (len(PASS), len(FAIL)))
sys.exit(1 if FAIL else 0)
