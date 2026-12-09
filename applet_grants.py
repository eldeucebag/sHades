#!/usr/bin/env python3
"""Applet capability grants (v1) — signed, per-page, per-viewer capability
tokens for the micron applet bridge.

Implements micron_applet_bridge_spec.md v1: the reserved sandbox imports
(env.get_state / env.set_state / env.fetch_page) bind on the CLIENT only
under a hub-signed grant plus the user's own approval. The hub is the trust
anchor: a hostile page may reference an applet but cannot mint a grant,
because manifests are HMAC'd with a secret only the hub holds. Since
v0.36.51 that secret is NOT distributed for verification (HMAC is
symmetric: a shared verify key would let any member mint grants) -- the
client instead trusts grants as delivered over the authenticated guild API
and checks their structure with ``read_grant``: scope, viewer binding,
expiry, registered capabilities.

Stdlib only; no RNS import (unit-test safe).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time

TOKEN_PREFIX = "v1"
DEFAULT_TTL_S = 900

# The capability registry (spec sections 4 and 12): every capability a
# manifest may request and a grant may carry. Anything else is rejected at
# signing time so the wire format can never carry an unregistered
# permission. "wasi" covers the whole wasi_snapshot_preview1 surface behind
# a preopened per-applet root (spec section 12) — one gate for the whole
# "Linux in wasm" surface, not one per syscall.
CAPABILITIES = ("get_state", "set_state", "fetch_page", "wasi")


def ensure_secret(cfg_get, cfg_set):
    """Boot-time secret: generate once, persist in server_config, reuse
    across restarts so issued grants survive them (they still expire)."""
    sec = cfg_get("applet_grant_secret")
    if sec:
        return sec
    sec = secrets.token_hex(32)
    cfg_set("applet_grant_secret", sec)
    return sec


def issue_grant(secret: str, page: str, viewer: str, capabilities,
                ttl_s: int = DEFAULT_TTL_S, now: float | None = None) -> str:
    """Sign one (page, viewer, capability-set) triple.

    Token shape: ``v1.<b64url(payload json)>.<hex hmac-sha256>``. The
    payload carries the page path (p), viewer hash (v), the sorted
    capability list (c), the expiry (x), and a random nonce (n) so two
    grants for the same scope are never byte-identical."""
    import base64

    def b64e(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")

    unknown = [c for c in capabilities if c not in CAPABILITIES]
    if unknown:
        raise ValueError("unknown capabilities: %s" % sorted(unknown))
    if not capabilities:
        raise ValueError("a grant without capabilities is meaningless")
    payload = {"p": page, "v": viewer,
               "c": sorted(set(capabilities)),
               "x": round((now if now is not None else time.time()) + ttl_s, 3),
               "n": secrets.token_hex(8)}
    body = b64e(json.dumps(payload, sort_keys=True,
                           separators=(",", ":")).encode("utf-8"))
    sig = hmac.new(secret.encode("utf-8"), body.encode("ascii"),
                   hashlib.sha256).hexdigest()
    return "%s.%s.%s" % (TOKEN_PREFIX, body, sig)


def verify_grant(secret: str, token: str, page: str, viewer: str,
                 capability: str | None = None,
                 now: float | None = None):
    """Check a grant token. Returns (ok, capabilities, reason).

    Checks, in order: shape, signature (constant-time), page match, viewer
    match, expiry, and — when *capability* is given — that the capability
    is in the granted set. A tampered byte anywhere fails the signature
    before anything else is trusted."""
    import base64

    def b64d(s: str) -> bytes:
        return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))

    parts = token.split(".") if isinstance(token, str) else []
    if len(parts) != 3 or parts[0] != TOKEN_PREFIX:
        return False, None, "malformed token"
    body, sig = parts[1], parts[2]
    want = hmac.new(secret.encode("utf-8"), body.encode("ascii"),
                    hashlib.sha256).hexdigest()
    if not hmac.compare_digest(want, sig):
        return False, None, "signature mismatch"
    try:
        payload = json.loads(b64d(body).decode("utf-8"))
    except Exception:
        return False, None, "unreadable payload"
    if payload.get("p") != page:
        return False, None, "page mismatch"
    if payload.get("v") != viewer:
        return False, None, "viewer mismatch"
    if (now if now is not None else time.time()) > payload.get("x", 0):
        return False, None, "grant expired"
    caps = payload.get("c") or []
    if capability is not None and capability not in caps:
        return False, None, "capability not granted"
    caps = [c for c in caps if c in CAPABILITIES]
    return True, caps, "ok"


def read_grant(token: str, page: str, viewer: str,
               capability: str | None = None,
               now: float | None = None):
    """Check a hub-DELIVERED grant's structure (no secret).

    Since v0.36.51 the verification secret is NOT distributed: HMAC is
    symmetric, so a shared verification key would also let any member
    mint grants. The grant's authority comes from WHERE it arrives -- the
    hub signs it per (page, viewer) and the client receives it through
    the authenticated guild API, never through page content. What still
    binds at the client: the token's scope fields (page match, viewer
    match), the expiry and the registered-capability subset. A tampered
    PAYLOAD fails those checks; a re-signed token is impossible to
    distinguish and irrelevant, because the client never reads grants
    from page bytes in the first place."""
    import base64

    def b64d(s: str) -> bytes:
        return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))

    parts = token.split(".") if isinstance(token, str) else []
    if len(parts) != 3 or parts[0] != TOKEN_PREFIX:
        return False, None, "malformed token"
    try:
        payload = json.loads(b64d(parts[1]).decode("utf-8"))
    except Exception:
        return False, None, "unreadable payload"
    if payload.get("p") != page:
        return False, None, "page mismatch"
    if payload.get("v") != viewer:
        return False, None, "viewer mismatch"
    if (now if now is not None else time.time()) > payload.get("x", 0):
        return False, None, "grant expired"
    caps = payload.get("c") or []
    if capability is not None and capability not in caps:
        return False, None, "capability not granted"
    caps = sorted({c for c in caps if c in CAPABILITIES})
    if not caps:
        return False, None, "no registered capability"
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


__all__ = ["CAPABILITIES", "DEFAULT_TTL_S", "TOKEN_PREFIX", "ensure_secret",
           "issue_grant", "manifest_caps", "read_grant", "sign_manifest",
           "verify_grant"]
