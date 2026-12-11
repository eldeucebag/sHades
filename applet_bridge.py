#!/usr/bin/env python3
"""Micron Applet Bridge (v1) — sandboxed client-side compute for micron pages.

Implements micron_applet_bridge_spec.md (v0 + v1): untrusted WebAssembly
applets run inside wasmtime with fuel metering, epoch-deadline wall clock, a
linear memory cap, and a closed import allowlist. No WASI, no filesystem, no
network, no ambient authority of any kind. Failure modes are REFUSED (before
instantiation) and TRAP (per call); neither blocks static micron rendering.

v1 (spec section 11): the reserved imports env.get_state / env.set_state /
env.fetch_page bind ONLY when (a) the applet's grant carries the capability
— signed by the hub via applet_grants.py, so a hostile page cannot mint it —
AND (b) the user's approval floor allows it. Decisions are remembered per
bridge (deny = load-time refusal, exactly like an ungranted import) and
every decision lands in the provenance log. With no capabilities granted and
no floor, v0 behavior is preserved bit for bit.

Dependencies: wasmtime (pinned in CI server-tests deps). Stdlib otherwise.
"""
from __future__ import annotations

import hashlib
import inspect
import os
import shutil
import tempfile
import threading
import time
from dataclasses import dataclass

try:
    import wasmtime
    from wasmtime import (Config, Engine, Func, FuncType, Linker, Memory,
                          Module, Store, ValType, WasiConfig)
    HAVE_WASMTIME = True
except ImportError:  # pragma: no cover - CI installs wasmtime; keep import safe
    HAVE_WASMTIME = False
except OSError as e:
    # The wasmtime wheel is pure-python but loads a native library at import
    # time. If the wheel does not match the platform (e.g. the py3-none-any
    # wheel, which ships only a Windows DLL), the import raises OSError, not
    # ImportError. Treat that as "wasmtime unavailable" so the caller sees a
    # clean refusal instead of a traceback.
    print("wasmtime unavailable: %s" % e)
    HAVE_WASMTIME = False


DEFAULT_FUEL = 1_000_000
DEFAULT_EPOCH_TICKS = 20          # 20 x 100 ms increments = 2 s wall clock
DEFAULT_MEMORY_CAP = 16 * 1024 * 1024
DEFAULT_SIZE_CAP = 256 * 1024

# v0 allowlist: closed under naming. Anything else is REFUSED at load.
# v1: the reserved imports bind only under a granted capability AND the
# user's approval floor (see RESERVED_IMPORTS below); everything else is
# still REFUSED at load.
ALLOWED_IMPORTS = frozenset({("env", "render_runs")})

# Reserved imports (spec section 4, bound since v1 under two gates).
RESERVED_IMPORTS = frozenset({
    ("env", "get_state"), ("env", "set_state"), ("env", "fetch_page")})

# v2 (spec section 12): WASI is bound as a WHOLE NAMESPACE under one
# capability ("wasi" in the registry) — a preopened per-applet root is the
# only filesystem, stdout/stderr land in the page's render buffer, and the
# resource budgets are unchanged. The preopen IS the sandbox boundary.
WASI_NS = "wasi_snapshot_preview1"

DEFAULT_KEY_CAP = 256      # bytes of one state key
DEFAULT_VALUE_CAP = 4096   # bytes of one state value / fetched page chunk
DEFAULT_RENDER_CAP = 64 * 1024    # one render_runs call: max bytes read
DEFAULT_OUTPUT_CAP = 256 * 1024   # one run tick: max total output bytes.
# Fuel meters WASM instructions, not host work: without these caps a module
# loops render_runs with a huge length and the HOST accumulates memory per
# call for a handful of fuel units (measured: ~1.5 MB accumulated per fuel
# unit on a 16 MiB guest — a 1M-fuel tick could demand terabytes). A page
# must never crash the client, only set render_error.


@dataclass
class AppletGrant:
    """What one page's applet may consume. Produced/verified from the page manifest."""
    sha256: str
    fuel: int = DEFAULT_FUEL
    epoch_ticks: int = DEFAULT_EPOCH_TICKS
    memory_cap: int = DEFAULT_MEMORY_CAP
    size_cap: int = DEFAULT_SIZE_CAP
    # v1: hub-signed capabilities (subset of get_state/set_state/fetch_page)
    # and the page path the grant was issued for.
    capabilities: tuple = ()
    page: str = ""


class AppletRefused(Exception):
    """Load-time refusal (spec section 6 steps 1-3). Never instantiated."""


def _prov(event: str, cap: str | None) -> dict:
    """One provenance record: every floor decision (and its breaker) is
    logged with a timestamp — Hermes' approval-provenance rule, sized to
    the bridge."""
    return {"ts": round(time.time(), 3), "event": event, "cap": cap}


class MicronAppletBridge:
    """One loaded applet instance per page. One store per applet."""

    def __init__(
        self,
        epoch_interval: float = 0.1,
        run_epoch_thread: bool = True,
        on_refused=None,
        on_trap=None,
        decide=None,
        page_fetcher=None,
    ):
        if not HAVE_WASMTIME:
            raise AppletRefused("wasmtime not installed")
        cfg = Config()
        cfg.consume_fuel = True
        cfg.epoch_interruption = True
        self.engine = Engine(cfg)
        self.epoch_interval = epoch_interval
        self.on_refused = on_refused or (lambda reason: None)
        self.on_trap = on_trap or (lambda reason: None)
        # v1 approval floor: decide(capability) -> bool. None (or a falsy
        # return) DENIES every reserved import — fail-closed, v0 behavior.
        self._decide = decide
        self._page_fetcher = page_fetcher
        self._approved: set = set()
        self._denied: set = set()
        self.provenance: list[dict] = []
        self.state_kv: dict = {}
        # v2 WASI state: the preopened root + the stdout tap live for this
        # applet instance only; close() removes them.
        self._wasi_root: str | None = None
        self._wasi_out_path: str | None = None
        self._epoch_stop = threading.Event()
        self._epoch_thread = None
        if run_epoch_thread and epoch_interval > 0:
            self._start_epoch_thread()
        self.grant: AppletGrant | None = None
        self.instance = None
        self.outputs: list[bytes] = []
        self.render_error: str | None = None
        self._tick_output = 0   # bytes accumulated this tick (output cap)

    # -- epoch wall clock ------------------------------------------------
    def _start_epoch_thread(self):
        def tick():
            while not self._epoch_stop.wait(self.epoch_interval):
                self.engine.increment_epoch()
        self._epoch_thread = threading.Thread(target=tick, daemon=True)
        self._epoch_thread.start()

    def close(self):
        self._epoch_stop.set()
        self.instance = None
        self.grant = None
        self.state_kv = {}   # the per-page namespace dies with the instance
        # v2: the applet's "Linux" root and its stdout tap are removed with
        # the instance — nothing an applet wrote outlives the page.
        if self._wasi_root:
            shutil.rmtree(self._wasi_root, ignore_errors=True)
            self._wasi_root = None
        if self._wasi_out_path:
            try:
                os.remove(self._wasi_out_path)
            except OSError:
                pass
            self._wasi_out_path = None

    # -- v1 approval floor ------------------------------------------------
    def _floor_allow(self, cap: str, grant: AppletGrant | None = None) -> bool:
        """A granted capability still needs the user's decision. Decisions
        are remembered for this bridge: allow binds for the applet's
        lifetime, deny refuses at load exactly like an ungranted import
        (spec section 6 step 3). Every decision — including a remembered
        denial — lands in the provenance log. The floor receives the
        PAGE the grant was issued for (the modal shows it and remembers
        'always'/'deny' per page+capability) — self.grant is only assigned
        after a successful load, so the page must come from the grant
        argument load() is still holding."""
        if cap in self._approved:
            return True
        if cap in self._denied:
            self.provenance.append(_prov("deny-remembered", cap))
            return False
        allowed = False
        if self._decide:
            page = grant.page if grant is not None else ""
            # the floor may take (capability) or (capability, page)
            try:
                params = inspect.signature(self._decide).parameters
                takes_page = any(p.kind == p.VAR_POSITIONAL
                                 for p in params.values()) or len(
                    [p for p in params.values()
                     if p.kind in (p.POSITIONAL_ONLY,
                                   p.POSITIONAL_OR_KEYWORD)]) >= 2
            except (TypeError, ValueError):
                takes_page = False
            allowed = bool(self._decide(cap, page) if takes_page
                           else self._decide(cap))
        (self._approved if allowed else self._denied).add(cap)
        self.provenance.append(_prov("allow" if allowed else "deny", cap))
        return allowed

    def reset_denials(self):
        """The denial breaker: forget remembered denials so the user can
        change their mind without restarting the client."""
        self._denied.clear()
        self.provenance.append(_prov("denials-reset", None))

    def _refuse(self, reason: str):
        """Every load-time refusal path runs through here: stop everything
        this bridge already started (the epoch thread, any WASI root/tap),
        report, then refuse. Without this a refused applet leaks its epoch
        thread (started in __init__, stopped only by close()) — and on the
        instantiate-failure path its preopened tempdir — for the lifetime
        of the process."""
        self.close()
        self.on_refused(reason)
        raise AppletRefused(reason)

    # -- load pipeline (order = spec section 6) --------------------------
    def load(self, module_bytes: bytes, grant: AppletGrant):
        # 1. Hash
        digest = hashlib.sha256(module_bytes).hexdigest()
        if digest != grant.sha256:
            self._refuse(
                f"module sha256 {digest[:16]}.. does not match "
                f"manifest {grant.sha256[:16]}..")
        # 2. Size
        if len(module_bytes) > grant.size_cap:
            self._refuse(f"module size {len(module_bytes)} exceeds cap {grant.size_cap}")
        # 3. Imports (enumerate BEFORE instantiation; unknown = refuse).
        #    v1: a reserved import passes only when the grant carries its
        #    capability AND the floor allows; the checks happen here, at
        #    binding time, so a denial is a clean pre-instantiation refusal.
        module = Module(self.engine, module_bytes)
        requested = [(i.module, i.name) for i in module.imports]
        reserved = [pair for pair in requested if pair in RESERVED_IMPORTS]
        wasi_used = any(imod == WASI_NS for imod, _ in requested)
        bad = [pair for pair in requested
               if pair not in ALLOWED_IMPORTS and pair not in RESERVED_IMPORTS
               and pair[0] != WASI_NS]
        if bad:
            self._refuse(
                f"unknown import(s) {bad}; allowlist is "
                f"{sorted(ALLOWED_IMPORTS | RESERVED_IMPORTS)} "
                f"(reserved imports need a capability grant)")
        for imod, iname in sorted(set(reserved)):
            if iname not in grant.capabilities:
                self._refuse(
                    f"import env.{iname} needs a capability grant "
                    f"(not in the page manifest)")
            if not self._floor_allow(iname, grant):
                self._refuse(f"capability {iname} denied by user "
                             f"(applet refused)")
        # v2: WASI rides the SAME two gates as one capability ("wasi") —
        # hub-signed grant, then the user's floor. Denied or ungranted, the
        # module refuses here, before instantiation, like any other import.
        if wasi_used:
            if "wasi" not in grant.capabilities:
                self._refuse(
                    "import wasi_snapshot_preview1 needs the 'wasi' "
                    "capability grant (not in the page manifest)")
            if not self._floor_allow("wasi", grant):
                self._refuse("capability wasi denied by user (applet refused)")
        # 4. Instantiate with store already limited.
        #    wasmtime v50 charges fuel to INSTANTIATION itself (default store
        #    fuel is 0 -> "all fuel consumed" before a single instruction of
        #    the module runs). Set the budget BEFORE instantiate; recharge
        #    per call in call_run.
        self.store = Store(self.engine)
        self.store.set_limits(memory_size=grant.memory_cap)
        self.store.set_epoch_deadline(grant.epoch_ticks)
        self.store.set_fuel(grant.fuel)
        linker = Linker(self.engine)
        linker.define(
            self.store, "env", "render_runs",
            # access_caller=True: the host callback MUST receive the wasmtime
            # Caller to reach the applet's own memory (default False would
            # prepend nothing and hand us raw wasm args instead, v50 API).
            Func(self.store, FuncType([ValType.i32(), ValType.i32()], []),
                 self._render_runs, access_caller=True),
        )
        # v1: bind exactly the reserved imports the module requested and the
        # two gates approved (grant + floor) — nothing else.
        for imod, iname in sorted(set(reserved)):
            linker.define(self.store, imod, iname, self._reserved_func(iname))
        # v2: the WASI surface — a preopened per-applet root is the ONLY
        # filesystem (the preopen IS the sandbox boundary), stdin is
        # /dev/null, and stdout/stderr are tapped into the render buffer.
        if wasi_used:
            self._wasi_root = tempfile.mkdtemp(prefix="shades-applet-")
            self._wasi_out_path = self._wasi_root + ".out"
            wc = WasiConfig()
            wc.preopen_dir(self._wasi_root, "/")
            wc.stdin_file = os.devnull
            wc.stdout_file = self._wasi_out_path
            wc.stderr_file = self._wasi_out_path
            self.store.set_wasi(wc)
            linker.define_wasi()
        try:
            self.instance = linker.instantiate(self.store, module)
        except Exception as e:  # WasmtimeError: e.g. memory minimum exceeds limits
            # the WASI root (if any) exists by now — close() before reporting
            self.close()
            self.on_trap(f"instantiation failed: {e}")
            raise
        exports = self.instance.exports(self.store)
        mem = exports.get("mem")
        if mem is None:
            # WASI modules must export their memory as "memory" (the WASI
            # contract); v0 pages export "mem". Either satisfies the bridge.
            mem = exports.get("memory")
        run = exports.get("run")
        if not isinstance(mem, Memory) or run is None:
            self._refuse(
                "module missing required exports 'mem' (or 'memory' for "
                "WASI modules) and 'run'")
        self.grant = grant
        self.outputs = []
        self.render_error = None
        return self

    # -- imports ---------------------------------------------------------
    def _render_runs(self, caller, ptr: int, ln: int):
        # a negative length is the module rendering a miss sentinel (the
        # fixture pattern renders a fetch/get result directly): render
        # nothing, set no error. First error wins: a state/fetch failure
        # earlier in the tick is the root cause — a later render_runs
        # failure (e.g. on the -1 it returned) must not clobber it.
        if ln < 0:
            return
        try:
            if ln > DEFAULT_RENDER_CAP:
                raise ValueError(f"render_runs length {ln} exceeds cap "
                                 f"{DEFAULT_RENDER_CAP}")
            if self._tick_output + ln > DEFAULT_OUTPUT_CAP:
                raise ValueError("render output exceeded the per-tick cap "
                                 f"({DEFAULT_OUTPUT_CAP})")
            mem = self._caller_mem(caller)
            if mem is None:
                raise ValueError("the calling module exports no memory")
            if ptr < 0 or ptr + ln > mem.data_len(caller):
                raise ValueError(f"render_runs range [{ptr},{ptr + ln}) "
                                 f"outside memory")
            data = mem.read(caller, ptr, ptr + ln)
            self.outputs.append(bytes(data))
            self._tick_output += ln
        except Exception as e:  # bounds-checked; a page cannot crash the client
            self._fail(f"render_runs read failed: {e}")

    # -- v1 reserved imports ----------------------------------------------
    def _reserved_func(self, name: str):
        """Host function for one approved reserved import. Signatures
        (spec section 11): buffers live in the applet's OWN memory; every
        access is bounds-checked, a page cannot crash the client."""
        # ValType is resolved HERE, not at class-definition time: this
        # module must import cleanly on a host without wasmtime (the
        # client CI job does not install it, and the client import smoke
        # test imports the whole app).
        i32 = ValType.i32()
        if name == "get_state":
            return Func(self.store, FuncType([i32] * 4, [i32]),
                        self._get_state, access_caller=True)
        if name == "set_state":
            return Func(self.store, FuncType([i32] * 4, [i32]),
                        self._set_state, access_caller=True)
        if name == "fetch_page":
            return Func(self.store, FuncType([i32] * 4, [i32]),
                        self._fetch_page, access_caller=True)
        raise AppletRefused(f"no host function for reserved import {name}")

    def _caller_mem(self, caller):
        """The calling module's memory. v0 pages export it as "mem"; WASI
        modules export it as "memory" (the WASI contract) — load() accepts
        either as the required export, so every host callback must too,
        or a WASI module's state/render imports fail silently (v0.36.55
        review, finding 6)."""
        mem = caller.get("mem")
        if mem is None:
            mem = caller.get("memory")
        return mem

    def _fail(self, msg: str):
        """First error wins for the tick: a root cause (e.g. 'no page
        fetcher') must not be clobbered by a downstream consequence
        (e.g. the render_runs call that got its -1 back)."""
        if self.render_error is None:
            self.render_error = msg

    def _mem_read(self, caller, ptr: int, ln: int, cap: int, what: str) -> bytes:
        if ln < 0 or ln > cap:
            raise ValueError(f"{what} length {ln} exceeds cap {cap}")
        mem = self._caller_mem(caller)
        if mem is None:
            raise ValueError("the calling module exports no memory")
        if ptr < 0 or ptr + ln > mem.data_len(caller):
            raise ValueError(f"{what} range [{ptr},{ptr + ln}) outside memory")
        return bytes(mem.read(caller, ptr, ptr + ln))

    def _mem_write(self, caller, data: bytes, ptr: int):
        mem = self._caller_mem(caller)
        if mem is None:
            raise ValueError("the calling module exports no memory")
        if ptr < 0 or ptr + len(data) > mem.data_len(caller):
            raise ValueError("write range outside memory")
        mem.write(caller, data, ptr)

    def _get_state(self, caller, kp, kl, op, oc):
        """(key_ptr, key_len, out_ptr, out_cap) -> out_len | -1 on miss."""
        try:
            key = self._mem_read(caller, kp, kl, DEFAULT_KEY_CAP, "state key")
            val = self.state_kv.get(key)
            if val is None:
                return -1
            n = min(len(val), max(oc, 0), DEFAULT_VALUE_CAP)
            self._mem_write(caller, val[:n], op)
            return n
        except Exception as e:
            self._fail(f"get_state failed: {e}")
            return -1

    def _set_state(self, caller, kp, kl, vp, vl):
        """(key_ptr, key_len, val_ptr, val_len) -> 0 | -1. State lives in
        this bridge instance only: per-page namespace, never on disk."""
        try:
            key = self._mem_read(caller, kp, kl, DEFAULT_KEY_CAP, "state key")
            val = self._mem_read(caller, vp, vl, DEFAULT_VALUE_CAP,
                                 "state value")
            self.state_kv[key] = val
            return 0
        except Exception as e:
            self._fail(f"set_state failed: {e}")
            return -1

    def _fetch_page(self, caller, pp, pl, op, oc):
        """(path_ptr, path_len, out_ptr, out_cap) -> out_len | -1. Pages
        come from the host's page_fetcher callable (the client wires its
        site cache); the sandbox itself stays network-free."""
        try:
            path = self._mem_read(caller, pp, pl, DEFAULT_KEY_CAP,
                                  "page path").decode("utf-8", "replace")
            if self._page_fetcher is None:
                self._fail("fetch_page: no page fetcher wired")
                return -1
            data = self._page_fetcher(path)
            if data is None:
                return -1
            n = min(len(data), max(oc, 0), DEFAULT_VALUE_CAP)
            self._mem_write(caller, data[:n], op)
            return n
        except Exception as e:
            self._fail(f"fetch_page failed: {e}")
            return -1

    # -- per-tick call ----------------------------------------------------
    def call_run(self, state: int = 0) -> dict:
        """Spec step 5/6: fuel + deadline reset per call; one `run(state)` call."""
        if self.instance is None or self.grant is None:
            raise AppletRefused("no applet loaded")
        self.outputs = []
        self.render_error = None
        self._tick_output = 0
        self.store.set_fuel(self.grant.fuel)
        self.store.set_epoch_deadline(self.grant.epoch_ticks)
        try:
            rc = self.instance.exports(self.store)["run"](self.store, state)
            used = self.grant.fuel - self.store.get_fuel()
            r = {"trapped": False, "return": rc, "outputs": b"".join(self.outputs),
                 "fuel_used": used, "fuel_cap": self.grant.fuel}
        except wasmtime.Trap as t:
            self.on_trap(f"run trapped: {t}")
            r = {"trapped": True, "error": str(t), "outputs": b"".join(self.outputs)}
        except wasmtime.WasmtimeError as e:
            self.on_trap(f"run failed: {e}")
            r = {"trapped": True, "error": str(e), "outputs": b"".join(self.outputs)}
        self._drain_wasi_output(r)
        # the tick's render/state failures ride the result so the page can
        # show WHY output is missing or truncated (they never raise)
        r["render_error"] = self.render_error
        return r

    def _drain_wasi_output(self, result: dict):
        """Spec section 12: WASI stdout/stderr land in the page's render
        buffer. The tap file is drained (and emptied) after every call so
        the next tick only reports fresh output."""
        if not self._wasi_out_path:
            return
        try:
            with open(self._wasi_out_path, "rb") as f:
                data = f.read(DEFAULT_OUTPUT_CAP + 1)
            if len(data) > DEFAULT_OUTPUT_CAP:
                # same cap law as render_runs: a chatty tick may not grow
                # the host buffer without bound; the excess is dropped
                data = data[:DEFAULT_OUTPUT_CAP]
                self._fail("wasi output truncated at the per-tick cap")
            if data:
                result["outputs"] = (result.get("outputs") or b"") + data
                open(self._wasi_out_path, "wb").close()
        except OSError:
            pass
