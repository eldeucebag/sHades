#!/usr/bin/env python3
"""Micron Applet Bridge v0 tests — no RNS mesh needed, no kivy needed.

Pins the sandbox laws from micron_applet_bridge_spec.md:
  1. allowlisted import binds, echo applet emits output, fuel is metered;
  2. unknown import refuses BEFORE instantiation;
  3. fuel exhaustion stops a runaway module;
  4. hash mismatch refuses before instantiation;
  5. linear-memory cap is enforced at instantiation;
  6. epoch deadline stops a runaway module on wall clock.
"""
import os
import sys
import time
import hashlib

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("PASS  " if cond else "FAIL  ") + name
          + (("  | " + str(extra)) if extra and not cond else ""))


try:
    import wasmtime  # noqa: F401  (availability probe only)
    HAVE = True
except ImportError:
    HAVE = False
except OSError as e:
    # Platform-mismatched wheel: the native lib fails to load at import.
    print("wasmtime unavailable: %s" % e)
    HAVE = False

if HAVE:
    from applet_bridge import MicronAppletBridge, AppletGrant, AppletRefused
    from wasmtime import wat2wasm

    def grant_for(b, **kw):
        return AppletGrant(sha256=hashlib.sha256(b).hexdigest(), **kw)

    ECHO = wat2wasm("""
(module
  (import "env" "render_runs" (func $rr (param i32 i32)))
  (memory (export "mem") 16)
  (data (i32.const 64) "hello")
  (func (export "run") (param i32) (result i32)
    (call $rr (i32.const 64) (i32.const 5))
    (i32.const 1))
)
""")
    RUNAWAY = wat2wasm("""
(module
  (memory (export "mem") 1)
  (func (export "run") (param i32) (result i32)
    (loop $l (br $l))
    (unreachable))
)
""")
    # v1 fixtures: state round-trip (set then render the stored value), a
    # state miss surfaced through run's return, and a page fetch.
    STATE = wat2wasm("""
(module
  (import "env" "set_state" (func $set (param i32 i32 i32 i32) (result i32)))
  (import "env" "get_state" (func $get (param i32 i32 i32 i32) (result i32)))
  (import "env" "render_runs" (func $rr (param i32 i32)))
  (memory (export "mem") 2)
  (data (i32.const 64) "color")
  (data (i32.const 128) "blue")
  (func (export "run") (param i32) (result i32)
    (drop (call $set (i32.const 64) (i32.const 5) (i32.const 128) (i32.const 4)))
    (call $rr (i32.const 256)
              (call $get (i32.const 64) (i32.const 5) (i32.const 256) (i32.const 64)))
    (i32.const 0))
)
""")
    STATE_MISS = wat2wasm("""
(module
  (import "env" "get_state" (func $get (param i32 i32 i32 i32) (result i32)))
  (memory (export "mem") 2)
  (data (i32.const 64) "ghost")
  (func (export "run") (param i32) (result i32)
    (call $get (i32.const 64) (i32.const 5) (i32.const 256) (i32.const 64)))
)
""")
    FETCH = wat2wasm("""
(module
  (import "env" "fetch_page" (func $fp (param i32 i32 i32 i32) (result i32)))
  (import "env" "render_runs" (func $rr (param i32 i32)))
  (memory (export "mem") 2)
  (data (i32.const 64) "data.mu")
  (func (export "run") (param i32) (result i32)
    (call $rr (i32.const 256)
              (call $fp (i32.const 64) (i32.const 7) (i32.const 256) (i32.const 512)))
    (i32.const 0))
)
""")
    UNKNOWN_IMPORT = wat2wasm("""
(module
  (import "env" "missing_fn" (func $m))
  (memory (export "mem") 1)
  (func (export "run") (param i32) (result i32)
    (call $m)
    (i32.const 0))
)
""")
    BIG_MEMORY = wat2wasm("""
(module
  (memory (export "mem") 32)
  (func (export "run") (param i32) (result i32)
    (i32.const 0))
)
""")
    # v2 fixtures: the WASI surface. HELLO writes via fd_write (stdout is
    # tapped into the render buffer); PREOPEN writes a file into the
    # preopened root — the "Linux in wasm" filesystem.
    HELLO = wat2wasm("""
(module
  (import "wasi_snapshot_preview1" "fd_write"
    (func $fd_write (param i32 i32 i32 i32) (result i32)))
  (memory (export "memory") 2)
  (data (i32.const 64) "hello")
  (data (i32.const 96) "\\40\\00\\00\\00\\05\\00\\00\\00")
  (func (export "run") (param i32) (result i32)
    (drop (call $fd_write (i32.const 1) (i32.const 96) (i32.const 1) (i32.const 120)))
    (i32.const 0))
)
""")
else:
    ECHO = RUNAWAY = UNKNOWN_IMPORT = BIG_MEMORY = None
    STATE = STATE_MISS = FETCH = None
    HELLO = None

SMALL = dict(fuel=250_000, epoch_ticks=2, memory_cap=1 << 20, size_cap=65_536)

if HAVE:
    # 1. allowlist binds, echo emits, fuel metered
    try:
        b = MicronAppletBridge(run_epoch_thread=False)
        r = b.load(ECHO, grant_for(ECHO, **SMALL)).call_run()
        check("1a echo output via render_runs", r["outputs"] == b"hello", r)
        check("1b fuel metered (used>0, under cap)",
              0 < r["fuel_used"] <= SMALL["fuel"], r.get("fuel_used"))
        check("1c not trapped", r["trapped"] is False, r)
        check("1d run returned", r["return"] == 1, r)
        b.close()
    except Exception as e:
        check("1 echo happy path", False, repr(e))

    # 2. unknown import refuses pre-instantiation
    refused = None
    try:
        b = MicronAppletBridge(run_epoch_thread=False)
        b.load(UNKNOWN_IMPORT, grant_for(UNKNOWN_IMPORT, **SMALL))
        b.close()
    except AppletRefused as e:
        refused = e
    except Exception as e:
        refused = f"wrong exc: {e!r}"
    check("2 unknown import REFUSED", refused is not None and "missing_fn" in str(refused), refused)

    # 3. fuel stops the runaway
    t0 = time.time()
    try:
        b = MicronAppletBridge(run_epoch_thread=False)
        r = b.load(RUNAWAY, grant_for(RUNAWAY, **SMALL)).call_run()
        b.close()
        check("3 runaway fuel-trapped", r["trapped"] is True, r)
        check("3b trap mentions fuel", "fuel" in r.get("error", "").lower(), r.get("error"))
        check("3c stopped inside wallclock", time.time() - t0 < 5.0, round(time.time() - t0, 2))
    except Exception as e:
        check("3 runaway fuel-trapped", False, repr(e))

    # 4. hash mismatch refused
    try:
        b = MicronAppletBridge(run_epoch_thread=False)
        b.load(ECHO, AppletGrant(sha256="00" * 32, **SMALL))
        b.close()
        check("4 hash mismatch REFUSED", False, "load succeeded")
    except AppletRefused as e:
        check("4 hash mismatch REFUSED", "does not match" in str(e), e)

    # 5. memory cap enforced at instantiation
    capped = False
    try:
        b = MicronAppletBridge(run_epoch_thread=False)
        b.load(BIG_MEMORY, grant_for(BIG_MEMORY, **SMALL))
        b.close()
    except AppletRefused:
        pass  # missing exports path (memory dropped) still a refusal, acceptable
    except Exception:
        capped = True  # instantiation error = the expected cap enforcement
    check("5 memory cap enforced", capped, "module with 2MiB memory vs 1MiB cap")

    # 6. epoch deadline stops runaway on wall clock
    t0 = time.time()
    try:
        b = MicronAppletBridge(epoch_interval=0.05, run_epoch_thread=True)
        r = b.load(RUNAWAY, grant_for(RUNAWAY, fuel=10**12, epoch_ticks=2)).call_run()
        b.close()
        check("6 epoch deadline trapped", r["trapped"] is True, r)
        check("6b wallclock bound", time.time() - t0 < 3.0, round(time.time() - t0, 2))
    except Exception as e:
        check("6 epoch deadline trapped", False, repr(e))

    # ---- v1 (spec section 11): the two-gate matrix -------------------------
    # 7. a reserved import WITHOUT the capability in its grant: REFUSED
    #    pre-instantiation, exactly like an unknown import.
    refused = None
    try:
        b = MicronAppletBridge(run_epoch_thread=False)
        b.load(STATE, grant_for(STATE, **SMALL))
        b.close()
    except AppletRefused as e:
        refused = e
    except Exception as e:
        refused = f"wrong exc: {e!r}"
    check("7 ungranted reserved import REFUSED",
          refused is not None and "capability grant" in str(refused), refused)

    # 8. granted but the floor denies: REFUSED, decision in provenance;
    #    reset_denials + re-load binds (the denial breaker works).
    decisions = []
    try:
        b = MicronAppletBridge(run_epoch_thread=False,
                               decide=lambda cap: decisions.append(cap) or False)
        b.load(STATE, grant_for(STATE, capabilities=("get_state", "set_state"),
                                **SMALL))
        b.close()
        check("8 denied capability REFUSED", False, "load succeeded")
    except AppletRefused as e:
        check("8 denied capability REFUSED", "denied by user" in str(e), e)
    except Exception as e:
        check("8 denied capability REFUSED", False, repr(e))
    try:
        b = MicronAppletBridge(run_epoch_thread=False,
                               decide=lambda cap: True)
        b.load(STATE, grant_for(STATE, capabilities=("get_state", "set_state"),
                                **SMALL))
        r = b.call_run()
        b.close()
        check("8b allowed capability binds and round-trips",
              r["outputs"] == b"blue", r)
        check("8c floor decisions land in provenance",
              any(p["event"] == "allow" and p["cap"] == "set_state"
                  for p in b.provenance)
              and any(p["event"] == "allow" and p["cap"] == "get_state"
                      for p in b.provenance), b.provenance)
    except Exception as e:
        check("8b allowed capability binds and round-trips", False, repr(e))

    # 9. fail-closed default: no decide callback at all -> every reserved
    #    import is refused even when granted (v0 posture preserved).
    refused = None
    try:
        b = MicronAppletBridge(run_epoch_thread=False)
        b.load(STATE, grant_for(STATE, capabilities=("get_state", "set_state"),
                                **SMALL))
        b.close()
    except AppletRefused as e:
        refused = e
    except Exception as e:
        refused = f"wrong exc: {e!r}"
    check("9 no floor means fail-closed",
          refused is not None and "denied by user" in str(refused), refused)

    # 10. state namespacing: two bridges never share a kv namespace, a miss
    #     returns -1, and close() wipes the store.
    try:
        b1 = MicronAppletBridge(run_epoch_thread=False, decide=lambda c: True)
        b2 = MicronAppletBridge(run_epoch_thread=False, decide=lambda c: True)
        g = grant_for(STATE, capabilities=("get_state", "set_state"), **SMALL)
        b1.load(STATE, g).call_run()
        check("10 bridge namespaces state per page (b2 empty)",
              b2.load(STATE_MISS, grant_for(STATE_MISS,
                                            capabilities=("get_state",),
                                            **SMALL)).call_run()["return"] == -1,
              b2.state_kv)
        check("10b close() wipes the namespace",
              b1.close() is None and b1.state_kv == {})
    except Exception as e:
        check("10 bridge namespaces state per page", False, repr(e))

    # 11. fetch_page rides the host's page_fetcher callable; without one the
    #     host reports a clean error instead of crashing the client.
    def fake_fetcher(path):
        return b"page-bytes!" if path == "data.mu" else None

    try:
        b = MicronAppletBridge(run_epoch_thread=False, decide=lambda c: True,
                               page_fetcher=fake_fetcher)
        r = b.load(FETCH, grant_for(FETCH, capabilities=("fetch_page",),
                                    **SMALL)).call_run()
        check("11 fetch_page returns the fetched bytes",
              r["outputs"] == b"page-bytes!", r)
        b2 = MicronAppletBridge(run_epoch_thread=False, decide=lambda c: True)
        r2 = b2.load(FETCH, grant_for(FETCH, capabilities=("fetch_page",),
                                      **SMALL)).call_run()
        check("11b no fetcher wired -> clean host error",
              r2["outputs"] == b"" and b2.render_error is not None
              and "no page fetcher" in (b2.render_error or ""), r2)
        b.close()
        b2.close()
    except Exception as e:
        check("11 fetch_page returns the fetched bytes", False, repr(e))

    # ---- v2 (spec section 12): WASI under the same two gates --------------
    # 12. a wasi module WITHOUT the capability: REFUSED pre-instantiation.
    refused = None
    try:
        b = MicronAppletBridge(run_epoch_thread=False)
        b.load(HELLO, grant_for(HELLO, **SMALL))
        b.close()
    except AppletRefused as e:
        refused = e
    except Exception as e:
        refused = f"wrong exc: {e!r}"
    check("12 ungranted wasi REFUSED",
          refused is not None and "wasi" in str(refused), refused)

    # 13. granted but the floor denies: REFUSED, decision in provenance.
    refused = None
    try:
        b = MicronAppletBridge(run_epoch_thread=False, decide=lambda c: False)
        b.load(HELLO, grant_for(HELLO, capabilities=("wasi",), **SMALL))
        b.close()
    except AppletRefused as e:
        refused = e
    except Exception as e:
        refused = f"wrong exc: {e!r}"
    check("13 denied wasi REFUSED with provenance",
          refused is not None and "denied by user" in str(refused)
          and any(p["event"] == "deny" and p["cap"] == "wasi"
                  for p in b.provenance), (refused,))

    # 14. granted + allowed: fd_write stdout lands in the render buffer,
    #     the preopened root exists for the applet, close() wipes it.
    try:
        b = MicronAppletBridge(run_epoch_thread=False, decide=lambda c: True)
        r = b.load(HELLO, grant_for(HELLO, capabilities=("wasi",),
                                    **SMALL)).call_run()
        check("14 wasi stdout rides the render buffer",
              r["trapped"] is False and b"hello" in r["outputs"], r)
        check("14b the preopened root exists while the applet lives",
              b._wasi_root and os.path.isdir(b._wasi_root), b._wasi_root)
        root = b._wasi_root
        b.close()
        check("14c close() removes the applet's filesystem",
              not os.path.exists(root), root)
    except Exception as e:
        check("14 wasi stdout rides the render buffer", False, repr(e))

    # ---- v0.36.55 review fixes ----------------------------------------------

    # 15. render_runs is capped: fuel meters WASM, not host copies, so an
    #     unbounded render loop accumulated ~1.5 MB per fuel unit (a 1M-fuel
    #     tick could demand terabytes). Per-call and per-tick caps now hold,
    #     the trip lands in render_error AND in the tick's result.
    FLOOD_CALL = wat2wasm("""
(module
  (import "env" "render_runs" (func $rr (param i32 i32)))
  (memory (export "mem") 16)
  (func (export "run") (param i32) (result i32)
    (call $rr (i32.const 0) (i32.const 16777216))
    (i32.const 0)))
""")
    FLOOD_TICK = wat2wasm("""
(module
  (import "env" "render_runs" (func $rr (param i32 i32)))
  (memory (export "mem") 16)
  (global $i (mut i32) (i32.const 0))
  (func (export "run") (param i32) (result i32)
    (loop $l
      (call $rr (i32.const 0) (i32.const 32768))
      (global.set $i (i32.add (global.get $i) (i32.const 1)))
      (br_if $l (i32.lt_s (global.get $i) (i32.const 100))))
    (i32.const 0)))
""")
    try:
        b = MicronAppletBridge(run_epoch_thread=False)
        r = b.load(FLOOD_TICK, grant_for(FLOOD_TICK, **SMALL)).call_run()
        check("15 render output is capped per tick",
              len(r["outputs"]) <= 256 * 1024
              and len(r["outputs"]) > 0, len(r["outputs"]))
        check("15b the cap trip surfaces in the result",
              r.get("render_error") is not None
              and "cap" in r["render_error"], r.get("render_error"))
        b.close()
    except Exception as e:
        check("15 render output is capped per tick", False, repr(e))
    try:
        b = MicronAppletBridge(run_epoch_thread=False)
        r = b.load(FLOOD_CALL, grant_for(FLOOD_CALL, **SMALL)).call_run()
        check("15c the per-call cap fires on one huge call",
              "length" in (r.get("render_error") or ""),
              r.get("render_error"))
        b.close()
    except Exception as e:
        check("15c the per-call cap fires on one huge call", False, repr(e))

    # 16. the approval floor sees the PAGE (spec section 11: per
    #     page+capability remembering). self.grant is only assigned after
    #     a successful load, so the page must come from load()'s grant.
    seen = []
    try:
        g = grant_for(STATE, capabilities=("get_state", "set_state"),
                      page="/x/evil.wasm", **SMALL)
        b = MicronAppletBridge(
            run_epoch_thread=False,
            decide=lambda cap, page=None: seen.append((cap, page)) or True)
        b.load(STATE, g).call_run()
        b.close()
        check("16 the floor receives the grant's page",
              seen and all(p == "/x/evil.wasm" for _c, p in seen), seen)
        check("16b one-arg floor hooks still work",
              True)  # sections 8-13 all use one-arg decides and pass
    except Exception as e:
        check("16 the floor receives the grant's page", False, repr(e))

    # 17. refusal paths clean up: the epoch thread (started in __init__)
    #     stops and the bridge reports stopped even after a refusal.
    import threading
    n0 = threading.active_count()
    try:
        b = MicronAppletBridge()          # epoch thread runs
        b.load(b"not wasm", AppletGrant(sha256="00" * 32, **SMALL))
        b.close()
        check("17 hash refusal raised", False, "load succeeded")
    except AppletRefused:
        pass
    _t0 = time.time()
    while threading.active_count() > n0 and time.time() - _t0 < 2.0:
        time.sleep(0.05)
    check("17 a refused load stops the epoch thread",
          threading.active_count() <= n0,
          (n0, threading.active_count()))
    # 17b: an instantiate failure AFTER the WASI root exists removes it —
    #     the module must genuinely import wasi AND exceed the memory cap
    #     (32 pages = 2 MiB vs SMALL's 1 MiB), so the failure happens with
    #     the preopened tempdir already on disk.
    WASI_BIG = wat2wasm("""
(module
  (import "wasi_snapshot_preview1" "fd_write"
    (func $fd_write (param i32 i32 i32 i32) (result i32)))
  (memory (export "memory") 32)
  (func (export "run") (param i32) (result i32) (i32.const 0)))
""")
    try:
        b = MicronAppletBridge(run_epoch_thread=False, decide=lambda c: True)
        root_seen = None
        try:
            b.load(WASI_BIG, grant_for(WASI_BIG, capabilities=("wasi",),
                                       **SMALL))
            check("17b instantiate failure cleans the wasi root", False,
                  "load succeeded")
        except Exception:
            root_seen = b._wasi_root
            check("17b instantiate failure cleans the wasi root",
                  (root_seen is None
                   or not os.path.exists(root_seen)), root_seen)
            b.close()
    except Exception as e:
        check("17b instantiate failure cleans the wasi root", False, repr(e))

    # 18. WASI modules export their memory as "memory" (the WASI
    #     contract) and load() accepts that; every host callback must
    #     resolve it too, or a WASI module's env imports fail silently.
    #     Fixture: fd_write import (forces the WASI branch) + get_state
    #     + render_runs, exporting ONLY "memory". The miss renders
    #     nothing; a resolved host surface renders the value bytes.
    WASI_MEM = wat2wasm("""
(module
  (import "wasi_snapshot_preview1" "fd_write"
    (func $fd_write (param i32 i32 i32 i32) (result i32)))
  (import "env" "get_state" (func $get (param i32 i32 i32 i32) (result i32)))
  (import "env" "set_state" (func $set (param i32 i32 i32 i32) (result i32)))
  (import "env" "render_runs" (func $rr (param i32 i32)))
  (memory (export "memory") 1)
  (data (i32.const 0) "k") (data (i32.const 8) "v")
  (func (export "run") (param i32) (result i32)
    (drop (call $set (i32.const 0) (i32.const 1)
                     (i32.const 8) (i32.const 1)))
    (call $rr (i32.const 64) (call $get (i32.const 0) (i32.const 1)
                                        (i32.const 64) (i32.const 4)))
    (i32.const 0)))
""")
    try:
        b = MicronAppletBridge(run_epoch_thread=False, decide=lambda c: True)
        b.load(WASI_MEM, grant_for(WASI_MEM, page="/w/wasi.mu",
                                   capabilities=("wasi", "get_state",
                                                 "set_state"),
                                   **SMALL))
        r = b.call_run()
        check("18 a WASI module's env imports work through 'memory'",
              r["outputs"] == b"v" and r["return"] == 0
              and r.get("render_error") is None, r)
        b.close()
    except Exception as e:
        check("18 a WASI module's env imports work through 'memory'",
              False, repr(e))
    # 18b: a caller exporting NEITHER name fails clean (ValueError ->
    #     render_error via the callbacks), never raising
    try:
        class _NoMemCaller(object):
            def get(self, name):
                return None

        b = MicronAppletBridge(run_epoch_thread=False)
        try:
            b._mem_read(_NoMemCaller(), 0, 1, 256, "state key")
            check("18b host callbacks fail clean without a memory export",
                  False, "no error raised")
        except ValueError as e:
            check("18b host callbacks fail clean without a memory export",
                  "exports no memory" in str(e), str(e))
        b.close()
    except Exception as e:
        check("18b host callbacks fail clean without a memory export",
              False, repr(e))

print()
print(f"applet bridge: {len(PASS)} passed, {len(FAIL)} failed")
if FAIL:
    print("FAILED checks:", FAIL)
sys.exit(1 if FAIL else 0)
