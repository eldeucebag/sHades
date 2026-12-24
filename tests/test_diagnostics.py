#!/usr/bin/env python3
"""Persistent logging captures Python/Kivy records and traceback details."""

import logging
import os
import sys
import tempfile
import threading

sys.path.insert(
    0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app_diagnostics import DiagnosticLog


def main():
    base = tempfile.mkdtemp(prefix="shades_diagnostics_")
    path = os.path.join(base, "sHades_debug.log")
    diagnostics = DiagnosticLog()
    diagnostics.configure(path)
    try:
        logging.getLogger("diagnostics-test").warning(
            "visible test warning")
        logging.getLogger("kivy").error("captured Kivy logger error")
        try:
            raise RuntimeError("traceback test")
        except RuntimeError as exc:
            diagnostics.log_exception(
                "test worker", type(exc), exc, exc.__traceback__)

        def fail_in_thread():
            raise ValueError("thread traceback test")

        worker = threading.Thread(
            target=fail_in_thread, name="diagnostic-worker")
        worker.start()
        worker.join()
        entries = "\n".join(diagnostics.snapshot())
        with open(path, encoding="utf-8") as stream:
            saved = stream.read()
        assert "visible test warning" in entries
        assert "captured Kivy logger error" in entries
        assert "traceback test" in entries
        assert "Uncaught exception in thread diagnostic-worker" in entries
        assert "thread traceback test" in entries
        assert "RuntimeError" in saved
        assert "visible test warning" in saved
        assert "captured Kivy logger error" in saved
        assert "thread traceback test" in saved
        print("PASS: structured logs and exception tracebacks persist")
    finally:
        diagnostics.close()


if __name__ == "__main__":
    main()
