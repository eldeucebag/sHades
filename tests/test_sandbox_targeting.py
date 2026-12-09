#!/usr/bin/env python3
"""The sandbox relay's addressing + the refusal of the grant-secret route.

Findings fixed in v0.36.51 (harness sandbox audit):

  1. the relayed sandbox_exec event TARGETS one member (the emitted
     event carries the requester's user hash);
  2. the client executes only events addressed to IT (an event naming
     another member's hash is dropped before any sandbox exists);
  3. the model's program is size-capped before it reaches an event ring;
  4. the hub waits long enough for the linux backend (240 s >= 120 s);
  5. /api/v1/applets/key no longer hands out the hub's HMAC mint key.
"""
import json
import os
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.chdir(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import sHades  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("PASS  " if cond else "FAIL  ") + name
          + (("  | " + str(extra)) if extra and not cond else ""))


VIEWER = "a" * 32
OTHER = "c" * 32
CID = "b" * 64

WAT = """
(module
  (func (export "_start") (unreachable))
)
"""
BIG = ("(module" + "\n" + "(func (export \"_start\"))" + "\n"
       + ";" + "x" * (sHades.LLM_SANDBOX_CODE_MAX + 1024) + "\n" + ")")


def main():
    sHades.STORAGE = tempfile.mkdtemp(prefix="shades_targeting_test_")
    sHades.viewer_of = lambda ri: ri if isinstance(ri, str) else VIEWER
    events = []
    sHades.SUBSCRIPTIONS = {"L1": {"channel": CID, "user_hash": VIEWER,
                                   "cursor": 0}}
    sHades._emit_event = lambda cid, kind, data, guild_wide=False: \
        events.append((cid, kind, data))

    # ---- 1. the event targets the requester ------------------------------
    def answer_as(viewer_hash, stdout="done\n"):
        """A client-side answerer that replies as the named viewer."""
        deadline = time.time() + 5
        while time.time() < deadline and not events:
            time.sleep(0.01)
        if not events:
            return
        _cid, _kind, data = events[0]
        raw = sHades.API_ROUTES["/api/v1/llm/sandbox_result"](
            "/api/v1/llm/sandbox_result",
            {"req_id": data["req_id"],
             "result": {"ok": True, "stdout": stdout, "stderr": "",
                        "exit_code": 0, "trapped": False, "error": "",
                        "files": []}},
            "req-1", "L1", viewer_hash, None)
        return json.loads(raw.decode("utf-8"))

    threading.Thread(target=answer_as, args=(VIEWER,), daemon=True).start()
    out = sHades._llm_sandbox_request(VIEWER, WAT)
    check("1 the relayed event names the requester as its target",
          events and events[0][2].get("target") == VIEWER, events[:1])
    check("1b the addressed member's answer is accepted",
          isinstance(out, dict) and out.get("ok") is True, out)

    # ---- 2. the client drops another member's event -----------------------
    from app_stream import sandbox_exec_targets_me
    check("2 an event for another member does not target me",
          not sandbox_exec_targets_me({"target": OTHER}, VIEWER))
    check("2b an event for me targets me",
          sandbox_exec_targets_me({"target": VIEWER}, VIEWER))
    check("2c an untargeted event (old hub) still runs (legacy)",
          sandbox_exec_targets_me({"req_id": "x"}, VIEWER))
    check("2d a missing hash never matches a target",
          not sandbox_exec_targets_me({"target": VIEWER}, None))

    # ---- 3. the program size is capped before the event ring -------------
    events[:] = []
    out = sHades._llm_sandbox_request(VIEWER, BIG)
    check("3 an oversized program is refused with a clean error",
          isinstance(out, dict) and not out.get("ok")
          and "KB" in (out.get("error") or ""), out)
    check("3b the oversized program never reaches an event ring",
          not events, events[:1])

    # ---- 4. the hub waits past the linux budget ---------------------------
    check("4 the hub wait ({}s) covers the linux epoch (120s)".format(
              sHades.LLM_SANDBOX_TIMEOUT_S),
          sHades.LLM_SANDBOX_TIMEOUT_S >= 240)

    # ---- 5. the grant secret is no longer distributed ---------------------
    raw = sHades.API_ROUTES["/api/v1/applets/key"](VIEWER, {})
    from RNS.vendor import umsgpack as msgpack
    resp = msgpack.unpackb(raw, raw=False)
    check("5 applets/key refuses (ok=0)",
          isinstance(resp, dict) and resp.get("ok") == 0, resp)
    check("5b the response carries no secret",
          "secret" not in resp, resp)

    # ---- 6. the epoch deadline is a live mechanism -------------------------
    try:
        from wasmtime import Config, Engine, Linker, Module, Store, WasiConfig
        from client_sandbox import _EpochTicker
        cfg = Config()
        cfg.consume_fuel = True
        cfg.epoch_interruption = True
        eng = Engine(cfg)
        spin = """
(module
  (memory (export "memory") 1)
  (func (export "_start") (loop $l (br $l)))
)
"""
        try:
            mb = Module(eng, spin)
        except Exception:
            from wasmtime import wat2wasm
            mb = Module(eng, wat2wasm(spin))
        store = Store(eng)
        wasi = WasiConfig()
        wasi.stdin_file = os.devnull
        wasi.stdout_file = os.devnull
        wasi.stderr_file = os.devnull
        store.set_wasi(wasi)
        store.set_fuel(1_000_000_000)
        tick = _EpochTicker(eng, period_s=0.05)
        # deadline = 2 ticks = 2 increments away: with a live ticker the
        # trap lands within ~0.2 s; without one it NEVER lands
        store.set_epoch_deadline(2)
        linker = Linker(eng)
        linker.define_wasi()
        inst = linker.instantiate(store, mb)
        t0 = time.time()
        detail = "no exception (the loop ended)"
        try:
            inst.exports(store)["_start"](store)
        except Exception as e:
            detail = str(e)[:300]
        elapsed = time.time() - t0
        tick.stop()
        # fuel is 1e9 (seconds of compute); a stop this fast with deadline=2
        # can only be the epoch mechanism the ticker drives
        low = detail.lower()
        check("6 an epoch-deadline trap fires while the ticker runs",
              elapsed < 5 and ("epoch" in low or "deadline" in low
                               or "interrupt" in low), "%.2fs | %s"
              % (elapsed, detail[:120]))
    except ImportError:
        print("SKIP  6 wasmtime unavailable: epoch mechanism unchecked")

    print("sandbox targeting: %d checks, %d failed"
          % (len(PASS) + len(FAIL), len(FAIL)))
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
