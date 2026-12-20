#!/usr/bin/env python3
"""Exercise the connect form and drawer navigation with a real Kivy window."""

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from kivy.clock import Clock  # noqa: E402
from kivy.core.window import Window  # noqa: E402
from kivy.metrics import dp  # noqa: E402
from kivy_client import sHadesClientApp  # noqa: E402


class LayoutProbe(sHadesClientApp):
    def on_start(self):
        self.failures = []
        # KivyMD textfields width-settle ~1s after the first frame on a
        # fast machine (probed at 52 -> 420 at dt=1.0) and later on slow
        # ones (software GL). Poll until settled or the deadline passes;
        # a real width regression still fails the check at the deadline.
        self._settle_deadline = time.time() + 12
        Clock.schedule_once(self.check_connect, 1.2)

    def check(self, condition, message):
        print(("PASS " if condition else "FAIL ") + message, flush=True)
        if not condition:
            self.failures.append(message)

    def check_connect(self, dt):
        screen = self.root.get_screen("connect")
        fields = [screen.ids[k] for k in
                  ("hub_address", "username", "advanced_toggle")]
        if (time.time() < self._settle_deadline
                and any(w.width < dp(220) for w in fields)):
            Clock.schedule_once(self.check_connect, 0.4)
            return
        self.check(all(w.width >= dp(220) for w in fields),
                   "connection controls retain a readable width on mobile")
        self.check(all(0 <= w.to_window(*w.pos)[0]
                       and w.to_window(*w.pos)[0] + w.width <= Window.width
                       for w in fields), "connection controls fit the viewport")
        self.check(fields[0].y > fields[1].top - dp(1)
                   and fields[1].y > fields[2].top - dp(1),
                   "connection controls do not overlap")
        screen.toggle_advanced()
        self.check(screen.ids.advanced_box.height >= dp(98),
                   "advanced connection fields expand")

        self.root.current = "main"
        main = self.root.get_screen("main")
        main.toggle_left()
        main.toggle_right()
        self.check(main.right_open and not main.left_open,
                   "opening members closes channels")
        main.toggle_left()
        self.check(main.left_open and not main.right_open,
                   "opening channels closes members")
        Clock.schedule_once(self.check_main, 0.3)

    def check_main(self, dt):
        main = self.root.get_screen("main")
        self.check(main.ids.left_sidebar.width <= main.width * 0.8 + 1,
                   "channel drawer leaves a visible chat edge")
        header = main.ids.chat_header
        self.check(main.ids.channel_header.width >= dp(120),
                   "channel title has room on a 360dp screen")
        for key in ("channels_toggle", "chat_search", "people_toggle"):
            button = main.ids[key]
            self.check(button.width >= dp(48) and button.height >= dp(48)
                       and header.x <= button.x and button.right <= header.right,
                       "%s fits the header at a 48dp touch target" % key)

        bar = main.ids.composer_bar
        field = main.ids.msg_input
        pfp = main.ids.composer_pfp
        holder = main.ids.composer_pfp_holder
        attach = main.ids.attach_btn
        send = main.ids.send_btn
        self.check(field.height >= dp(48) and field.height <= bar.height - dp(16) + 1,
                   "composer field stays inside its toolbar")
        self.check(pfp.x >= bar.x and pfp.right <= holder.right
                   and pfp.y >= bar.y and pfp.top <= bar.top,
                   "profile avatar stays inside the composer")
        self.check(holder.right <= attach.x and attach.right <= field.x
                   and field.right <= send.x and send.right <= bar.right,
                   "profile, attachment, message field, and send fit without overlap")
        self.check(all(w.width >= dp(48) and w.height >= dp(48)
                       for w in (holder, attach, send)),
                   "composer actions meet the 48dp touch target")
        self.check(field.helper_text_mode == "persistent",
                   "attach-progress helper line stays visible")

        # ---- v0.32: drawers are overlay windows on one body ----
        # (kivy ids return WeakProxy handles: compare with ==, never is)
        body = main.ids.chat_body
        chat = main.ids.chat_screen
        self.check(chat.parent == body
                   and main.ids.left_sidebar.parent == body
                   and main.ids.right_sidebar.parent == body,
                   "drawers and the chat share one overlay body")
        chain = []
        node = main.ids.add_server_btn
        while node is not None and len(chain) < 40:
            chain.append(node)
            node = node.parent
        self.check(any(w == main.ids.left_clip for w in chain),
                   "server rail is clipped inside the drawer")
        # ---- v0.36.9 (tay): closed drawer must not eat composer taps --
        btn = main.ids.add_server_btn
        main.left_open = False
        self.check(btn.disabled,
                   "closed drawer disables add server (no ghost taps)")
        main.left_open = True
        self.check(not btn.disabled,
                   "open drawer re-enables add server")
        kv = open(os.path.join(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))), "kv_md.kv"), "rb").read()
        self.check(b"disabled: not root.left_open" in kv,
                   "kv pins the drawer touch gate")
        self.check(b"app.open_profile(app.my_hash or '', app.username or '')"
                   in kv,
                   "composer pfp press opens the profile editor")
        spec = open(os.path.join(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))), "buildozer.spec"), "rb").read()
        self.check(b"android.window_soft_input_mode = adjustResize" in spec,
                   "android builds resize above the keyboard")
        main.left_open = False
        drawer = main.ids.left_sidebar
        self._drawer_overlay_width = drawer.width
        main.left_open = True
        self.check(abs(chat.width - main.width) <= 1,
                   "chat stays full width under the open drawer")
        # settle-read: the inline read sampled the open-state drawer
        # geometry mid-anim on starved software-GL runners (CI: green at
        # 21:33Z, red at 21:37/21:52Z twice, client code identical in all
        # three; desktop GL passes the inline read). Read after the open
        # animation lands instead.
        Clock.schedule_once(self.check_drawer_settled, 0.4)

    def check_drawer_settled(self, dt):
        main = self.root.get_screen("main")
        drawer = main.ids.left_sidebar
        pfp = main.ids.composer_pfp
        overlay_width = self._drawer_overlay_width
        self.check(drawer.width >= overlay_width
                   and drawer.x >= 0 and drawer.right >= pfp.x,
                   "open drawer covers the composer rail")
        scrim = main.ids.drawer_scrim
        self.check(scrim.opacity > 0 and not scrim.disabled,
                   "phone drawer dims the chat and intercepts outside taps")
        scrim.dispatch("on_release")
        self.check(not main.left_open and not main.right_open,
                   "tapping outside closes the drawer")
        Window.size = (1024, 768)
        main.left_open = True
        Clock.schedule_once(self.check_wide_chat, 0.6)

    def check_wide_chat(self, dt):
        main = self.root.get_screen("main")
        if main.width < dp(720):
            # a tiling WM may refuse the resize: the desktop-mode
            # assertions need the wide geometry they are named for
            print("SKIP  desktop drawer/scrim checks (window is %dx%d)"
                  % (main.width, main.height), flush=True)
            self.stop()
            return
        drawer = main.ids.left_sidebar
        chat = main.ids.chat_screen
        self.check(chat.x >= drawer.right - 1 and chat.width + drawer.width <= main.width + 1,
                   "desktop drawer leaves a fully visible, interactive chat column")
        self.check(not main.ids.drawer_scrim.opacity, "desktop chat has no modal scrim")
        field = main.ids.msg_input
        field.text = "general draft"
        self._activate_composer_draft(main, ("hub", "general"), ("hub", "lounge"))
        self.check(field.text == "", "switching channels opens the destination draft")
        field.text = "lounge draft"
        self._activate_composer_draft(main, ("hub", "lounge"), ("hub", "general"))
        self.check(field.text == "general draft", "returning to a channel restores its draft")
        field.text = ""
        main.channel_mode = "site"
        self.check(not main.ids.composer_bar.opacity and main.ids.composer_bar.disabled,
                   "Micron pages have no chat composer")
        main.channel_mode = "term"
        self.check(main.ids.composer_bar.opacity and main.ids.attach_btn.disabled,
                   "console mode keeps input and disables attachments")
        main.channel_mode = "chat"
        main.close_drawers()
        Window.size = (360, 640)
        self.root.current = "config"
        Clock.schedule_once(self.check_config, 0.3)

    def check_config(self, dt):
        config = self.root.get_screen("config")
        original = dict(self.theme_colors)
        config._color_fields["bg_main"].text = "#123456"
        config._color_fields["border_subtle"].text = "invalid"
        config.save_config()
        self.check(dict(self.theme_colors) == original,
                   "invalid theme cannot partially change live colors")

        class InvalidAddress:
            def __init__(self):
                self.status = ""

            def _set_status(self, message):
                self.status = message

            def _add_server(self, *args):
                raise AssertionError("invalid address was persisted")

        for address in (":29221", "example.com:0", "example.com:65536",
                        "example.com\nextra:29221"):
            target = InvalidAddress()
            sHadesClientApp.connect_to_guild(target, address, "tester")
            self.check(bool(target.status),
                       "invalid hub address rejected: " + address)
        self.stop()


if __name__ == "__main__":
    Window.size = (360, 640)
    probe = LayoutProbe()
    probe.run()
    sys.exit(bool(probe.failures))
