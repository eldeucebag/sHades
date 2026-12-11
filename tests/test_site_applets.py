#!/usr/bin/env python3
"""Applets run CLIENT-side: the site render path fetches, verifies and
runs a .wasm applet in the local sandbox.

The hub signs the manifest; the CLIENT executes it. This battery drives
app_site.SiteMixin._add_site_applet with a fake guild API (the hub's
endpoints, faked) and a real wasm module, then checks:
  1. a signed manifest loads in the client sandbox and its output renders;
  2. an UNSIGNED manifest (no registered capability) is refused;
  3. a grant signed for another viewer is refused;
  4. module bytes that miss the manifest hash are refused;
  5. a user-denied capability is refused, with the reason on screen;
  6. no approval hook at all -> fail-closed (refused);
  7. navigating away closes the sandbox (its preopened root dies with it);
  8. a tick's state/fetch/render failure (render_error) is shown on
     screen exactly ONCE — silent failure was the v0.36.55 review's
     finding 6.
"""
import hashlib
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.chdir(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ.setdefault("LIBGL_ALWAYS_SOFTWARE", "1")

from kivy.clock import Clock  # noqa: E402
from kivy.uix.boxlayout import BoxLayout  # noqa: E402
from kivy.uix.label import Label  # noqa: E402

import applet_grants  # noqa: E402
import app_site  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("PASS  " if cond else "FAIL  ") + name
          + (("  | " + str(extra)) if extra and not cond else ""))


CID = "b" * 64
VIEWER = "a" * 32
SECRET = "d" * 64
REL = "x.wasm"            # the path the client fetches (no leading slash)
GRANT_PATH = "/x.wasm"    # the grant scope (the hub signs "/" + rel)


def wasm_echo():
    from wasmtime import wat2wasm
    return wat2wasm("""
(module
  (import "env" "render_runs" (func $rr (param i32 i32)))
  (memory (export "mem") 1)
  (data (i32.const 32) "hi")
  (func (export "run") (param i32) (result i32)
    (call $rr (i32.const 32) (i32.const 2))
    (i32.const 1))
)
""")


def wasm_gated():
    """An applet that REQUESTS a gated capability (env.get_state): it only
    loads when the grant carries it AND the user allows it."""
    from wasmtime import wat2wasm
    return wat2wasm("""
(module
  (import "env" "get_state" (func $get (param i32 i32 i32 i32) (result i32)))
  (import "env" "render_runs" (func $rr (param i32 i32)))
  (memory (export "mem") 1)
  (data (i32.const 32) "k")
  (func (export "run") (param i32) (result i32)
    (call $rr (i32.const 32)
              (call $get (i32.const 32) (i32.const 1) (i32.const 64) (i32.const 16)))
    (i32.const 1))
)
""")


class FakeApi(object):
    def __init__(self, secret, manifest, blob):
        self.secret = secret
        self.manifest = manifest
        self.blob = blob
        self.fetched = []

    def applets_key(self):
        # the REAL endpoint serves the PUBLIC verify key (asymmetric v2
        # signing): the client verifies with it and could never mint a grant
        return {"ok": 1, "key": applet_grants.public_key(self.secret)}

    def applet_manifest(self, channel, path):
        self.fetched.append(("manifest", path))
        return {"ok": 1, "manifest": self.manifest}

    def site_get_all(self, channel, path):
        self.fetched.append(("bytes", path))
        return {"ok": 1, "data": self.blob}


class StubApp(app_site.SiteMixin):
    def __init__(self, api, decide=None):
        self.guild_api = api
        self.my_hash = VIEWER
        self._site_theme = {}
        self._site_current = None
        self._site_applet_hosts = []
        self._site_applet_events = []
        self._site_live_clocks = []
        if decide is not None:
            self._applet_decide = decide

    def _micron_label(self, markup, heading=False, center=False, code=False):
        return Label(text=markup, markup=True)


def region_text(container):
    for child in container.children:
        for sub in child.children:
            if isinstance(sub, Label):
                return sub.text or ""
    return ""


def pump(seconds=1.2):
    end = time.time() + seconds
    while time.time() < end:
        Clock.tick()
        time.sleep(0.02)


def main():
    try:
        from wasmtime import wat2wasm  # noqa: F401
    except (ImportError, OSError) as e:
        # no wasmtime on this host (the client CI lane does not install
        # it): the applet batteries simply do not apply here
        print("wasmtime unavailable: %s" % e)
        print("site applets: 0 checks, 0 failed")
        sys.exit(0)
    blob = wasm_echo()
    digest = hashlib.sha256(blob).hexdigest()
    manifest = {"sha256": digest, "size": len(blob)}
    manifest["grant"] = applet_grants.issue_grant(
        SECRET, GRANT_PATH, VIEWER, ("get_state",))

    # ---- 1. the happy path -----------------------------------------------
    api = FakeApi(SECRET, manifest, blob)
    app = StubApp(api, decide=lambda cap: True)
    container = BoxLayout()
    app._add_site_applet(container, CID,
                         {"link": "/file/sites/%s/x.wasm" % CID})
    pump(1.5)
    text = region_text(container)
    check("1 the applet's output renders client-side", "hi" in text, text)
    check("1b the client fetched the manifest and the module bytes",
          ("manifest", REL) in api.fetched and ("bytes", REL) in api.fetched,
          api.fetched)
    check("1c the sandbox host is alive on the client",
          len(app._site_applet_hosts) == 1, app._site_applet_hosts)

    # ---- 2. an unsigned manifest is refused -------------------------------
    api = FakeApi(SECRET, {"sha256": digest, "size": len(blob)}, blob)
    app = StubApp(api, decide=lambda cap: True)
    container = BoxLayout()
    app._add_site_applet(container, CID,
                         {"link": "/file/sites/%s/x.wasm" % CID})
    pump(1.0)
    text = region_text(container)
    check("2 an unsigned manifest is refused on screen",
          "refused" in text and "malformed" in text, text)

    # ---- 3. a grant for another viewer ------------------------------------
    other = dict(manifest)
    other["grant"] = applet_grants.issue_grant(
        SECRET, GRANT_PATH, "e" * 32, ("get_state",))
    api = FakeApi(SECRET, other, blob)
    app = StubApp(api, decide=lambda cap: True)
    container = BoxLayout()
    app._add_site_applet(container, CID,
                         {"link": "/file/sites/%s/x.wasm" % CID})
    pump(1.0)
    text = region_text(container)
    check("3 a grant for another viewer is refused on screen",
          "refused" in text and "viewer mismatch" in text, text)

    # ---- 4. bytes vs the manifest hash ------------------------------------
    api = FakeApi(SECRET, manifest, blob + b"\x00")
    app = StubApp(api, decide=lambda cap: True)
    container = BoxLayout()
    app._add_site_applet(container, CID,
                         {"link": "/file/sites/%s/x.wasm" % CID})
    pump(1.0)
    text = region_text(container)
    check("4 module bytes missing the manifest hash are refused",
          "refused" in text and "does not match" in text, text)

    # ---- 5. the user's floor ----------------------------------------------
    # a module that REQUESTS a gated capability: the floor decides
    gated = wasm_gated()
    gdigest = hashlib.sha256(gated).hexdigest()
    gmanifest = {"sha256": gdigest, "size": len(gated)}
    gmanifest["grant"] = applet_grants.issue_grant(
        SECRET, GRANT_PATH, VIEWER, ("get_state",))
    api = FakeApi(SECRET, gmanifest, gated)
    app = StubApp(api, decide=lambda cap: False)
    container = BoxLayout()
    app._add_site_applet(container, CID,
                         {"link": "/file/sites/%s/x.wasm" % CID})
    pump(1.0)
    text = region_text(container)
    check("5 a denied capability is refused on screen",
          "denied by user" in text, text)

    # ---- 6. no approval hook -> the default approver asks the USER --------
    from ui_applet_approval import ALLOW_ONCE, AppletApprover
    asked = []

    def fake_prompt(capability, page, respond):
        asked.append(capability)
        respond(ALLOW_ONCE)

    api = FakeApi(SECRET, gmanifest, gated)
    app = StubApp(api)
    app._applet_approver = AppletApprover(prompt_factory=fake_prompt)
    container = BoxLayout()
    app._add_site_applet(container, CID,
                         {"link": "/file/sites/%s/x.wasm" % CID})
    pump(1.5)
    text = region_text(container)
    check("6 without a hook the user is asked (the default approver)",
          asked == ["get_state"] and "refused" not in text, (asked, text))

    # ---- 7b. a tick's render_error is shown once, then keep rendering ----
    # the client always wires its site cache as the page fetcher, so the
    # reachable client-side failure is a bad host call: this module
    # renders from OUTSIDE its memory. The callback refuses with a
    # reason (never raises), the tick result carries it, and the label
    # shows it ONCE no matter how many ticks fire while the page lives.
    def wasm_badptr():
        # wat2wasm is already bound in main()'s scope (the wasmtime check)
        return wat2wasm("""
(module
  (import "env" "render_runs" (func $rr (param i32 i32)))
  (memory (export "mem") 1)
  (func (export "run") (param i32) (result i32)
    (call $rr (i32.const 1048576) (i32.const 4))
    (i32.const 1)))
""")
    badptr = wasm_badptr()
    bdigest = hashlib.sha256(badptr).hexdigest()
    bmanifest = {"sha256": bdigest, "size": len(badptr)}
    bmanifest["grant"] = applet_grants.issue_grant(
        SECRET, GRANT_PATH, VIEWER, ("get_state",))
    api = FakeApi(SECRET, bmanifest, badptr)
    app = StubApp(api, decide=lambda cap: True)
    container = BoxLayout()
    app._add_site_applet(container, CID,
                         {"link": "/file/sites/%s/x.wasm" % CID})
    pump(1.5)   # ~6 ticks: the error must show exactly once
    text = region_text(container)
    check("7b a tick's render_error surfaces on screen",
          "[applet error: render_runs read failed: render_runs range"
          in text, text)
    check("7c the error is shown once, not per tick",
          text.count("[applet error:") == 1, text)

    # ---- 7. navigating away closes the sandbox ----------------------------
    api = FakeApi(SECRET, manifest, blob)
    app = StubApp(api, decide=lambda cap: True)
    container = BoxLayout()
    app._add_site_applet(container, CID,
                         {"link": "/file/sites/%s/x.wasm" % CID})
    pump(1.0)
    app._cancel_site_live()
    check("7 navigation closes the client sandbox",
          app._site_applet_hosts == []
          and app._site_applet_events == [],
          (app._site_applet_hosts, app._site_applet_events))

    print("site applets: %d checks, %d failed" % (len(PASS) + len(FAIL),
                                                  len(FAIL)))
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
