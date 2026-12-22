#!/usr/bin/env python3
"""Applet capability approval — the user's decision, on the client.

An applet that wants a capability (state, page fetch, WASI) asks the USER
before it binds. The question is asked from the worker's thread (the load
happens off the UI thread), so the prompt is built on the main thread
(Clock.schedule_once) and the answer travels back over an Event.

This is Hermes' approval floor, sized to the client: allow once, always
for this page, or deny — and every decision is the caller's to record
(the bridge writes its own provenance).

The prompt UI is injectable: tests (and future surfaces) can pass their
own factory. The default is a Kivy modal.
"""
from __future__ import annotations

import threading

from kivy.clock import Clock

# Kivy imports are guarded so the module imports cleanly without Kivy
# (the server bundle never carries it).
try:
    from kivy.metrics import dp
    from kivy.uix.boxlayout import BoxLayout
    from kivy.uix.label import Label
    from kivy.uix.modalview import ModalView
    KIVY = True
except Exception:  # pragma: no cover
    KIVY = False

# The house blircle buttons (client_widgets imports Kivy guarded itself,
# so this is safe with or without a display).
from client_widgets import _fancy_button  # noqa: E402

ALLOW_ONCE = "allow_once"
ALLOW_ALWAYS = "allow_always"
DENY = "deny"


def default_prompt(capability, page, respond):
    """The modal: which capability, which page, three answers. Returns the
    modal (so a caller can close it); `respond` takes one of the ALLOW_*
    /DENY constants."""
    content = BoxLayout(orientation="vertical", padding=dp(12), spacing=dp(8))
    content.add_widget(Label(
        text="An applet on this page asks for:\n\n%s\n\n%s"
             % (capability, page),
        halign="center", valign="middle"))
    buttons = BoxLayout(size_hint_y=None, height=dp(48), spacing=dp(8))
    mv = ModalView(size_hint=(0.92, None), height=dp(240),
                   auto_dismiss=False)
    mv.add_widget(content)

    def finish(answer):
        try:
            mv.dismiss()
        except Exception:
            pass
        respond(answer)

    for label, answer, variant in (("Allow once", ALLOW_ONCE, "primary"),
                                   ("Always", ALLOW_ALWAYS, "accent"),
                                   ("Deny", DENY, "danger")):
        btn = _fancy_button(variant, label, size_hint=(1, 1))
        btn.bind(on_release=lambda _i, a=answer: finish(a))
        buttons.add_widget(btn)
    content.add_widget(buttons)
    mv.open()
    return mv


class AppletApprover:
    """Decides capability requests: allow once, always (this client
    session, per page+capability), or deny. Thread-safe: the request is
    asked on the main thread, the caller waits for the answer."""

    def __init__(self, prompt_factory=None, timeout=120.0):
        self.prompt_factory = prompt_factory or default_prompt
        self.timeout = timeout
        self.always = set()      # (page, capability) allowed for the session
        self.never = set()       # (page, capability) denied for the session
        self._lock = threading.Lock()

    def decide(self, capability, page):
        """True/False for the bridge's floor. Blocks the calling (worker)
        thread until the user answers."""
        key = (page or "", capability or "")
        with self._lock:
            if key in self.always:
                return True
            if key in self.never:
                return False
        answer = {"value": DENY}
        done = threading.Event()

        def respond(value):
            answer["value"] = value
            done.set()

        def show(dt):
            try:
                self.prompt_factory(capability, page, respond)
            except Exception:
                respond(DENY)
        if threading.current_thread() is threading.main_thread():
            # Asked from the UI thread: a modal cannot be answered while
            # we block it, so open it directly with a short leash and
            # fail closed if nobody answers. (The app asks from the
            # load worker; this is the safety net.)
            try:
                self.prompt_factory(capability, page, respond)
            except Exception:
                respond(DENY)
            done.wait(1.0)
        else:
            Clock.schedule_once(show, 0)
            done.wait(self.timeout)
        value = answer["value"]
        with self._lock:
            if value == ALLOW_ALWAYS:
                self.always.add(key)
            elif value == DENY:
                self.never.add(key)
        return value in (ALLOW_ONCE, ALLOW_ALWAYS)


__all__ = ["ALLOW_ALWAYS", "ALLOW_ONCE", "AppletApprover", "DENY",
           "default_prompt"]
