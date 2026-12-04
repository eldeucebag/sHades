#!/usr/bin/env python3
"""The kivy client's side of the AI chat page (llamacpp UI port).

Renders the llm.mu page grammar through the real SiteMixin block loop
under a stub app (the test_offline_cache pattern): field runs become
TextInputs, the send link's var list is recoverable per-ref, and the
live partial schedules a Clock-driven re-fetch that re-renders the
region in place. Needs a display: run under xvfb like the rest of the
client batteries.
"""
import os
import sys
import time
from types import SimpleNamespace

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
os.chdir(REPO)

from kivy.clock import Clock  # noqa: E402
from kivy.uix.boxlayout import BoxLayout  # noqa: E402
from kivy.uix.label import Label  # noqa: E402
from kivy.uix.textinput import TextInput  # noqa: E402

import micron  # noqa: E402
from app_site import SiteMixin  # noqa: E402

CID = "c" * 64

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("PASS  " if cond else "FAIL  ") + name
          + (("  | " + str(extra)) if extra and not cond else ""))


LLM_MU = ("#!c=0\n> AI chat\n-\n"
          "`{:/page/sHades/llm_live.mu`2}\n"
          "-\n"
          "`B333`<prompt`>`b  `[Send`:/page/sHades/llm_send.mu`prompt|token=abc]\n")
LIVE_V1 = "`F8a8assistant is thinking`f\n"
LIVE_V2 = "`F8a8you`f\nsay hi\n`!assistant`!\nhello **world**"


class _FakeAPI(object):
    def __init__(self):
        self.pages = [LIVE_V1.encode("utf-8"), LIVE_V2.encode("utf-8")]
        self.calls = []

    def fetch_file(self, path, data=None):
        self.calls.append((path, data))
        return self.pages[min(len(self.calls) - 1, len(self.pages) - 1)]


class _ProbeApp(SiteMixin):
    def __init__(self):
        self._site_theme = {}
        self.guild_api = _FakeAPI()
        self._site_current = (CID, "/page/sHades/llm.mu")
        self._site_stack = []
        self._site_fields = {}
        self._site_refmap = {}
        # _micron_link_tapped reads the current channel off the root's
        # main screen before dispatching a /page/ target
        self.root = SimpleNamespace(get_screen=lambda name: SimpleNamespace(
            _current_channel="general"))

    def _channel_cid(self, name):
        return CID

    def _set_status(self, text):
        pass


def walk(widget, cls):
    out = []
    for c in widget.children:
        if isinstance(c, cls):
            out.append(c)
        out.extend(walk(c, cls))
    return out


def main():
    app = _ProbeApp()
    page = BoxLayout(orientation="vertical")
    app._micron_blocks_into(page, micron.micron_parse(LLM_MU), CID)

    fields = walk(page, TextInput)
    check("prompt field rendered as a TextInput", len(fields) == 1, fields)
    check("field registered under its name",
          app._site_fields.get("prompt") is fields[0] if fields else False)
    entry = app._site_refmap.get("/page/sHades/llm_send.mu") or {}
    check("send link's var list recoverable via the ref map",
          entry.get("vars") == "prompt|token=abc", entry)
    check("one live partial scheduled", len(app._site_live_clocks) == 1,
          app._site_live_clocks)

    # form submission: tapping Send gathers the field + the link constants
    captured = {}

    def fake_load(cid, path, push=False, restore_y=None, vars=None):
        captured.update(cid=cid, path=path, vars=vars)

    app._site_load_page = fake_load
    fields[0].text = "hello chat"
    app._micron_link_tapped("/page/sHades/llm_send.mu")
    check("tap submits field + token as var_ payload",
          captured.get("vars") == {"var_prompt": "hello chat",
                                   "var_token": "abc"}, captured)

    # live partial: the region re-fetches on the Clock and re-renders
    regions = [w for w in walk(page, BoxLayout)
               if w.height == 1 and w.parent is page]
    check("live region exists in the page", len(regions) == 1, regions)
    if regions:
        region = regions[0]
        deadline = time.time() + 5.0
        while time.time() < deadline:
            time.sleep(0.05)
            Clock.tick()
            texts = [c.text for c in walk(region, Label)]
            if any("hello **world**" in t for t in texts):
                break
        texts = [c.text for c in walk(region, Label)]
        check("live region re-rendered the streamed page",
              any("hello **world**" in t for t in texts), texts[:4])
        check("live fetches went to the live path",
              app.guild_api.calls
              and all(c[0] == "/page/sHades/llm_live.mu"
                      for c in app.guild_api.calls),
              app.guild_api.calls)

    app._cancel_site_live()
    check("cancel drops the live clocks", app._site_live_clocks == [])

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    if FAIL:
        print("FAILED:", FAIL)
        sys.exit(1)


if __name__ == "__main__":
    main()
