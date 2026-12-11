#!/usr/bin/env python3
"""The harness's execution environment: the client-side sandbox round trip.

The model's tool call happens hub-side; the sandbox is in the member's
client process. This battery proves the spine:
  1. the sandbox_exec tool is offered to the model;
  2. the hub relays the request to the member's client (an event on the
     channel the client watches) and WAITS for the answer;
  3. the client's answer comes back and becomes the tool result the model
     sees (stdout, exit code, the files in the box);
  4. with no client attached, the tool fails cleanly (the hub never runs
     model-supplied code itself);
  5. a request id cannot be answered by another member;
  6. the client-side WASI box really runs a program: stdout comes back,
     files persist between runs, and the directory is the sandbox root;
  7. a runaway program is stopped by the fuel/epoch budget, not left to
     hang the client.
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

# a WASI command module: prints "hello" and writes a file
HELLO_WAT = """
(module
  (import "wasi_snapshot_preview1" "fd_write"
    (func $fd_write (param i32 i32 i32 i32) (result i32)))
  (import "wasi_snapshot_preview1" "fd_close"
    (func $fd_close (param i32) (result i32)))
  (import "wasi_snapshot_preview1" "path_open"
    (func $path_open (param i32 i32 i32 i32 i32 i64 i64 i32 i32) (result i32)))
  (import "wasi_snapshot_preview1" "fd_write"
    (func $fd_write2 (param i32 i32 i32 i32) (result i32)))
  (memory (export "memory") 2)
  (data (i32.const 64) "hello\\n")
  (data (i32.const 96) "\\40\\00\\00\\00\\06\\00\\00\\00")
  (data (i32.const 128) "note.txt")
  (func (export "_start")
    (drop (call $fd_write (i32.const 1) (i32.const 96) (i32.const 1) (i32.const 120)))
    (drop (call $fd_close (i32.const 1)))
  )
)
"""

RUNAWAY_WAT = """
(module
  (memory (export "memory") 1)
  (func (export "_start")
    (loop $l (br $l)))
)
"""


def main():
    sHades.STORAGE = tempfile.mkdtemp(prefix="shades_sandbox_test_")
    sHades.viewer_of = lambda ri: ri if isinstance(ri, str) else VIEWER

    # ---- 1. the tool is offered ------------------------------------------
    names = [t["function"]["name"] for t in sHades._llm_tool_schemas()]
    check("1 sandbox_exec is a harness tool", "sandbox_exec" in names, names)

    # ---- 2./3. the relay: the hub waits for the client's answer ----------
    events = []
    sHades.SUBSCRIPTIONS = {"L1": {"channel": CID, "user_hash": VIEWER,
                                   "cursor": 0}}
    sHades._emit_event = lambda cid, kind, data, guild_wide=False: \
        events.append((cid, kind, data))

    def fake_client():
        """The client's job: receive the request, answer it."""
        deadline = time.time() + 5
        while time.time() < deadline and not events:
            time.sleep(0.01)
        if not events:
            return
        cid, kind, data = events[0]
        raw = sHades.API_ROUTES["/api/v1/llm/sandbox_result"](
            "/api/v1/llm/sandbox_result",
            {"req_id": data["req_id"],
             "result": {"ok": True, "stdout": "hello\n", "stderr": "",
                        "exit_code": 0, "trapped": False, "error": "",
                        "files": [{"name": "note.txt", "size": 3}]}},
            "req-1", "L1", VIEWER, None)
        check("3 the client's answer is accepted", json.loads(
            raw.decode("utf-8")).get("ok") == 1, raw[:120])

    threading.Thread(target=fake_client, daemon=True).start()
    out = sHades._llm_exec_tool(
        VIEWER, "sandbox_exec", json.dumps({"code": HELLO_WAT}), False)
    out = json.loads(out)
    check("2 the hub relays the request to the watching client",
          events and events[0][1] == "sandbox_exec"
          and events[0][0] == CID, events[:1])
    check("3b the tool result carries the client's stdout",
          out.get("stdout") == "hello\n" and out.get("exit_code") == 0
          and out.get("files"), out)

    # ---- 4. no client attached -> a clean failure ------------------------
    sHades.SUBSCRIPTIONS = {}
    # no live link either: an earlier step bound this client's link
    # through the result API, and a CONNECTED client is a different
    # fault with a different message (see 10z)
    sHades.ONLINE_LINKS = {}
    events[:] = []
    out = sHades._llm_exec_tool(
        VIEWER, "sandbox_exec", json.dumps({"code": HELLO_WAT}), False)
    out = json.loads(out)
    check("4 with no client the tool fails cleanly",
          not out.get("ok") and "no client" in (out.get("error") or ""), out)

    # ---- 5. another member cannot answer a request -----------------------
    sHades.SUBSCRIPTIONS = {"L1": {"channel": CID, "user_hash": VIEWER,
                                   "cursor": 0}}
    holder = {}

    def hold_request():
        deadline = time.time() + 5
        while time.time() < deadline and not events:
            time.sleep(0.01)
        if events:
            holder["req_id"] = events[0][2]["req_id"]

    threading.Thread(target=hold_request, daemon=True).start()
    threading.Thread(
        target=lambda: sHades._llm_sandbox_request(VIEWER, HELLO_WAT),
        daemon=True).start()
    deadline = time.time() + 5
    while time.time() < deadline and not holder:
        time.sleep(0.01)
    raw = sHades.API_ROUTES["/api/v1/llm/sandbox_result"](
        "/api/v1/llm/sandbox_result",
        {"req_id": holder.get("req_id") or "nope",
         "result": {"ok": True, "stdout": "stolen"}}, "req-1", "L1", OTHER,
        None)
    resp = json.loads(raw.decode("utf-8"))
    check("5 another member cannot answer a request",
          resp.get("ok") == 0 and resp.get("code") == 404, resp)
    with sHades.LLM_SANDBOX_LOCK:
        sHades.LLM_SANDBOX_REQS.clear()

    # ---- 6./7. the client-side WASI box ----------------------------------
    try:
        from client_sandbox import ClientSandbox
    except (ImportError, OSError) as e:
        print("wasmtime unavailable: %s" % e)
        print("sandbox round trip: %d checks, %d failed"
              % (len(PASS), len(FAIL)))
        sys.exit(1 if FAIL else 0)
    root = tempfile.mkdtemp(prefix="shades_box_")
    sb = ClientSandbox(root, epoch_ticks=20)
    r = sb.run(HELLO_WAT)
    check("6a the box runs a WASI program and returns its stdout",
          r["stdout"] == "hello\n" and r["exit_code"] == 0
          and not r["trapped"], r)
    check("6b the box's directory is the sandbox root",
          os.path.isdir(root) and sb.files() == [], sb.files())
    sb.write_file("state.txt", b"kept")
    check("6c state persists between runs (the model can build on it)",
          sb.read_file("state.txt") == b"kept"
          and any(f["name"] == "state.txt" for f in sb.files()),
          sb.files())
    t0 = time.time()
    r2 = sb.run(RUNAWAY_WAT)
    check("7 a runaway program is stopped by the budget",
          r2["trapped"] is True and time.time() - t0 < 8.0,
          (r2.get("trapped"), round(time.time() - t0, 2)))
    try:
        r3 = sb.run("(module (func (export \"_start\")))", lang="nonsense")
        check("8 an unknown lang is refused", False, r3)
    except Exception as e:
        check("8 an unknown lang is refused", "unknown lang" in str(e), e)

    # ---- 9. the toolbox: the model names a command -----------------------
    tb = b""
    try:
        import client_toolbox
        tb = client_toolbox.toolbox_bytes()
    except Exception as e:
        check("9a the toolbox is embedded in the client", False, str(e))
    if tb:
        check("9a the toolbox is embedded in the client",
              len(tb) == client_toolbox.WASM_SIZE, len(tb))
        r = sb.run_command("echo", ["hello", "world"])
        check("9b a named command runs in the box",
              r["stdout"] == "hello world\n" and r["exit_code"] == 0
              and not r["trapped"], r)
        sb.write_file("notes.txt", b"alpha\nbeta\n")
        r = sb.run_command("cat", ["notes.txt"])
        check("9c the command sees the box's files",
              r["stdout"] == "alpha\nbeta\n", r)
        r = sb.run_command("grep", ["beta", "notes.txt"])
        check("9d grep filters the file", r["stdout"] == "beta\n", r)
        r = sb.run_command("ls")
        check("9e ls lists the working directory",
              "notes.txt" in (r["stdout"] or ""), r)
        r = sb.run_command("wc", ["-l", "notes.txt"])
        check("9f wc counts lines", r["stdout"].strip() == "2", r)
        r = sb.run_command("definitely-not-a-command")
        check("9g an unknown command is refused",
              r["exit_code"] != 0 and "not found" in (r["stderr"] or ""), r)
        try:
            sb.run_command("")
            check("9h an empty command is refused", False)
        except Exception as e:
            check("9h an empty command is refused", "needs a name" in str(e), e)

    # ---- 9i. the model can write and run a script -----------------------
    r = sb.run_command("write", ["hello.txt", "alpha", "beta"])
    check("9i a script file can be written from the model",
          "wrote hello.txt" in (r["stdout"] or ""), r)
    r = sb.run_command("cat", ["hello.txt"])
    check("9j the file holds what the model wrote",
          r["stdout"] == "alpha beta\n", r)
    r = sb.run_command("append", ["hello.txt", "gamma"])
    r = sb.run_command("cat", ["hello.txt"])
    check("9k append adds to the file",
          r["stdout"] == "alpha beta\ngamma\n", r)
    # a script file with a pipe and a redirection
    sb.write_file("demo.sh", b"cat hello.txt | grep beta\n")
    r = sb.run_command("run", ["demo.sh"])
    check("9l a script runs and its pipeline works",
          r["stdout"] == "alpha beta\n" and r["exit_code"] == 0, r)
    sb.write_file("out.sh", b"echo written > out.txt\n")
    r = sb.run_command("run", ["out.sh"])
    r = sb.run_command("cat", ["out.txt"])
    check("9m a script can redirect into a file",
          r["stdout"] == "written\n", r)

    # ---- 9n. python: MicroPython in the sandbox -------------------------
    try:
        import client_python
        pyb = client_python.python_bytes()
    except Exception as e:
        pyb = b""
        check("9n python is embedded in the client", False, str(e))
    if pyb:
        check("9n python is embedded in the client",
              len(pyb) == client_python.WASM_SIZE, len(pyb))
        sb.write_file("script.py",
                      b"import sys\n"
                      b"print('python', sys.implementation.version[0])\n"
                      b"open('made.txt','w').write('by python')\n")
        r = sb.run_command("python", ["script.py"])
        check("9o a python script runs in the sandbox",
              r["exit_code"] == 0 and "python" in (r["stdout"] or "")
              and not r["trapped"], r)
        r = sb.run_command("cat", ["made.txt"])
        check("9p the python script's files are in the box",
              r["stdout"] == "by python", r)
        r = sb.run_command("python", ["-c", "print('inline', 6*7)"])
        check("9q python runs an inline expression",
              r["stdout"].strip() == "inline 42", r)

    # ---- 9r. the backend selector ---------------------------------------
    from client_sandbox import BACKENDS
    check("9s wasi and linux are both offered",
          "wasi" in BACKENDS and "linux" in BACKENDS, BACKENDS)
    note = sb.set_backend("linux")
    check("9t the backend can be switched", sb.backend == "linux", note)
    note = sb.set_backend("wasi")
    check("9u and switched back", sb.backend == "wasi", note)
    try:
        sb.set_backend("plan9")
        check("9v an unknown backend is refused", False)
    except Exception as e:
        check("9v an unknown backend is refused", "unknown sandbox backend" in str(e), e)

    # ---- 9w. the Linux backend fails closed until it is ready -----------
    from client_linux import LinuxSandbox, LinuxSandboxError
    lbox = LinuxSandbox(root)
    missing = lbox.ready()
    check("9w the Linux backend reports what it is missing",
          isinstance(missing, list), missing)
    if missing:
        try:
            lbox.run_command("uname")
            check("9x the Linux backend refuses while it is not ready", False)
        except LinuxSandboxError as e:
            check("9x the Linux backend refuses while it is not ready",
                  "not ready" in str(e), str(e))
    else:
        check("9x the Linux backend refuses while it is not ready", True)

    # ---- 9m. the shell runs a real bash script --------------------------
    # The model asks for "a simple bash script"; the box has to run one:
    # variables, for, if/else, while, arithmetic, $(...), functions.
    BASH = b"""#!/bin/bash
NAME="sHades"
echo "hello $NAME"
for i in 1 2 3; do
  echo "item $i"
done
COUNT=0
while [ $COUNT -lt 2 ]; do
  echo "count $COUNT"
  COUNT=$((COUNT+1))
done
if [ -f notes.txt ]; then
  echo "notes present"
else
  echo "notes missing"
fi
echo "nested $(echo inner)"
greet() { echo "hi from a function"; }
greet
"""
    r = sb.run_script(BASH.decode("utf-8"))
    out = r.get("stdout") or ""
    check("9m a bash script runs in the sandbox",
          r.get("ok") and r.get("exit_code") == 0, r)
    check("9n the script's variables expand",
          "hello sHades" in out, out)
    check("9o the script's for loop runs",
          all(("item %d" % i) in out for i in (1, 2, 3)), out)
    check("9p the script's while loop counts",
          "count 0" in out and "count 1" in out, out)
    check("9q the script's if/else takes the branch",
          "notes present" in out, out)
    check("9r the script's command substitution works",
          "nested inner" in out, out)
    check("9s the script's function runs",
          "hi from a function" in out, out)
    check("9t the harness's script file is not in the model's listing",
          ".model_script.sh" not in [f.get("name")
                                     for f in (r.get("files") or [])],
          r.get("files"))

    # the function's own arguments, a function inside a substitution,
    # and a pipeline into a command with a flag
    r = sb.run_script(
        'count_words() { echo $1 | wc -w; }\n'
        'echo "count: $(count_words \"the quick brown fox\")"\n'
        'echo a b c | wc -w\n')
    out = r.get("stdout") or ""
    check("9u a function's own argument reaches its body",
          "count: 4" in out, out)
    check("9v a pipeline into a flagged command reads the pipe",
          out.strip().splitlines()[-1] == "3", out)

    # ---- 10. the hub relays a command request ---------------------------
    events[:] = []
    sHades.SUBSCRIPTIONS = {"L1": {"channel": CID, "user_hash": VIEWER,
                                   "cursor": 0}}

    def fake_client_cmd():
        deadline = time.time() + 5
        while time.time() < deadline and not events:
            time.sleep(0.01)
        if not events:
            return
        cid, kind, data = events[0]
        check("10a the request carries the command and its args",
              data.get("cmd") == "ls" and data.get("args") == ["-l"],
              data)
        sHades.API_ROUTES["/api/v1/llm/sandbox_result"](
            "/api/v1/llm/sandbox_result",
            {"req_id": data["req_id"],
             "result": {"ok": True, "stdout": "notes.txt\n", "stderr": "",
                        "exit_code": 0, "trapped": False, "error": "",
                        "files": []}}, "req-1", "L1", VIEWER, None)

    threading.Thread(target=fake_client_cmd, daemon=True).start()
    out = json.loads(sHades._llm_exec_tool(
        VIEWER, "sandbox_exec",
        json.dumps({"cmd": "ls", "args": ["-l"]}), False))
    check("10b the command's output is the tool result",
          out.get("stdout") == "notes.txt\n", out)

    # ---- 10z. the relay says WHY it cannot reach the client --------------
    sHades.SUBSCRIPTIONS = {}
    sHades.ONLINE_LINKS = {"L9": VIEWER}
    try:
        out = json.loads(sHades._llm_exec_tool(
            VIEWER, "sandbox_exec",
            json.dumps({"cmd": "ls", "args": []}), False))
    finally:
        sHades.ONLINE_LINKS = {}
    check("10z a connected but unsubscribed client is named in the error",
          "not watching any channel" in str(out.get("error", "")),
          out)

    # ---- 11. the backend choice travels hub -> client -------------------
    events[:] = []
    sHades.SUBSCRIPTIONS = {"L1": {"channel": CID, "user_hash": VIEWER,
                                   "cursor": 0}}

    def fake_client_backend():
        deadline = time.time() + 5
        while time.time() < deadline and not events:
            time.sleep(0.01)
        if not events:
            return
        cid, kind, data = events[0]
        check("11a the request carries the chosen backend",
              data.get("backend") == "linux", data)
        sHades.API_ROUTES["/api/v1/llm/sandbox_result"](
            "/api/v1/llm/sandbox_result",
            {"req_id": data["req_id"],
             "result": {"ok": True, "stdout": "linux\n", "stderr": "",
                        "exit_code": 0, "trapped": False, "error": "",
                        "files": []}}, "req-1", "L1", VIEWER, None)

    threading.Thread(target=fake_client_backend, daemon=True).start()
    out = json.loads(sHades._llm_exec_tool(
        VIEWER, "sandbox_exec",
        json.dumps({"cmd": "uname", "backend": "linux"}), False))
    check("11b the backend's answer is the tool result",
          out.get("stdout") == "linux\n", out)
    out = json.loads(sHades._llm_exec_tool(
        VIEWER, "sandbox_exec",
        json.dumps({"cmd": "ls", "backend": "plan9"}), False))
    check("11c an unknown backend is refused by the hub",
          not out.get("ok") and "unknown sandbox backend" in
          (out.get("error") or ""), out)

    # ---- 12. the model is told what the sandbox is ----------------------
    prompt = getattr(sHades, "LLM_SANDBOX_PROMPT", "")
    for needle, label in (
            ("write <name> <content>", "the prompt shows how to write a file"),
            ("run <name>", "the prompt shows how to run a script"),
            ("python <name>", "the prompt shows python"),
            ("ONLY as its own tool call",
             "the prompt keeps python out of scripts (WASI cannot start a"
             " second module from one)"),
            ("MicroPython", "the prompt names the python"),
            ("Never tell the member that a script has to be compiled",
             "the prompt forbids the 'compile it first' answer"),
            ("backend", "the prompt explains the backend choice"),
            ("linux", "the prompt names the linux backend")):
        check("12 " + label, needle in prompt, needle)

    # ---- 13. the sandbox's output is piped into the harness thread -----
    # the sandbox runs on the client, so its stdout has to come back
    # over the wire to be visible at all: without this a stuck run is
    # silent and "it hangs" looks the same as "it never arrived"
    sHades.SUBSCRIPTIONS = {"L1": {"channel": CID, "user_hash": VIEWER,
                                   "cursor": 0}}
    sHades.ONLINE_LINKS = {"L1": VIEWER}
    with sHades.LLM_STATE_LOCK:
        sHades.LLM_STATE[VIEWER] = sHades._llm_state_default()

    events[:] = []

    def fake_client_progress():
        deadline = time.time() + 5
        while time.time() < deadline and not events:
            time.sleep(0.01)
        if not events:
            return
        cid, kind, data = events[0]
        # the client streams its progress while the run is going
        sHades.API_ROUTES["/api/v1/llm/sandbox_progress"](
            "/api/v1/llm/sandbox_progress",
            {"req_id": data["req_id"],
             "text": "running on the client: ls -l", "phase": "start"},
            "req-1", "L1", VIEWER, None)
        sHades.API_ROUTES["/api/v1/llm/sandbox_progress"](
            "/api/v1/llm/sandbox_progress",
            {"req_id": data["req_id"],
             "text": "notes.txt\nreadme.md", "phase": "stdout"},
            "req-1", "L1", VIEWER, None)
        sHades.API_ROUTES["/api/v1/llm/sandbox_result"](
            "/api/v1/llm/sandbox_result",
            {"req_id": data["req_id"],
             "result": {"ok": True, "stdout": "notes.txt\nreadme.md",
                        "stderr": "", "exit_code": 0, "trapped": False,
                        "error": "", "files": []}},
            "req-1", "L1", VIEWER, None)

    threading.Thread(target=fake_client_progress, daemon=True).start()
    out = json.loads(sHades._llm_exec_tool(
        VIEWER, "sandbox_exec",
        json.dumps({"cmd": "ls", "args": ["-l"]}), False))
    check("13a the tool result still carries the output",
          out.get("stdout") == "notes.txt\nreadme.md", out)
    with sHades.LLM_STATE_LOCK:
        draft = sHades.LLM_STATE[VIEWER].get("draft") or ""
        notes = list(sHades.LLM_STATE[VIEWER].get("notes") or [])
    check("13b the sandbox's stdout lands in the live harness thread",
          "notes.txt" in draft, draft[-200:])
    check("13c the run's start is visible too",
          "running on the client" in draft, draft[-200:])
    check("13d the notes are kept for the thread's save",
          any("notes.txt" in (n.get("content") or "") for n in notes),
          notes[-2:])
    sHades.ONLINE_LINKS = {}

    # ---- 14. the push frame carries the sandbox request -----------------
    # The client is PUSH-ONLY: its 45 s tick is a zero-wait poll that
    # only touches the subscription, so an event that is not in the
    # pushed frame is never delivered at all. The sandbox request used
    # to sit in the ring only -- the hub waited out its full timeout and
    # the member saw a hang. The frame must carry the request.
    import msgpack
    from collections import deque

    frames = []

    class _FakeLink:
        def __init__(self, lid):
            self.link_id = lid
            self.status = sHades.RNS.Link.ACTIVE

    class _FakePacket:
        def __init__(self, link, payload):
            frames.append(payload)

        def send(self):
            pass

    old_links = sHades.RNS.Transport.active_links
    old_packet = sHades.RNS.Packet
    old_perm = sHades.has_perm
    sHades.RNS.Transport.active_links = [_FakeLink("L1")]
    sHades.RNS.Packet = _FakePacket
    sHades.has_perm = lambda u, c, b: True
    try:
        with sHades.EVENT_COND:
            sHades.EVENT_SEQ += 1
            seq = sHades.EVENT_SEQ
            ev = {"seq": seq, "kind": "sandbox_exec", "ts": sHades.now(),
                  "data": {"req_id": "abc12345", "code": "", "lang": "wat",
                           "cmd": "ls", "args": [], "backend": ""}}
            sHades.EVENT_LOG.setdefault(CID, deque(maxlen=50)).append((seq, ev))
        sHades._push_stream(CID)
    finally:
        sHades.RNS.Transport.active_links = old_links
        sHades.RNS.Packet = old_packet
        sHades.has_perm = old_perm
    check("14a a frame went out", frames, frames)
    if frames:
        frame = msgpack.unpackb(frames[0], raw=False)
        check("14b the frame carries the sandbox request",
              any(e.get("kind") == "sandbox_exec"
                  for e in (frame.get("events") or [])), frame)
        check("14c the frame stays inside the link MTU",
              len(frames[0]) <= 500, len(frames[0]))
        check("14d the frame names the pending request",
              frame.get("sandbox") == "abc12345", frame.get("sandbox"))

    # ---- 15. the pull path is for the issuing member only ----------------
    with sHades.LLM_SANDBOX_LOCK:
        sHades.LLM_SANDBOX_REQS["pull1"] = {
            "viewer": VIEWER, "event": threading.Event(), "result": None,
            "req": {"req_id": "pull1", "code": "", "lang": "wat",
                    "cmd": "ls", "args": [], "backend": ""}}
    try:
        got = sHades.API_ROUTES["/api/v1/llm/sandbox_pull"](
            "/api/v1/llm/sandbox_pull", {"req_id": "pull1"},
            "req-1", "L1", VIEWER, None)
        check("15a the issuing member can pull the request",
              json.loads(got).get("ok") == 1, got)
        other = sHades.API_ROUTES["/api/v1/llm/sandbox_pull"](
            "/api/v1/llm/sandbox_pull", {"req_id": "pull1"},
            "req-2", "L2", "b" * 32, None)
        check("15b another member cannot pull the request",
              json.loads(other).get("ok") == 0, other)
    finally:
        with sHades.LLM_SANDBOX_LOCK:
            sHades.LLM_SANDBOX_REQS.pop("pull1", None)

    # ---- 16. a script is a script, never a wasm module -----------------
    # The model used to hand a bash script over as `code`, which went
    # down the raw wasm path and died with "could not compile the WAT
    # program".
    sent = []

    def capture_request(viewer, code, lang="wat", cmd="", args=None,
                        backend="", script=""):
        sent.append({"code": code, "lang": lang, "cmd": cmd,
                     "script": script})
        return {"ok": True, "stdout": "", "stderr": "", "exit_code": 0,
                "files": []}

    real_request = sHades._llm_sandbox_request
    sHades._llm_sandbox_request = capture_request
    try:
        BASH = "#!/bin/bash\necho hello from bash\n"
        json.loads(sHades._llm_exec_tool(
            VIEWER, "sandbox_exec", json.dumps({"code": BASH}), False))
        check("16a a script sent as code travels as a script",
              sent and sent[-1]["script"] == BASH
              and sent[-1]["lang"] != "wat", sent[-1] if sent else None)
        json.loads(sHades._llm_exec_tool(
            VIEWER, "sandbox_exec", json.dumps({"script": BASH}), False))
        check("16b the explicit script form travels as a script",
              sent[-1]["script"] == BASH, sent[-1])
        json.loads(sHades._llm_exec_tool(
            VIEWER, "sandbox_program",
            json.dumps({"code": "(module)", "lang": "wat"}), False))
        check("16c a program still travels as a program",
              sent[-1]["lang"] == "wat" and sent[-1]["script"] == "", sent[-1])
        # THE EXACT FAILURE: the model sent a bash script with lang='wat'
        # (the schema mentions wat, so it guessed). It used to go down
        # the wasm path and die with "could not compile the WAT program".
        json.loads(sHades._llm_exec_tool(
            VIEWER, "sandbox_exec",
            json.dumps({"code": BASH, "lang": "wat"}), False))
        check("16d a script claiming to be wat still travels as a script",
              sent[-1]["script"] == BASH and sent[-1]["lang"] != "wat",
              sent[-1])
        # a real WAT module in sandbox_exec still travels as a program
        json.loads(sHades._llm_exec_tool(
            VIEWER, "sandbox_exec",
            json.dumps({"code": "(module (func (export \"_start\")))",
                        "lang": "wat"}), False))
        check("16e a real wat module still travels as a program",
              sent[-1]["lang"] == "wat" and sent[-1]["script"] == "", sent[-1])
        # and the detector itself
        check("16f the detector knows a module from a script",
              sHades._llm_code_is_wasm("(module)", "wat")
              and not sHades._llm_code_is_wasm("#!/bin/bash\necho hi", "wat")
              and not sHades._llm_code_is_wasm("echo hi", "wat"),
              "the detector is wrong")
    finally:
        sHades._llm_sandbox_request = real_request

    # ---- 17. the tool result is ALWAYS valid JSON -------------------------
    # a chatty run caps its stdout at 64 KiB client-side; the tool result
    # must stay within LLM_TOOL_RESULT_MAX WITHOUT breaking the JSON (the
    # old code sliced the SERIALIZED text and handed the model a string
    # cut in half -- malformed exactly when a script was most productive)
    big = {"ok": True, "stdout": "spin\n" * 13000, "stderr": "",
           "exit_code": 0, "trapped": False, "error": "", "files": []}
    raw = sHades._llm_tool_result_json(dict(big))
    check("17 a huge stdout serializes back into VALID json",
          len(raw) <= sHades.LLM_TOOL_RESULT_MAX
          and isinstance(json.loads(raw), dict), (len(raw), raw[:80]))
    parsed = json.loads(raw)
    check("17b the head of the output survives, with a marker",
          parsed["stdout"].startswith("spin\n")
          and "truncated" in parsed["stdout"], parsed["stdout"][-40:])
    skill_raw = sHades._llm_tool_result_json(
        {"ok": True, "name": "s", "body": "x" * 8000})
    parsed = json.loads(skill_raw)
    check("17c a long skill body keeps its head and stays valid",
          len(skill_raw) <= sHades.LLM_TOOL_RESULT_MAX
          and len(parsed["body"]) > 64, (len(skill_raw), len(parsed["body"])))
    check("17d a small result is byte-identical",
          sHades._llm_tool_result_json({"ok": True, "stdout": "hi"})
          == '{"ok": true, "stdout": "hi"}')

    # ---- 18. python inside a script: the shell parts still run, and the
    # model gets a recipe instead of a bare 'command not found' ---------
    r = sb.run_script("write seen.txt 'from the shell'\n"
                      "python task.py\n")
    check("18 a script's shell lines run even when it tries python",
          any(f.get("name") == "seen.txt" for f in (r.get("files") or [])
              ) or "from the shell" in (r.get("stdout") or ""), r)
    check("18b the failure carries the recipe (own tool call)",
          "[hint] python does not work INSIDE a script" in
          (r.get("stderr") or "")
          and "cmd='python'" in (r.get("stderr") or ""), r.get("stderr"))
    # and the recipe works end to end: the client dispatches python itself
    sb.run_command("write", ["task.py", "print('ran as own call')"])
    r = sb.run_command("python", ["task.py"])
    check("18c python as its own tool call runs the file",
          r.get("exit_code") == 0 and "ran as own call" in (r.get("stdout")
                                                            or ""), r)

    print("sandbox round trip: %d checks, %d failed" % (len(PASS) + len(FAIL),
                                                        len(FAIL)))
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
