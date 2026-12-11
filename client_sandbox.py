#!/usr/bin/env python3
"""The harness's execution environment: a client-side WASI sandbox.

The AI harness runs its code HERE, on the member's own client -- the hub
never executes model-supplied code (it only relays the request and the
answer). The sandbox is a WebAssembly System Interface (WASI) instance:

  - a preopened root directory is the ONLY filesystem it can see (the
    preopen IS the sandbox boundary), and it persists between runs, so the
    model can build up state the way a shell would;
  - stdout/stderr are captured and handed back to the model verbatim;
  - fuel, an epoch deadline and a linear-memory cap bound every run, so a
    runaway program stops instead of hanging the client.

The program is a WASI *command* module (it exports `_start`). Two input
forms are accepted: WebAssembly text (WAT), compiled here with wasmtime's
wat2wasm, or a base64 wasm module.

Import-safe without wasmtime: the sandbox then refuses runs cleanly.
"""
from __future__ import annotations

import base64
import os
import re
import shutil

try:
    from wasmtime import Config, Engine, Linker, Module, Store, WasiConfig
    from wasmtime import wat2wasm
    HAVE_WASMTIME = True
except ImportError:  # pragma: no cover
    HAVE_WASMTIME = False
except OSError as e:  # pragma: no cover - platform-mismatched wheel
    print("wasmtime unavailable: %s" % e)
    HAVE_WASMTIME = False

DEFAULT_FUEL = 50_000_000        # generous for a shell-ish workload
DEFAULT_EPOCH_TICKS = 100        # 100 x 100 ms = 10 s wall clock per run
DEFAULT_MEMORY_CAP = 256 * 1024 * 1024
MAX_OUTPUT = 64 * 1024           # stdout/stderr kept per run


class SandboxError(Exception):
    """The sandbox refused or could not run the program."""


def compile_program(code, lang="wat"):
    """Turn the model's payload into wasm bytes. lang: wat | wasm_b64."""
    if lang in (None, "", "wat", "wast", "text"):
        try:
            return wat2wasm(code)
        except Exception as e:
            raise SandboxError("could not compile the WAT program: %s" % e)
    if lang in ("wasm", "wasm_b64", "base64"):
        try:
            raw = base64.b64decode((code or "").strip(), validate=True)
        except Exception as e:
            raise SandboxError("could not decode the wasm module: %s" % e)
        if not raw:
            raise SandboxError("empty wasm module")
        return raw
    raise SandboxError("unknown lang %r (use wat or wasm_b64)" % (lang,))


BACKENDS = ("wasi", "linux")


class ClientSandbox:
    """One sandbox per member.

    Two backends, both client-side:

      - "wasi": the WASI box. A preopened root is the only filesystem the
        model can see, the toolbox commands run in-process, and python is
        MicroPython compiled to wasm. Cheap and fast.
      - "linux": a full emulated minimal Linux (v86 + a small distro),
        for when the model needs a real userland. Heavier and slower.

    persistence: the WASI backend keeps its root between runs (a shell's
    working directory does not vanish). The Linux backend can either keep
    its disk image between runs or start from a clean image each time.
    """

    def __init__(self, root, fuel=DEFAULT_FUEL,
                 epoch_ticks=DEFAULT_EPOCH_TICKS,
                 memory_cap=DEFAULT_MEMORY_CAP,
                 backend="wasi", persist=True):
        if not HAVE_WASMTIME:
            raise SandboxError("wasmtime is not installed on this client")
        backend = (backend or "wasi").strip().lower()
        if backend not in BACKENDS:
            raise SandboxError("unknown sandbox backend %r (use %s)"
                               % (backend, " or ".join(BACKENDS)))
        self.backend = backend
        self.persist = bool(persist)
        self.root = os.path.abspath(root)
        os.makedirs(self.root, exist_ok=True)
        self.fuel = fuel
        self.epoch_ticks = epoch_ticks
        self.memory_cap = memory_cap
        cfg = Config()
        cfg.consume_fuel = True
        cfg.epoch_interruption = True
        self.engine = Engine(cfg)
        self._linux = None

    def set_backend(self, backend):
        """Switch backends. Returns a note about what changed."""
        backend = (backend or "").strip().lower()
        if not backend:
            return {"backend": self.backend, "changed": False}
        if backend not in BACKENDS:
            raise SandboxError("unknown sandbox backend %r (use %s)"
                               % (backend, " or ".join(BACKENDS)))
        if backend == self.backend:
            return {"backend": backend, "changed": False}
        self.backend = backend
        self._linux = None
        note = ""
        if backend == "linux":
            try:
                missing = self._linux_box().ready()
            except Exception as e:
                missing = [str(e)]
            if missing:
                note = ("the Linux backend is not ready on this client "
                        "(missing: %s)" % ", ".join(missing))
        return {"backend": backend, "changed": True, "note": note}

    # -- the Linux backend ------------------------------------------------
    def _linux_box(self):
        """The emulated minimal Linux (v86 + a distro image)."""
        if self._linux is None:
            from client_linux import LinuxSandbox
            self._linux = LinuxSandbox(self.root, persist=self.persist)
        return self._linux

    def describe(self):
        """What this sandbox is (for the harness status / the model)."""
        if self.backend == "linux":
            return {"backend": "linux", "persist": self.persist,
                    "root": self.root,
                    "note": "a full emulated minimal Linux (v86); the "
                            "image and its disk live in the client's own "
                            "sandbox directory"}
        return {"backend": "wasi", "persist": True, "root": self.root,
                "note": "a WASI box: the preopened root is the whole "
                        "filesystem, toolbox commands + MicroPython"}

    # -- the model's view of the box ---------------------------------------
    def files(self, limit=200):
        """The root's listing (name, size) -- what the model can see."""
        out = []
        try:
            for name in sorted(os.listdir(self.root)):
                p = os.path.join(self.root, name)
                try:
                    size = os.path.getsize(p) if os.path.isfile(p) else 0
                except OSError:
                    size = 0
                out.append({"name": name, "size": size,
                            "dir": os.path.isdir(p)})
                if len(out) >= limit:
                    break
        except OSError:
            pass
        return out

    def read_file(self, name, cap=MAX_OUTPUT):
        """Read a file from the root (the model's cat)."""
        safe = os.path.basename(name or "")
        path = os.path.join(self.root, safe)
        if not os.path.isfile(path):
            return None
        try:
            with open(path, "rb") as f:
                return f.read(cap)
        except OSError:
            return None

    def write_file(self, name, data):
        """Write a file into the root (the model's redirect/cat > file)."""
        safe = os.path.basename(name or "")
        if not safe:
            raise SandboxError("a file needs a name")
        path = os.path.join(self.root, safe)
        payload = data if isinstance(data, bytes) else str(data).encode()
        with open(path, "wb") as f:
            f.write(payload)
        return len(payload)

    # -- running ------------------------------------------------------------
    def run(self, code, lang="wat", timeout_s=None):
        """Run one program in the sandbox. Returns the tool-result dict:
        ok / stdout / stderr / exit_code / trapped / files."""
        if not HAVE_WASMTIME:
            raise SandboxError("wasmtime is not installed on this client")
        return self._execute(compile_program(code, lang))

    def run_script(self, script, timeout_s=None):
        """Run a whole shell script in the sandbox.

        The script goes to the toolbox's shell (the same one 'run' and
        'sh' use), written to a file in the sandbox root so the model
        can see and re-run it afterwards.
        """
        if not HAVE_WASMTIME:
            raise SandboxError("wasmtime is not installed on this client")
        text = str(script or "")
        if not text.strip():
            raise SandboxError("the script is empty")
        # a script cannot run python itself: WASI has no fork/exec, so the
        # toolbox cannot start the (separate) python module -- only the
        # CLIENT dispatches python, and only as a direct cmd call. When the
        # script tried, turn the shell's bare "command not found" into a
        # recipe the model can act on (the shell parts still ran; their
        # output and any files they wrote are kept).
        wants_python = any(
            line.split("#", 1)[0].strip().startswith(("python ", "python3 "))
            for line in text.split("\n"))
        name = ".model_script.sh"
        path = os.path.join(self.root, name)
        with open(path, "wb") as f:
            f.write(text.encode("utf-8"))
        try:
            result = self.run_command("run", [name], timeout_s=timeout_s)
        finally:
            try:
                os.remove(path)
            except OSError:
                pass
        if wants_python and "python" in (result.get("stderr") or "") \
                and "command not found" in (result.get("stderr") or ""):
            result["stderr"] = ((result.get("stderr") or "").rstrip("\n")
                                + "\n[hint] python does not work INSIDE a"
                                " script (the box cannot start a second"
                                " module): send it as its OWN tool call --"
                                " cmd='python', args=['file.py']. Your shell"
                                " lines above still ran and their files are"
                                " in the box.\n")
        result["command"] = "script"
        # the listing is taken while the temporary script still exists:
        # it is the harness's file, not the model's
        result["files"] = [f for f in (result.get("files") or [])
                           if f.get("name") != name]
        return result

    def run_command(self, cmd, args=None, timeout_s=None):
        """Run one command in the sandbox: a toolbox command (ls, cat,
        grep, sed, ...) or python.

        WASI preview1 has no fork/exec, so the toolbox is a single module
        that carries the commands and dispatches on argv[1]; the model
        names a command instead of shipping a program. python is a
        separate module (a wasm program cannot load another one), so the
        client dispatches it itself.
        """
        if not HAVE_WASMTIME:
            raise SandboxError("wasmtime is not installed on this client")
        name = (cmd or "").strip()
        if not name:
            raise SandboxError("a command needs a name")
        args = [str(a) for a in (args or [])]
        if self.backend == "linux":
            result = self._linux_box().run_command(name, args)
            result["command"] = " ".join([name] + args)
            return result
        if name in ("python", "python3"):
            result = self._execute(self._python_module(), argv=["python"] + args)
        else:
            try:
                import client_toolbox
                wasm_bytes = client_toolbox.toolbox_bytes()
            except Exception as e:
                raise SandboxError("the toolbox is missing from this build: %s" % e)
            result = self._execute(wasm_bytes, argv=["toolbox", name] + args)
        result["command"] = " ".join([name] + args)
        return result

    def _python_module(self):  # noqa: D401
        """The python module for the sandbox.

        A full CPython wasm dropped into the working directory wins (it
        brings pip, for local wheels only); otherwise the compact python
        that ships with the client is used.
        """
        for candidate in ("python3.wasm", "python.wasm"):
            path = os.path.join(self.root, candidate)
            if os.path.isfile(path):
                try:
                    with open(path, "rb") as f:
                        return f.read()
                except OSError:
                    pass
        try:
            import client_python
            return client_python.python_bytes()
        except Exception as e:
            raise SandboxError(
                "python is not available in this build: %s" % e)

    def _execute(self, wasm_bytes, argv=None, env=None):
        """Run one wasm module in the sandbox and collect its output."""
        out_path = os.path.join(self.root, ".stdout")
        err_path = os.path.join(self.root, ".stderr")
        wasi = WasiConfig()
        wasi.preopen_dir(self.root, "/")
        wasi.stdin_file = os.devnull
        wasi.stdout_file = out_path
        wasi.stderr_file = err_path
        if argv:
            wasi.argv = list(argv)
        if env:
            wasi.env = [(str(k), str(v)) for k, v in env]
        store = Store(self.engine)
        store.set_wasi(wasi)
        store.set_limits(memory_size=self.memory_cap)
        store.set_fuel(self.fuel)
        store.set_epoch_deadline(self.epoch_ticks)
        linker = Linker(self.engine)
        linker.define_wasi()
        exit_code = 0
        trapped = False
        error = ""
        try:
            module = Module(self.engine, wasm_bytes)
            instance = linker.instantiate(store, module)
            exports = instance.exports(store)
            start = exports.get("_start") or exports.get("run")
            if start is None:
                raise SandboxError(
                    "the module exports neither '_start' nor 'run'")
            start(store)
        except SandboxError:
            raise
        except Exception as e:
            msg = str(e)
            # a WASI proc_exit is a normal termination, not a trap. The
            # message reads "Exited with i32 exit status 125" (wasmtime
            # puts the width in the middle), so match the status loosely.
            m = re.search(r"exit (?:status|code)[: ]+(\d+)", msg, re.I)
            if m:
                exit_code = int(m.group(1))
            else:
                trapped = True
                error = msg[:400]
        stdout = b""
        stderr = b""
        try:
            with open(out_path, "rb") as f:
                stdout = f.read(MAX_OUTPUT)
        except OSError:
            pass
        try:
            with open(err_path, "rb") as f:
                stderr = f.read(MAX_OUTPUT)
        except OSError:
            pass
        for path in (out_path, err_path):
            try:
                os.remove(path)
            except OSError:
                pass
        return {"ok": not trapped,
                "stdout": stdout.decode("utf-8", "replace"),
                "stderr": stderr.decode("utf-8", "replace"),
                "exit_code": exit_code,
                "trapped": trapped,
                "error": error,
                "files": self.files()}

    def close(self):
        """Wipe the sandbox (the member asked for a clean box)."""
        shutil.rmtree(self.root, ignore_errors=True)


def sandbox_root(base_dir, viewer):
    """The per-member sandbox root under the client's data dir."""
    import hashlib
    digest = hashlib.sha256((viewer or "").encode("utf-8")).hexdigest()[:32]
    return os.path.join(os.path.abspath(base_dir), "sandbox", digest)


__all__ = ["ClientSandbox", "SandboxError", "compile_program",
           "sandbox_root"]
