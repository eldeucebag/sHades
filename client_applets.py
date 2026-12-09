#!/usr/bin/env python3
"""Client-side applet host — runs micron page applets in the sandbox.

CLIENT-SIDE ONLY. The hub (sHades.py) never imports this module, nor
applet_bridge, nor wasmtime: the server signs capability grants and
ships manifests; the CLIENT executes the applet. That boundary is pinned
by tests/test_client_applets.py (an AST scan of the hub's imports).

This module is the glue between the hub's signed manifest and the
sandbox: it verifies the hub's grant for this (page, viewer) —
structurally since v0.36.51, because the verification secret is no
longer distributed (HMAC is symmetric; a shared verify key would let
any member mint grants; the grant's authority is its hub-delivered
provenance over the authenticated guild API) — hash-checks the module
bytes against the manifest, wires the user's approval floor and the
page fetcher, and turns the sandbox's output into page bytes.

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
    own permissions by editing the manifest.
    """

    def __init__(self, page, viewer, manifest, module_bytes, secret=None,
                 decide=None, page_fetcher=None, on_refused=None,
                 on_trap=None):
        """``secret`` is accepted for caller compatibility and IGNORED
        since v0.36.51: the grant is not signature-verified client-side,
        it is structurally verified (see applet_grants.read_grant)."""
        self.page = page
        self.viewer = viewer
        self.manifest = manifest or {}
        self.module_bytes = module_bytes or b""
        self.bridge = None
        self.refusal = None
        self.capabilities = ()
        self._on_refused = on_refused or (lambda reason: None)
        self._on_trap = on_trap or (lambda reason: None)

        # 1. the hub's grant: scoped to THIS page and THIS viewer. The
        #    structural checks (read_grant) are what the client can bind;
        #    the crypto lives hub-side where the secret stays.
        ok, caps, why = applet_grants.read_grant(
            self.manifest.get("grant") or "", page, viewer)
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
            self.bridge = MicronAppletBridge(
                on_refused=self._on_refused, on_trap=self._on_trap,
                decide=decide, page_fetcher=page_fetcher)
            self.bridge.load(self.module_bytes, grant)
        except AppletRefused as e:
            self._refuse("applet refused: %s" % e)
        except Exception as e:
            self._refuse("applet refused: %s" % e)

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
        """The approval decisions behind this applet (empty when it never
        loaded)."""
        return list(self.bridge.provenance) if self.bridge else []

    def close(self):
        if self.bridge is not None:
            self.bridge.close()
            self.bridge = None


__all__ = ["AppletHost"]
