"""Client-local opt-in notification history and unread badge counts."""

import json
import os
import re
import threading
import time
import uuid

from client_widgets import _app_data_dir
from mesh_ui import split_reply

try:
    from kivy.clock import Clock
except Exception:  # pragma: no cover - Kivy missing at import time
    Clock = None


class NotificationsMixin:
    """Persist notification preferences and local unread events."""

    _NOTIFICATION_CAP = 500

    def _notification_path(self):
        return os.path.join(_app_data_dir(), "notifications.json")

    def _load_notifications(self):
        self._notification_lock = threading.RLock()
        self._notification_state = {
            "enabled": False, "items": [], "guild_unread": {}}
        try:
            with open(self._notification_path()) as f:
                state = json.load(f)
            if isinstance(state, dict):
                items = state.get("items")
                unread = state.get("guild_unread")
                self._notification_state["enabled"] = bool(
                    state.get("enabled", False))
                if isinstance(items, list):
                    self._notification_state["items"] = [
                        item for item in items[-self._NOTIFICATION_CAP:]
                        if isinstance(item, dict)
                        and isinstance(item.get("read"), bool)]
                if isinstance(unread, dict):
                    clean_unread = {}
                    for guild, rows in unread.items():
                        if (not isinstance(guild, str)
                                or not isinstance(rows, dict)):
                            continue
                        clean_rows = {}
                        for channel, count in rows.items():
                            try:
                                clean_rows[str(channel)] = max(
                                    0, int(count))
                            except (TypeError, ValueError):
                                continue
                        clean_unread[guild] = clean_rows
                    self._notification_state["guild_unread"] = clean_unread
        except (OSError, ValueError) as exc:
            if not isinstance(exc, FileNotFoundError):
                print("notification state load failed:", repr(exc))
        self.notification_enabled = self._notification_state["enabled"]
        self.personal_unread_count = (self._unread_dm_notifications()
                                      + getattr(self, "_server_mentions_unread", 0))

    def _save_notifications(self):
        with self._notification_lock:
            path = self._notification_path()
            try:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                tmp = path + ".tmp"
                with open(tmp, "w") as f:
                    json.dump(self._notification_state, f, indent=1)
                os.replace(tmp, path)
            except OSError as exc:
                print("notification state save failed:", repr(exc))

    def _active_guild_key(self):
        idx = getattr(self, "_active_server_idx", -1)
        servers = getattr(self, "_servers", [])
        if idx < 0 or idx >= len(servers):
            return ""
        server = servers[idx]
        return "%s:%s" % (server.get("host", ""),
                          server.get("port", ""))

    def _remember_guild_unreads(self, channels, guild_key=None):
        key = guild_key or self._active_guild_key()
        if not key:
            return
        counts = {}
        for row in channels:
            if not isinstance(row, dict) or not row.get("id"):
                continue
            try:
                counts[row["id"]] = max(0, int(row.get("unread", 0) or 0))
            except (TypeError, ValueError):
                continue
        with self._notification_lock:
            self._notification_state["guild_unread"][key] = counts
        self._save_notifications()
        self._schedule_notification_badges()

    def _clear_guild_channel_unread(self, channel, guild_key=None):
        guild_key = guild_key or self._active_guild_key()
        self._channel_unread[channel] = 0
        with self._notification_lock:
            guild_unread = self._notification_state["guild_unread"].get(
                guild_key, {})
            guild_unread[channel] = 0
            self._notification_state["guild_unread"][guild_key] = guild_unread
        self._save_notifications()
        self._schedule_notification_badges()

    def _guild_unread_count(self, guild_key):
        with self._notification_lock:
            message_counts = self._notification_state[
                "guild_unread"].get(guild_key, {})
            message_total = sum(
                max(0, int(count or 0))
                for cid, count in message_counts.items()
                if cid not in getattr(self, "_muted_channels", set()))
            event_total = sum(
                1 for item in self._notification_state["items"]
                if not item["read"] and item.get("guild") == guild_key
                and item.get("channel") not in
                getattr(self, "_muted_channels", set()))
            return message_total + (event_total
                                    if self.notification_enabled else 0)

    def _channel_notification_unread(self, channel):
        if not self.notification_enabled:
            return 0
        guild_key = self._active_guild_key()
        with self._notification_lock:
            return sum(
                1 for item in self._notification_state["items"]
                if not item["read"] and item.get("guild") == guild_key
                and item.get("channel") == channel)

    def _unread_dm_notifications(self):
        if not self.notification_enabled:
            return 0
        with self._notification_lock:
            return sum(1 for item in self._notification_state["items"]
                       if not item["read"] and item.get("peer"))

    def _record_notification(self, kind, text, channel=None, peer=None,
                             actor=""):
        if not self.notification_enabled:
            return
        item = {
            "id": uuid.uuid4().hex,
            "kind": str(kind)[:24],
            "text": str(text)[:240],
            "channel": channel or "",
            "guild": self._active_guild_key() if channel else "",
            "peer": peer or "",
            "actor": str(actor)[:80],
            "ts": time.time(),
            "read": False,
        }
        with self._notification_lock:
            self._notification_state["items"].append(item)
            self._notification_state["items"] = (
                self._notification_state["items"][-self._NOTIFICATION_CAP:])
        self._save_notifications()
        self._schedule_notification_badges()

    def _notify_incoming_message(self, message, channel):
        if not self.notification_enabled or not isinstance(message, dict):
            return
        author = (message.get("author_hash") or "").lower()
        if not author or author == (getattr(self, "my_hash", "") or "").lower():
            return
        content = message.get("content") or ""
        reply_author, _excerpt, _body = split_reply(content)
        username = (getattr(self, "username", "") or "").strip()
        channel_name = self._channel_name(channel) or "channel"
        actor = message.get("username") or author[:8]
        if (reply_author and username
                and reply_author.casefold() == username.casefold()):
            self._record_notification(
                "reply", "@%s replied to you in #%s" % (actor, channel_name),
                channel=channel, actor=actor)
        if username and re.search(
                r"(?<![\w])@%s(?![\w])" % re.escape(username),
                content, flags=re.IGNORECASE):
            self._record_notification(
                "mention", "@%s mentioned you in #%s" % (actor, channel_name),
                channel=channel, actor=actor)

    def _mark_notifications_read(self, channel=None, peer=None):
        changed = False
        with self._notification_lock:
            for item in self._notification_state["items"]:
                if item["read"]:
                    continue
                if (channel is not None and item.get("channel") == channel
                        and item.get("guild") == self._active_guild_key()):
                    item["read"] = True
                    changed = True
                elif peer is not None and item.get("peer") == peer:
                    item["read"] = True
                    changed = True
                elif channel is None and peer is None:
                    item["read"] = True
                    changed = True
        if changed:
            self._save_notifications()
        self._schedule_notification_badges()

    def _set_notifications_enabled(self, enabled):
        self.notification_enabled = bool(enabled)
        self._notification_state["enabled"] = self.notification_enabled
        self._save_notifications()
        self._schedule_notification_badges()

    def _schedule_notification_badges(self):
        if Clock is not None:
            Clock.schedule_once(lambda dt: self._refresh_notification_badges(), 0)

    def _refresh_notification_badges(self):
        self._update_channel_badges()
        self.personal_unread_count = (self._unread_dm_notifications()
                                      + getattr(self, "_server_mentions_unread", 0))
        root = getattr(self, "root", None)
        if root is None:
            return
        screens = getattr(root, "screens", [])
        main = next((screen for screen in screens
                     if getattr(screen, "name", "") == "main"), None)
        if main is None:
            return
        grid = main.ids.server_grid
        for button in grid.children:
            if button.index == self._active_server_idx:
                button.badge = self._guild_unread_count(
                    self._active_guild_key())
