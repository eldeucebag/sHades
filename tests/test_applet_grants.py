#!/usr/bin/env python3
"""Applet capability grants (v2) — the hub-side trust anchor battery.

No mesh, no wasmtime needed. Pins applet_grants.py against
micron_applet_bridge_spec.md section 11 (as amended v0.36.55):
  1. the Ed25519 seed generates once and persists across restarts;
  2. issue/verify round-trip with capability and scope checks — and
     verification works with the PUBLIC key alone (what every client
     holds) exactly like with the hub's private seed;
  3. tampering any byte fails the signature before anything is trusted;
  4. wrong page, wrong viewer, expiry, and ungranted capability refuse;
  5. unregistered capabilities never enter the wire format;
  6. sign_manifest embeds the grant and filters declared capabilities;
  7. grants are byte-unique per issue (nonce) so replays are visible;
  8. HOSTILE tokens never raise: non-ASCII bytes, signed non-dict
     payloads and unusable keys all refuse with a reason (the token can
     be page-supplied through the unsigned-manifest path);
  9. the signatures cross-verify with the cryptography wheel directly
     and match the RFC 8032 key derivation.
"""
import base64
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import applet_grants as ag  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("PASS  " if cond else "FAIL  ") + name
          + (("  | " + str(extra)) if extra and not cond else ""))


SECRET = "a" * 64          # the hub's private seed (64 hex chars)
PAGE = "/page/guild/panel.mu"
VIEWER = "a" * 32
OTHER = "b" * 32


def main():
    if ag._ed25519() is None:
        print("cryptography unavailable: skipping the grants battery "
              "(the wheel ships with rns==1.1.3 in every CI lane)")
        print("applet grants: 0 checks, 0 failed")
        sys.exit(0)

    # ---- 1. the signing-key lifecycle ------------------------------------
    store = {}

    def cfg_get(k, d=None):
        return store.get(k, d)

    def cfg_set(k, v):
        store.update({k: v})
    s1 = ag.ensure_secret(cfg_get, cfg_set)
    check("seed generates when absent",
          isinstance(s1, str) and len(s1) == 64 and ag._looks_seed(s1), s1)
    s2 = ag.ensure_secret(cfg_get, cfg_set)
    check("seed persists across restarts", s1 == s2)
    pub = ag.public_key(SECRET)
    pub_raw = base64.urlsafe_b64decode(pub + "=" * (-len(pub) % 4))
    check("public_key is the raw 32-byte verify key, b64url",
          len(pub_raw) == 32, pub)
    check("public_key passes an already-public key through",
          ag.public_key(pub) == pub)

    # ---- 2. issue/verify round-trip (both key forms) ----------------------
    tok = ag.issue_grant(SECRET, PAGE, VIEWER, ("get_state", "set_state"))
    ok, caps, why = ag.verify_grant(SECRET, tok, PAGE, VIEWER)
    check("round-trip verifies with the private seed",
          ok and caps == ["get_state", "set_state"], (ok, caps, why))
    ok, caps, why = ag.verify_grant(pub, tok, PAGE, VIEWER)
    check("the SAME token verifies with the PUBLIC key alone",
          ok and caps == ["get_state", "set_state"], (ok, caps, why))
    ok, caps, why = ag.verify_grant(pub, tok, PAGE, VIEWER,
                                    capability="get_state")
    check("per-capability check passes for a granted cap", ok, why)
    ok, caps, why = ag.verify_grant(pub, tok, PAGE, VIEWER,
                                    capability="fetch_page")
    check("per-capability check fails for an ungranted cap",
          not ok and "not granted" in why, (ok, why))
    check("token shape v2.<payload>.<sig>",
          tok.startswith("v2.") and tok.count(".") == 2, tok[:24])

    # ---- 3. tamper fails closed ------------------------------------------
    body, sig = tok[3:].rsplit(".", 1)
    evil = body[:-2] + ("AA" if body[-2:] != "AA" else "BB")
    ok, caps, why = ag.verify_grant(pub, "v2." + evil + "." + sig,
                                    PAGE, VIEWER)
    check("tampered payload fails the signature",
          not ok and "signature mismatch" in why, (ok, why))
    # flip the signature's FIRST char (a b64url tail char can alias: only
    # its top 2 bits reach the decoded byte, so tok[-1] flips can no-op)
    sig2 = ("0" if sig[0] != "0" else "1") + sig[1:]
    ok, caps, why = ag.verify_grant(pub, "v2." + body + "." + sig2,
                                    PAGE, VIEWER)
    check("tampered signature fails",
          not ok and "signature mismatch" in why, (ok, why))
    other_pub = ag.public_key("f" * 64)
    ok, caps, why = ag.verify_grant(other_pub, tok, PAGE, VIEWER)
    check("wrong key fails",
          not ok and "signature mismatch" in why, (ok, why))
    ok, caps, why = ag.verify_grant(pub, "v1.abc.def", PAGE, VIEWER)
    check("a v1 token is malformed now",
          not ok and "malformed" in why, (ok, why))
    ok, caps, why = ag.verify_grant("not a key", tok, PAGE, VIEWER)
    check("unusable verify key refuses", not ok and "unusable" in why, why)

    # ---- 4. scope + expiry ------------------------------------------------
    ok, caps, why = ag.verify_grant(pub, tok, "/other.mu", VIEWER)
    check("wrong page refuses", not ok and "page mismatch" in why, why)
    ok, caps, why = ag.verify_grant(pub, tok, PAGE, OTHER)
    check("wrong viewer refuses", not ok and "viewer mismatch" in why, why)
    tok_t = ag.issue_grant(SECRET, PAGE, VIEWER, ("get_state",), ttl_s=5,
                           now=time.time() - 100)
    ok, caps, why = ag.verify_grant(pub, tok_t, PAGE, VIEWER)
    check("expired grant refuses", not ok and "expired" in why, why)

    # ---- 5. unregistered capabilities never reach the wire ----------------
    try:
        ag.issue_grant(SECRET, PAGE, VIEWER, ("filesystem",))
        check("unknown capability rejected at signing", False, "issued")
    except ValueError as e:
        check("unknown capability rejected at signing",
              "unknown capabilities" in str(e), str(e))
    try:
        ag.issue_grant(SECRET, PAGE, VIEWER, ())
        check("empty capability set rejected", False, "issued")
    except ValueError as e:
        check("empty capability set rejected",
              "without capabilities" in str(e), str(e))

    # ---- 6. sign_manifest --------------------------------------------------
    manifest = {"sha256": "ab" * 32, "size": 1234, "capabilities":
                ["set_state", "bogus", "get_state"]}
    signed = ag.sign_manifest(SECRET, PAGE, VIEWER, manifest)
    ok, caps, why = ag.verify_grant(pub, signed["grant"], PAGE, VIEWER)
    check("signed manifest carries a valid grant",
          ok and caps == ["get_state", "set_state"], (ok, caps, why))
    check("manifest keeps its hash/size untouched",
          signed["sha256"] == "ab" * 32 and signed["size"] == 1234, signed)
    check("declared capabilities are filtered to the registry",
          "bogus" not in signed["capabilities"], signed["capabilities"])
    try:
        ag.sign_manifest(SECRET, PAGE, VIEWER, {"sha256": "ab" * 32})
        check("manifest without registered caps refused", False, "signed")
    except ValueError as e:
        check("manifest without registered caps refused",
              "no registered capabilities" in str(e), str(e))

    # ---- 7. byte-uniqueness (nonce) ----------------------------------------
    t1 = ag.issue_grant(SECRET, PAGE, VIEWER, ("get_state",), now=1000.0)
    t2 = ag.issue_grant(SECRET, PAGE, VIEWER, ("get_state",), now=1000.0)
    check("two grants of the same scope differ (nonce)",
          t1 != t2, (t1[:40], t2[:40]))

    # ---- 8. hostile tokens REFUSE, never raise ------------------------------
    # (the token can be page-supplied: the hub serves an UNSIGNED manifest
    # verbatim when it declares no registered capability, so whatever
    # "grant" a hostile site file embedded reaches verify_grant intact)
    hostile = [
        ("non-ascii body", "v2.éé.aa"),
        ("non-ascii sig", "v2.YWJj.éé"),
        ("empty token", ""),
        ("non-string token", 12345),
        ("four parts", "v2.a.b.c"),
    ]
    for label, bad in hostile:
        try:
            ok, caps, why = ag.verify_grant(pub, bad, PAGE, VIEWER)
            check("hostile %s refuses (no raise)" % label,
                  not ok, (ok, why))
        except Exception as e:
            check("hostile %s refuses (no raise)" % label, False,
                  "%s: %s" % (type(e).__name__, e))
    # a PROPERLY SIGNED payload that is not a dict: refuse, don't raise
    ed = ag._ed25519()
    priv = ed[0].from_private_bytes(bytes.fromhex(SECRET))
    list_body = ag._b64e(b"[1]")
    list_tok = "v2.%s.%s" % (list_body, ag._b64e(priv.sign(list_body.encode())))
    try:
        ok, caps, why = ag.verify_grant(pub, list_tok, PAGE, VIEWER)
        check("signed non-dict payload refuses",
              not ok and "unreadable payload" in why, (ok, why))
    except Exception as e:
        check("signed non-dict payload refuses", False,
              "%s: %s" % (type(e).__name__, e))
    # a signed STRING-typed caps list (substring tricks must not widen)
    str_payload = {"p": PAGE, "v": VIEWER, "c": "get_statexwasi",
                   "x": time.time() + 900, "n": "ff"}
    str_body = ag._b64e(json_bytes(str_payload))
    str_tok = "v2.%s.%s" % (str_body, ag._b64e(priv.sign(str_body.encode())))
    ok, caps, why = ag.verify_grant(pub, str_tok, PAGE, VIEWER)
    check("string-typed caps verify to an empty registry set",
          ok and caps == [], (ok, caps, why))

    # ---- 9. cross-verify with the wheel + RFC 8032 ---------------------------
    from cryptography.hazmat.primitives.asymmetric.ed25519 import (
        Ed25519PrivateKey, Ed25519PublicKey)
    # RFC 8032 appendix A test 1 keypair
    rfc_seed = bytes.fromhex(
        "9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
    rfc_pub = "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a"
    got = Ed25519PrivateKey.from_private_bytes(rfc_seed).public_key(
    ).public_bytes(ed[2].Raw, ed[4].Raw).hex()
    check("key derivation matches RFC 8032", got == rfc_pub, got)
    try:
        Ed25519PublicKey.from_public_bytes(pub_raw).verify(
            ag._b64d(sig), body.encode("utf-8"))
        check("the wheel verifies our token directly", True)
    except Exception as e:
        check("the wheel verifies our token directly", False, repr(e))
    payload = ag._b64e(b'{"p":"/x.mu","v":"w","c":["wasi"],"x":9999999999,"n":"ab"}')
    wheel_tok = "v2.%s.%s" % (payload, ag._b64e(priv.sign(payload.encode())))
    ok, caps, why = ag.verify_grant(pub, wheel_tok, "/x.mu", "w")
    check("we verify a wheel-made signature",
          ok and caps == ["wasi"], (ok, caps, why))

    print("applet grants: %d checks, %d failed" % (len(PASS) + len(FAIL),
                                                   len(FAIL)))
    sys.exit(1 if FAIL else 0)


def json_bytes(d):
    return __import__("json").dumps(d).encode("utf-8")


if __name__ == "__main__":
    main()
