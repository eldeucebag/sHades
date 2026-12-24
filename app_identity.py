"""Identity-bound client profile and known-name persistence."""

import json
import os
import re
import threading
import time

from client_widgets import _app_data_dir


_USER_HASH_RE = re.compile(r"^[0-9a-f]{32}$")


class IdentityNamesMixin:
    """Keep local profile names bound to both a guild and user hash."""

    def _identity_state_path(self):
        return os.path.join(_app_data_dir(), "identity_names.json")

    def _identity_guild_key(self):
        node = (getattr(self, "guild_node_hash", None) or "").lower()
        if _USER_HASH_RE.fullmatch(node):
            return "node:" + node
        idx = getattr(self, "_active_server_idx", -1)
        servers = getattr(self, "_servers", [])
        if 0 <= idx < len(servers):
            server = servers[idx]
            host = (server.get("host") or "").strip().lower()
            port = server.get("port")
            if host:
                return "hub:%s:%s" % (host, port or "")
        address = (getattr(self, "hub_address", None) or "").strip().lower()
        return "hub:" + address if address else ""

    def _load_identity_names(self):
        self._identity_names_lock = threading.RLock()
        self._identity_names = {}
        try:
            with open(self._identity_state_path()) as stream:
                data = json.load(stream)
        except FileNotFoundError:
            return
        except (OSError, ValueError) as exc:
            print("known-name state load failed:", repr(exc))
            return
        if not isinstance(data, dict):
            return
        for guild, users in data.items():
            if not isinstance(guild, str) or not isinstance(users, dict):
                continue
            kept = {}
            for user_hash, record in users.items():
                if (not isinstance(user_hash, str)
                        or not _USER_HASH_RE.fullmatch(user_hash)
                        or not isinstance(record, dict)):
                    continue
                username = record.get("username")
                if isinstance(username, str) and username.strip():
                    try:
                        updated = float(record.get("updated") or 0)
                    except (TypeError, ValueError):
                        updated = 0
                    kept[user_hash] = {
                        "username": username.strip()[:32],
                        "profile_node": self._valid_profile_node(
                            record.get("profile_node")),
                        "updated": updated,
                    }
            if kept:
                self._identity_names[guild] = kept
        self._restore_known_members()

    @staticmethod
    def _valid_profile_node(value):
        if isinstance(value, str) and _USER_HASH_RE.fullmatch(value.lower()):
            return value.lower()
        return ""

    def _guild_avatar_key(self, avatar_key):
        prefix, separator, user_hash = avatar_key.partition(":")
        guild_key = self._identity_guild_key()
        return ("%s:%s:%s" % (prefix, guild_key, user_hash)
                if separator and guild_key else avatar_key)

    @staticmethod
    def _is_fallback_username(username, user_hash):
        return username == "user-" + user_hash[:6]

    def _remember_identity_name(self, user_hash, username, profile_node="",
                                guild_key=None):
        user_hash = (user_hash or "").lower()
        if not _USER_HASH_RE.fullmatch(user_hash):
            return False
        username = (username or "").strip()
        if not username:
            return False
        guild_key = guild_key or self._identity_guild_key()
        if not guild_key:
            return False
        profile_node = self._valid_profile_node(profile_node)
        with self._identity_names_lock:
            users = self._identity_names.setdefault(guild_key, {})
            previous = users.get(user_hash, {})
            old_name = previous.get("username", "")
            if (self._is_fallback_username(username, user_hash)
                    and old_name
                    and not self._is_fallback_username(old_name, user_hash)):
                username = old_name
            users[user_hash] = {
                "username": username,
                "profile_node": profile_node or previous.get(
                    "profile_node", ""),
                "updated": time.time(),
            }
        return self._save_identity_names()

    def _known_identity(self, user_hash, guild_key=None):
        user_hash = (user_hash or "").lower()
        if not _USER_HASH_RE.fullmatch(user_hash):
            return {}
        guild_key = guild_key or self._identity_guild_key()
        with self._identity_names_lock:
            return dict(self._identity_names.get(guild_key, {}).get(
                user_hash, {}))

    def _restore_known_members(self):
        guild_key = self._identity_guild_key()
        with self._identity_names_lock:
            records = dict(self._identity_names.get(guild_key, {}))
        members = getattr(self, "_members", None)
        if members is not None:
            members.update({
                user_hash: record["username"]
                for user_hash, record in records.items()
                if record.get("username")
            })

    def _save_identity_names(self):
        with self._identity_names_lock:
            path = self._identity_state_path()
            tmp = path + ".tmp"
            try:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(tmp, "w") as stream:
                    json.dump(self._identity_names, stream, indent=1)
                os.replace(tmp, path)
            except OSError as exc:
                print("known-name state save failed:", repr(exc))
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                return False
        return True

    def _record_member(self, author_hash, username):
        author_hash = (author_hash or "").lower()
        username = (username or "").strip()
        if not _USER_HASH_RE.fullmatch(author_hash):
            return
        known = self._known_identity(author_hash)
        if (not username or self._is_fallback_username(username, author_hash)):
            username = known.get("username") or (
                "user-" + author_hash[:6])
        self._members[author_hash] = username
        if username and not self._is_fallback_username(username, author_hash):
            self._remember_identity_name(author_hash, username)

    def _reconcile_own_profile(self, user_hash, username, profile_node="",
                               api=None, server_index=None):
        """Trust server profile data only when it identifies this client."""
        user_hash = (user_hash or "").lower()
        own_hash = (getattr(self, "my_hash", None) or "").lower()
        if not own_hash or user_hash != own_hash:
            return False
        username = (username or "").strip()
        if not username:
            return False
        if api is not None and api is not getattr(self, "guild_api", None):
            return False
        if (server_index is not None
                and server_index != getattr(self, "_active_server_idx", -1)):
            return False
        self.username = username
        self.my_user_hash = user_hash
        guild_key = self._identity_guild_key()
        self._remember_identity_name(
            user_hash, username, profile_node, guild_key)
        if (server_index is not None
                and 0 <= server_index < len(self._servers)):
            server = self._servers[server_index]
            server["identity_hash"] = user_hash
            server["username"] = username
            server["profile_node"] = (
                self._valid_profile_node(profile_node)
                or server.get("profile_node", ""))
            self._save_servers()
        self._save_session()
        return True
