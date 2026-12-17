#!/usr/bin/env python3
"""Applet capability grants (v2) — signed, per-page, per-viewer capability
tokens for the micron applet bridge.

Implements micron_applet_bridge_spec.md v1 (as amended v0.36.55): the
reserved sandbox imports (env.get_state / env.set_state / env.fetch_page)
and the WASI surface bind on the CLIENT only under a hub-signed grant plus
the user's own approval. The hub is the trust anchor — and the signature is
now ASYMMETRIC (Ed25519): the hub holds a private seed in server_config
(`applet_signing_key`, generated once at boot) and never serves it; clients
hold only the PUBLIC verify key, served by /api/v1/applets/key. Possessing
the client-side key is therefore worthless for minting: a hostile member
cannot forge a grant, and the hub's per-channel applets opt-in holds.

Token shape: ``v2.<b64url(payload json)>.<b64url(ed25519 signature)>`` over
the payload {p: page, v: viewer, c: sorted caps, x: expiry, n: nonce}.

Verify accepts EITHER the hub's private seed hex (hub-side tests/signing
tools) or the public verify key (what every client holds) — verification
only ever needs the public half.

Dependency: `cryptography` (Ed25519), imported lazily inside the functions
that use it so this module imports cleanly where the wheel is absent (the
wheel arrives with rns==1.1.3 everywhere the module actually runs: hub,
client, APK, bundles). Stdlib otherwise; no RNS import (unit-test safe).

Every verify failure mode returns (False, None, reason) — a hostile token
(the wire carries page-supplied bytes through the unsigned-manifest path)
must never raise.
"""
from __future__ import annotations

import base64
import json
import secrets
import time

TOKEN_PREFIX = "v2"
DEFAULT_TTL_S = 900
SEED_KEY = "applet_signing_key"   # server_config key: Ed25519 private seed hex

# The capability registry (spec sections 4 and 12): every capability a
# manifest may request and a grant may carry. Anything else is rejected at
# signing time so the wire format can never carry an unregistered
# permission. "wasi" covers the whole wasi_snapshot_preview1 surface behind
# a preopened per-applet root (spec section 12) — one gate for the whole
# "Linux in wasm" surface, not one per syscall. "review_suggest" lets an
# automation contribute a SUGGESTION to a review case under a grant
# (plan_governance.md M11) — it never carries the authority to assess,
# close, or decide: those are human acts and the hub refuses a
# grant-carrying request where a human decision is recorded.
CAPABILITIES = ("get_state", "set_state", "fetch_page", "wasi",
                "review_suggest")


def _ed25519():
    """The Ed25519 classes, or None when the wheel is absent. Lazy on
    purpose: module import must succeed everywhere (the client import
    smoke test); only actually signing/verifying needs the wheel."""
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import (
            Ed25519PrivateKey, Ed25519PublicKey)
        from cryptography.hazmat.primitives.serialization import (
            Encoding, PrivateFormat, PublicFormat, NoEncryption)
    except Exception:  # ImportError, or a wheel whose native lib will not load
        return None
    return Ed25519PrivateKey, Ed25519PublicKey, Encoding, PrivateFormat, \
        PublicFormat, NoEncryption


def _looks_seed(key) -> bool:
    """A 64-hex-char string is the hub's private seed; anything else a
    client-side public verify key (43-char b64url for 32 raw bytes)."""
    return (isinstance(key, str) and len(key) == 64
            and all(c in "0123456789abcdefABCDEF" for c in key))


def _b64e(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def ensure_secret(cfg_get, cfg_set):
    """Boot-time signing key: generate once, persist the private seed in
    server_config, reuse across restarts. Old v1 HMAC secrets (the previous
    `applet_grant_secret`) are ignored — v2 tokens and v1 secrets never
    cross-verify, and grants are short-lived (900 s) so nothing needs to
    survive the switch."""
    key = cfg_get(SEED_KEY)
    if key and _looks_seed(key):
        return key
    ed = _ed25519()
    if ed is None:
        raise RuntimeError(
            "the applet signing key needs the 'cryptography' wheel "
            "(it ships with rns==1.1.3); cannot boot applet signing")
    Ed25519PrivateKey, Encoding, PrivateFormat, NoEncryption = \
        ed[0], ed[2], ed[3], ed[5]
    seed = Ed25519PrivateKey.generate().private_bytes(
        Encoding.Raw, PrivateFormat.Raw, NoEncryption()).hex()
    cfg_set(SEED_KEY, seed)
    return seed


def public_key(key: str) -> str:
    """The b64url PUBLIC verify key for this signing key. Pass the hub's
    private seed (or an already-public key through unchanged). This is the
    only key form that ever leaves the hub."""
    if not _looks_seed(key):
        return key or ""
    ed = _ed25519()
    if ed is None:
        return ""
    Ed25519PrivateKey, Encoding, PublicFormat = ed[0], ed[2], ed[4]
    priv = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(key))
    return _b64e(priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw))


def _verify_key(key):
    """The Ed25519PublicKey for a seed (derive) or a public key (load).
    None when the wheel is missing or the key bytes are unusable."""
    ed = _ed25519()
    if ed is None:
        return None
    Ed25519PrivateKey, Ed25519PublicKey = ed[0], ed[1]
    try:
        if _looks_seed(key):
            priv = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(key))
            return priv.public_key()
        raw = _b64d(str(key or ""))
        if len(raw) != 32:
            return None
        return Ed25519PublicKey.from_public_bytes(raw)
    except Exception:
        return None


def issue_grant(secret: str, page: str, viewer: str, capabilities,
                ttl_s: int = DEFAULT_TTL_S, now: float | None = None) -> str:
    """Sign one (page, viewer, capability-set) triple with the hub's
    Ed25519 private seed.

    Token shape: ``v2.<b64url(payload json)>.<b64url signature)``. The
    payload carries the page path (p), viewer hash (v), the sorted
    capability list (c), the expiry (x), and a random nonce (n) so two
    grants for the same scope are never byte-identical. The signature
    covers the b64url payload bytes — the same bytes a verifier checks."""
    unknown = [c for c in capabilities if c not in CAPABILITIES]
    if unknown:
        raise ValueError("unknown capabilities: %s" % sorted(unknown))
    if not capabilities:
        raise ValueError("a grant without capabilities is meaningless")
    payload = {"p": page, "v": viewer,
               "c": sorted(set(capabilities)),
               "x": round((now if now is not None else time.time()) + ttl_s, 3),
               "n": secrets.token_hex(8)}
    body = _b64e(json.dumps(payload, sort_keys=True,
                            separators=(",", ":")).encode("utf-8"))
    ed = _ed25519()
    if ed is None:
        raise RuntimeError(
            "signing a grant needs the 'cryptography' wheel "
            "(it ships with rns==1.1.3)")
    Ed25519PrivateKey = ed[0]
    priv = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(secret))
    sig = priv.sign(body.encode("utf-8"))
    return "%s.%s.%s" % (TOKEN_PREFIX, body, _b64e(sig))


def verify_grant(key: str, token: str, page: str, viewer: str,
                 capability: str | None = None,
                 now: float | None = None):
    """Check a grant token. Returns (ok, capabilities, reason).

    `key` is the hub's private seed hex OR the public verify key —
    verification only needs the public half, so a client (holding the
    public key) verifies exactly like the hub.

    Checks, in order: shape, signature, payload readability and type, page
    match, viewer match, expiry, and — when *capability* is given — that
    the capability is in the granted set. A tampered byte anywhere fails
    the signature before anything else is trusted. Hostile input (non-ASCII
    token bytes, non-dict payloads, bad base64, unusable keys) REFUSES
    with a reason; it never raises — the token may be page-supplied."""
    parts = token.split(".") if isinstance(token, str) else []
    if len(parts) != 3 or parts[0] != TOKEN_PREFIX:
        return False, None, "malformed token"
    body, sig = parts[1], parts[2]
    vk = _verify_key(key)
    if vk is None:
        return False, None, "verification key unusable"
    try:
        sig_bytes = _b64d(sig)
    except Exception:
        return False, None, "malformed token"
    try:
        vk.verify(sig_bytes, body.encode("utf-8"))
    except Exception:
        return False, None, "signature mismatch"
    try:
        payload = json.loads(_b64d(body).decode("utf-8"))
    except Exception:
        return False, None, "unreadable payload"
    if not isinstance(payload, dict):
        return False, None, "unreadable payload"
    if payload.get("p") != page:
        return False, None, "page mismatch"
    if payload.get("v") != viewer:
        return False, None, "viewer mismatch"
    if (now if now is not None else time.time()) > payload.get("x", 0):
        return False, None, "grant expired"
    caps = payload.get("c")
    if not isinstance(caps, list):
        caps = []
    if capability is not None and capability not in caps:
        return False, None, "capability not granted"
    caps = [c for c in caps if c in CAPABILITIES]
    return True, caps, "ok"


def sign_manifest(secret: str, page: str, viewer: str, manifest: dict,
                  ttl_s: int = DEFAULT_TTL_S, now: float | None = None) -> dict:
    """Attach a hub-signed grant to an applet manifest dict.

    The manifest's declared ``capabilities`` are filtered to the registered
    set and signed; the returned dict carries the token under ``grant``.
    The rest of the manifest (hash, size, budgets) is untouched — the
    client hash-checks the module bytes against it before anything else."""
    if not isinstance(manifest, dict):
        raise ValueError("manifest must be a dict")
    caps = [c for c in (manifest.get("capabilities") or [])
            if c in CAPABILITIES]
    if not caps:
        raise ValueError("manifest declares no registered capabilities")
    token = issue_grant(secret, page, viewer, caps, ttl_s=ttl_s, now=now)
    out = dict(manifest)
    out["capabilities"] = caps
    out["grant"] = token
    return out


def manifest_caps(manifest: dict):
    """The registered capabilities a manifest declares (grant or not)."""
    if not isinstance(manifest, dict):
        return []
    return [c for c in (manifest.get("capabilities") or [])
            if c in CAPABILITIES]


__all__ = ["CAPABILITIES", "DEFAULT_TTL_S", "SEED_KEY", "TOKEN_PREFIX",
           "ensure_secret", "issue_grant", "manifest_caps", "public_key",
           "sign_manifest", "verify_grant"]
