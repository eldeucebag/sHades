#!/usr/bin/env python3
"""Identity-bound names survive fallback updates, guild switches, and restart."""

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app_identity


class Probe(app_identity.IdentityNamesMixin):
    def __init__(self):
        self.my_hash = "1" * 32
        self.my_user_hash = None
        self.username = "before"
        self.guild_node_hash = "a" * 32
        self._active_server_idx = 0
        self._servers = [{"host": "hub.local", "port": 29221}]
        self._members = {}
        self.saved = False

    def _save_servers(self):
        self.saved = True
        return True

    def _save_session(self):
        self.saved = True


def main():
    base = tempfile.mkdtemp(prefix="shades_identity_names_")
    app_identity._app_data_dir = lambda: base
    first = Probe()
    first._load_identity_names()
    first._record_member("2" * 32, "KnownName")
    first._record_member("2" * 32, "user-222222")
    assert first._members["2" * 32] == "KnownName"

    first_guild = first._identity_guild_key()
    first_avatar_key = first._guild_avatar_key("av:" + "2" * 32)
    first.guild_node_hash = "b" * 32
    second_guild = first._identity_guild_key()
    assert first._guild_avatar_key("av:" + "2" * 32) != first_avatar_key
    assert first._guild_avatar_key("av:" + "2" * 32).endswith("2" * 32)
    first._record_member("2" * 32, "OtherGuildName")
    assert first._known_identity("2" * 32)["username"] == "OtherGuildName"

    restored = Probe()
    restored._load_identity_names()
    assert restored._members["2" * 32] == "KnownName"
    assert restored._known_identity("2" * 32, first_guild)[
        "username"] == "KnownName"
    assert restored._known_identity("2" * 32, second_guild)[
        "username"] == "OtherGuildName"

    server = restored._servers[0]
    assert not restored._reconcile_own_profile(
        "3" * 32, "wrong-user", api=None, server_index=0)
    assert restored.username == "before"
    assert "identity_hash" not in server
    assert restored._reconcile_own_profile(
        restored.my_hash, "VerifiedUser", "4" * 32,
        api=None, server_index=0)
    assert restored.username == "VerifiedUser"
    assert server["identity_hash"] == restored.my_hash
    assert server["username"] == "VerifiedUser"
    assert server["profile_node"] == "4" * 32
    print("PASS: per-guild/user names, verified own profile, and restart restore")


if __name__ == "__main__":
    main()
