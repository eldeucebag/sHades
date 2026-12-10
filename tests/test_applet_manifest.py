#!/usr/bin/env python3
"""Applet manifests on the hub: the hub SIGNS, the client RUNS.

The hub's side of the applet transport: /api/v1/site/applet_manifest
returns the manifest beside a .wasm resource with the declared
capabilities signed for THIS viewer (scope: the wasm path). What is
proven:
  1. a manifest with registered capabilities comes back signed, and the
     grant verifies for (path, viewer);
  2. the grant is path-scoped and viewer-scoped (no replay elsewhere);
  3. a manifest with no registered capability is served UNSIGNED (the
     client then refuses -- fail-closed);
  4. the gates: view permission, .wasm paths only, manifest must exist
     and be a JSON object;
  5. the hub NEVER imports the sandbox (the AST boundary check from
     tests/test_client_applets.py holds here too).
"""
import ast
import inspect
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.chdir(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import applet_grants  # noqa: E402
import sHades  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("PASS  " if cond else "FAIL  ") + name
          + (("  | " + str(extra)) if extra and not cond else ""))


REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VIEWER = "a" * 32
OTHER = "c" * 32
CID = "b" * 64
SECRET = "d" * 64


def call(payload, viewer=VIEWER):
    raw = sHades.API_ROUTES["/api/v1/site/applet_manifest"](
        "/api/v1/site/applet_manifest", payload, "req-1", "L1", viewer, None)
    return json.loads(raw.decode("utf-8"))


def main():
    store = {}
    manifests = {}

    def cfg_get(k, d=None):
        return store.get(k, d)

    def cfg_set(k, v):
        store.update({k: v})

    sHades._cfg_get = cfg_get
    sHades._cfg_set = cfg_set
    sHades.viewer_of = lambda ri: ri
    sHades._site_channel = lambda cid: cid == CID
    sHades.has_perm = lambda viewer, cid, bits: True
    sHades._site_file_path = lambda cid, rel: (
        manifests.get(rel) if cid == CID else None)
    store["applet_signing_key"] = SECRET
    # the channel's site manifest carries the opt-in (spec 9.1: default off)
    channel_manifest = {"applets": True}
    sHades.store.channel_row = lambda conn, lock, cid: (
        {"manifest": json.dumps(channel_manifest)} if cid == CID else None)

    # ---- 5. the boundary (the hub must not run applets) ------------------
    with open(os.path.join(REPO, "sHades.py"), encoding="utf-8") as f:
        tree = ast.parse(f.read())
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    check("5 the hub imports no sandbox module",
          not [m for m in ("applet_bridge", "client_applets", "wasmtime")
               if m in imported], sorted(imported))

    # ---- 5b. the key endpoint answers on the RNS wire --------------------
    # RNS dispatches response generators on SIGNATURE ARITY (Link.py calls
    # only 5- or 6-parameter handlers; anything else raises and NEVER
    # answers). The key endpoint once sat unwrapped with two parameters —
    # unreachable over the wire, so no client could fetch the verify key
    # and every applet showed 'unavailable' while this battery (which
    # drives handlers directly) stayed green. Pin BOTH the arity and the
    # served shape: the PUBLIC verify key, never the private seed.
    fn = sHades.API_ROUTES["/api/v1/applets/key"]
    n_params = len(inspect.signature(fn).parameters)
    check("5b the key endpoint has an RNS-callable arity",
          n_params in (5, 6), n_params)
    raw = fn("/api/v1/applets/key", {}, "req-1", "L1", VIEWER, None)
    key_res = json.loads(raw.decode("utf-8"))
    check("5c the key endpoint serves the PUBLIC verify key",
          key_res.get("ok") == 1 and key_res.get("key")
          and key_res["key"] != SECRET
          and key_res["key"] not in ("d" * 64, store["applet_signing_key"]),
          key_res)
    check("5d the served key verifies grants but signs nothing",
          applet_grants.verify_grant(
              key_res["key"],
              applet_grants.issue_grant(SECRET, "/x.wasm", VIEWER,
                                        ("get_state",)),
              "/x.wasm", VIEWER)[0] is True)

    # ---- 1. a signed manifest --------------------------------------------
    manifests["x.applet.json"] = "/tmp/x.applet.json"
    with open("/tmp/x.applet.json", "w", encoding="utf-8") as f:
        json.dump({"sha256": "ab" * 32, "size": 10,
                   "capabilities": ["get_state", "fetch_page"]}, f)
    res = call({"channel": CID, "path": "/x.wasm"})
    check("1a the manifest comes back ok", res.get("ok") == 1, res)
    manifest = res.get("manifest") or {}
    check("1b the manifest carries a grant",
          bool(manifest.get("grant")), manifest)
    ok, caps, why = applet_grants.verify_grant(
        SECRET, manifest.get("grant") or "", "/x.wasm", VIEWER)
    check("1c the grant verifies for (path, viewer)",
          ok and caps == ["fetch_page", "get_state"], (ok, caps, why))

    # ---- 2. scope ---------------------------------------------------------
    ok, caps, why = applet_grants.verify_grant(
        SECRET, manifest["grant"], "/other.wasm", VIEWER)
    check("2a the grant is path-scoped",
          not ok and "page mismatch" in why, why)
    ok, caps, why = applet_grants.verify_grant(
        SECRET, manifest["grant"], "/x.wasm", OTHER)
    check("2b the grant is viewer-scoped",
          not ok and "viewer mismatch" in why, why)

    # ---- 3. no registered capability -> unsigned --------------------------
    with open("/tmp/x.applet.json", "w", encoding="utf-8") as f:
        json.dump({"sha256": "ab" * 32, "capabilities": ["bogus"]}, f)
    res = call({"channel": CID, "path": "/x.wasm"})
    manifest = res.get("manifest") or {}
    check("3 a manifest with no registered capability is served unsigned",
          res.get("ok") == 1 and not manifest.get("grant"), manifest)

    # ---- 4. the gates ------------------------------------------------------
    res = call({"channel": CID, "path": "/x.txt"})
    check("4a a non-wasm path is refused",
          res.get("ok") == 0 and res.get("code") == 400, res)
    res = call({"channel": "e" * 64, "path": "/x.wasm"})
    check("4b an unknown channel is refused",
          res.get("ok") == 0 and res.get("code") == 404, res)
    sHades.has_perm = lambda viewer, cid, bits: False
    res = call({"channel": CID, "path": "/x.wasm"})
    check("4c view permission is required",
          res.get("ok") == 0 and res.get("code") == 403, res)
    sHades.has_perm = lambda viewer, cid, bits: True
    del manifests["x.applet.json"]
    res = call({"channel": CID, "path": "/x.wasm"})
    check("4d a missing manifest file is refused",
          res.get("ok") == 0 and res.get("code") == 404, res)
    with open("/tmp/x.applet.json", "w", encoding="utf-8") as f:
        f.write("{not json")
    manifests["x.applet.json"] = "/tmp/x.applet.json"
    res = call({"channel": CID, "path": "/x.wasm"})
    check("4e a malformed manifest is refused",
          res.get("ok") == 0 and res.get("code") == 400, res)

    # ---- 6. the per-channel opt-in (spec 9.1: default OFF) ----------------
    channel_manifest = {}
    res = call({"channel": CID, "path": "/x.wasm"})
    check("6a a channel without the opt-in gets no grant",
          res.get("ok") == 0 and res.get("code") == 403
          and "disabled" in (res.get("error") or ""), res)
    channel_manifest = {"applets": True}
    with open("/tmp/x.applet.json", "w", encoding="utf-8") as f:
        json.dump({"sha256": "ab" * 32, "capabilities": ["get_state"]}, f)
    res = call({"channel": CID, "path": "/x.wasm"})
    check("6b an opted-in channel is served a signed manifest",
          res.get("ok") == 1 and bool((res.get("manifest") or {}).get("grant")),
          res)

    print("applet manifest: %d checks, %d failed" % (len(PASS) + len(FAIL),
                                                     len(FAIL)))
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
