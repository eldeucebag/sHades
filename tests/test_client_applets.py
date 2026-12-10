#!/usr/bin/env python3
"""Client-side applet host + the hub/client execution boundary.

The user's rule: the WASI sandbox runs CLIENT-side, never on the server.
This battery pins that rule and proves the client host works:

  1. BOUNDARY: the hub module (sHades.py) imports neither applet_bridge,
     client_applets, nor wasmtime — the server signs grants, the client
     executes applets. (AST scan, not a grep: an import inside a function
     would be caught too.)
  2. a hub-signed manifest loads and its output renders;
  3. a tampered grant is refused (page bytes cannot forge authority);
  4. a grant signed for another page/viewer is refused;
  5. module bytes that do not match the manifest hash are refused;
  6. a user-denied capability is refused, with the decision in provenance;
  7. the host reports a refusal instead of raising (the page still renders).
"""
import ast
import hashlib
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import applet_grants  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("PASS  " if cond else "FAIL  ") + name
          + (("  | " + str(extra)) if extra and not cond else ""))


REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SECRET = "b" * 64           # the hub's private seed — NEVER on a client
VERIFY_KEY = applet_grants.public_key(SECRET)   # what a client holds
PAGE = "/page/guild/panel.mu"
VIEWER = "a" * 32
OTHER = "c" * 32


def hub_imports():
    """Every module name the hub imports, including function-local ones."""
    with open(os.path.join(REPO, "sHades.py"), encoding="utf-8") as f:
        tree = ast.parse(f.read())
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                names.add(node.module.split(".")[0])
    return names


def main():
    try:
        from wasmtime import wat2wasm
    except (ImportError, OSError) as e:
        print("wasmtime unavailable: %s" % e)
        print("applet host: %d checks, %d failed" % (len(PASS), len(FAIL)))
        sys.exit(1 if FAIL else 0)
    from client_applets import AppletHost

    # ---- 1. the execution boundary -------------------------------------
    imports = hub_imports()
    forbidden = [m for m in ("applet_bridge", "client_applets", "wasmtime")
                 if m in imports]
    check("1 hub never imports the sandbox or wasmtime",
          not forbidden, forbidden)
    check("1b the hub only signs (applet_grants is the signing side)",
          "applet_grants" in imports, sorted(imports & {"applet_grants"}))

    # ---- the fixture: an echo applet ------------------------------------
    ECHO = wat2wasm("""
(module
  (import "env" "render_runs" (func $rr (param i32 i32)))
  (memory (export "mem") 1)
  (data (i32.const 32) "hi")
  (func (export "run") (param i32) (result i32)
    (call $rr (i32.const 32) (i32.const 2))
    (i32.const 1))
)
""")
    digest = hashlib.sha256(ECHO).hexdigest()

    def signed_manifest(caps=(), page=PAGE, viewer=VIEWER):
        manifest = {"sha256": digest, "size": len(ECHO),
                    "capabilities": list(caps)}
        if caps:
            return applet_grants.sign_manifest(SECRET, page, viewer, manifest)
        # no capabilities: hand-sign a bare grant for the manifest anyway
        manifest["grant"] = applet_grants.issue_grant(
            SECRET, page, viewer, ("get_state",))
        return manifest

    # ---- 2. the happy path (client verifies with the PUBLIC key) ---------
    host = AppletHost(PAGE, VIEWER, signed_manifest(), ECHO, VERIFY_KEY)
    check("2a host loaded the applet", host.refusal is None, host.refusal)
    r = host.run_tick()
    check("2b the applet's output renders", r["outputs"] == b"hi", r)
    host.close()
    check("2c verify_grant also accepts the hub-side seed (tools only)",
          applet_grants.verify_grant(
              SECRET, signed_manifest()["grant"], PAGE, VIEWER)[0] is True)

    # ---- 3. a tampered grant --------------------------------------------
    manifest = signed_manifest()
    token = manifest["grant"]
    # flip the signature's first char (a b64url tail char can alias — only
    # its top 2 bits reach the decoded byte, so a tok[-1] flip can no-op)
    t_body, t_sig = token[3:].rsplit(".", 1)
    manifest["grant"] = ("v2." + t_body + "."
                         + ("0" if t_sig[0] != "0" else "1") + t_sig[1:])
    host = AppletHost(PAGE, VIEWER, manifest, ECHO, VERIFY_KEY)
    check("3 tampered grant refused", host.refusal is not None
          and "signature mismatch" in host.refusal, host.refusal)
    check("3b a refused host still reports a renderable result",
          host.run_tick()["outputs"] == b""
          and host.run_tick()["trapped"] is True, host.run_tick())
    host.close()

    # ---- 4. wrong scope --------------------------------------------------
    manifest = signed_manifest(page="/page/other.mu")
    host = AppletHost(PAGE, VIEWER, manifest, ECHO, VERIFY_KEY)
    check("4 a grant for another page is refused",
          host.refusal is not None and "page mismatch" in host.refusal,
          host.refusal)
    host.close()
    manifest = signed_manifest()
    host = AppletHost(PAGE, OTHER, manifest, ECHO, VERIFY_KEY)
    check("4b a grant for another viewer is refused",
          host.refusal is not None and "viewer mismatch" in host.refusal,
          host.refusal)
    host.close()

    # ---- 5. bytes vs manifest hash --------------------------------------
    manifest = signed_manifest()
    other = bytearray(ECHO)
    other[-1] = (other[-1] + 1) % 256
    # v0.36.55: a refused load must not leak the bridge. The host drops it,
    # run_tick reports the refusal as a renderable result (spec section 7)
    # instead of raising, and the bridge's epoch thread is stopped.
    import threading
    import time as _t
    n0 = threading.active_count()
    host = AppletHost(PAGE, VIEWER, manifest, bytes(other), VERIFY_KEY)
    check("5 module bytes that miss the manifest hash are refused",
          host.refusal is not None and "does not match" in host.refusal,
          host.refusal)
    check("5b a refused host drops its bridge",
          host.bridge is None, host.bridge)
    try:
        r = host.run_tick()
        check("5c run_tick after refusal returns the refusal dict",
              r.get("trapped") is True and r.get("outputs") == b""
              and host.refusal in r.get("error", ""), r)
    except Exception as e:
        check("5c run_tick after refusal returns the refusal dict", False,
              "raised %s: %s" % (type(e).__name__, e))
    host.close()
    _t.sleep(0.5)   # a leaked epoch thread parks on a 0.1 s wait — let it show
    check("5d a refused applet leaks no epoch thread",
          threading.active_count() <= n0,
          (n0, threading.active_count()))

    # ---- 6. the user's floor --------------------------------------------
    WASI = wat2wasm("""
(module
  (import "wasi_snapshot_preview1" "fd_write"
    (func $fd_write (param i32 i32 i32 i32) (result i32)))
  (memory (export "memory") 1)
  (func (export "run") (param i32) (result i32)
    (drop (call $fd_write (i32.const 1) (i32.const 0) (i32.const 0) (i32.const 0)))
    (i32.const 0))
)
""")
    manifest = applet_grants.sign_manifest(
        SECRET, PAGE, VIEWER,
        {"sha256": hashlib.sha256(WASI).hexdigest(),
         "size": len(WASI), "capabilities": ["wasi"]})
    host = AppletHost(PAGE, VIEWER, manifest, WASI, VERIFY_KEY,
                      decide=lambda cap: False)
    check("6 a user-denied capability refuses the applet",
          host.refusal is not None and "denied by user" in host.refusal,
          host.refusal)
    check("6b the denial is in the provenance",
          any(p["event"] == "deny" and p["cap"] == "wasi"
              for p in host.provenance()), host.provenance())
    host.close()
    host = AppletHost(PAGE, VIEWER, manifest, WASI, VERIFY_KEY,
                      decide=lambda cap: True)
    check("6c the same applet loads once the user allows it",
          host.refusal is None, host.refusal)
    host.close()

    print("applet host: %d checks, %d failed" % (len(PASS) + len(FAIL),
                                                 len(FAIL)))
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
