#!/usr/bin/env python3
"""Applet capability grants (v1) — the hub-side trust anchor battery.

No mesh, no wasmtime needed. Pins applet_grants.py against
micron_applet_bridge_spec.md section 11:
  1. the secret generates once and persists across restarts;
  2. issue/verify round-trip with capability and scope checks;
  3. tampering any byte fails the signature before anything is trusted;
  4. wrong page, wrong viewer, expiry, and ungranted capability refuse;
  5. unregistered capabilities never enter the wire format;
  6. sign_manifest embeds the grant and filters declared capabilities;
  7. grants are byte-unique per issue (nonce) so replays are visible.
"""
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


SECRET = "a" * 64
PAGE = "/page/guild/panel.mu"
VIEWER = "a" * 32
OTHER = "b" * 32


def main():
    # ---- 1. the secret lifecycle ----------------------------------------
    store = {}

    def cfg_get(k, d=None):
        return store.get(k, d)

    def cfg_set(k, v):
        store.update({k: v})
    s1 = ag.ensure_secret(cfg_get, cfg_set)
    check("secret generates when absent",
          isinstance(s1, str) and len(s1) == 64, s1)
    s2 = ag.ensure_secret(cfg_get, cfg_set)
    check("secret persists across restarts", s1 == s2)

    # ---- 2. issue/verify round-trip --------------------------------------
    tok = ag.issue_grant(SECRET, PAGE, VIEWER,
                         ("get_state", "set_state"))
    ok, caps, why = ag.verify_grant(SECRET, tok, PAGE, VIEWER)
    check("round-trip verifies with the granted caps",
          ok and caps == ["get_state", "set_state"], (ok, caps, why))
    ok, caps, why = ag.verify_grant(SECRET, tok, PAGE, VIEWER,
                                    capability="get_state")
    check("per-capability check passes for a granted cap", ok, why)
    ok, caps, why = ag.verify_grant(SECRET, tok, PAGE, VIEWER,
                                    capability="fetch_page")
    check("per-capability check fails for an ungranted cap",
          not ok and "not granted" in why, (ok, why))
    check("token shape v1.<payload>.<sig>",
          tok.startswith("v1.") and tok.count(".") == 2, tok[:24])

    # ---- 3. tamper fails closed ------------------------------------------
    body, sig = tok[3:].rsplit(".", 1)
    evil = body[:-2] + ("AA" if body[-2:] != "AA" else "BB")
    ok, caps, why = ag.verify_grant(SECRET, "v1." + evil + "." + sig,
                                    PAGE, VIEWER)
    check("tampered payload fails the signature",
          not ok and "signature mismatch" in why, (ok, why))
    ok, caps, why = ag.verify_grant(SECRET, tok[:-1] + ("0" if tok[-1] != "0"
                                                        else "1"),
                                    PAGE, VIEWER)
    check("tampered signature fails",
          not ok and "signature mismatch" in why, (ok, why))
    ok, caps, why = ag.verify_grant("f" * 64, tok, PAGE, VIEWER)
    check("wrong secret fails",
          not ok and "signature mismatch" in why, (ok, why))
    ok, caps, why = ag.verify_grant(SECRET, "v2.abc.def", PAGE, VIEWER)
    check("malformed token fails",
          not ok and "malformed" in why, (ok, why))

    # ---- 4. scope + expiry ------------------------------------------------
    ok, caps, why = ag.verify_grant(SECRET, tok, "/other.mu", VIEWER)
    check("wrong page refuses", not ok and "page mismatch" in why, why)
    ok, caps, why = ag.verify_grant(SECRET, tok, PAGE, OTHER)
    check("wrong viewer refuses", not ok and "viewer mismatch" in why, why)
    tok_t = ag.issue_grant(SECRET, PAGE, VIEWER, ("get_state",), ttl_s=5,
                           now=time.time() - 100)
    ok, caps, why = ag.verify_grant(SECRET, tok_t, PAGE, VIEWER)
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
    ok, caps, why = ag.verify_grant(SECRET, signed["grant"], PAGE, VIEWER)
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

    print("applet grants: %d checks, %d failed" % (len(PASS) + len(FAIL),
                                                   len(FAIL)))
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
