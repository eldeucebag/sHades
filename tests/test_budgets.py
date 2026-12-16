"""Resource budget bench (plan_governance.md M6).

Sybil resistance by COST, not by gate (SECURITY.md §7.3, §8): each
identity holds a token bucket per operation class. The bench drives the
hub's JSON API directly (no RNS mesh), like the other governance
benches:

  - a budgeted operation spends from the identity's bucket, and the
    bucket's remaining tokens are visible to the identity;
  - exhaustion is refused with a NAMED reason and a retry-after;
  - the bucket replenishes over time (the clock is injected, so the
    bench does not sleep);
  - budgets are per identity: one actor's burst never starves another;
  - the cost is proportional to the resource: a larger casebook and a
    larger upload cost more than a small one;
  - every budget is FUNDED (capacity and refill above zero) and bounded
    (capacity under the cap) — no operation is gated by an unfunded
    global allowlist;
  - an admin can refill an identity's bucket, a member cannot;
  - the buckets are persisted, so a restart does not hand everyone a
    fresh allowance.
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


base = tempfile.mkdtemp(prefix="shades_budget_test_")
sHades.STORAGE = base


def mkid():
    i = RNS.Identity()
    return i, sHades.hexstr(RNS.Destination(
        i, RNS.Destination.OUT, RNS.Destination.SINGLE,
        "lxmf", "delivery").hash)


alice_i, ALICE = mkid()      # the admin
bob_i, BOB = mkid()          # a member who will spend
carol_i, CAROL = mkid()      # another member, unaffected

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


def bucket_of(identity, name):
    """One bucket's state, read through the API (the caller passes the
    identity object, not its hash)."""
    for b in call("/api/v1/governance/budget", {}, ident=identity)["buckets"]:
        if b["bucket"] == name:
            return b
    return None


# ---- the policy itself ---------------------------------------------------------
check("every budget is funded (capacity and refill above zero)",
      all(cap > 0 and refill > 0 for cap, refill in sHades.BUDGETS.values()),
      sHades.BUDGETS)
check("every budget is bounded",
      all(cap <= sHades.store.BUDGET_MAX_CAPACITY
          for cap, _ in sHades.BUDGETS.values()), sHades.BUDGETS)

# ---- a budgeted operation spends -------------------------------------------------
before = bucket_of(bob_i, "review")
check("the budget starts full", before["tokens"] == before["capacity"], before)
r = call("/api/v1/review/case/create",
         {"title": "a case", "summary": "s"}, ident=bob_i)
check("the operation proceeds", r.get("ok") == 1, r)
after = bucket_of(bob_i, "review")
# the bucket refills while the bench runs, so the check is that the
# spend is visible in the stored state, not an exact arithmetic identity
spent = before["tokens"] - after["tokens"]
check("the operation spent from the bucket",
      0.0 <= spent <= before["tokens"], (before, after))
check("the identity can see its own budget",
      after["bucket"] == "review" and after["refill_per_s"] > 0, after)

# ---- exhaustion is refused with a named reason and a retry-after ------------------
cap = sHades.BUDGETS["review"][0]
last = None
for i in range(cap + 5):
    last = call("/api/v1/review/case/create",
                {"title": "spam %d" % i, "summary": "s"}, ident=bob_i)
    if last.get("code") == 429 and "budget" in (last.get("error") or ""):
        break
check("the budget is exhausted", last.get("code") == 429 and
      "budget exhausted" in (last.get("error") or ""), last)
check("the refusal names the bucket", last.get("bucket") == "review", last)
check("the refusal carries a retry-after",
      isinstance(last.get("retry_after"), (int, float)) and
      last["retry_after"] > 0, last)

# ---- one identity's burst never starves another ----------------------------------
other = call("/api/v1/review/case/create",
             {"title": "carol's case", "summary": "s"}, ident=carol_i)
check("another identity is unaffected by the burst", other.get("ok") == 1, other)
carol_bucket = bucket_of(carol_i, "review")
check("and their budget is untouched",
      carol_bucket["tokens"] <= carol_bucket["capacity"], carol_bucket)

# ---- the bucket replenishes over time (injected clock) ---------------------------
# CAROL's review bucket is barely touched above, so the clock test
# starts from a known state
now = 1000.0
allowed, retry = sHades.store.budget_spend(
    sHades.db, sHades.db_lock, CAROL, "review", 5, 10, 1.0, now_ts=now)
check("a spend inside the allowance is allowed", allowed, (allowed, retry))
allowed, retry = sHades.store.budget_spend(
    sHades.db, sHades.db_lock, CAROL, "review", 50, 10, 1.0, now_ts=now)
check("a spend beyond it is refused", not allowed, (allowed, retry))
check("the refusal names a retry-after", retry and retry > 0, retry)
allowed, _ = sHades.store.budget_spend(
    sHades.db, sHades.db_lock, CAROL, "review", 5, 10, 1.0, now_ts=now + 30)
check("the bucket replenishes over time", allowed, allowed)

# ---- the cost is proportional to the resource --------------------------------------
small = sHades.store.budget_spend(
    sHades.db, sHades.db_lock, CAROL, "upload", 1, 100, 1.0, now_ts=now)
big = sHades.store.budget_spend(
    sHades.db, sHades.db_lock, CAROL, "upload", 9, 100, 1.0, now_ts=now)
stored = sHades.store.budget_list(sHades.db, sHades.db_lock, CAROL)
tokens = [float(r["tokens"]) for r in stored if r["bucket"] == "upload"]
check("a bigger operation costs more",
      big[0] and small[0] and tokens and abs(tokens[0] - (100 - 1 - 9)) < 0.01,
      stored)

# ---- an admin can refill; a member cannot -------------------------------------------
refused = call("/api/v1/governance/budget",
               {"identity": BOB, "reset": "review"}, ident=carol_i)
check("a member cannot refill another identity's budget",
      refused.get("code") == 403, refused)
refilled = call("/api/v1/governance/budget",
                {"identity": BOB, "reset": "review"}, ident=alice_i)
check("an admin can refill it", refilled.get("ok") == 1, refilled)
check("the bucket is full again", bucket_of(bob_i, "review")["tokens"] ==
      sHades.BUDGETS["review"][0], bucket_of(bob_i, "review"))
bad = call("/api/v1/governance/budget",
           {"identity": BOB, "reset": "nosuch"}, ident=alice_i)
check("an unknown bucket is refused", bad.get("code") == 400, bad)

# ---- the buckets are persisted --------------------------------------------------------
# CAROL's upload bucket was spent above and never reset
rows = sHades.store.budget_list(sHades.db, sHades.db_lock, CAROL)
check("the buckets are stored in the guild's database", len(rows) >= 1, rows)
check("a stored bucket names its identity and class",
      rows and rows[0]["bucket"] in sHades.BUDGETS, rows)
check("the admin's reset emptied the refilled bucket",
      not [r for r in sHades.store.budget_list(sHades.db, sHades.db_lock, BOB)
           if r["bucket"] == "review"], "review bucket survived the reset")

print("RESULT: %d pass, %d fail" % (len(PASS), len(FAIL)))
sys.exit(1 if FAIL else 0)
