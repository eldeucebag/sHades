"""The community's signing key (plan_governance.md M5).

A community key is NOT a participant's identity key. It belongs to the
community's own records — charter versions, casebooks, delegation
certificates — it is rotated by the community's admins, and it is
retired or revoked through a signed transition chain
(SECURITY.md §13: rotation, revocation, and the separation of community
keys from individual identity keys).

Trust boundary, stated plainly: anyone who can read the guild's storage
can sign as the community. That is the same boundary as the hub's own
RNS identity file — the community key is a server-side key, not a
participant's secret.

One serialization serves both the chain digest and the signature
(`canonical_event_bytes`), so a signature can never cover something the
digest does not.
"""
import secrets

try:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import (
        Ed25519PrivateKey, Ed25519PublicKey)
    _CRYPTO_MISSING = None
except ImportError as _exc:  # Android APKs omit the cryptography wheel
    serialization = None
    Ed25519PrivateKey = Ed25519PublicKey = None
    _CRYPTO_MISSING = _exc


def _require_crypto():
    if _CRYPTO_MISSING is not None:
        raise RuntimeError(
            "governance keys need the cryptography wheel, absent on this "
            "build (%r)" % (_CRYPTO_MISSING,))


KEY_ID_BYTES = 8


def canonical_event_bytes(scope, seq, ts, etype, actor, payload, prev_hash):
    """The exact bytes a digest AND a signature cover: the record's
    scope, its position in the chain, the time, the type, the actor, the
    payload and the previous event's digest."""
    parts = (scope, str(seq), repr(ts), etype or "", actor or "",
             payload or "", prev_hash or "")
    return "\x1f".join(parts).encode("utf-8")


def canonical_document_bytes(document):
    """The bytes a published document's signature covers: the document
    without its signature fields, serialized deterministically."""
    body = {k: v for k, v in document.items()
            if k not in ("signature", "signer_key", "signer_public_key")}
    import json
    return json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")


def generate_keypair():
    """(private_bytes, public_bytes) — raw Ed25519 keys."""
    _require_crypto()
    priv = Ed25519PrivateKey.generate()
    priv_bytes = priv.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption())
    pub_bytes = priv.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw)
    return priv_bytes, pub_bytes


def public_from_private(priv_bytes):
    """The public key of a private key (used when restoring a key)."""
    _require_crypto()
    key = Ed25519PrivateKey.from_private_bytes(priv_bytes)
    return key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw)


def sign(private_bytes, data):
    """The signature bytes over `data`."""
    _require_crypto()
    return Ed25519PrivateKey.from_private_bytes(private_bytes).sign(data)


def verify(public_bytes, data, signature):
    """True when `signature` is a valid signature of `data`."""
    _require_crypto()
    try:
        Ed25519PublicKey.from_public_bytes(public_bytes).verify(signature, data)
        return True
    except Exception:
        return False


def new_key_id():
    """A short, opaque key id — the name a transition event refers to."""
    return secrets.token_hex(KEY_ID_BYTES)
