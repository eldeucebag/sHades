"""Clipboard access with platform helper fallbacks when Kivy's provider fails."""

import os
import shutil
import subprocess
import sys


class ClipboardUnavailable(RuntimeError):
    pass


def _kivy_copy(text):
    from kivy.core.clipboard import Clipboard
    Clipboard.copy(text)


def _kivy_paste():
    from kivy.core.clipboard import Clipboard
    return Clipboard.paste() or ""


def _commands(operation):
    if os.environ.get("ANDROID_ARGUMENT"):
        return []
    if sys.platform == "darwin":
        return [("pbcopy", [])] if operation == "copy" \
            else [("pbpaste", [])]
    if sys.platform == "win32":
        return [("clip", [])] if operation == "copy" else [
            ("powershell", ["-NoProfile", "-Command", "Get-Clipboard"])]
    if operation == "copy":
        return [
            ("wl-copy", []),
            ("xclip", ["-selection", "clipboard"]),
            ("xsel", ["--clipboard", "--input"]),
        ]
    return [
        ("wl-paste", ["--no-newline"]),
        ("xclip", ["-selection", "clipboard", "-o"]),
        ("xsel", ["--clipboard", "--output"]),
    ]


def _run_helper(operation, text=""):
    errors = []
    for executable, args in _commands(operation):
        path = shutil.which(executable)
        if not path:
            continue
        try:
            result = subprocess.run(
                [path] + args, input=text if operation == "copy" else None,
                text=True, capture_output=True, check=True, timeout=4)
            return result.stdout if operation == "paste" else ""
        except (OSError, subprocess.SubprocessError) as exc:
            errors.append("%s: %s" % (executable, exc))
    raise ClipboardUnavailable(
        "No working clipboard provider%s" % (
            (" (" + "; ".join(errors) + ")") if errors else ""))


def copy_text(text):
    """Copy text using Kivy first, then a native platform helper."""
    value = str(text)
    try:
        _kivy_copy(value)
        return
    except Exception as primary:
        try:
            _run_helper("copy", value)
        except ClipboardUnavailable as fallback:
            raise ClipboardUnavailable(
                "Clipboard copy failed: %s; %s" % (primary, fallback)
            ) from primary


def paste_text():
    """Paste text using Kivy first, then a native platform helper."""
    try:
        return _kivy_paste()
    except Exception as primary:
        try:
            return _run_helper("paste")
        except ClipboardUnavailable as fallback:
            raise ClipboardUnavailable(
                "Clipboard paste failed: %s; %s" % (primary, fallback)
            ) from primary
