#!/usr/bin/env python3
"""Context menus expose actions appropriate to the clicked target."""

import os
import sys

os.environ.setdefault("KIVY_GL_BACKEND", "mock")
os.environ.setdefault("KIVY_NO_ARGS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import kivy_client as kc
from kivy.app import App


class FakeApp:
    def __init__(self):
        self.my_hash = "1" * 32
        self.guild_api = object()
        self.lxmf_router = object()
        self.lxmf_delivery = object()
        self._friends = []
        self.i_am_moderator = False
        self.i_am_admin = True
        self._active_server_idx = 0
        self.theme_colors = dict(kc.DEFAULT_THEME_COLORS)
        self._servers = [{"host": "active", "port": 1},
                         {"host": "inactive", "port": 2}]

    def _can_manage_roles(self):
        return False

    def bind(self, **kwargs):
        return None


def labels(widget):
    return {label: enabled for label, enabled, _ in
            widget.build_context_menu()}


def main():
    app = FakeApp()
    previous = App._running_app
    App._running_app = app
    try:
        peer = "2" * 32
        message = kc.MessageRow(
            author_hash=peer, username="peer", content="hello",
            msg_id="message-1")
        message_menu = labels(message)
        assert {"copy text", "reply", "react", "direct message",
                "add friend"} <= message_menu.keys()
        assert message_menu["reply"] and message_menu["react"]
        assert message_menu["direct message"]
        assert "edit" not in message_menu and "delete message" not in message_menu

        own = kc.MessageRow(
            author_hash=app.my_hash, username="me", content="own message",
            msg_id="message-2", is_own=True)
        own_menu = labels(own)
        assert {"edit", "delete message"} <= own_menu.keys()
        assert "direct message" not in own_menu

        app.i_am_moderator = True
        moderated = labels(message)
        assert "delete message" in moderated
        assert "edit" not in moderated

        member = kc.MemberRow(username="peer", author_hash=peer)
        member_menu = labels(member)
        assert {"open profile", "mention @peer", "direct message",
                "add friend", "mute user", "ban user"} <= member_menu.keys()

        chip = kc.ClickableLabel(text="😂 2")
        chip_menu = labels(chip)
        assert "open profile" not in chip_menu
        assert "mention @😂 2" not in chip_menu

        active = kc.GuildRailButton(display_name="active", index=0)
        inactive = kc.GuildRailButton(display_name="inactive", index=1)
        assert "server settings" in labels(active)
        assert "server settings" not in labels(inactive)
        assert "copy invite link" not in labels(inactive)
        print("PASS: message, member, and server menus are target-specific")
    finally:
        App._running_app = previous


if __name__ == "__main__":
    main()
