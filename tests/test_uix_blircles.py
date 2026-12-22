#!/usr/bin/env python3
"""UIX blircles: every button is a pill (plan_blircles.md, stage 1).

Boots a minimal MDApp under Xvfb and asserts the blircle contract and
the completed plain-Button migration:

- FancyMDButton draws its fill with radius = min(w, h) / 2 at ANY size
  (pill at any height, circle when square), re-derived on resize; the
  KivyMD [dp(20)] default only matched this at 40dp and the contract
  must not depend on it
- fill_rgba / background_color overrides survive the state machine:
  base AND hover return the assigned fill (segmented toggles repaint
  the active state and must not be fought by hover)
- the composer's drawn attach button keeps a pill canvas radius
  (kv_md.kv: self.height / 2, not a fixed dp)
- the context menu is a rounded (blircle) container built on house
  outlined rows -- no plain Button rows
- SOURCE: no plain Button(text=...)/= Button( remains in any client
  module that builds controls (kivy_client, app_menus, app_governance,
  ui_user_settings, ui_applet_approval, client_widgets)

Run: xvfb-run -a /usr/bin/python tests/test_uix_blircles.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.chdir(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from kivy.clock import Clock  # noqa: E402
from kivy.metrics import dp  # noqa: E402
from kivy.properties import DictProperty  # noqa: E402
from kivy.uix.boxlayout import BoxLayout  # noqa: E402
from kivymd.app import MDApp  # noqa: E402

import kivy_client as kc  # noqa: E402
from client_widgets import (  # noqa: E402
    ContextMenuOverlay, FancyMDButton, _fancy_button,
)

PASS = []
FAIL = []


def check(name, cond, extra=""):
    if cond:
        PASS.append(name)
    else:
        FAIL.append("%s -- %s" % (name, extra))


def _pill(btn):
    """The radius a blircle button must carry for its CURRENT size."""
    r = min(btn.width, btn.height) / 2.0
    return [r, r, r, r]


def _close(a, b, tol=0.5):
    return (a is not None and len(a) == 4
            and all(abs(a[i] - b[i]) <= tol for i in range(4)))


def check_blircle_sizes():
    """Radius follows size: 40dp pill, 30dp pill, 44dp pill, square
    circle -- resized live, not just at build."""
    btn = FancyMDButton(variant="primary",
                        theme_width="Custom", theme_height="Custom",
                        size_hint=(None, None))
    for w, h in ((100, 40), (90, 30), (120, 44), (40, 40), (70, 52)):
        btn.size = (dp(w), dp(h))
        want = _pill(btn)
        check("blircle radius at %dx%d" % (w, h),
              _close(list(btn.radius), want),
              "got %r want %r" % (btn.radius, want))


def check_fill_override():
    """fill_rgba wins for base AND hover; background_color routes into
    it and survives a hover cycle."""
    btn = FancyMDButton(variant="secondary",
                        theme_width="Custom", theme_height="Custom",
                        size_hint=(None, None), size=(dp(90), dp(36)))
    fill = (0.2, 0.2, 0.25, 1)
    btn.background_color = fill
    check("background_color proxy sets the fill",
          _close(list(btn.md_bg_color), list(fill)),
          repr(btn.md_bg_color))
    btn.on_enter()
    check("hover keeps a caller-owned fill",
          _close(list(btn.md_bg_color), list(fill)),
          repr(btn.md_bg_color))
    btn.on_leave()
    check("hover leave keeps a caller-owned fill",
          _close(list(btn.md_bg_color), list(fill)),
          repr(btn.md_bg_color))
    # fill_rgba direct: same contract, and a disabled cycle keeps it
    btn.fill_rgba = (0.2, 0.35, 0.2, 1)
    btn.disabled = True
    btn.disabled = False
    check("fill_rgba survives a disabled cycle",
          _close(list(btn.md_bg_color), [0.2, 0.35, 0.2, 1]),
          repr(btn.md_bg_color))


def check_default_construction_is_pill():
    """The _fancy_button helper path (the one every migrated popup
    uses) lands pill-shaped at its explicit height."""
    btn = _fancy_button("primary", "check", size_hint_y=None, height=dp(44))
    btn.size = (dp(120), dp(44))
    check("helper-built button is a pill at dp(44)",
          _close(list(btn.radius), _pill(btn)),
          "got %r want %r" % (btn.radius, _pill(btn)))
    check("helper honors an explicit height (not the 40dp clamp)",
          abs(btn.height - dp(44)) < 1.0, repr(btn.height))
    label = getattr(btn, "_fancy_label", None)
    check("helper keeps the label child", label is not None
          and label.text == "check", repr(label))


def check_context_menu():
    """The context menu: house outlined rows inside a rounded container;
    no plain Button rows remain."""
    overlay = ContextMenuOverlay(
        [("open profile", True, lambda: None),
         ("locked action", False, lambda: None)],
        (dp(20), dp(20)))
    rows = [w for w in overlay.menu.children
            if isinstance(w, FancyMDButton)]
    check("context menu rows are house buttons", len(rows) == 2,
          "got %d" % len(rows))
    plain = [w for w in overlay.menu.children
             if type(w).__name__ == "Button"]
    check("context menu keeps no plain Button rows", not plain,
          repr(plain))
    check("context menu rows are pill radius",
          all(_close(list(r.radius), _pill(r)) for r in rows),
          repr([list(r.radius) for r in rows]))
    rects = [c for c in overlay.menu.canvas.before.children
             if type(c).__name__ == "RoundedRectangle"]
    check("menu container draws a rounded surface", len(rects) == 1,
          "got %d" % len(rects))
    if rects:
        # RoundedRectangle.radius holds per-corner [rx, ry] pairs.
        corners = [v for pair in rects[0].radius for v in pair]
        check("menu container radius is dp(12)",
              all(abs(v - dp(12)) < 0.5 for v in corners),
              repr(rects[0].radius))
    disabled = [r for r in rows if r.disabled]
    check("disabled menu row stays disabled", len(disabled) == 1,
          repr([r.disabled for r in rows]))


def check_sources():
    """The migration is total: no plain Button construction remains in
    any module that builds controls."""
    modules = ("kivy_client.py", "app_menus.py", "app_governance.py",
               "ui_user_settings.py", "ui_applet_approval.py",
               "client_widgets.py")
    for mod in modules:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "..", mod)
        with open(path) as f:
            src = f.read()
        check("%s builds no plain Button(" % mod,
              "= Button(" not in src and "Button(text=" not in src,
              "plain Button remains")
    kv_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "..", "kv_md.kv")
    with open(kv_path) as f:
        kv = f.read()
    check("kv attach button draws a pill canvas radius",
          "radius: [self.height / 2]" in kv,
          "fixed-dp attach radius remains")


class _ProbeApp(MDApp):
    theme_colors = DictProperty({})

    def build(self):
        self.theme_colors = dict(kc.DEFAULT_THEME_COLORS)
        root = BoxLayout(orientation="vertical")
        root.add_widget(FancyMDButton(variant="primary"))
        Clock.schedule_once(self._run, 0.5)
        return root

    def _run(self, dt):
        try:
            check_blircle_sizes()
            check_fill_override()
            check_default_construction_is_pill()
            check_context_menu()
            check_sources()
        except Exception as e:
            import traceback
            traceback.print_exc()
            check("checks complete without raising", False, repr(e))
        finally:
            self.stop()


def main():
    _ProbeApp().run()
    print()
    for item in FAIL:
        print("FAIL: %s" % item)
    print("PASS: %d  FAIL: %d" % (len(PASS), len(FAIL)))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
