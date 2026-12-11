#!/usr/bin/env python3
"""Client-side applet host — runs micron page applets in the sandbox.

CLIENT-SIDE ONLY. The hub (sHades.py) never imports this module, nor
applet_bridge, nor wasmtime: the server signs capability grants and
ships manifests; the CLIENT executes the applet. That boundary is pinned
by tests/test_client_applets.py (an AST scan of the hub's imports).

This module is the glue between the hub's signed manifest and the
sandbox: it verifies the hub's grant for this (page, viewer), hash-checks
the module bytes against the manifest, wires the user's approval floor
and the page fetcher, and turns the sandbox's output into page bytes.

Import-safe everywhere: wasmtime is imported lazily inside
applet_bridge, so this module imports fine on a host without wasmtime
(the host then refuses applets cleanly instead of crashing).
"""
from __future__ import annotations

import applet_grants
from applet_bridge import AppletGrant, AppletRefused, MicronAppletBridge


class AppletHost:
    """One applet instance for one page render.

    The signed grant decides the capabilities — the manifest's own
    "capabilities" list is advisory only, so a page cannot widen its
    own permissions by editing the manifest. `verify_key` is the hub's
    PUBLIC Ed25519 verify key (asymmetric v2 signing): it verifies
    grants and can never mint one.
    """

    def __init__(self, page, viewer, manifest, module_bytes, verify_key,
                 decide=None, page_fetcher=None, on_refused=None,
                 on_trap=None):
        self.page = page
        self.viewer = viewer
        self.manifest = manifest or {}
        self.module_bytes = module_bytes or b""
        self.verify_key = verify_key
        self.bridge = None
        self.refusal = None
        self.capabilities = ()
        # a refused bridge is dropped for cleanup, but its provenance (the
        # approval decisions behind the refusal) is kept for the page
        self._dropped_provenance: list = []
        # the last render_error the page has already shown (app_site's tick
        # surfaces each tick's state/fetch/render failure exactly once)
        self._shown_render_error = None
        self._on_refused = on_refused or (lambda reason: None)
        self._on_trap = on_trap or (lambda reason: None)

        # 1. the hub's grant: signed for THIS page and THIS viewer
        ok, caps, why = applet_grants.verify_grant(
            verify_key, self.manifest.get("grant") or "", page, viewer)
        if not ok:
            self._refuse("applet refused: %s" % why)
            return
        self.capabilities = tuple(caps)

        # 2. the module bytes: the bridge's load pipeline hash-checks them
        #    against the manifest and enforces the size cap
        grant = AppletGrant(sha256=self.manifest.get("sha256") or "",
                            capabilities=self.capabilities,
                            page=page)
        try:
            bridge = MicronAppletBridge(
                on_refused=self._on_refused, on_trap=self._on_trap,
                decide=decide, page_fetcher=page_fetcher)
            self.bridge = bridge
            bridge.load(self.module_bytes, grant)
        except AppletRefused as e:
            self._drop_bridge()
            self._refuse("applet refused: %s" % e)
        except Exception as e:
            self._drop_bridge()
            self._refuse("applet refused: %s" % e)

    def _drop_bridge(self):
        """A refused load must not leak the bridge's epoch thread or its
        WASI root: close it and forget it, so run_tick() reports the
        refusal as a renderable result (spec section 7) instead of
        raising, and close() stays safe to call again. The approval
        provenance outlives the drop — the page still shows WHY."""
        if self.bridge is not None:
            try:
                self._dropped_provenance = list(self.bridge.provenance)
            except Exception:
                pass
            try:
                self.bridge.close()
            except Exception:
                pass
            self.bridge = None

    def _refuse(self, reason):
        self.refusal = reason
        self._on_refused(reason)

    def run_tick(self, state: int = 0) -> dict:
        """One render tick: the sandbox's output bytes, ready to append to
        the page's rendered micron. A refusal is reported as a trapped
        result so the page still renders (spec section 7)."""
        if self.bridge is None:
            return {"trapped": True, "error": self.refusal or "not loaded",
                    "outputs": b""}
        return self.bridge.call_run(state)

    def provenance(self) -> list:
        """The approval decisions behind this applet — including a refused
        load's (the bridge is dropped but its decisions are kept)."""
        if self.bridge is not None:
            return list(self.bridge.provenance)
        return list(self._dropped_provenance)

    def close(self):
        if self.bridge is not None:
            self.bridge.close()
            self.bridge = None


__all__ = ["AppletHost"]
