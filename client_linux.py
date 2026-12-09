"""The Linux backend: a full emulated minimal Linux in the client's sandbox.

WHAT IT IS
    v86 (the x86 emulator) driven by its JavaScript build, running inside a
    JavaScript engine that is itself WebAssembly (QuickJS), so the whole
    thing executes inside the client's wasm runtime -- the hub never runs
    any of it.

    The distro image (kernel + rootfs) and the writable disk live in the
    member's own sandbox directory, so persistence is just "keep the disk
    file".

WHY IT IS OPTIONAL
    The WASI backend is fast and small; the Linux backend is a real kernel
    with a real userland (apt-style package tools, shells, compilers) but
    costs a lot more memory and time. The model can be told which one is
    in use.

WHAT IS HONEST ABOUT IT
    v86 in a wasm JavaScript engine is SLOW (roughly an order of magnitude
    slower than v86 in a browser). It is a real Linux, but it is not fast.
"""
from __future__ import annotations

import os

try:
    from wasmtime import Config, Engine, Linker, Module, Store, WasiConfig
    HAVE_WASMTIME = True
except (ImportError, OSError):  # pragma: no cover
    HAVE_WASMTIME = False

from client_sandbox import _EpochTicker   # noqa: E402 - makes deadlines real


class LinuxSandboxError(Exception):
    """The Linux sandbox could not start."""


DEFAULT_MEMORY = 128 * 1024 * 1024
DEFAULT_TIMEOUT_S = 120


class LinuxSandbox:
    """The emulated Linux for one member."""

    def __init__(self, root, persist=True, memory=DEFAULT_MEMORY,
                 timeout_s=DEFAULT_TIMEOUT_S):
        if not HAVE_WASMTIME:
            raise LinuxSandboxError("wasmtime is not installed on this client")
        self.root = os.path.abspath(root)
        os.makedirs(self.root, exist_ok=True)
        self.persist = bool(persist)
        self.memory = memory
        self.timeout_s = timeout_s
        self.disk = os.path.join(self.root, "linux-disk.img")
        self.image = os.path.join(self.root, "linux-image.tar.gz")

    # -- the pieces --------------------------------------------------------
    def pieces(self):
        """Where the runtime pieces live (the client ships them; the image
        is fetched once and cached here)."""
        here = os.path.dirname(os.path.abspath(__file__))
        assets = os.path.join(here, "assets", "wasi")
        return {
            "quickjs": os.path.join(assets, "quickjs.wasm"),
            "v86": os.path.join(assets, "v86.js"),
            "image": self.image,
            "disk": self.disk,
        }

    def ready(self):
        """What is present, and what is missing."""
        p = self.pieces()
        missing = []
        for key in ("quickjs", "v86"):
            if not os.path.isfile(p[key]):
                missing.append(key)
        if not os.path.isfile(p["image"]):
            missing.append("image")
        return missing

    def require(self):
        """Raise unless this client can actually run the Linux backend."""
        missing = self.ready()
        if missing:
            raise LinuxSandboxError(
                "the Linux sandbox is not ready on this client (missing: %s). "
                "The runtime pieces ship with the client; the Linux image "
                "is fetched from the guild hub. Use backend 'wasi' until "
                "the image is here." % ", ".join(missing))

    # -- running -----------------------------------------------------------
    def run_command(self, cmd, args=None, timeout_s=None):
        """Run one command inside the emulated Linux.

        The command runs through the guest's shell, so it is an ordinary
        Linux command line -- pipes, redirections and all.
        """
        self.require()
        args = list(args or [])
        line = " ".join([cmd] + args)
        return self.run_shell(line, timeout_s=timeout_s)

    def run_shell(self, line, timeout_s=None):
        """Run a shell line inside the guest."""
        self.require()
        timeout_s = timeout_s or self.timeout_s
        p = self.pieces()
        # the command reaches the guest through /cmd.txt: the preopen root
        # is the guest's "/", and the harness script reads the file between
        # output markers. (v0.36.50 built `line` and never delivered it.)
        cmd_path = os.path.join(self.root, "cmd.txt")
        with open(cmd_path, "w", encoding="utf-8") as f:
            f.write((line or "").strip() + "\n")
        engine = Engine(_config())
        ticker = _EpochTicker(engine)   # makes the deadline real
        wasi = WasiConfig()
        wasi.preopen_dir(self.root, "/")
        wasi.stdin_file = os.devnull
        wasi.stdout_file = os.path.join(self.root, ".linux.out")
        wasi.stderr_file = os.path.join(self.root, ".linux.err")
        wasi.argv = ["quickjs", "/v86.js"]
        wasi.env = [("HOME", "/"), ("SHELL", "/bin/sh")]
        store = Store(engine)
        store.set_wasi(wasi)
        store.set_limits(memory_size=self.memory)
        store.set_fuel(2_000_000_000)
        store.set_epoch_deadline(timeout_s * 10)
        linker = Linker(engine)
        linker.define_wasi()
        module = Module.from_file(engine, p["quickjs"])
        instance = linker.instantiate(store, module)
        exit_code = 0
        trapped = False
        error = ""
        try:
            instance.exports(store)["_start"](store)
        except Exception as e:
            msg = str(e)
            if "exit status" in msg or "exit code" in msg:
                digits = ""
                for ch in msg:
                    if ch.isdigit():
                        digits += ch
                    elif digits:
                        break
                exit_code = int(digits) if digits else 1
            else:
                trapped = True
                error = msg[:400]
        finally:
            ticker.stop()
            try:
                os.remove(cmd_path)
            except OSError:
                pass
        stdout = _read(os.path.join(self.root, ".linux.out"))
        stderr = _read(os.path.join(self.root, ".linux.err"))
        return {"ok": not trapped,
                "stdout": stdout,
                "stderr": stderr,
                "exit_code": exit_code,
                "trapped": trapped,
                "error": error,
                "files": []}


def _config():
    cfg = Config()
    cfg.consume_fuel = True
    cfg.epoch_interruption = True
    return cfg


def _read(path):
    try:
        with open(path, "rb") as f:
            return f.read(64 * 1024).decode("utf-8", "replace")
    except OSError:
        return ""


__all__ = ["LinuxSandbox", "LinuxSandboxError"]
