#!/usr/bin/env python3
"""Clipboard helper fallback tests independent of desktop display servers."""

import os
import sys
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import client_clipboard


def main():
    with mock.patch.object(client_clipboard, "_kivy_copy") as kivy_copy, \
            mock.patch.object(client_clipboard, "_run_helper") as run_helper:
        client_clipboard.copy_text("copied by Kivy")
        kivy_copy.assert_called_once_with("copied by Kivy")
        run_helper.assert_not_called()

    calls = []
    with mock.patch.object(client_clipboard, "_kivy_copy",
                           side_effect=RuntimeError("no Kivy provider")), \
            mock.patch.object(client_clipboard.sys, "platform", "linux"), \
            mock.patch.dict(client_clipboard.os.environ,
                            {"ANDROID_ARGUMENT": ""},
                            clear=False), \
            mock.patch.object(client_clipboard.shutil, "which",
                              side_effect=lambda name: "/usr/bin/" + name), \
            mock.patch.object(
                client_clipboard.subprocess, "run",
                side_effect=lambda cmd, **kwargs: (
                    calls.append((cmd, kwargs))
                    or SimpleNamespace(stdout="pasted text"))):
        client_clipboard.copy_text("copied text")
        assert calls[0][0] == ["/usr/bin/wl-copy"]
        assert calls[0][1]["input"] == "copied text"

    calls.clear()
    with mock.patch.object(client_clipboard, "_kivy_paste",
                           side_effect=RuntimeError("no Kivy provider")), \
            mock.patch.object(client_clipboard.sys, "platform", "linux"), \
            mock.patch.dict(client_clipboard.os.environ,
                            {"ANDROID_ARGUMENT": ""},
                            clear=False), \
            mock.patch.object(client_clipboard.shutil, "which",
                              side_effect=lambda name: "/usr/bin/" + name), \
            mock.patch.object(
                client_clipboard.subprocess, "run",
                side_effect=lambda cmd, **kwargs: (
                    calls.append((cmd, kwargs))
                    or SimpleNamespace(stdout="pasted text"))):
        assert client_clipboard.paste_text() == "pasted text"
        assert calls[0][0] == ["/usr/bin/wl-paste", "--no-newline"]

    with mock.patch.object(client_clipboard, "_kivy_copy",
                           side_effect=RuntimeError("provider unavailable")), \
            mock.patch.object(client_clipboard.sys, "platform", "linux"), \
            mock.patch.object(client_clipboard.shutil, "which",
                              return_value=None):
        try:
            client_clipboard.copy_text("unavailable")
        except client_clipboard.ClipboardUnavailable:
            pass
        else:
            raise AssertionError("missing helpers must be reported")
    print("PASS: Kivy clipboard fallback, native helpers, and failure reporting")


if __name__ == "__main__":
    main()
