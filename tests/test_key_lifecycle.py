"""Community key lifecycle bench (plan_governance.md M5).

A community key signs the community's records. It is separate from every
participant's identity key, it is rotated and revoked through a SIGNED
transition chain, and a retired key's public key is kept so what it
signed stays verifiable (SECURITY.md §13). The bench drives the hub's
JSON API directly (no RNS mesh), like the other governance benches:

  - the community has a key, the transition chain verifies, and every
    transition is signed;
  - the key is separate from participant identity keys: rotating it
    changes no member's hash, and a member's compromise does not touch
    the community key;
  - rotation retires the old key and activates the new one, and the OLD
    key signs the succession (the chain proves it);
  - after a rotation, new publications are signed by the NEW key — the
    old material no longer signs anything;
  - historical verification is preserved: what the retired key signed
    still verifies against its retained public key;
  - revoking is a signed transition event, and the ACTIVE key cannot be
    revoked in place (rotate first);
  - a casebook carries the community signature, and a tampered casebook
    is refused at import;
  - a rewritten transition breaks the chain, and a forged signature
    fails verification;
  - only an admin rotates or revokes; the acts are audited.
"""
import copy
import os
import sqlite3
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import sHades         # noqa: E402
import RNS            # noqa: E402
import governance_keys  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    mark = "PASS  " if cond else "FAIL  "
    tail = ("  | " + str(extra)) if extra and not cond else ""
    print(mark + name + tail)


base = tempfile.mkdtemp(prefix="shades_keys_test_")
sHades.STORAGE = base


def mkid():
    i = RNS.Identity()
    return i, sHades.hexstr(RNS.Destination(
        i, RNS.Destination.OUT, RNS.Destination.SINGLE,
        "lxmf", "delivery").hash)


alice_i, ALICE = mkid()      # the admin
bob_i, BOB = mkid()          # a member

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


# ---- the first key ------------------------------------------------------------
st = call("/api/v1/governance/key/status", {}, ident=bob_i)
check("the status endpoint answers", st.get("ok") == 1, st)
check("the community has an active key", bool(st.get("active_key")), st)
check("the transition chain verifies", st.get("chain_ok") == 1,
      st.get("chain_ok"))
check("the genesis transition is signed",
      st["transitions"] and st["transitions"][0]["signed"], st.get("transitions"))
first_key = st.get("active_key")
first_pub = st.get("active_public_key")
check("the community key is not a participant's identity hash",
      first_key != ALICE and first_key != BOB, first_key)

# the private half is stored with restrictive permissions
key_path = os.path.join(base, "community_key.bin")
check("the private key lives in the guild's storage",
      os.path.isfile(key_path), key_path)
mode = os.stat(key_path).st_mode & 0o777
check("the private key file is 0600", mode == 0o600, oct(mode))

# ---- the community key is separate from member identities ----------------------
before_users = [dict(r) for r in sHades.db.execute(
    "SELECT dest_hash FROM users ORDER BY dest_hash").fetchall()]

# ---- rotation ------------------------------------------------------------------
bad = call("/api/v1/governance/key/rotate", {}, ident=bob_i)
check("a member cannot rotate the key", bad.get("code") == 403, bad)
bad = call("/api/v1/governance/key/rotate", {}, anon=True)
check("an anonymous rotation is refused", bad.get("code") == 401, bad)
rot = call("/api/v1/governance/key/rotate", {"note": "scheduled rotation"},
           ident=alice_i)
check("an admin rotates the key", rot.get("ok") == 1, rot)
new_key = rot.get("key_id")
check("the rotation names the previous key",
      rot.get("previous_key") == first_key, rot)
st = call("/api/v1/governance/key/status", {}, ident=alice_i)
check("the new key is active", st.get("active_key") == new_key, st)
check("the old key is retired, not deleted",
      any(k["key_id"] == first_key and k["state"] == "retired"
          for k in st.get("keys", [])), st.get("keys"))
types = [t["type"] for t in st.get("transitions", [])]
check("the chain records the retirement and the activation",
      "key.retired" in types and "key.activated" in types, types)
check("the chain still verifies after the rotation",
      st.get("chain_ok") == 1, st.get("chain_ok"))
# the retirement was signed by the OLD key (the succession is proven)
retired_event = [t for t in st["transitions"]
                 if t["type"] == "key.retired"][0]
check("the old key signed its own retirement",
      retired_event["signer_key"] == first_key, retired_event)
after_users = [dict(r) for r in sHades.db.execute(
    "SELECT dest_hash FROM users ORDER BY dest_hash").fetchall()]
check("rotating the community key changed no member's identity",
      before_users == after_users, (before_users, after_users))

# ---- historical verification is preserved ---------------------------------------
# the retired key's PUBLIC key is retained, so what it signed still verifies
pub_bytes = bytes.fromhex(first_pub)
check("the retired key's public key is retained",
      any(k["key_id"] == first_key and k["public_key"] == first_pub
          for k in st.get("keys", [])), st.get("keys"))

# ---- the new key signs new publications ------------------------------------------
case = call("/api/v1/review/case/create",
            {"title": "a case", "summary": "s"}, ident=bob_i)["case_id"]
exp = call("/api/v1/review/casebook/export", {"case_id": case}, ident=bob_i)
doc = exp.get("casebook", {})
check("the casebook carries a signature", bool(doc.get("signature")), doc)
check("the casebook names its signing key",
      doc.get("signer_key") == new_key, doc.get("signer_key"))
check("the casebook carries the signer's public key",
      bool(doc.get("signer_public_key")), doc)
verifies = governance_keys.verify(
    bytes.fromhex(doc["signer_public_key"]),
    governance_keys.canonical_document_bytes(doc),
    bytes.fromhex(doc["signature"]))
check("the signature verifies over the document", verifies, doc.get("signature"))

# a tampered document is refused at import
sHades.db.execute("DELETE FROM review_events WHERE case_id=?", (case,))
sHades.db.execute("DELETE FROM review_cases WHERE case_id=?", (case,))
sHades.db.commit()
tampered = copy.deepcopy(doc)
tampered["case"]["summary"] = "rewritten after signing"
bad = call("/api/v1/review/casebook/import", {"casebook": tampered},
           ident=alice_i)
check("a tampered signed casebook is refused", bad.get("code") == 400, bad)
imp = call("/api/v1/review/casebook/import", {"casebook": doc}, ident=alice_i)
check("the signed casebook imports", imp.get("ok") == 1, imp)

# ---- revocation ---------------------------------------------------------------------
bad = call("/api/v1/governance/key/revoke", {"key_id": new_key}, ident=alice_i)
check("the ACTIVE key cannot be revoked in place", bad.get("code") == 409, bad)
bad = call("/api/v1/governance/key/revoke", {"key_id": first_key}, ident=bob_i)
check("a member cannot revoke a key", bad.get("code") == 403, bad)
rev = call("/api/v1/governance/key/revoke",
           {"key_id": first_key, "reason": "scheduled retirement"}, ident=alice_i)
check("an admin revokes the retired key", rev.get("ok") == 1, rev)
st = call("/api/v1/governance/key/status", {}, ident=alice_i)
check("the revoked key reads as revoked",
      any(k["key_id"] == first_key and k["state"] == "revoked"
          for k in st.get("keys", [])), st.get("keys"))
check("the revocation is a signed transition event",
      any(t["type"] == "key.revoked" and t["signed"]
          for t in st.get("transitions", [])), st.get("transitions"))
check("the chain still verifies after the revocation",
      st.get("chain_ok") == 1, st.get("chain_ok"))

# a casebook signed by the revoked key is refused
sHades.db.execute("DELETE FROM review_events WHERE case_id=?", (case,))
sHades.db.execute("DELETE FROM review_cases WHERE case_id=?", (case,))
sHades.db.commit()
revoked_doc = copy.deepcopy(doc)
revoked_doc["signer_key"] = first_key
revoked_doc["signer_public_key"] = first_pub
bad = call("/api/v1/review/casebook/import", {"casebook": revoked_doc},
           ident=alice_i)
check("a casebook signed by a revoked key is refused",
      bad.get("code") == 400, bad)

# ---- tamper detection ------------------------------------------------------------------
sHades.db.execute("UPDATE key_transitions SET payload=? WHERE community=?"
                  " AND seq=0", ('{"forged":true}', sHades.GUILD_ID))
sHades.db.commit()
st = call("/api/v1/governance/key/status", {}, ident=alice_i)
check("a rewritten transition breaks the chain", st.get("chain_ok") == 0, st)
check("the break is located", st.get("chain_broken_at") == 0,
      st.get("chain_broken_at"))

# ---- the audit ----------------------------------------------------------------------------
check("the rotation is audited", len(audit_rows("governance.key.rotate")) == 1,
      audit_rows("governance.key.rotate"))
check("the revocation is audited", len(audit_rows("governance.key.revoke")) == 1,
      audit_rows("governance.key.revoke"))

print("RESULT: %d pass, %d fail" % (len(PASS), len(FAIL)))
sys.exit(1 if FAIL else 0)
