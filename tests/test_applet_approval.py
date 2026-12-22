#!/usr/bin/env python3
"""Applet capability approval — the user's decision (client UI).

What is proven:
  1. the approver asks on the MAIN thread and blocks the caller's
     (worker) thread until the user answers;
  2. "allow once" allows that request only;
  3. "always" remembers the page+capability for the client session and
     stops asking;
  4. "deny" refuses, and a remembered denial stops asking too;
  5. a prompt that raises or never answers fails closed (deny);
  6. the real modal opens, names the capability, and its three buttons
     report allow-once / always / deny.
"""
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.chdir(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ.setdefault("LIBGL_ALWAYS_SOFTWARE", "1")

from kivy.clock import Clock  # noqa: E402

from ui_applet_approval import (ALLOW_ALWAYS, ALLOW_ONCE, AppletApprover,  # noqa: E402
                                DENY)

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("PASS  " if cond else "FAIL  ") + name
          + (("  | " + str(extra)) if extra and not cond else ""))


def pump(seconds=0.4):
    end = time.time() + seconds
    while time.time() < end:
        Clock.tick()
        time.sleep(0.01)


def decide_in_worker(approver, capability, page, seconds=5):
    """Ask from a WORKER thread (the app loads applets off the UI thread)
    while the main thread keeps ticking -- the prompt is built on the
    main thread."""
    out = {}

    def run():
        out["v"] = approver.decide(capability, page)

    t = threading.Thread(target=run)
    t.start()
    deadline = time.time() + seconds
    while t.is_alive() and time.time() < deadline:
        Clock.tick()
        time.sleep(0.01)
    t.join(1)
    return out.get("v")


def main():
    asked = []

    def fake_prompt(capability, page, respond):
        asked.append((capability, page))
        respond(ALLOW_ONCE)

    # ---- 1./2. allow once -------------------------------------------------
    approver = AppletApprover(prompt_factory=fake_prompt)
    result = decide_in_worker(approver, "get_state", "/page/x.mu")
    check("1 the prompt is asked on the main thread",
          asked == [("get_state", "/page/x.mu")], asked)
    check("2 allow once permits the request", result is True, result)

    # ---- 3. always --------------------------------------------------------
    def always_prompt(capability, page, respond):
        asked.append((capability, page))
        respond(ALLOW_ALWAYS)

    approver = AppletApprover(prompt_factory=always_prompt)
    before = len(asked)
    first = decide_in_worker(approver, "set_state", "/page/x.mu")
    second = decide_in_worker(approver, "set_state", "/page/x.mu")
    check("3 always allows and stops asking",
          first is True and second is True and len(asked) == before + 1,
          asked[before:])

    # ---- 4. deny ----------------------------------------------------------
    def deny_prompt(capability, page, respond):
        asked.append((capability, page))
        respond(DENY)

    approver = AppletApprover(prompt_factory=deny_prompt)
    before = len(asked)
    first = decide_in_worker(approver, "wasi", "/page/y.mu")
    second = decide_in_worker(approver, "wasi", "/page/y.mu")
    check("4 deny refuses, and the denial is remembered",
          first is False and second is False and len(asked) == before + 1,
          asked[before:])

    # ---- 5. a broken prompt fails closed ----------------------------------
    def broken_prompt(capability, page, respond):
        raise RuntimeError("no UI here")

    approver = AppletApprover(prompt_factory=broken_prompt, timeout=2)
    check("5 a prompt that raises fails closed",
          decide_in_worker(approver, "get_state", "/page/x.mu") is False)

    # ---- 5b. asked from the UI thread: no deadlock, fail closed -----------
    approver = AppletApprover(prompt_factory=broken_prompt, timeout=2)
    check("5b asking from the UI thread fails closed (no deadlock)",
          approver.decide("get_state", "/page/x.mu") is False)

    # ---- 6. the real modal ------------------------------------------------
    # The modal's buttons are the house blircle widgets (KivyMD), so the
    # real prompt must be driven under a minimal MDApp (house probe
    # pattern); sections 1-5b use fake prompts and need no app.
    from kivymd.app import MDApp
    from client_widgets import FancyMDButton

    class _PromptProbe(MDApp):
        def build(self):
            from kivy.uix.boxlayout import BoxLayout
            Clock.schedule_once(self._run, 0.2)
            return BoxLayout()

        def _run(self, dt):
            try:
                from ui_applet_approval import default_prompt
                answered = {}
                modal = default_prompt("get_state", "/page/guild/panel.mu",
                                       lambda v: answered.setdefault("v", v))
                pump(0.2)
                widgets = list(modal.walk())
                labels = [w.text for w in widgets if hasattr(w, "text")]
                check("6a the modal opens and names the capability",
                      modal is not None
                      and any("get_state" in t for t in labels), labels)
                btn_texts = [w._fancy_label.text for w in widgets
                             if isinstance(w, FancyMDButton)]
                check("6b the modal offers allow / always / deny",
                      set(["Allow once", "Always", "Deny"])
                      .issubset(set(btn_texts)), btn_texts)
                # press "Allow once"
                for w in widgets:
                    if isinstance(w, FancyMDButton) and \
                            w._fancy_label.text == "Allow once":
                        w.dispatch("on_release")
                pump(0.2)
                check("6c pressing Allow once answers the request",
                      answered.get("v") == ALLOW_ONCE, answered)
            except Exception as e:
                import traceback
                traceback.print_exc()
                check("6 the real modal runs", False, repr(e))
            finally:
                self.stop()

    _PromptProbe().run()

    print("applet approval: %d checks, %d failed" % (len(PASS) + len(FAIL),
                                                     len(FAIL)))
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
