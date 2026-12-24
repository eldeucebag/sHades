#!/usr/bin/env python3
"""Client-local opt-in notification counts and persistence."""

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app_notifications


class Probe(app_notifications.NotificationsMixin):
    def __init__(self):
        self.notification_enabled = False
        self.personal_unread_count = 0
        self.my_hash = "1" * 32
        self.username = "me"
        self._active_server_idx = 0
        self._servers = [{"host": "hub.local", "port": 29123}]
        self._channel_unread = {}
        self._muted_channels = set()
        self._channels = {"general": "channel-1"}

    def _channel_name(self, cid):
        return next((name for name, channel in self._channels.items()
                     if channel == cid), None)

    def _update_channel_badges(self):
        pass


def main():
    base = tempfile.mkdtemp(prefix="shades_notifications_")
    app_notifications._app_data_dir = lambda: base
    app = Probe()
    app._load_notifications()
    assert app.notification_enabled is False

    app._record_notification("mention", "ignored while opted out",
                             channel="channel-1")
    assert not app._notification_state["items"]

    app._set_notifications_enabled(True)
    app._record_notification("mention", "mentioned in #general",
                             channel="channel-1")
    app._notify_incoming_message({
        "author_hash": "2" * 32, "username": "other",
        "content": "↳ @me · earlier message\n\nHello @me!",
    }, "channel-1")
    app._record_notification("dm", "message from friend", peer="a" * 32)
    assert app._channel_notification_unread("channel-1") == 3
    assert app._unread_dm_notifications() == 1
    assert app._guild_unread_count("hub.local:29123") == 3

    app._remember_guild_unreads([
        {"id": "channel-1", "unread": 4}])
    assert app._guild_unread_count("hub.local:29123") == 7
    app._mark_notifications_read(peer="a" * 32)
    assert app._unread_dm_notifications() == 0
    app._mark_notifications_read(channel="channel-1")
    assert app._channel_notification_unread("channel-1") == 0
    assert app._guild_unread_count("hub.local:29123") == 4
    app._clear_guild_channel_unread("channel-1")
    assert app._guild_unread_count("hub.local:29123") == 0

    restored = Probe()
    restored._load_notifications()
    assert restored.notification_enabled is True
    assert len(restored._notification_state["items"]) == 4
    assert all(item["read"] for item in restored._notification_state["items"])
    print("PASS: opt-in, scoped unread counts, read state, and persistence")


if __name__ == "__main__":
    main()
