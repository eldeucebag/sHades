#!/usr/bin/env python3
"""The server keeps usernames and profile nodes bound to user hashes."""

import os
import sqlite3
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import store


def main():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript(store.SCHEMA)
    lock = threading.RLock()
    first_hash = "1" * 32
    second_hash = "2" * 32

    assert not store.register_user(db, lock, first_hash, "FirstName",
                                  "a" * 32, 1, "Founder", 63)
    assert not store.register_user(db, lock, second_hash, "SecondName",
                                  "b" * 32, 2, "Founder", 63)
    assert not store.register_user(db, lock, first_hash, "RenamedFirst",
                                  None, 3, "Founder", 63)
    first = store.user_row(db, lock, first_hash)
    second = store.user_row(db, lock, second_hash)
    assert first["username"] == "RenamedFirst"
    assert first["profile_node"] == "a" * 32
    assert second["username"] == "SecondName"
    assert second["profile_node"] == "b" * 32
    print("PASS: server profile names and nodes remain tied to user hash")


if __name__ == "__main__":
    main()
