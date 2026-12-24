#!/usr/bin/env python3
"""sHades guild storage — SQLite schema, connection, channel/sequence helpers.

Carved out of sHades.py (storage layer, step 1). The functions here are
connection-explicit: they take the sqlite3 connection (and lock) as arguments
and never touch module-global state. sHades.py keeps owning the global `db` /
`db_lock` — and the unit tests keep assigning `sHades.db` directly — so the
thin wrappers there bind the guild connection at call time:

    sHades.ensure_channel(name)  ->  store.ensure_channel(sHades.db, ...)

Nothing in this module imports the server itself, so it stays import-safe for
unit tests (only stdlib + RNS, for the channel-id hash).
"""

import re
import secrets
import sqlite3
import time
import json
import hashlib

import RNS

import governance_keys

# Channel kinds: chat, a NomadNet micron "site", or a terminal stream.
CHANNEL_KINDS = ("chat", "site", "term", "announce", "voice")

# ----------------------------------------------------------------------------------
# Schema
# ----------------------------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS guilds (
    id TEXT PRIMARY KEY, name TEXT, node_hash TEXT, delivery_hash TEXT, prop_hash TEXT);
CREATE TABLE IF NOT EXISTS channels (
    id TEXT PRIMARY KEY, name TEXT UNIQUE COLLATE NOCASE, created REAL,
    kind TEXT NOT NULL DEFAULT 'chat', manifest TEXT NOT NULL DEFAULT '{}',
    topic TEXT, position INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS channel_state (
    channel_id TEXT PRIMARY KEY, seq INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS members (
    channel_id TEXT, member_hash TEXT, last_post REAL,
    PRIMARY KEY (channel_id, member_hash));
CREATE TABLE IF NOT EXISTS users (
    dest_hash TEXT PRIMARY KEY, username TEXT UNIQUE COLLATE NOCASE,
    profile_node TEXT, avatar_path TEXT, registered_at REAL);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT, msg_id TEXT UNIQUE,
    channel_id TEXT, ts REAL, author_hash TEXT, content TEXT,
    edited_at REAL, deleted_at REAL);
CREATE TABLE IF NOT EXISTS message_edits (
    msg_id TEXT NOT NULL, edited_at REAL NOT NULL, prior_content TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_message_edits ON message_edits(msg_id, edited_at);
CREATE TABLE IF NOT EXISTS attachments (
    msg_id TEXT, idx INTEGER, name TEXT, mime TEXT, size INTEGER, path TEXT,
    PRIMARY KEY (msg_id, idx));
CREATE TABLE IF NOT EXISTS blobs (
    id TEXT PRIMARY KEY, name TEXT, mime TEXT, size INTEGER, path TEXT,
    ts REAL, by TEXT);
CREATE TABLE IF NOT EXISTS banned (
    dest_hash TEXT PRIMARY KEY, reason TEXT, at REAL);
CREATE TABLE IF NOT EXISTS muted (
    dest_hash TEXT PRIMARY KEY, reason TEXT, at REAL, by TEXT);
CREATE TABLE IF NOT EXISTS receipts (
    channel_id TEXT, user_hash TEXT, last_id INTEGER NOT NULL DEFAULT 0, ts REAL,
    PRIMARY KEY (channel_id, user_hash));
CREATE TABLE IF NOT EXISTS reactions (
    msg_id TEXT, user_hash TEXT, emoji TEXT, ts REAL,
    PRIMARY KEY (msg_id, user_hash, emoji));
CREATE TABLE IF NOT EXISTS mentions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    msg_id TEXT NOT NULL,
    channel_id TEXT NOT NULL,
    mentioned_hash TEXT NOT NULL,
    author_hash TEXT NOT NULL,
    ts REAL NOT NULL,
    read_at REAL);
CREATE INDEX IF NOT EXISTS idx_mentions_user ON mentions(mentioned_hash, read_at);
CREATE INDEX IF NOT EXISTS idx_mentions_msg ON mentions(msg_id);
CREATE TABLE IF NOT EXISTS roles (
    role_id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT UNIQUE COLLATE NOCASE, color TEXT, position INTEGER DEFAULT 0,
    perms INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS user_roles (
    user_hash TEXT, role_id INTEGER,
    PRIMARY KEY (user_hash, role_id));
CREATE TABLE IF NOT EXISTS channel_overwrites (
    channel_id TEXT, role_id INTEGER, perms INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (channel_id, role_id));
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL, actor TEXT, action TEXT, target TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS server_config (
    key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS review_cases (
    case_id TEXT PRIMARY KEY, title TEXT, summary TEXT,
    subject_hash TEXT, opened_by TEXT, opened_at REAL,
    status TEXT NOT NULL DEFAULT 'open', community TEXT NOT NULL DEFAULT '',
    head_hash TEXT NOT NULL DEFAULT '',
    source_community TEXT NOT NULL DEFAULT '', publisher TEXT NOT NULL DEFAULT '',
    imported_at REAL);
CREATE TABLE IF NOT EXISTS review_events (
    case_id TEXT, seq INTEGER, ts REAL, type TEXT, actor TEXT, payload TEXT,
    prev_hash TEXT, event_hash TEXT, PRIMARY KEY (case_id, seq));
CREATE TABLE IF NOT EXISTS review_evidence (
    case_id TEXT, idx INTEGER, kind TEXT, submitted_by TEXT, ts REAL,
    body TEXT, digest TEXT, PRIMARY KEY (case_id, idx));
CREATE TABLE IF NOT EXISTS review_assessments (
    case_id TEXT, reviewer TEXT, verdict TEXT, rationale TEXT, ts REAL,
    event_hash TEXT, PRIMARY KEY (case_id, reviewer));
CREATE TABLE IF NOT EXISTS review_statements (
    case_id TEXT, participant TEXT, body TEXT, ts REAL, event_hash TEXT,
    PRIMARY KEY (case_id, participant));
CREATE TABLE IF NOT EXISTS review_suggestions (
    suggestion_id TEXT PRIMARY KEY, case_id TEXT, automation_hash TEXT,
    automation_name TEXT, grant_fingerprint TEXT, capability TEXT, kind TEXT,
    body TEXT, created_at REAL, state TEXT NOT NULL DEFAULT 'active',
    head_hash TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS review_suggestion_events (
    suggestion_id TEXT, seq INTEGER, ts REAL, type TEXT, actor TEXT,
    payload TEXT, prev_hash TEXT, event_hash TEXT,
    PRIMARY KEY (suggestion_id, seq));
CREATE TABLE IF NOT EXISTS automation_actions (
    action_id TEXT PRIMARY KEY, ts REAL, automation_hash TEXT,
    grant_fingerprint TEXT, capability TEXT, kind TEXT, target TEXT,
    detail TEXT);
CREATE TABLE IF NOT EXISTS transport_exclusions (
    exclusion_id TEXT PRIMARY KEY, peer_hash TEXT, scope TEXT, reason TEXT,
    issued_at REAL, issued_by TEXT, state TEXT NOT NULL DEFAULT 'active',
    revoked_at REAL, revoked_by TEXT, signature TEXT, signer_key TEXT,
    signer_public_key TEXT, head_hash TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS transport_exclusion_events (
    exclusion_id TEXT, seq INTEGER, ts REAL, type TEXT, actor TEXT,
    payload TEXT, prev_hash TEXT, event_hash TEXT,
    PRIMARY KEY (exclusion_id, seq));
CREATE TABLE IF NOT EXISTS trust_claims (
    claim_id TEXT PRIMARY KEY, subject_hash TEXT, source_hash TEXT,
    source_community TEXT, kind TEXT, statement TEXT, issued_at REAL,
    state TEXT NOT NULL DEFAULT 'active', withdrawn_at REAL, withdrawn_by TEXT,
    signature TEXT, signer_key TEXT, signer_public_key TEXT,
    head_hash TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS trust_events (
    claim_id TEXT, seq INTEGER, ts REAL, type TEXT, actor TEXT, payload TEXT,
    prev_hash TEXT, event_hash TEXT, PRIMARY KEY (claim_id, seq));
CREATE TABLE IF NOT EXISTS trust_policies (
    policy_id TEXT PRIMARY KEY, name TEXT, community TEXT, version INTEGER
    NOT NULL DEFAULT 0, rules TEXT NOT NULL DEFAULT '[]', created_by TEXT,
    created_at REAL, head_hash TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS trust_policy_versions (
    policy_id TEXT, version INTEGER, ts REAL, type TEXT, actor TEXT,
    payload TEXT, prev_hash TEXT, event_hash TEXT, signature TEXT,
    signer_key TEXT, PRIMARY KEY (policy_id, version));
CREATE TABLE IF NOT EXISTS budget_buckets (
    identity TEXT, bucket TEXT, tokens REAL NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0, PRIMARY KEY (identity, bucket));
CREATE TABLE IF NOT EXISTS community_keys (
    key_id TEXT PRIMARY KEY, public_key TEXT, state TEXT NOT NULL DEFAULT 'active',
    created_at REAL, created_by TEXT, state_changed_at REAL, note TEXT);
CREATE TABLE IF NOT EXISTS key_transitions (
    community TEXT, seq INTEGER, ts REAL, type TEXT, actor TEXT, payload TEXT,
    prev_hash TEXT, event_hash TEXT, signature TEXT, signer_key TEXT,
    PRIMARY KEY (community, seq));
CREATE TABLE IF NOT EXISTS delegations (
    cert_id TEXT PRIMARY KEY, delegator TEXT, delegate TEXT, scope TEXT,
    bits INTEGER NOT NULL DEFAULT 0, issued_at REAL, expires_at REAL NOT NULL DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'active', revoked_at REAL, revoked_by TEXT,
    note TEXT, head_hash TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS delegation_events (
    cert_id TEXT, seq INTEGER, ts REAL, type TEXT, actor TEXT, payload TEXT,
    prev_hash TEXT, event_hash TEXT, PRIMARY KEY (cert_id, seq));
CREATE TABLE IF NOT EXISTS stewardships (
    steward_id TEXT PRIMARY KEY, scope TEXT, declared_by TEXT, declared_at REAL,
    state TEXT NOT NULL DEFAULT 'active', revoked_at REAL, revoked_by TEXT,
    note TEXT);
CREATE TABLE IF NOT EXISTS charters (
    charter_id TEXT PRIMARY KEY, title TEXT, community TEXT,
    created_by TEXT, created_at REAL, head_hash TEXT NOT NULL DEFAULT '',
    version_count INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS charter_versions (
    charter_id TEXT, version INTEGER, ts REAL, type TEXT, actor TEXT,
    payload TEXT, prev_hash TEXT, event_hash TEXT,
    signature TEXT, signer_key TEXT,
    PRIMARY KEY (charter_id, version));
CREATE TABLE IF NOT EXISTS charter_accepts (
    charter_id TEXT, version INTEGER, member_hash TEXT, ts REAL,
    event_hash TEXT, PRIMARY KEY (charter_id, version, member_hash));
CREATE TABLE IF NOT EXISTS invites (
    code TEXT PRIMARY KEY, label TEXT, created_at REAL, expires_at REAL,
    max_uses INTEGER NOT NULL DEFAULT 0, uses INTEGER NOT NULL DEFAULT 0,
    created_by TEXT, channel_id TEXT);
CREATE TABLE IF NOT EXISTS guild_joins (
    user_hash TEXT PRIMARY KEY, joined_at REAL, code TEXT);
CREATE INDEX IF NOT EXISTS idx_reactions_msg ON reactions(msg_id);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_log(ts);
CREATE INDEX IF NOT EXISTS idx_messages_channel ON messages(channel_id, id);
CREATE TABLE IF NOT EXISTS llm_turns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    viewer TEXT NOT NULL, role TEXT NOT NULL,
    content TEXT NOT NULL, ts REAL NOT NULL,
    sid TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS idx_llm_turns_viewer ON llm_turns(viewer, id);
CREATE VIRTUAL TABLE IF NOT EXISTS llm_turns_fts USING fts5(
    content, viewer, content='llm_turns', content_rowid='id');
CREATE TRIGGER IF NOT EXISTS llm_turns_ai AFTER INSERT ON llm_turns BEGIN
    INSERT INTO llm_turns_fts(rowid, content, viewer)
    VALUES (new.id, new.content, new.viewer);
END;
CREATE TRIGGER IF NOT EXISTS llm_turns_ad AFTER DELETE ON llm_turns BEGIN
    INSERT INTO llm_turns_fts(llm_turns_fts, rowid, content, viewer)
    VALUES ('delete', old.id, old.content, old.viewer);
END;
CREATE TABLE IF NOT EXISTS llm_providers (
    name TEXT PRIMARY KEY,
    base_url TEXT NOT NULL DEFAULT '',
    models_url TEXT NOT NULL DEFAULT '',
    auth_type TEXT NOT NULL DEFAULT 'api_key',
    api_key TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS llm_sessions (
    viewer TEXT NOT NULL,
    sid TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    created REAL NOT NULL,
    updated REAL NOT NULL,
    active INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (viewer, sid));
CREATE INDEX IF NOT EXISTS idx_llm_sessions_viewer ON llm_sessions(viewer, updated);
"""


def migrate_schema(conn):
    """Additive migrations for databases written by earlier versions.

    CREATE TABLE IF NOT EXISTS never alters an existing table, so a column added
    to SCHEMA after a guild has already booted has to be added explicitly.

    Every ALTER is guarded by the table's own existence: a guild whose
    database predates a table has nothing to migrate, and ALTER on a
    missing table is an error (a guild upgrading from a pre-table build
    would otherwise fail to boot)."""
    tables = {r["name"] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}

    def add_columns(table, columns):
        if table not in tables:
            return
        have = {r["name"] for r in
                conn.execute("PRAGMA table_info(%s)" % table).fetchall()}
        for col, decl in columns:
            if col not in have:
                conn.execute("ALTER TABLE %s ADD COLUMN %s %s"
                             % (table, col, decl))

    add_columns("channels", (("kind", "TEXT NOT NULL DEFAULT 'chat'"),
                             ("manifest", "TEXT"), ("topic", "TEXT"),
                             ("position", "INTEGER NOT NULL DEFAULT 0")))
    add_columns("invites", (("channel_id", "TEXT"),))
    add_columns("review_cases", (("source_community",
                                  "TEXT NOT NULL DEFAULT ''"),
                                 ("publisher", "TEXT NOT NULL DEFAULT ''"),
                                 ("imported_at", "REAL")))
    # per-session transcripts: the column that existed before sessions
    # is the default session's history
    add_columns("llm_turns", (("sid", "TEXT NOT NULL DEFAULT ''"),))
    add_columns("charter_versions", (("signature", "TEXT"),
                                     ("signer_key", "TEXT")))


def open_db(path):
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    conn.executescript(SCHEMA)
    migrate_schema(conn)
    conn.commit()
    return conn


def channel_id_for(guild_id, name):
    """A channel's id is a hash of its name, so it is case-sensitive."""
    return RNS.hexrep(RNS.Identity.full_hash(f"{guild_id}:{name}".encode()),
                      delimit=False)


def ensure_channel(conn, lock, guild_id, name, kind="chat", emit=None):
    """Create a channel + its revision counter if needed. Returns channel id.

    A channel's id is a hash of its name, so it is case-sensitive, while the
    channels.name unique index is COLLATE NOCASE. The name lookup below is
    therefore NOCASE: '#General' resolves to the existing 'general' channel
    instead of computing a different id that the unique index then refuses.

    `emit`, when given, is called as emit(channel_id, event, payload,
    guild_wide=True) for a newly created channel.
    """
    with lock:
        row = conn.execute("SELECT id FROM channels WHERE name=? COLLATE NOCASE",
                           (name,)).fetchone()
        if row:
            return row["id"]
        cid = channel_id_for(guild_id, name)
        conn.execute("INSERT OR IGNORE INTO channels (id, name, created, kind) "
                     "VALUES (?, ?, ?, ?)",
                     (cid, name, time.time(), kind if kind in CHANNEL_KINDS else "chat"))
        conn.execute("INSERT OR IGNORE INTO channel_state (channel_id, seq) VALUES (?, 0)", (cid,))
        conn.commit()
        # v0.28: a NEW channel must reach stream subscribers (the 3s state
        # poller that used to notice renames/creates is being deleted);
        # name changes ride the same event.
        if emit is not None:
            emit(cid, "channels_changed", {"channel": name}, guild_wide=True)
    return cid


def channel_name(conn, cid):
    row = conn.execute("SELECT name FROM channels WHERE id=?", (cid,)).fetchone()
    return row["name"] if row else "unknown"


def bump_seq(conn, cid):
    conn.execute("UPDATE channel_state SET seq = seq + 1 WHERE channel_id=?", (cid,))


def get_seq(conn, cid):
    row = conn.execute("SELECT seq FROM channel_state WHERE channel_id=?", (cid,)).fetchone()
    return row["seq"] if row else 0

# ----------------------------------------------------------------------------------
# Moderation (banned / muted)
# ----------------------------------------------------------------------------------

def is_banned(conn, lock, sender):
    with lock:
        row = conn.execute("SELECT 1 FROM banned WHERE dest_hash=?",
                           (sender,)).fetchone()
    return row is not None


def ban_user(conn, lock, user, reason="", by=None):
    # `by` is accepted for the sHades.py wrapper's signature; the banned
    # table carries no `by` column.
    with lock:
        conn.execute("INSERT OR REPLACE INTO banned "
                     "(dest_hash, reason, at) VALUES (?, ?, ?)",
                     (user, (reason or "")[:200], time.time()))
        conn.commit()


def unban_user(conn, lock, user):
    with lock:
        conn.execute("DELETE FROM banned WHERE dest_hash=?", (user,))
        conn.commit()


def is_muted(conn, lock, sender):
    with lock:
        row = conn.execute("SELECT 1 FROM muted WHERE dest_hash=?",
                           (sender,)).fetchone()
    return row is not None


def mute_user(conn, lock, user, reason="", by=None):
    with lock:
        conn.execute("INSERT OR REPLACE INTO muted "
                     "(dest_hash, reason, at, by) VALUES (?, ?, ?, ?)",
                     (user, (reason or "")[:200], time.time(), by))
        conn.commit()


def unmute_user(conn, lock, user):
    with lock:
        conn.execute("DELETE FROM muted WHERE dest_hash=?", (user,))
        conn.commit()

# ----------------------------------------------------------------------------------
# Roles and permissions
# ----------------------------------------------------------------------------------

def user_has_role_perm(conn, lock, user, bits):
    """The SQL half of sHades.has_role_perm: does any of the user's roles
    carry any of `bits`? The legacy MODERATORS-set check lives in sHades."""
    if user is None:
        return False
    with lock:
        row = conn.execute(
            "SELECT 1 FROM user_roles ur JOIN roles r ON r.role_id = ur.role_id "
            "WHERE ur.user_hash = ? AND (r.perms & ?) != 0 LIMIT 1",
            (user, bits)).fetchone()
    return row is not None


def effective_perms(conn, lock, user_hash, channel_id, base):
    """The union: base + each of the user's roles' perms + each role's
    per-channel overwrite."""
    if user_hash is None:
        return 0
    with lock:
        rows = conn.execute(
            "SELECT co.perms AS operms, r.perms AS rperms "
            "FROM user_roles ur JOIN roles r ON r.role_id = ur.role_id "
            "LEFT JOIN channel_overwrites co ON co.role_id = ur.role_id "
            "AND co.channel_id=? WHERE ur.user_hash=?",
            (channel_id, user_hash)).fetchall()
    perms = base
    for r in rows:
        perms |= (r["operms"] or 0) | (r["rperms"] or 0)
    return perms


def channel_base_perms(conn, lock, channel_id):
    """The @everyone (role_id=0) overwrite for one channel, or None."""
    with lock:
        row = conn.execute("SELECT perms FROM channel_overwrites "
                           "WHERE channel_id=? AND role_id=0",
                           (channel_id,)).fetchone()
    return row["perms"] if row else None


def ensure_role(conn, lock, name, perms, position=0, color=None):
    """Create a role if missing. Returns id."""
    with lock:
        row = conn.execute("SELECT role_id FROM roles WHERE name=? COLLATE NOCASE",
                           (name,)).fetchone()
        if row:
            return row["role_id"]
        cur = conn.execute("INSERT INTO roles (name, color, position, perms) "
                           "VALUES (?, ?, ?, ?)", (name, color, position, perms))
        conn.commit()
        return cur.lastrowid


def assign_role(conn, lock, user_hash, role_id):
    with lock:
        conn.execute("INSERT OR IGNORE INTO user_roles (user_hash, role_id) "
                     "VALUES (?, ?)", (user_hash, role_id))
        conn.commit()


def count_users(conn, lock):
    with lock:
        return conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"]

# ----------------------------------------------------------------------------------
# Users, receipts, message rows
# ----------------------------------------------------------------------------------

def user_row(conn, lock, author_hash):
    """One users row (username, profile_node) or None."""
    with lock:
        return conn.execute("SELECT username, profile_node FROM users "
                            "WHERE dest_hash=?", (author_hash,)).fetchone()


def get_username(conn, lock, author_hash):
    row = user_row(conn, lock, author_hash)
    return row["username"] if row else "user-" + author_hash[:6]


def receipt_last_id(conn, lock, cid, viewer):
    with lock:
        row = conn.execute("SELECT last_id FROM receipts "
                           "WHERE channel_id=? AND user_hash=?",
                           (cid, viewer)).fetchone()
    return row["last_id"] if row else 0


def unread_count(conn, lock, cid, last_id):
    with lock:
        row = conn.execute("SELECT COUNT(*) AS n FROM messages "
                           "WHERE channel_id=? AND id>?",
                           (cid, last_id)).fetchone()
    return row["n"]


def message_attachments(conn, lock, msg_id):
    with lock:
        return conn.execute("SELECT idx, name, mime, size, path FROM attachments "
                            "WHERE msg_id=? ORDER BY idx", (msg_id,)).fetchall()


def message_reactions(conn, lock, msg_id):
    with lock:
        return conn.execute("SELECT emoji, user_hash FROM reactions "
                            "WHERE msg_id=? ORDER BY ts", (msg_id,)).fetchall()


def get_user_by_username(conn, lock, username):
    """Return dest_hash for username, or None."""
    with lock:
        row = conn.execute("SELECT dest_hash FROM users "
                           "WHERE username=? COLLATE NOCASE", (username,)).fetchone()
    return row["dest_hash"] if row else None


def insert_mentions(conn, lock, msg_id, channel_id, author_hash, mentioned_hashes, ts):
    """Record mentions for a message. mentioned_hashes is a list of dest_hash."""
    if not mentioned_hashes:
        return
    with lock:
        for mh in mentioned_hashes:
            conn.execute(
                "INSERT INTO mentions (msg_id, channel_id, mentioned_hash, author_hash, ts) "
                "VALUES (?, ?, ?, ?, ?)",
                (msg_id, channel_id, mh, author_hash, ts))
        conn.commit()


def fetch_mentions(conn, lock, user_hash, limit=50, unread_only=False):
    """Return list of mention rows for user, newest first."""
    with lock:
        sql = ("SELECT m.id, m.msg_id, m.channel_id, m.author_hash, m.ts, m.read_at, "
               "msg.content, msg.author_hash AS msg_author "
               "FROM mentions m "
               "JOIN messages msg ON msg.msg_id = m.msg_id "
               "WHERE m.mentioned_hash = ?")
        params = [user_hash]
        if unread_only:
            sql += " AND m.read_at IS NULL"
        sql += " ORDER BY m.ts DESC LIMIT ?"
        params.append(limit)
        return conn.execute(sql, params).fetchall()


def mark_mentions_read(conn, lock, user_hash, mention_ids):
    """Mark specific mention IDs as read."""
    if not mention_ids:
        return
    with lock:
        placeholders = ",".join("?" for _ in mention_ids)
        conn.execute(
            f"UPDATE mentions SET read_at = ? WHERE mentioned_hash = ? AND id IN ({placeholders})",
            [time.time(), user_hash] + mention_ids)
        conn.commit()


def unread_mention_count(conn, lock, user_hash):
    """Count unread mentions for a user."""
    with lock:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM mentions "
            "WHERE mentioned_hash = ? AND read_at IS NULL", (user_hash,)).fetchone()
    return row["n"] if row else 0


# ----------------------------------------------------------------------------------
# Audit log, server config, guild joins
# ----------------------------------------------------------------------------------

def audit(conn, lock, actor, action, target=None, detail=None):
    """Append one audit row. Never raises — an audit failure must not break
    the action that was being audited."""
    try:
        with lock:
            conn.execute("INSERT INTO audit_log (ts, actor, action, target, detail) "
                         "VALUES (?, ?, ?, ?, ?)",
                         (time.time(), actor or "-", str(action)[:64],
                          (target or "")[:128], (detail or "")[:400]))
            conn.commit()
    except Exception as e:
        RNS.log("audit write failed: %s" % e, RNS.LOG_ERROR)


def config_get(conn, lock, key, default=None):
    with lock:
        row = conn.execute("SELECT value FROM server_config WHERE key=?",
                           (key,)).fetchone()
    return row["value"] if row else default


def config_set(conn, lock, key, value):
    with lock:
        conn.execute("INSERT INTO server_config (key, value) VALUES (?, ?) "
                     "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                     (key, str(value)))
        conn.commit()


# ---------------------------------------------------------------------------
# LLM harness turns (plan_ai.md stage 1): the durable transcript behind the
# AI chat, one row per completed turn, with an FTS5 index for search_history.
# The per-viewer JSON thread files stay the live state (draft + ordering);
# this table is the searchable record. A guild DB without FTS5 support (or a
# broken index) degrades to a LIKE substring route inside llm_turn_search.
# ---------------------------------------------------------------------------

def llm_turn_add(conn, lock, viewer, role, content, ts, sid=""):
    with lock:
        conn.execute("INSERT INTO llm_turns (viewer, role, content, ts, sid) "
                     "VALUES (?, ?, ?, ?, ?)",
                     (viewer, role, content, ts, sid or ""))
        conn.commit()


# ---------------------------------------------------------------------------
# LLM harness sessions: one member may have several conversations, each with
# its own thread, its own transcript slice and its own name. The active
# session is the one the chat page talks to.
# ---------------------------------------------------------------------------

DEFAULT_SESSION = "main"


def llm_session_ensure(conn, lock, viewer, sid=DEFAULT_SESSION, name=""):
    """Make sure a session row exists and return it. The default session
    ('main') is what a member has before they make any of their own."""
    with lock:
        row = conn.execute("SELECT viewer, sid, name, created, updated, active "
                           "FROM llm_sessions WHERE viewer=? AND sid=?",
                           (viewer, sid)).fetchone()
        if row is None:
            ts = time.time()
            conn.execute("INSERT INTO llm_sessions "
                         "(viewer, sid, name, created, updated, active) "
                         "VALUES (?, ?, ?, ?, ?, ?)",
                         (viewer, sid, name or sid, ts, ts,
                          1 if sid == DEFAULT_SESSION else 0))
            conn.commit()
            row = conn.execute("SELECT viewer, sid, name, created, updated, "
                               "active FROM llm_sessions WHERE viewer=? AND sid=?",
                               (viewer, sid)).fetchone()
        elif not row["name"] and name:
            conn.execute("UPDATE llm_sessions SET name=? WHERE viewer=? AND sid=?",
                         (name, viewer, sid))
            conn.commit()
        return dict(row)


def llm_session_list(conn, lock, viewer):
    """The member's sessions, newest activity first."""
    with lock:
        rows = conn.execute(
            "SELECT viewer, sid, name, created, updated, active "
            "FROM llm_sessions WHERE viewer=? ORDER BY updated DESC",
            (viewer,)).fetchall()
    return [dict(r) for r in rows]


def llm_session_active(conn, lock, viewer):
    """The member's active session id (the default session if none)."""
    with lock:
        row = conn.execute("SELECT sid FROM llm_sessions "
                           "WHERE viewer=? AND active=1 LIMIT 1",
                           (viewer,)).fetchone()
    if row is not None:
        return row["sid"]
    llm_session_ensure(conn, lock, viewer)
    return DEFAULT_SESSION


def llm_session_create(conn, lock, viewer, name=""):
    """Create a new session and make it the active one."""
    sid = secrets.token_hex(6)
    llm_session_ensure(conn, lock, viewer, sid, name or ("session " + sid[:4]))
    with lock:
        conn.execute("UPDATE llm_sessions SET active=0 WHERE viewer=?", (viewer,))
        conn.execute("UPDATE llm_sessions SET active=1, updated=? "
                     "WHERE viewer=? AND sid=?", (time.time(), viewer, sid))
        conn.commit()
    return sid


def llm_session_activate(conn, lock, viewer, sid):
    """Switch to an existing session. False when it is not this member's."""
    with lock:
        row = conn.execute("SELECT sid FROM llm_sessions WHERE viewer=? AND sid=?",
                           (viewer, sid)).fetchone()
        if row is None:
            return False
        conn.execute("UPDATE llm_sessions SET active=0 WHERE viewer=?", (viewer,))
        conn.execute("UPDATE llm_sessions SET active=1, updated=? "
                     "WHERE viewer=? AND sid=?", (time.time(), viewer, sid))
        conn.commit()
    return True


def llm_session_touch(conn, lock, viewer, sid):
    """Record activity on a session (its timestamp is the sort key)."""
    with lock:
        conn.execute("UPDATE llm_sessions SET updated=? WHERE viewer=? AND sid=?",
                     (time.time(), viewer, sid))
        conn.commit()


def llm_session_delete(conn, lock, viewer, sid):
    """Delete a session. The transcript stays: it is the durable record
    search_history recalls from, not the live thread."""
    with lock:
        cur = conn.execute("DELETE FROM llm_sessions WHERE viewer=? AND sid=?",
                           (viewer, sid))
        conn.commit()
        deleted = cur.rowcount > 0
    return deleted


def llm_session_turn_counts(conn, lock, viewer):
    """How many turns each session holds (for the sessions page)."""
    with lock:
        rows = conn.execute("SELECT sid, COUNT(*) AS n FROM llm_turns "
                            "WHERE viewer=? GROUP BY sid", (viewer,)).fetchall()
    return {r["sid"]: r["n"] for r in rows}


def _fts_match(query):
    """Sanitized FTS5 MATCH string for a raw user query: every word and
    balanced quoted phrase becomes a quoted term (no operator parsing, so
    nothing a viewer types can raise), terms are implicit-ANDed — the same
    'sanitize before matching' shape as Hermes' persistence/conversation/
    search.py, reduced to what one table needs."""
    words = re.findall(r'"[^"]*"|\w+', query or "")
    out = []
    for w in words:
        if w.startswith('"'):
            inner = w[1:-1].strip()
            if inner:
                out.append('"%s"' % inner.replace('"', " "))
        elif w:
            out.append('"%s"' % w)
    return " ".join(out)


def llm_turn_search(conn, lock, viewer, query, limit=5):
    """Full-text search over ONE viewer's past turns (privacy: the tool
    scope is the caller's own transcript; guild-wide search is admin work,
    not a chat tool). Returns [{role, content, ts, snippet}], newest first.
    Blank queries match nothing; an FTS5 failure falls back to a LIKE scan."""
    match = _fts_match(query)
    if not match:
        return []
    with lock:
        try:
            rows = conn.execute(
                "SELECT t.role AS role, t.content AS content, t.ts AS ts, "
                "snippet(llm_turns_fts, 0, '>>>', '<<<', ' ', 10) AS snippet "
                "FROM llm_turns_fts JOIN llm_turns t ON t.id = llm_turns_fts.rowid "
                "WHERE llm_turns_fts MATCH ? AND t.viewer = ? "
                "ORDER BY t.id DESC LIMIT ?",
                (match, viewer, limit)).fetchall()
        except sqlite3.OperationalError:
            # degraded route: a whole-word probe would miss too much, so
            # substring the first quoted term like upstream's fallback
            first = match.strip('"')
            rows = conn.execute(
                "SELECT role, content, ts, content AS snippet "
                "FROM llm_turns WHERE viewer = ? AND content LIKE ? "
                "ORDER BY id DESC LIMIT ?",
                (viewer, "%" + first + "%", limit)).fetchall()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------------------
# LLM provider profiles (plan_ai.md §4, stage 1): declarative endpoint
# definitions in the shape of Hermes' ProviderProfile, reduced to what the
# hub proxies: base URL, models URL (default {base_url}/models), auth type
# (api_key | none), optional token, default model, and which profile is
# active. Exactly one profile is active at a time; no active profile means
# the legacy llm_* server_config keys still drive the endpoint.
# ---------------------------------------------------------------------------

def llm_provider_add(conn, lock, name, base_url, models_url, auth_type,
                     api_key, model):
    with lock:
        conn.execute(
            "INSERT INTO llm_providers (name, base_url, models_url, "
            "auth_type, api_key, model) VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(name) DO UPDATE SET base_url=excluded.base_url, "
            "models_url=excluded.models_url, auth_type=excluded.auth_type, "
            "api_key=excluded.api_key, model=excluded.model",
            (name, base_url, models_url, auth_type, api_key, model))
        conn.commit()


def llm_provider_get(conn, lock, name):
    with lock:
        row = conn.execute("SELECT * FROM llm_providers WHERE name=?",
                           (name,)).fetchone()
    return dict(row) if row else None


def llm_provider_delete(conn, lock, name):
    with lock:
        conn.execute("DELETE FROM llm_providers WHERE name=?", (name,))
        conn.commit()


def llm_provider_set_active(conn, lock, name):
    with lock:
        conn.execute("UPDATE llm_providers SET active=0")
        conn.execute("UPDATE llm_providers SET active=1 WHERE name=?", (name,))
        conn.commit()


def llm_provider_active(conn, lock):
    with lock:
        row = conn.execute(
            "SELECT * FROM llm_providers WHERE active=1 "
            "ORDER BY name LIMIT 1").fetchone()
    return dict(row) if row else None


def llm_provider_list(conn, lock):
    """All profiles; the token itself never leaves the store, only its
    length (the admin page renders set/none)."""
    with lock:
        rows = conn.execute(
            "SELECT name, base_url, models_url, auth_type, model, active, "
            "length(api_key) AS key_len FROM llm_providers "
            "ORDER BY active DESC, name").fetchall()
    return [dict(r) for r in rows]


def config_all(conn, lock):
    with lock:
        rows = conn.execute("SELECT key, value FROM server_config").fetchall()
    return {r["key"]: r["value"] for r in rows}


def has_joined(conn, lock, user_hash):
    """True if this user already joined with a code or registered a
    username (so turning the join gate on never locks existing members
    out)."""
    if not user_hash:
        return False
    with lock:
        if conn.execute("SELECT 1 FROM guild_joins WHERE user_hash=?",
                        (user_hash,)).fetchone():
            return True
        row = conn.execute("SELECT username FROM users WHERE dest_hash=?",
                           (user_hash,)).fetchone()
    return bool(row and row["username"])

# ----------------------------------------------------------------------------------
# Channel transactions and blobs
# ----------------------------------------------------------------------------------

def create_channel(conn, lock, cid, name, kind, manifest_json, created):
    """Insert a channel + its revision counter if it does not exist.
    Returns (cid, None) or (None, error)."""
    with lock:
        if conn.execute("SELECT 1 FROM channels WHERE id=? OR (name=? COLLATE NOCASE)",
                        (cid, name)).fetchone():
            return None, "channel exists"
        # explicit ordering: new channels sink to the end of the drag list
        nxt = (conn.execute("SELECT COALESCE(MAX(position), 0) + 1 AS nxt "
                            "FROM channels").fetchone()["nxt"])
        conn.execute("INSERT INTO channels (id, name, created, kind, manifest, position) "
                     "VALUES (?, ?, ?, ?, ?, ?)",
                     (cid, name, created, kind, manifest_json, nxt))
        conn.execute("INSERT OR IGNORE INTO channel_state (channel_id, seq) VALUES (?, 0)", (cid,))
        conn.commit()
    return cid, None


def delete_channel_data(conn, lock, cid):
    """Look the channel up, refuse the last one, and cascade-delete its
    rows (messages, attachments, reactions, receipts, members, state).
    Returns (error_or_None, name_or_None)."""
    with lock:
        row = conn.execute("SELECT id, name FROM channels WHERE id=?", (cid,)).fetchone()
        if not row:
            return "unknown channel", None
        n = conn.execute("SELECT COUNT(*) AS n FROM channels").fetchone()["n"]
        if n <= 1:
            return "cannot delete the last channel", None
        name = row["name"]
        msg_ids = "SELECT msg_id FROM messages WHERE channel_id=?"
        conn.execute("DELETE FROM attachments WHERE msg_id IN (%s)" % msg_ids, (cid,))
        conn.execute("DELETE FROM reactions WHERE msg_id IN (%s)" % msg_ids, (cid,))
        conn.execute("DELETE FROM messages WHERE channel_id=?", (cid,))
        conn.execute("DELETE FROM receipts WHERE channel_id=?", (cid,))
        conn.execute("DELETE FROM members WHERE channel_id=?", (cid,))
        conn.execute("DELETE FROM channel_state WHERE channel_id=?", (cid,))
        conn.execute("DELETE FROM channels WHERE id=?", (cid,))
        conn.commit()
    return None, name


def record_blob(conn, lock, digest, name, mime, size, fname, by):
    """Insert one blobs metadata row (the database carries metadata only,
    never bytes)."""
    with lock:
        conn.execute("INSERT OR IGNORE INTO blobs (id, name, mime, size, path, ts, by) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (digest, name, mime, size, fname, time.time(), by))
        conn.commit()

# ----------------------------------------------------------------------------------
# H1 — message reads (channels, messages, users, roles, audit)
# ----------------------------------------------------------------------------------

def channel_row(conn, lock, cid):
    """One channels row (all columns) or None."""
    with lock:
        return conn.execute("SELECT * FROM channels WHERE id=?", (cid,)).fetchone()


def channel_exists(conn, lock, cid):
    with lock:
        return conn.execute("SELECT 1 FROM channels WHERE id=?",
                            (cid,)).fetchone() is not None


def list_channel_names(conn, lock):
    with lock:
        return conn.execute("SELECT id, name FROM channels ORDER BY name ASC").fetchall()


def list_channel_ids(conn, lock):
    with lock:
        return conn.execute("SELECT id FROM channels").fetchall()


def list_channels(conn, lock):
    """All channels with their stream seq, as plain dicts, ordered for
    the drag list. The seq is read under the same lock as the rows."""
    with lock:
        rows = conn.execute("SELECT id, name, kind, created, topic, position FROM channels "
                            "ORDER BY position ASC, name ASC").fetchall()
        return [{"id": r["id"], "name": r["name"], "kind": r["kind"],
                 "created": r["created"], "topic": r["topic"],
                 "position": r["position"], "seq": get_seq(conn, r["id"])}
                for r in rows]


def channel_members(conn, lock, cid):
    with lock:
        return conn.execute(
            "SELECT m.member_hash, m.last_post, u.username FROM members m "
            "LEFT JOIN users u ON u.dest_hash = m.member_hash "
            "WHERE m.channel_id=? ORDER BY m.last_post DESC LIMIT 100", (cid,)).fetchall()


def list_banned(conn, lock):
    with lock:
        return conn.execute(
            "SELECT b.dest_hash, b.reason, b.at, u.username FROM banned b "
            "LEFT JOIN users u ON u.dest_hash = b.dest_hash ORDER BY b.at DESC").fetchall()


def channel_messages(conn, lock, cid, before, limit):
    """Newest-first page of a channel's messages. `before` is an integer
    message id (or None for the latest page)."""
    with lock:
        if before is not None:
            return conn.execute(
                "SELECT * FROM messages WHERE channel_id=? AND id<? "
                "ORDER BY id DESC LIMIT ?", (cid, before, limit)).fetchall()
        return conn.execute(
            "SELECT * FROM messages WHERE channel_id=? "
            "ORDER BY id DESC LIMIT ?", (cid, limit)).fetchall()


def count_messages_before(conn, lock, cid, oldest):
    with lock:
        row = conn.execute("SELECT COUNT(*) AS n FROM messages WHERE channel_id=? AND id<?",
                           (cid, oldest)).fetchone()
    return row["n"]


def message_by_msg_id(conn, lock, msg_id):
    """One full messages row by its msg_id hash, or None."""
    with lock:
        return conn.execute("SELECT * FROM messages WHERE msg_id=?", (msg_id,)).fetchone()


def latest_message_stamp(conn, lock, cid):
    """The newest message's id and latest edit/delete timestamp, or None."""
    with lock:
        return conn.execute("SELECT msg_id, "
                            "max(coalesce(edited_at,0), coalesce(deleted_at,0)) AS mt "
                            "FROM messages WHERE channel_id=? ORDER BY id DESC LIMIT 1",
                            (cid,)).fetchone()


def fetch_messages(conn, lock, cid, since_id, since_ts, before, limit_raw):
    """The /api/messages delta block, verbatim: channel check, seq, then
    the before / since_id / default branch plus the since_ts updates.
    Returns (seq, new_rows, upd_rows), or None for an unknown channel."""
    with lock:
        if not conn.execute("SELECT 1 FROM channels WHERE id=?", (cid,)).fetchone():
            return None
        seq = get_seq(conn, cid)
        limit = min(int(limit_raw), 200)
        if before:
            brow = conn.execute("SELECT id FROM messages WHERE msg_id=?", (before,)).fetchone()
            new_rows = conn.execute(
                "SELECT * FROM messages WHERE channel_id=? AND id<? ORDER BY id DESC LIMIT ?",
                (cid, brow["id"] if brow else 0, limit)).fetchall()
            new_rows = list(reversed(new_rows))
        elif isinstance(since_id, int):
            new_rows = conn.execute(
                "SELECT * FROM messages WHERE channel_id=? AND id>? ORDER BY id ASC LIMIT ?",
                (cid, since_id, limit)).fetchall()
        elif isinstance(since_id, str) and since_id:
            # since_id is a msg_id hash string, not the integer PK. Resolve it
            # first so delta polling returns rows after the last seen message.
            bound = conn.execute(
                "SELECT id FROM messages WHERE msg_id=? AND channel_id=?",
                (since_id, cid)).fetchone()
            if bound:
                new_rows = conn.execute(
                    "SELECT * FROM messages WHERE channel_id=? AND id>? ORDER BY id ASC LIMIT ?",
                    (cid, bound["id"], limit)).fetchall()
            else:
                new_rows = []
        else:
            new_rows = conn.execute(
                "SELECT * FROM messages WHERE channel_id=? ORDER BY id DESC LIMIT ?",
                (cid, limit)).fetchall()
            new_rows = list(reversed(new_rows))
        upd_rows = []
        if isinstance(since_ts, (int, float)) and since_ts > 0:
            id_bound = since_id if isinstance(since_id, int) else None
            if id_bound is not None:
                upd_rows = conn.execute(
                    "SELECT * FROM messages WHERE channel_id=? AND id<=? AND "
                    "(coalesce(edited_at,0) > ? OR coalesce(deleted_at,0) > ?) "
                    "ORDER BY id ASC LIMIT ?",
                    (cid, id_bound, since_ts, since_ts, limit)).fetchall()
            else:
                upd_rows = conn.execute(
                    "SELECT * FROM messages WHERE channel_id=? AND "
                    "(coalesce(edited_at,0) > ? OR coalesce(deleted_at,0) > ?) "
                    "ORDER BY id ASC LIMIT ?",
                    (cid, since_ts, since_ts, limit)).fetchall()
    return seq, new_rows, upd_rows


def user_avatar_path(conn, lock, uh):
    with lock:
        return conn.execute("SELECT avatar_path FROM users WHERE dest_hash=?",
                            (uh,)).fetchone()


def user_by_username(conn, lock, token):
    with lock:
        return conn.execute("SELECT dest_hash FROM users WHERE username=? COLLATE NOCASE",
                            (token,)).fetchone()


def search_messages(conn, lock, sql, args):
    """Run a caller-built, parameterized search query (the LIKE pattern
    and channel filter are assembled by the handler)."""
    with lock:
        return conn.execute(sql, args).fetchall()


def user_roles(conn, lock, viewer):
    with lock:
        return conn.execute(
            "SELECT r.role_id, r.name, r.perms, r.color FROM user_roles ur "
            "JOIN roles r ON r.role_id = ur.role_id WHERE ur.user_hash=? "
            "ORDER BY r.position DESC", (viewer,)).fetchall()


def list_audit(conn, lock, limit):
    with lock:
        return conn.execute("SELECT ts, actor, action, target, detail FROM "
                            "audit_log ORDER BY id DESC LIMIT ?",
                            (limit,)).fetchall()


def public_moderation_log(conn, lock, actions, limit):
    with lock:
        return conn.execute(
            "SELECT ts, actor, action, target FROM audit_log WHERE action IN "
            "(%s) ORDER BY id DESC LIMIT ?" % ",".join("?" for _ in actions),
            (*actions, limit)).fetchall()


# ---- review records (plan_governance.md M1: signed portable records) ------
# A review case is NOT a chat message: it is a private record whose
# history is a hash chain. Every event names its actor and carries the
# digest of the event before it, so a rewritten history is detectable
# (store.review_case_verify) and the record stays portable (the chain
# is plain JSON-ready rows). The tables below are the CURRENT projection;
# review_events is the history.

REVIEW_MAX_EVENTS = 512
REVIEW_MAX_EVIDENCE = 64
REVIEW_MAX_ASSESSMENTS = 64
REVIEW_MAX_STATEMENTS = 64
REVIEW_VERDICTS = ("uphold", "reject", "escalate", "abstain")


def record_event_hash(scope, seq, ts, etype, actor, payload, prev_hash):
    """The chain digest primitive: the record's scope, the position in
    the chain, the time, the type, the actor, the payload and the
    previous event's digest. A changed event breaks every later digest,
    so a rewritten history is visible. Every portable record in the hub
    (review cases, charters) is built on this one function."""
    return hashlib.sha256(
        governance_keys.canonical_event_bytes(scope, seq, ts, etype, actor,
                                              payload, prev_hash)).hexdigest()


def chain_verify(scope, rows, seq_key="seq"):
    """(ok, broken_position) for a chain of events. broken_position is -1
    when the chain is intact; otherwise the first event whose digest
    does not follow from its predecessor. seq_key names the column that
    holds the event's position in the chain ("seq" for review events,
    "version" for charter versions)."""
    prev = ""
    for r in rows:
        if (r["prev_hash"] or "") != prev:
            return (False, r[seq_key])
        expect = record_event_hash(scope, r[seq_key], r["ts"], r["type"],
                                   r["actor"], r["payload"], prev)
        if expect != r["event_hash"]:
            return (False, r[seq_key])
        prev = r["event_hash"]
    return (True, -1)


def review_event_hash(case_id, seq, ts, etype, actor, payload, prev_hash):
    """The review-scoped name of the chain primitive."""
    return record_event_hash(case_id, seq, ts, etype, actor, payload,
                             prev_hash)


def review_case_create(conn, lock, case_id, title, summary, subject_hash,
                       opened_by, community=""):
    """Create a case row. False if the id is already taken."""
    with lock:
        row = conn.execute("SELECT case_id FROM review_cases WHERE case_id=?",
                           (case_id,)).fetchone()
        if row is not None:
            return False
        conn.execute(
            "INSERT INTO review_cases (case_id, title, summary, subject_hash,"
            " opened_by, opened_at, status, community, head_hash)"
            " VALUES (?, ?, ?, ?, ?, ?, 'open', ?, '')",
            (case_id, title, summary, subject_hash, opened_by, time.time(),
             community or ""))
        conn.commit()
    return True


def review_case_append_event(conn, lock, case_id, etype, actor, payload):
    """Append one hash-chained event. Returns (seq, event_hash), or None
    when the case does not exist or its chain is full."""
    with lock:
        row = conn.execute("SELECT head_hash FROM review_cases WHERE case_id=?",
                           (case_id,)).fetchone()
        if row is None:
            return None
        seq = conn.execute("SELECT COUNT(*) c FROM review_events WHERE case_id=?",
                           (case_id,)).fetchone()["c"]
        if seq >= REVIEW_MAX_EVENTS:
            return None
        prev = row["head_hash"] or ""
        ts = time.time()
        ph = review_event_hash(case_id, seq, ts, etype, actor, payload, prev)
        conn.execute(
            "INSERT INTO review_events (case_id, seq, ts, type, actor, payload,"
            " prev_hash, event_hash) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (case_id, seq, ts, etype, actor, payload, prev, ph))
        conn.execute("UPDATE review_cases SET head_hash=? WHERE case_id=?",
                     (ph, case_id))
        conn.commit()
    return (seq, ph)


def review_evidence_add(conn, lock, case_id, idx, kind, submitted_by, body,
                        digest):
    with lock:
        conn.execute(
            "INSERT OR REPLACE INTO review_evidence (case_id, idx, kind,"
            " submitted_by, ts, body, digest) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (case_id, idx, kind, submitted_by, time.time(), body, digest))
        conn.commit()


def review_assessment_set(conn, lock, case_id, reviewer, verdict, rationale,
                          event_hash):
    """One reviewer's CURRENT assessment. A revised assessment replaces
    this projection; the chain keeps both events, so dissent and its
    history are preserved."""
    with lock:
        conn.execute(
            "INSERT OR REPLACE INTO review_assessments (case_id, reviewer,"
            " verdict, rationale, ts, event_hash) VALUES (?, ?, ?, ?, ?, ?)",
            (case_id, reviewer, verdict, rationale, time.time(), event_hash))
        conn.commit()


def review_statement_set(conn, lock, case_id, participant, body, event_hash):
    with lock:
        conn.execute(
            "INSERT OR REPLACE INTO review_statements (case_id, participant,"
            " body, ts, event_hash) VALUES (?, ?, ?, ?, ?)",
            (case_id, participant, body, time.time(), event_hash))
        conn.commit()


def review_case_row(conn, lock, case_id):
    with lock:
        return conn.execute("SELECT * FROM review_cases WHERE case_id=?",
                            (case_id,)).fetchone()


def review_case_head(conn, lock, case_id):
    with lock:
        row = conn.execute("SELECT head_hash FROM review_cases WHERE case_id=?",
                           (case_id,)).fetchone()
        return (row["head_hash"] if row is not None else None)


def review_case_status_set(conn, lock, case_id, status):
    with lock:
        conn.execute("UPDATE review_cases SET status=? WHERE case_id=?",
                     (status, case_id))
        conn.commit()


def review_case_events(conn, lock, case_id, limit):
    with lock:
        return conn.execute(
            "SELECT seq, ts, type, actor, payload, prev_hash, event_hash FROM"
            " review_events WHERE case_id=? ORDER BY seq LIMIT ?",
            (case_id, limit)).fetchall()


def review_case_evidence(conn, lock, case_id):
    with lock:
        return conn.execute(
            "SELECT idx, kind, submitted_by, ts, body, digest FROM"
            " review_evidence WHERE case_id=? ORDER BY idx", (case_id,)).fetchall()


def review_case_assessments(conn, lock, case_id):
    with lock:
        return conn.execute(
            "SELECT reviewer, verdict, rationale, ts, event_hash FROM"
            " review_assessments WHERE case_id=? ORDER BY ts",
            (case_id,)).fetchall()


def review_case_statements(conn, lock, case_id):
    with lock:
        return conn.execute(
            "SELECT participant, body, ts, event_hash FROM review_statements"
            " WHERE case_id=? ORDER BY ts", (case_id,)).fetchall()


def review_case_list(conn, lock, limit, status=None):
    """The cases, newest first. subject_hash is part of the row because
    the caller's party check reads it (the API layer decides what the
    viewer may see)."""
    with lock:
        if status:
            return conn.execute(
                "SELECT case_id, title, subject_hash, status, opened_by,"
                " opened_at, community, source_community FROM review_cases"
                " WHERE status=? ORDER BY opened_at DESC LIMIT ?",
                (status, limit)).fetchall()
        return conn.execute(
            "SELECT case_id, title, subject_hash, status, opened_by,"
            " opened_at, community, source_community FROM review_cases"
            " ORDER BY opened_at DESC LIMIT ?", (limit,)).fetchall()


def review_case_import(conn, lock, case_id, case_fields, events, head,
                       publisher, source_community="", community=""):
    """Import a portable casebook.

    The imported events are stored VERBATIM — their digests are the
    source community's, not this hub's — so the record stays verifiable
    against the publisher's chain and the local copy can be checked
    against it later.

    Returns (status, detail). status is one of:
      "created"   the case was new here; the chain was inserted as-is;
      "extended"  the local chain was a strict prefix; the tail was added;
      "duplicate" the local chain already reaches the same head;
      "ahead"     the local chain is longer than the imported one;
      "conflict"  the chains diverge — NOTHING is written, and the
                  caller reports both heads (MODERATION.md §6.3: a
                  conflicting history is shown, never silently merged).
    detail carries the heads, the lengths and the divergence point.
    """
    with lock:
        row = conn.execute("SELECT * FROM review_cases WHERE case_id=?",
                           (case_id,)).fetchone()
        local = conn.execute(
            "SELECT seq, ts, type, actor, payload, prev_hash, event_hash FROM"
            " review_events WHERE case_id=? ORDER BY seq", (case_id,)).fetchall()
        overlap = min(len(local), len(events))
        div = -1
        for i in range(overlap):
            l, r = local[i], events[i]
            if (l["seq"] != r["seq"] or l["type"] != r["type"]
                    or l["actor"] != r["actor"] or l["payload"] != r["payload"]
                    or (l["prev_hash"] or "") != (r["prev_hash"] or "")
                    or l["event_hash"] != r["event_hash"]):
                div = i
                break
        detail = {"local_head": (row["head_hash"] if row is not None else ""),
                  "remote_head": head or "",
                  "local_events": len(local), "remote_events": len(events),
                  "diverged_at": div}
        if div != -1:
            return ("conflict", detail)
        if row is None:
            conn.execute(
                "INSERT INTO review_cases (case_id, title, summary,"
                " subject_hash, opened_by, opened_at, status, community,"
                " head_hash, source_community, publisher, imported_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (case_id, case_fields.get("title") or "",
                 case_fields.get("summary") or "",
                 case_fields.get("subject") or "",
                 case_fields.get("opened_by") or "", time.time(),
                 case_fields.get("status") or "closed",
                 community or source_community or "", head or "",
                 source_community or "", publisher or "", time.time()))
            for e in events:
                conn.execute(
                    "INSERT INTO review_events (case_id, seq, ts, type, actor,"
                    " payload, prev_hash, event_hash)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (case_id, e["seq"], e["ts"], e["type"], e["actor"],
                     e["payload"], e["prev_hash"], e["event_hash"]))
            conn.commit()
            return ("created", detail)
        if len(local) >= len(events):
            if (row["head_hash"] or "") == (head or ""):
                return ("duplicate", detail)
            return ("ahead", detail)
        for e in events[len(local):]:
            conn.execute(
                "INSERT INTO review_events (case_id, seq, ts, type, actor,"
                " payload, prev_hash, event_hash)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (case_id, e["seq"], e["ts"], e["type"], e["actor"],
                 e["payload"], e["prev_hash"], e["event_hash"]))
        conn.execute("UPDATE review_cases SET head_hash=? WHERE case_id=?",
                     (head or "", case_id))
        conn.commit()
        return ("extended", detail)


# ---- attributed automation (plan_governance.md M11) ------------------------
# Automation may ASSIST a review; it never decides one. Its suggestions
# live in their own table — never in the assessments table — and every
# automated action is recorded with the automation's identity and the
# grant it acted under (MODERATION.md §12, §4.4; SECURITY.md §16).

REVIEW_MAX_SUGGESTIONS = 64


def review_suggestion_add(conn, lock, suggestion_id, case_id, automation_hash,
                          automation_name, grant_fingerprint, capability,
                          kind, body):
    """Record one automation's suggestion. It is an INPUT to a human
    review, never a verdict: it lives apart from the assessments."""
    with lock:
        row = conn.execute("SELECT suggestion_id FROM review_suggestions"
                           " WHERE suggestion_id=?", (suggestion_id,)).fetchone()
        if row is not None:
            return None
        ts = time.time()
        conn.execute(
            "INSERT INTO review_suggestions (suggestion_id, case_id,"
            " automation_hash, automation_name, grant_fingerprint, capability,"
            " kind, body, created_at, state, head_hash)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', '')",
            (suggestion_id, case_id, automation_hash, automation_name,
             grant_fingerprint, capability, kind, body, ts))
        payload = json.dumps({"case": case_id, "kind": kind,
                              "capability": capability,
                              "grant": grant_fingerprint}, sort_keys=True)
        ph = record_event_hash(suggestion_id, 0, ts, "suggestion.added",
                               automation_hash, payload, "")
        conn.execute(
            "INSERT INTO review_suggestion_events (suggestion_id, seq, ts,"
            " type, actor, payload, prev_hash, event_hash)"
            " VALUES (?, 0, ?, ?, ?, ?, '', ?)",
            (suggestion_id, ts, "suggestion.added", automation_hash, payload,
             ph))
        conn.execute("UPDATE review_suggestions SET head_hash=? WHERE"
                     " suggestion_id=?", (ph, suggestion_id))
        conn.commit()
    return (0, ph)


def review_suggestions_for(conn, lock, case_id, limit):
    with lock:
        return conn.execute(
            "SELECT * FROM review_suggestions WHERE case_id=? AND"
            " state='active' ORDER BY created_at LIMIT ?",
            (case_id, limit)).fetchall()


def review_suggestion_count(conn, lock, case_id):
    with lock:
        return conn.execute("SELECT COUNT(*) c FROM review_suggestions"
                            " WHERE case_id=? AND state='active'",
                            (case_id,)).fetchone()["c"]


def automation_action_record(conn, lock, action_id, automation_hash,
                             grant_fingerprint, capability, kind, target,
                             detail=""):
    """The attribution log: what the automation did, under which grant."""
    with lock:
        conn.execute(
            "INSERT OR REPLACE INTO automation_actions (action_id, ts,"
            " automation_hash, grant_fingerprint, capability, kind, target,"
            " detail) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (action_id, time.time(), automation_hash, grant_fingerprint,
             capability, kind, target or "", (detail or "")[:400]))
        conn.commit()


def automation_actions_for(conn, lock, case_id, limit):
    with lock:
        return conn.execute(
            "SELECT ts, automation_hash, grant_fingerprint, capability, kind,"
            " target FROM automation_actions WHERE target=? ORDER BY ts"
            " LIMIT ?", (case_id, limit)).fetchall()


# ---- defensive exclusion (plan_governance.md M8) ---------------------------
# TWO different things, kept apart (MODERATION.md §8.1-8.4, §15):
#   - APPLICATION exclusion: the community's decision about a
#     participant's participation here (the ban/mute tables);
#   - TRANSPORT exclusion: THIS OPERATOR's decision about traffic at its
#     own infrastructure — an operator statement, never a community
#     decision, and never produced automatically from a ban.
# The tables are separate on purpose, and the hub exposes no path that
# converts one into the other.

TRANSPORT_EXCLUSION_MAX = 256


def transport_exclusion_issue(conn, lock, exclusion_id, peer_hash, scope,
                              reason, issued_by, signature="", signer_key="",
                              signer_public_key=""):
    """Record an OPERATOR's transport-level exclusion."""
    with lock:
        row = conn.execute("SELECT exclusion_id FROM transport_exclusions"
                           " WHERE exclusion_id=?", (exclusion_id,)).fetchone()
        if row is not None:
            return None
        ts = time.time()
        conn.execute(
            "INSERT INTO transport_exclusions (exclusion_id, peer_hash,"
            " scope, reason, issued_at, issued_by, state, signature,"
            " signer_key, signer_public_key, head_hash)"
            " VALUES (?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, '')",
            (exclusion_id, peer_hash, scope, reason, ts, issued_by,
             signature or "", signer_key or "", signer_public_key or ""))
        payload = json.dumps({"peer": peer_hash, "scope": scope,
                              "reason": reason}, sort_keys=True)
        ph = record_event_hash(exclusion_id, 0, ts, "transport.excluded",
                               issued_by, payload, "")
        conn.execute(
            "INSERT INTO transport_exclusion_events (exclusion_id, seq, ts,"
            " type, actor, payload, prev_hash, event_hash)"
            " VALUES (?, 0, ?, ?, ?, ?, '', ?)",
            (exclusion_id, ts, "transport.excluded", issued_by, payload, ph))
        conn.execute("UPDATE transport_exclusions SET head_hash=? WHERE"
                     " exclusion_id=?", (ph, exclusion_id))
        conn.commit()
    return (0, ph)


def transport_exclusion_revoke(conn, lock, exclusion_id, actor, reason=""):
    """Withdraw an operator's transport exclusion — it is the operator's
    own decision to undo, and the withdrawal is in its history."""
    with lock:
        row = conn.execute("SELECT state FROM transport_exclusions WHERE"
                           " exclusion_id=?", (exclusion_id,)).fetchone()
        if row is None or row["state"] != "active":
            return None
        ts = time.time()
        seq = conn.execute("SELECT COUNT(*) c FROM transport_exclusion_events"
                           " WHERE exclusion_id=?",
                           (exclusion_id,)).fetchone()["c"]
        prev = conn.execute("SELECT head_hash FROM transport_exclusions WHERE"
                            " exclusion_id=?",
                            (exclusion_id,)).fetchone()["head_hash"]
        payload = json.dumps({"reason": reason or ""}, sort_keys=True)
        ph = record_event_hash(exclusion_id, seq, ts, "transport.revoked",
                               actor, payload, prev or "")
        conn.execute(
            "INSERT INTO transport_exclusion_events (exclusion_id, seq, ts,"
            " type, actor, payload, prev_hash, event_hash)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (exclusion_id, seq, ts, "transport.revoked", actor, payload,
             prev or "", ph))
        conn.execute(
            "UPDATE transport_exclusions SET state='revoked', revoked_at=?,"
            " revoked_by=?, head_hash=? WHERE exclusion_id=?",
            (ts, actor, ph, exclusion_id))
        conn.commit()
    return (seq, ph)


def transport_exclusion_row(conn, lock, exclusion_id):
    with lock:
        return conn.execute("SELECT * FROM transport_exclusions WHERE"
                            " exclusion_id=?", (exclusion_id,)).fetchone()


def transport_exclusion_events(conn, lock, exclusion_id):
    with lock:
        return conn.execute(
            "SELECT seq, ts, type, actor, payload, prev_hash, event_hash FROM"
            " transport_exclusion_events WHERE exclusion_id=? ORDER BY seq",
            (exclusion_id,)).fetchall()


def transport_exclusion_verify(conn, lock, exclusion_id):
    with lock:
        rows = transport_exclusion_events(conn, lock, exclusion_id)
        if not rows:
            return (True, -1)
        ok, broken = chain_verify(exclusion_id, rows)
        if not ok:
            return (False, broken)
        head = conn.execute("SELECT head_hash FROM transport_exclusions WHERE"
                            " exclusion_id=?",
                            (exclusion_id,)).fetchone()
        if head is not None and (head["head_hash"] or "") != rows[-1]["event_hash"]:
            return (False, len(rows))
    return (True, -1)


def transport_exclusion_list(conn, lock, limit, state=None):
    with lock:
        if state:
            return conn.execute(
                "SELECT * FROM transport_exclusions WHERE state=?"
                " ORDER BY issued_at DESC LIMIT ?", (state, limit)).fetchall()
        return conn.execute(
            "SELECT * FROM transport_exclusions ORDER BY issued_at DESC"
            " LIMIT ?", (limit,)).fetchall()


def transport_exclusion_count(conn, lock):
    with lock:
        return conn.execute("SELECT COUNT(*) c FROM transport_exclusions"
                            " WHERE state='active'").fetchone()["c"]


# ---- trust constellations (plan_governance.md M7) ---------------------------
# Trust is a set of CLAIMS, each from a named source, each verifiable —
# never a universal score (MODERATION.md §7.1, §7.4). The community's
# POLICY decides what a claim means: which kinds it recognizes, which
# sources it accepts, and what each claim grants. Withdrawal is a fact
# in the claim's own history, not a deletion.

TRUST_MAX_CLAIMS = 512
TRUST_MAX_RULES = 32
TRUST_MAX_STATEMENT = 1000


def trust_claim_issue(conn, lock, claim_id, subject_hash, source_hash,
                      source_community, kind, statement, signature="",
                      signer_key="", signer_public_key=""):
    """Record one trust claim. The claim's history is a chain, like every
    other portable record."""
    with lock:
        row = conn.execute("SELECT claim_id FROM trust_claims WHERE"
                           " claim_id=?", (claim_id,)).fetchone()
        if row is not None:
            return None
        ts = time.time()
        conn.execute(
            "INSERT INTO trust_claims (claim_id, subject_hash, source_hash,"
            " source_community, kind, statement, issued_at, state,"
            " signature, signer_key, signer_public_key, head_hash)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, '')",
            (claim_id, subject_hash, source_hash, source_community or "",
             kind, statement, ts, signature or "", signer_key or "",
             signer_public_key or ""))
        payload = json.dumps({"subject": subject_hash, "kind": kind,
                              "source": source_hash,
                              "source_community": source_community or ""},
                             sort_keys=True)
        ph = record_event_hash(claim_id, 0, ts, "claim.issued", source_hash,
                               payload, "")
        conn.execute(
            "INSERT INTO trust_events (claim_id, seq, ts, type, actor,"
            " payload, prev_hash, event_hash) VALUES (?, 0, ?, ?, ?, ?, '', ?)",
            (claim_id, ts, "claim.issued", source_hash, payload, ph))
        conn.execute("UPDATE trust_claims SET head_hash=? WHERE claim_id=?",
                     (ph, claim_id))
        conn.commit()
    return (0, ph)


def trust_claim_withdraw(conn, lock, claim_id, actor, reason=""):
    """Withdraw a claim: it stops counting at once, and the withdrawal is
    an event in the claim's history."""
    with lock:
        row = conn.execute("SELECT state FROM trust_claims WHERE claim_id=?",
                           (claim_id,)).fetchone()
        if row is None or row["state"] != "active":
            return None
        ts = time.time()
        seq = conn.execute("SELECT COUNT(*) c FROM trust_events"
                           " WHERE claim_id=?", (claim_id,)).fetchone()["c"]
        prev = conn.execute("SELECT head_hash FROM trust_claims WHERE"
                            " claim_id=?", (claim_id,)).fetchone()["head_hash"]
        payload = json.dumps({"reason": reason or ""}, sort_keys=True)
        ph = record_event_hash(claim_id, seq, ts, "claim.withdrawn", actor,
                               payload, prev or "")
        conn.execute(
            "INSERT INTO trust_events (claim_id, seq, ts, type, actor,"
            " payload, prev_hash, event_hash) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (claim_id, seq, ts, "claim.withdrawn", actor, payload,
             prev or "", ph))
        conn.execute(
            "UPDATE trust_claims SET state='withdrawn', withdrawn_at=?,"
            " withdrawn_by=?, head_hash=? WHERE claim_id=?",
            (ts, actor, ph, claim_id))
        conn.commit()
    return (seq, ph)


def trust_claim_row(conn, lock, claim_id):
    with lock:
        return conn.execute("SELECT * FROM trust_claims WHERE claim_id=?",
                            (claim_id,)).fetchone()


def trust_claim_events(conn, lock, claim_id):
    with lock:
        return conn.execute(
            "SELECT seq, ts, type, actor, payload, prev_hash, event_hash FROM"
            " trust_events WHERE claim_id=? ORDER BY seq", (claim_id,)).fetchall()


def trust_claim_verify(conn, lock, claim_id):
    """(ok, broken_seq) for a claim's chain."""
    with lock:
        rows = trust_claim_events(conn, lock, claim_id)
        if not rows:
            return (True, -1)
        ok, broken = chain_verify(claim_id, rows)
        if not ok:
            return (False, broken)
        head = conn.execute("SELECT head_hash FROM trust_claims WHERE"
                            " claim_id=?", (claim_id,)).fetchone()
        if head is not None and (head["head_hash"] or "") != rows[-1]["event_hash"]:
            return (False, len(rows))
    return (True, -1)


def trust_claims_for(conn, lock, subject_hash, limit):
    """The ACTIVE claims about one subject (the community's policy reads
    these; there is no score)."""
    with lock:
        return conn.execute(
            "SELECT * FROM trust_claims WHERE subject_hash=? AND state='active'"
            " LIMIT ?", (subject_hash, limit)).fetchall()


def trust_claims_by_source(conn, lock, source_hash, limit):
    with lock:
        return conn.execute(
            "SELECT * FROM trust_claims WHERE source_hash=? AND state='active'"
            " LIMIT ?", (source_hash, limit)).fetchall()


def trust_claim_count(conn, lock):
    with lock:
        return conn.execute("SELECT COUNT(*) c FROM trust_claims"
                            " WHERE state='active'").fetchone()["c"]


def trust_policy_set(conn, lock, policy_id, name, community, rules, actor,
                     payload=None, signature="", signer_key=""):
    """Publish a policy version: the rules the community recognizes and
    what each claim kind grants."""
    with lock:
        row = conn.execute("SELECT * FROM trust_policies WHERE policy_id=?",
                           (policy_id,)).fetchone()
        version = (row["version"] + 1) if row is not None else 1
        if row is None:
            conn.execute(
                "INSERT INTO trust_policies (policy_id, name, community,"
                " version, rules, created_by, created_at, head_hash)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, '')",
                (policy_id, name, community or "", version, rules, actor,
                 time.time()))
            prev = ""
        else:
            prev = row["head_hash"] or ""
            conn.execute(
                "UPDATE trust_policies SET version=?, rules=?, head_hash=?"
                " WHERE policy_id=?", (version, rules, "", policy_id))
        if payload is None:
            payload = json.dumps({"rules": rules}, sort_keys=True)
        ts = time.time()
        ph = record_event_hash(policy_id, version, ts, "policy.published",
                               actor, payload, prev)
        conn.execute(
            "INSERT INTO trust_policy_versions (policy_id, version, ts, type,"
            " actor, payload, prev_hash, event_hash, signature, signer_key)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (policy_id, version, ts, "policy.published", actor, payload, prev,
             ph, signature or "", signer_key or ""))
        conn.execute("UPDATE trust_policies SET head_hash=? WHERE policy_id=?",
                     (ph, policy_id))
        conn.commit()
    return (version, ph)


def trust_policy_row(conn, lock, policy_id):
    with lock:
        return conn.execute("SELECT * FROM trust_policies WHERE policy_id=?",
                            (policy_id,)).fetchone()


def trust_policy_versions(conn, lock, policy_id):
    with lock:
        return conn.execute(
            "SELECT version, ts, type, actor, payload, prev_hash, event_hash,"
            " signature, signer_key FROM trust_policy_versions"
            " WHERE policy_id=? ORDER BY version", (policy_id,)).fetchall()


def trust_policy_verify(conn, lock, policy_id):
    with lock:
        rows = trust_policy_versions(conn, lock, policy_id)
        if not rows:
            return (True, -1)
        ok, broken = chain_verify(policy_id, rows, "version")
        if not ok:
            return (False, broken)
        head = conn.execute("SELECT head_hash FROM trust_policies WHERE"
                            " policy_id=?", (policy_id,)).fetchone()
        if head is not None and (head["head_hash"] or "") != rows[-1]["event_hash"]:
            return (False, len(rows))
    return (True, -1)


# ---- resource budgets (plan_governance.md M6) ------------------------------
# Sybil resistance by COST, not by gate (SECURITY.md §7.3, §8): each
# identity holds a token bucket per operation class. The bucket holds at
# most `capacity` tokens and refills at `refill_per_s` tokens per second,
# so an expensive operation costs more than a cheap one and a burst by
# one identity never starves another. The buckets are persisted, so a
# restart does not hand everyone a fresh allowance.

BUDGET_MAX_CAPACITY = 4096


def budget_spend(conn, lock, identity, bucket, cost, capacity, refill_per_s,
                 now_ts=None):
    """Spend from an identity's budget.

    Returns (allowed, retry_after_s). retry_after_s is None when the
    bucket never refills (an unfunded budget is a configuration error,
    not a silent block)."""
    ts = now_ts if now_ts is not None else time.time()
    with lock:
        row = conn.execute(
            "SELECT tokens, updated_at FROM budget_buckets WHERE identity=?"
            " AND bucket=?", (identity, bucket)).fetchone()
        if row is None:
            tokens = float(capacity)
        else:
            tokens = float(row["tokens"])
            elapsed = max(0.0, ts - float(row["updated_at"]))
            tokens = min(float(capacity),
                         tokens + elapsed * float(refill_per_s))
        if tokens + 1e-9 < float(cost):
            needed = float(cost) - tokens
            retry = (needed / float(refill_per_s)) if refill_per_s > 0 else None
            conn.execute(
                "INSERT OR REPLACE INTO budget_buckets (identity, bucket,"
                " tokens, updated_at) VALUES (?, ?, ?, ?)",
                (identity, bucket, tokens, ts))
            conn.commit()
            return (False, retry)
        tokens -= float(cost)
        conn.execute(
            "INSERT OR REPLACE INTO budget_buckets (identity, bucket, tokens,"
            " updated_at) VALUES (?, ?, ?, ?)",
            (identity, bucket, tokens, ts))
        conn.commit()
    return (True, 0.0)


def budget_state(conn, lock, identity, bucket, capacity, refill_per_s,
                 now_ts=None):
    """The read-only view of one bucket: tokens now, capacity, refill."""
    ts = now_ts if now_ts is not None else time.time()
    with lock:
        row = conn.execute(
            "SELECT tokens, updated_at FROM budget_buckets WHERE identity=?"
            " AND bucket=?", (identity, bucket)).fetchone()
        if row is None:
            tokens = float(capacity)
        else:
            tokens = min(float(capacity), float(row["tokens"]) +
                         max(0.0, ts - float(row["updated_at"])) *
                         float(refill_per_s))
    return {"bucket": bucket, "tokens": round(tokens, 3),
            "capacity": capacity, "refill_per_s": refill_per_s}


def budget_list(conn, lock, identity):
    with lock:
        return conn.execute(
            "SELECT bucket, tokens, updated_at FROM budget_buckets"
            " WHERE identity=? ORDER BY bucket", (identity,)).fetchall()


def budget_reset(conn, lock, identity, bucket):
    """An admin's remedy: refill one identity's bucket."""
    with lock:
        conn.execute("DELETE FROM budget_buckets WHERE identity=? AND"
                     " bucket=?", (identity, bucket))
        conn.commit()


# ---- the community signing key (plan_governance.md M5) ----------------------
# One community, one key lifecycle: the transition chain is the record
# of every key this community has had — generated, retired, revoked —
# and each event is signed by the key that was active when it happened.
# A retired key's PUBLIC key is kept, so records it signed stay
# verifiable for as long as the community keeps the history
# (SECURITY.md §13: historical verification is preserved where possible).

KEY_STATE_ACTIVE = "active"
KEY_STATE_RETIRED = "retired"
KEY_STATE_REVOKED = "revoked"


def community_key_insert(conn, lock, key_id, public_key, created_by, note=""):
    with lock:
        conn.execute(
            "INSERT INTO community_keys (key_id, public_key, state,"
            " created_at, created_by, state_changed_at, note)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (key_id, public_key, KEY_STATE_ACTIVE, time.time(), created_by,
             time.time(), note or ""))
        conn.commit()


def community_key_row(conn, lock, key_id):
    with lock:
        return conn.execute("SELECT * FROM community_keys WHERE key_id=?",
                            (key_id,)).fetchone()


def community_key_active(conn, lock):
    with lock:
        return conn.execute(
            "SELECT * FROM community_keys WHERE state=? ORDER BY created_at"
            " DESC LIMIT 1", (KEY_STATE_ACTIVE,)).fetchone()


def community_key_set_state(conn, lock, key_id, state, note=None):
    with lock:
        if note is None:
            conn.execute(
                "UPDATE community_keys SET state=?, state_changed_at=?"
                " WHERE key_id=?", (state, time.time(), key_id))
        else:
            conn.execute(
                "UPDATE community_keys SET state=?, state_changed_at=?,"
                " note=? WHERE key_id=?", (state, time.time(), note, key_id))
        conn.commit()


def key_transition_prepare(conn, lock, community):
    """(seq, prev_hash, ts): what the caller needs BEFORE it signs, so
    the signature covers exactly the bytes the stored event covers."""
    with lock:
        row = conn.execute(
            "SELECT event_hash FROM key_transitions WHERE community=?"
            " ORDER BY seq DESC LIMIT 1", (community,)).fetchone()
        seq = conn.execute("SELECT COUNT(*) c FROM key_transitions"
                           " WHERE community=?", (community,)).fetchone()["c"]
        prev = row["event_hash"] if row is not None else ""
        return (seq, prev, time.time())


def key_transition_append(conn, lock, community, seq, ts, prev_hash, etype,
                          actor, payload, signature, signer_key):
    """Append one signed transition event to the community's key chain.

    The event's digest covers the same bytes its signature covers, so a
    signature cannot be detached from the event it belongs to."""
    with lock:
        prev = prev_hash or ""
        ph = record_event_hash(community, seq, ts, etype, actor, payload, prev)
        conn.execute(
            "INSERT INTO key_transitions (community, seq, ts, type, actor,"
            " payload, prev_hash, event_hash, signature, signer_key)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (community, seq, ts, etype, actor, payload, prev, ph,
             signature or "", signer_key or ""))
        conn.commit()
    return (seq, ph)


def key_transitions(conn, lock, community):
    with lock:
        return conn.execute(
            "SELECT seq, ts, type, actor, payload, prev_hash, event_hash,"
            " signature, signer_key FROM key_transitions WHERE community=?"
            " ORDER BY seq", (community,)).fetchall()


def key_transition_verify(conn, lock, community):
    """(ok, broken_seq): the chain's digests AND every event's signature.

    A transition is valid when its digest follows from its predecessor
    and its signature verifies under the public key named by its
    signer_key."""
    with lock:
        rows = key_transitions(conn, lock, community)
        if not rows:
            return (True, -1)
        ok, broken = chain_verify(community, rows)
        if not ok:
            return (False, broken)
        for r in rows:
            signer = community_key_row(conn, lock, r["signer_key"])
            if signer is None:
                return (False, r["seq"])
            data = governance_keys.canonical_event_bytes(
                community, r["seq"], r["ts"], r["type"], r["actor"],
                r["payload"], r["prev_hash"])
            try:
                sig = bytes.fromhex(r["signature"] or "")
                pub = bytes.fromhex(signer["public_key"])
            except ValueError:
                return (False, r["seq"])
            if not governance_keys.verify(pub, data, sig):
                return (False, r["seq"])
    return (True, -1)


# ---- delegations and stewardship (plan_governance.md M4) -------------------
# A delegation is an explicit, revocable certificate: the delegator, the
# delegate, the scope (a channel, or "*" for the whole community), the
# permission bits, and an expiry (0 = never). Its lifecycle is a chain,
# like every other portable record.
#
# Two rules are enforced in the CODE, not by convention:
#   - a certificate can never grant a bit the delegator does not hold;
#   - a certificate stops conferring anything the moment it is revoked,
#     expires, or the delegator loses the underlying authority.
# (MODERATION.md §4.3, §15: no authority over resources the delegating
# identity does not own or control.)

DELEGATION_MAX_CERTS = 256
DELEGATION_SCOPE_ALL = "*"


def delegation_issue(conn, lock, cert_id, delegator, delegate, scope, bits,
                     expires_at=0, note=""):
    """Issue one delegation certificate. Returns (seq, event_hash), or
    None when the certificate id is taken."""
    with lock:
        row = conn.execute("SELECT cert_id FROM delegations WHERE cert_id=?",
                           (cert_id,)).fetchone()
        if row is not None:
            return None
        ts = time.time()
        conn.execute(
            "INSERT INTO delegations (cert_id, delegator, delegate, scope,"
            " bits, issued_at, expires_at, state, note, head_hash)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?, '')",
            (cert_id, delegator, delegate, scope, bits, ts, expires_at,
             note or ""))
        payload = json.dumps({"delegate": delegate, "scope": scope,
                              "bits": bits, "expires_at": expires_at,
                              "note": note or ""}, sort_keys=True)
        ph = record_event_hash(cert_id, 0, ts, "delegation.issued", delegator,
                               payload, "")
        conn.execute(
            "INSERT INTO delegation_events (cert_id, seq, ts, type, actor,"
            " payload, prev_hash, event_hash) VALUES (?, 0, ?, ?, ?, ?, '', ?)",
            (cert_id, ts, "delegation.issued", delegator, payload, ph))
        conn.execute("UPDATE delegations SET head_hash=? WHERE cert_id=?",
                     (ph, cert_id))
        conn.commit()
    return (0, ph)


def delegation_revoke(conn, lock, cert_id, actor, reason=""):
    """Revoke a certificate: the capability stops at once, and the
    revocation is an event in the certificate's chain."""
    with lock:
        row = conn.execute("SELECT state FROM delegations WHERE cert_id=?",
                           (cert_id,)).fetchone()
        if row is None or row["state"] != "active":
            return None
        ts = time.time()
        payload = json.dumps({"reason": reason or ""}, sort_keys=True)
        seq = conn.execute("SELECT COUNT(*) c FROM delegation_events"
                           " WHERE cert_id=?", (cert_id,)).fetchone()["c"]
        prev = conn.execute("SELECT head_hash FROM delegations WHERE cert_id=?",
                            (cert_id,)).fetchone()["head_hash"]
        ph = record_event_hash(cert_id, seq, ts, "delegation.revoked", actor,
                               payload, prev or "")
        conn.execute(
            "INSERT INTO delegation_events (cert_id, seq, ts, type, actor,"
            " payload, prev_hash, event_hash) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (cert_id, seq, ts, "delegation.revoked", actor, payload,
             prev or "", ph))
        conn.execute(
            "UPDATE delegations SET state='revoked', revoked_at=?,"
            " revoked_by=?, head_hash=? WHERE cert_id=?",
            (ts, actor, ph, cert_id))
        conn.commit()
    return (seq, ph)


def delegation_row(conn, lock, cert_id):
    with lock:
        return conn.execute("SELECT * FROM delegations WHERE cert_id=?",
                            (cert_id,)).fetchone()


def delegation_events(conn, lock, cert_id):
    with lock:
        return conn.execute(
            "SELECT seq, ts, type, actor, payload, prev_hash, event_hash FROM"
            " delegation_events WHERE cert_id=? ORDER BY seq",
            (cert_id,)).fetchall()


def delegation_verify(conn, lock, cert_id):
    """(ok, broken_seq) for a certificate's chain."""
    with lock:
        rows = delegation_events(conn, lock, cert_id)
        if not rows:
            return (True, -1)
        ok, broken = chain_verify(cert_id, rows)
        if not ok:
            return (False, broken)
        head = conn.execute("SELECT head_hash FROM delegations WHERE cert_id=?",
                            (cert_id,)).fetchone()
        if head is not None and (head["head_hash"] or "") != rows[-1]["event_hash"]:
            return (False, len(rows))
    return (True, -1)


def delegation_active(conn, lock, cert_id, now_ts=None):
    """(active, row): a certificate is active while it is unrevoked and
    unexpired. The expiry is checked at USE time, not only at issue
    time — a certificate that lapses stops conferring without anyone
    having to revoke it."""
    row = delegation_row(conn, lock, cert_id)
    if row is None:
        return (False, None)
    if row["state"] != "active":
        return (False, row)
    if row["expires_at"]:
        if (now_ts if now_ts is not None else time.time()) >= row["expires_at"]:
            return (False, row)
    return (True, row)


def delegation_find(conn, lock, delegate, scope, now_ts=None):
    """The active certificates held by one delegate for one scope
    (bounded — a delegate's certificate list is small)."""
    with lock:
        rows = conn.execute(
            "SELECT * FROM delegations WHERE delegate=? AND scope=?"
            " AND state='active' LIMIT ?",
            (delegate, scope, DELEGATION_MAX_CERTS)).fetchall()
    ts = now_ts if now_ts is not None else time.time()
    return [r for r in rows
            if not r["expires_at"] or ts < r["expires_at"]]


def delegation_list(conn, lock, user_hash, limit):
    """The certificates a user is party to — the ones they issued and
    the ones issued to them."""
    with lock:
        return conn.execute(
            "SELECT * FROM delegations WHERE delegator=? OR delegate=?"
            " ORDER BY issued_at DESC LIMIT ?",
            (user_hash, user_hash, limit)).fetchall()


def steward_declare(conn, lock, steward_id, scope, declared_by, note=""):
    """Declare stewardship of a scope. Stewardship is declared, not
    assumed (MODERATION.md §4.1)."""
    with lock:
        conn.execute(
            "INSERT OR REPLACE INTO stewardships (steward_id, scope,"
            " declared_by, declared_at, state, revoked_at, revoked_by, note)"
            " VALUES (?, ?, ?, ?, 'active', NULL, NULL, ?)",
            (steward_id, scope, declared_by, time.time(), note or ""))
        conn.commit()


def steward_revoke(conn, lock, steward_id, actor):
    with lock:
        conn.execute(
            "UPDATE stewardships SET state='revoked', revoked_at=?,"
            " revoked_by=? WHERE steward_id=? AND state='active'",
            (time.time(), actor, steward_id))
        conn.commit()


def steward_row(conn, lock, steward_id):
    with lock:
        return conn.execute("SELECT * FROM stewardships WHERE steward_id=?",
                            (steward_id,)).fetchone()


def steward_list(conn, lock, limit):
    with lock:
        return conn.execute(
            "SELECT * FROM stewardships ORDER BY declared_at DESC LIMIT ?",
            (limit,)).fetchall()


# ---- charters (plan_governance.md M3) ---------------------------------------
# A charter is the community's published governance document: a chain of
# versions, each with its own digest, plus the explicit set of members
# who accepted each version (MODERATION.md §3.2). Publishing a charter
# confers NO capability — the text is a document, not an enforcement
# path (MODERATION.md §15: participation is not authority).

CHARTER_MAX_VERSIONS = 256
CHARTER_MAX_TITLE = 120
CHARTER_MAX_TEXT = 20000
CHARTER_MAX_SUMMARY = 500


def charter_publish(conn, lock, charter_id, title, text, actor, community="",
                    payload=None, signature=None, signer_key=None):
    """Publish a charter's first version. Returns (version, event_hash).

    The caller may pass the payload it signed (the community key's
    signature over the version's content) — the signature is stored with
    the version, so what the community published stays verifiable."""
    with lock:
        row = conn.execute("SELECT charter_id FROM charters WHERE charter_id=?",
                           (charter_id,)).fetchone()
        if row is not None:
            return None
        conn.execute(
            "INSERT INTO charters (charter_id, title, community, created_by,"
            " created_at, head_hash, version_count)"
            " VALUES (?, ?, ?, ?, ?, '', 0)",
            (charter_id, title, community or "", actor or "", time.time()))
        version = 0
        if payload is None:
            payload = json.dumps({"text": text}, sort_keys=True)
        ts = time.time()
        ph = record_event_hash(charter_id, version, ts, "charter.published",
                               actor, payload, "")
        conn.execute(
            "INSERT INTO charter_versions (charter_id, version, ts, type,"
            " actor, payload, prev_hash, event_hash, signature, signer_key)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (charter_id, version, ts, "charter.published", actor, payload,
             "", ph, signature or "", signer_key or ""))
        conn.execute("UPDATE charters SET head_hash=?, version_count=1"
                     " WHERE charter_id=?", (ph, charter_id))
        conn.commit()
    return (version, ph)


def charter_append_version(conn, lock, charter_id, etype, actor, payload,
                           signature=None, signer_key=None):
    """Append one charter version. Returns (version, event_hash), or None
    when the charter does not exist or its chain is full."""
    with lock:
        row = conn.execute("SELECT head_hash, version_count FROM charters"
                           " WHERE charter_id=?", (charter_id,)).fetchone()
        if row is None:
            return None
        version = row["version_count"]
        if version >= CHARTER_MAX_VERSIONS:
            return None
        prev = row["head_hash"] or ""
        ts = time.time()
        ph = record_event_hash(charter_id, version, ts, etype, actor, payload,
                               prev)
        conn.execute(
            "INSERT INTO charter_versions (charter_id, version, ts, type,"
            " actor, payload, prev_hash, event_hash, signature, signer_key)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (charter_id, version, ts, etype, actor, payload, prev, ph,
             signature or "", signer_key or ""))
        conn.execute("UPDATE charters SET head_hash=?, version_count=?"
                     " WHERE charter_id=?",
                     (ph, version + 1, charter_id))
        conn.commit()
    return (version, ph)


def charter_accept(conn, lock, charter_id, version, member_hash, event_hash):
    """Record one member's acceptance of a version. One row per member per
    version; accepting again is idempotent."""
    with lock:
        conn.execute(
            "INSERT OR REPLACE INTO charter_accepts (charter_id, version,"
            " member_hash, ts, event_hash) VALUES (?, ?, ?, ?, ?)",
            (charter_id, version, member_hash, time.time(), event_hash or ""))
        conn.commit()


def charter_row(conn, lock, charter_id):
    with lock:
        return conn.execute("SELECT * FROM charters WHERE charter_id=?",
                            (charter_id,)).fetchone()


def charter_versions(conn, lock, charter_id):
    with lock:
        return conn.execute(
            "SELECT version, ts, type, actor, payload, prev_hash, event_hash"
            " FROM charter_versions WHERE charter_id=? ORDER BY version",
            (charter_id,)).fetchall()


def charter_accepts(conn, lock, charter_id, version):
    with lock:
        return conn.execute(
            "SELECT member_hash, ts, event_hash FROM charter_accepts"
            " WHERE charter_id=? AND version=? ORDER BY ts",
            (charter_id, version)).fetchall()


def charter_accept_count(conn, lock, charter_id, version):
    with lock:
        return conn.execute(
            "SELECT COUNT(*) c FROM charter_accepts WHERE charter_id=?"
            " AND version=?", (charter_id, version)).fetchone()["c"]


def charter_list(conn, lock, limit):
    with lock:
        return conn.execute(
            "SELECT charter_id, title, community, created_by, created_at,"
            " head_hash, version_count FROM charters ORDER BY created_at"
            " LIMIT ?", (limit,)).fetchall()


def charter_verify(conn, lock, charter_id):
    """(ok, broken_version) for the charter's version chain."""
    with lock:
        rows = conn.execute(
            "SELECT version, ts, type, actor, payload, prev_hash, event_hash"
            " FROM charter_versions WHERE charter_id=? ORDER BY version",
            (charter_id,)).fetchall()
        if not rows:
            return (True, -1)
        ok, broken = chain_verify(charter_id, rows, "version")
        if not ok:
            return (False, broken)
        head = conn.execute("SELECT head_hash FROM charters WHERE charter_id=?",
                            (charter_id,)).fetchone()
        if head is not None and (head["head_hash"] or "") != rows[-1]["event_hash"]:
            return (False, len(rows))
    return (True, -1)


def review_case_verify(conn, lock, case_id):
    """Recompute the chain: (ok, broken_seq). broken_seq is -1 when the
    chain is intact; otherwise the first event whose digest does not
    follow from its predecessor (or the head, if the head disagrees)."""
    with lock:
        rows = conn.execute(
            "SELECT seq, ts, type, actor, payload, prev_hash, event_hash FROM"
            " review_events WHERE case_id=? ORDER BY seq", (case_id,)).fetchall()
        ok, broken = chain_verify(case_id, rows)
        if not ok:
            return (False, broken)
        head = conn.execute("SELECT head_hash FROM review_cases WHERE case_id=?",
                            (case_id,)).fetchone()
        if head is not None:
            prev = rows[-1]["event_hash"] if rows else ""
            if (head["head_hash"] or "") != prev:
                return (False, len(rows))
    return (True, -1)


def role_members(conn, lock, role_id):
    with lock:
        return conn.execute("SELECT user_hash FROM user_roles WHERE role_id=? "
                            "ORDER BY user_hash LIMIT 64", (role_id,)).fetchall()


def list_roles(conn, lock):
    with lock:
        return conn.execute("SELECT * FROM roles ORDER BY position DESC, name").fetchall()


def message_edits(conn, lock, msg_id):
    with lock:
        return conn.execute("SELECT edited_at, prior_content FROM message_edits "
                            "WHERE msg_id=? ORDER BY edited_at DESC LIMIT 50",
                            (msg_id,)).fetchall()


def receipt_row(conn, lock, cid, viewer):
    """One receipts row, or None (distinct from receipt_last_id's 0)."""
    with lock:
        return conn.execute("SELECT last_id FROM receipts WHERE channel_id=? AND user_hash=?",
                            (cid, viewer)).fetchone()


def catchup_count(conn, lock, cid, last_id, viewer):
    with lock:
        return conn.execute("SELECT count(*) FROM messages WHERE channel_id=? "
                            "AND id>? AND author_hash!=? AND deleted_at IS NULL",
                            (cid, last_id, viewer)).fetchone()[0]


def catchup_samples(conn, lock, cid, last_id, viewer):
    with lock:
        return conn.execute("SELECT author_hash, content, ts FROM messages "
                            "WHERE channel_id=? AND id>? AND author_hash!=? "
                            "AND deleted_at IS NULL ORDER BY id DESC LIMIT 3",
                            (cid, last_id, viewer)).fetchall()

# ----------------------------------------------------------------------------------
# H2 — message writes
# ----------------------------------------------------------------------------------

def message_exists(conn, lock, msg_id):
    with lock:
        return conn.execute("SELECT 1 FROM messages WHERE msg_id=?",
                            (msg_id,)).fetchone() is not None


def ingest_insert(conn, lock, msg_id, channel_id, ts, author_hash, content, att_rows):
    """Insert one message with its attachment rows and membership row, in
    one transaction. `att_rows` is a list of (idx, name, mime, size, fname)
    whose files the caller already stored. Returns False if the msg_id
    already exists (nothing is written)."""
    with lock:
        if conn.execute("SELECT 1 FROM messages WHERE msg_id=?", (msg_id,)).fetchone():
            return False
        # zero-login: auto-register placeholder username on first post
        conn.execute("INSERT OR IGNORE INTO users (dest_hash, username, registered_at) "
                     "VALUES (?, ?, ?)", (author_hash, "user-" + author_hash[:6], time.time()))
        conn.execute(
            "INSERT INTO messages (msg_id, channel_id, ts, author_hash, content) "
            "VALUES (?, ?, ?, ?, ?)", (msg_id, channel_id, ts, author_hash, content))
        for idx, name, mime, size, fname in att_rows:
            conn.execute("INSERT OR REPLACE INTO attachments "
                         "(msg_id, idx, name, mime, size, path) VALUES (?, ?, ?, ?, ?, ?)",
                         (msg_id, idx, name, mime, size, fname))
        conn.execute("INSERT INTO members (channel_id, member_hash, last_post) "
                     "VALUES (?, ?, ?) "
                     "ON CONFLICT(channel_id, member_hash) "
                     "DO UPDATE SET last_post=excluded.last_post",
                     (channel_id, author_hash, ts))
        bump_seq(conn, channel_id)
        conn.commit()
    return True


def mutate_message(conn, lock, msg_id, viewer, action, content, max_len, ts):
    """One edit/delete transaction, verbatim: lookup, author check, then
    the edit branch (history row + update) or the delete branch (tombstone
    + reaction/history cleanup), seq bump, commit. Returns
    (error_or_None, channel_id, seq, event_dict)."""
    with lock:
        row = conn.execute("SELECT * FROM messages WHERE msg_id=?", (msg_id,)).fetchone()
        if not row:
            return "unknown message", None, None, None
        if row["author_hash"] != viewer:
            return "not your message", None, None, None
        if action == "edit":
            if not isinstance(content, str) or not content.strip():
                return "empty content", None, None, None
            new_content = content.strip()[:max_len]
            conn.execute("INSERT INTO message_edits (msg_id, edited_at, prior_content) "
                         "VALUES (?, ?, ?)", (msg_id, ts, row["content"]))
            conn.execute("UPDATE messages SET content=?, edited_at=? WHERE msg_id=?",
                         (new_content, ts, msg_id))
            event = {"msg_id": msg_id, "content": new_content,
                     "edited_at": ts, "deleted_at": None}
        else:
            conn.execute("UPDATE messages SET deleted_at=? WHERE msg_id=?", (ts, msg_id))
            conn.execute("DELETE FROM reactions WHERE msg_id=?", (msg_id,))
            conn.execute("DELETE FROM message_edits WHERE msg_id=?", (msg_id,))
            event = {"msg_id": msg_id, "content": "", "edited_at": None,
                     "deleted_at": ts}
        bump_seq(conn, row["channel_id"])
        conn.commit()
        seq = get_seq(conn, row["channel_id"])
    return None, row["channel_id"], seq, event


def toggle_reaction(conn, lock, msg_id, viewer, emoji, max_emoji, ts):
    """Toggle one reaction (one emoji per user per message). Returns
    (error_or_None, active, counts)."""
    with lock:
        existing = conn.execute("SELECT 1 FROM reactions WHERE msg_id=? AND user_hash=? "
                                "AND emoji=?", (msg_id, viewer, emoji)).fetchone()
        if existing:
            conn.execute("DELETE FROM reactions WHERE msg_id=? AND user_hash=? AND emoji=?",
                         (msg_id, viewer, emoji))
            active = False
        else:
            distinct = conn.execute("SELECT COUNT(DISTINCT emoji) AS n FROM reactions "
                                    "WHERE msg_id=?", (msg_id,)).fetchone()["n"]
            if distinct >= max_emoji:
                return "too many reactions on this message", None, None
            conn.execute("INSERT INTO reactions (msg_id, user_hash, emoji, ts) "
                         "VALUES (?, ?, ?, ?)", (msg_id, viewer, emoji, ts))
            active = True
        counts = {r["emoji"]: r["n"] for r in conn.execute(
            "SELECT emoji, COUNT(*) AS n FROM reactions WHERE msg_id=? "
            "GROUP BY emoji", (msg_id,)).fetchall()}
        conn.commit()
    return None, active, counts

# ----------------------------------------------------------------------------------
# H3 — account lifecycle (register, joins, invites, export, purge, leave)
# ----------------------------------------------------------------------------------

def register_user(conn, lock, user_hash, username, profile_node, registered_at,
                  founder_name, founder_perms):
    """Claim a username (upsert), with the first-member Founder grant.
    Returns True if the username is taken by someone else."""
    with lock:
        clash = conn.execute("SELECT dest_hash FROM users WHERE username=? COLLATE NOCASE "
                             "AND dest_hash<>?", (username, user_hash)).fetchone()
        if clash:
            return True
        conn.execute("INSERT INTO users (dest_hash, username, profile_node, registered_at) "
                     "VALUES (?, ?, ?, ?) "
                     "ON CONFLICT(dest_hash) DO UPDATE SET username=excluded.username, "
                     "profile_node=COALESCE(excluded.profile_node, users.profile_node)",
                     (user_hash, username, profile_node, registered_at))
        conn.commit()
        n = conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"]
        if n == 1:
            rid = ensure_role(conn, lock, founder_name, founder_perms,
                              position=200, color="FB8")
            assign_role(conn, lock, user_hash, rid)
            audit(conn, lock, user_hash, "role.founder", None,
                  "first member granted Founder")
    return False


def record_join_open(conn, lock, viewer, code, joined_at):
    """Open-guild join: record the join and resolve the code's landing
    channel (if any). Returns the channel id or None."""
    with lock:
        conn.execute("INSERT OR IGNORE INTO guild_joins (user_hash, joined_at, "
                     "code) VALUES (?, ?, ?)", (viewer, joined_at, code))
        conn.commit()
        row = conn.execute("SELECT channel_id FROM invites WHERE code=?",
                           (code,)).fetchone()
    return (row["channel_id"] or None) if row else None


def invite_channel(conn, lock, code):
    """The landing channel of one invite code, or None."""
    with lock:
        row = conn.execute("SELECT channel_id FROM invites WHERE code=?",
                           (code,)).fetchone()
    return (row["channel_id"] or None) if row else None


def redeem_invite(conn, lock, viewer, code, ts):
    """Code-guild join: validate the invite, bump its use count and record
    the join. Returns an error string or None."""
    with lock:
        row = conn.execute("SELECT * FROM invites WHERE code=?", (code,)).fetchone()
        if not row:
            return "invalid code"
        if row["expires_at"] and ts > row["expires_at"]:
            return "code expired"
        if row["max_uses"] and row["uses"] >= row["max_uses"]:
            return "code exhausted"
        conn.execute("UPDATE invites SET uses = uses + 1 WHERE code=?", (code,))
        conn.execute("INSERT OR IGNORE INTO guild_joins (user_hash, joined_at, "
                     "code) VALUES (?, ?, ?)", (viewer, ts, code))
        conn.commit()
    return None


def list_invites(conn, lock):
    with lock:
        return conn.execute("SELECT * FROM invites ORDER BY created_at DESC").fetchall()


def invite_exists(conn, lock, code):
    with lock:
        return conn.execute("SELECT 1 FROM invites WHERE code=?",
                            (code,)).fetchone() is not None


def create_invite(conn, lock, code, label, created_at, expires_at, max_uses,
                  created_by, channel_id):
    with lock:
        conn.execute("INSERT INTO invites (code, label, created_at, "
                     "expires_at, max_uses, uses, created_by, channel_id) "
                     "VALUES (?, ?, ?, ?, ?, 0, ?, ?)",
                     (code, label, created_at, expires_at, max_uses, created_by,
                      channel_id))
        conn.commit()


def revoke_invite(conn, lock, code):
    """Delete one invite code. Returns the number of rows removed."""
    with lock:
        cur = conn.execute("DELETE FROM invites WHERE code=?", (code,))
        conn.commit()
    return cur.rowcount


def list_own_messages(conn, lock, viewer, after, limit):
    with lock:
        return conn.execute("SELECT * FROM messages WHERE author_hash=? AND id>? "
                            "ORDER BY id LIMIT ?", (viewer, after, limit)).fetchall()


def message_edits_asc(conn, lock, msg_id):
    with lock:
        return conn.execute("SELECT edited_at, prior_content FROM message_edits "
                            "WHERE msg_id=? ORDER BY edited_at ASC",
                            (msg_id,)).fetchall()


def delete_own_posts(conn, lock, viewer, deleted_at):
    """Erase one identity's ledger text and references, retaining
    tombstones. Returns (all_ids, channels, orphaned, orphaned_blobs);
    the caller deletes the orphaned files itself."""
    with lock:
        rows = conn.execute("SELECT msg_id, channel_id FROM messages WHERE "
                            "author_hash=? AND deleted_at IS NULL", (viewer,)).fetchall()
        all_ids = [r["msg_id"] for r in conn.execute(
            "SELECT msg_id FROM messages WHERE author_hash=?", (viewer,)).fetchall()]
        paths = set()
        for msg_id in all_ids:
            paths.update(r["path"] for r in conn.execute(
                "SELECT path FROM attachments WHERE msg_id=?", (msg_id,)).fetchall())
            conn.execute("DELETE FROM attachments WHERE msg_id=?", (msg_id,))
            conn.execute("DELETE FROM reactions WHERE msg_id=?", (msg_id,))
            conn.execute("DELETE FROM message_edits WHERE msg_id=?", (msg_id,))
        conn.execute("UPDATE messages SET content='', deleted_at=coalesce(deleted_at, ?) "
                     "WHERE author_hash=?", (deleted_at, viewer))
        channels = {r["channel_id"] for r in rows}
        for cid in channels:
            bump_seq(conn, cid)
        conn.commit()
        orphaned = [path for path in paths if not conn.execute(
            "SELECT 1 FROM attachments WHERE path=? LIMIT 1", (path,)).fetchone()]
        orphaned_blobs = []
        for path in orphaned:
            if not re.fullmatch(r"[0-9a-f]{32}\.[a-z0-9]{1,8}", path):
                continue
            digest = path.split(".", 1)[0]
            record = conn.execute("SELECT path FROM blobs WHERE id=? AND by=?",
                                  (digest, viewer)).fetchone()
            if record and not conn.execute(
                    "SELECT 1 FROM attachments WHERE path LIKE ? LIMIT 1",
                    (digest + ".%",)).fetchone():
                orphaned_blobs.append(record["path"])
                conn.execute("DELETE FROM blobs WHERE id=?", (digest,))
        conn.commit()
        # Clear the live WAL and compact historical page versions where possible.
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.execute("VACUUM")
        except sqlite3.Error as exc:
            RNS.log("post compaction deferred: %s" % exc, RNS.LOG_WARNING)
    return all_ids, channels, orphaned, orphaned_blobs


def leave_guild(conn, lock, viewer):
    """Release registration and roles. Returns the avatar path or None."""
    with lock:
        avatar = conn.execute("SELECT avatar_path FROM users WHERE dest_hash=?",
                              (viewer,)).fetchone()
        conn.execute("DELETE FROM guild_joins WHERE user_hash=?", (viewer,))
        conn.execute("DELETE FROM user_roles WHERE user_hash=?", (viewer,))
        conn.execute("DELETE FROM receipts WHERE user_hash=?", (viewer,))
        conn.execute("DELETE FROM members WHERE member_hash=?", (viewer,))
        conn.execute("DELETE FROM users WHERE dest_hash=?", (viewer,))
        conn.commit()
    return avatar["avatar_path"] if avatar else None

# ----------------------------------------------------------------------------------
# H4 — channels, roles, page edits
# ----------------------------------------------------------------------------------

def save_message_edit(conn, lock, msg_id, new_content, prior_content, edited_at,
                      channel_id):
    """Record the prior version and update the message, in one transaction."""
    with lock:
        conn.execute("INSERT INTO message_edits (msg_id, edited_at, prior_content) "
                     "VALUES (?, ?, ?)", (msg_id, edited_at, prior_content))
        conn.execute("UPDATE messages SET content=?, edited_at=? WHERE msg_id=?",
                     (new_content, edited_at, msg_id))
        bump_seq(conn, channel_id)
        conn.commit()


def soft_delete_message(conn, lock, msg_id, deleted_at, channel_id):
    """Tombstone one message, in one transaction."""
    with lock:
        conn.execute("UPDATE messages SET deleted_at=? WHERE msg_id=?", (deleted_at, msg_id))
        bump_seq(conn, channel_id)
        conn.commit()


def reorder_channels(conn, lock, order):
    """Rewrite every channel's position in one transaction. Returns False
    unless `order` covers every channel exactly once."""
    with lock:
        known = {r["id"] for r in conn.execute("SELECT id FROM channels").fetchall()}
        if set(order) != known:
            return False
        for idx, cid in enumerate(order, start=1):
            conn.execute("UPDATE channels SET position=? WHERE id=?", (idx, cid))
        conn.commit()
    return True


def create_role(conn, lock, name, color, position, perms):
    """Insert a role unless the name exists. Returns the new id or None."""
    with lock:
        if conn.execute("SELECT 1 FROM roles WHERE name=? COLLATE NOCASE",
                        (name,)).fetchone():
            return None
        cur = conn.execute("INSERT INTO roles (name, color, position, perms) "
                           "VALUES (?, ?, ?, ?)", (name, color, position, perms))
        conn.commit()
        return cur.lastrowid


def delete_role(conn, lock, role_id):
    """Delete a role and its assignments/overwrites. Returns the role's
    name, or None for an unknown role."""
    with lock:
        row = conn.execute("SELECT name FROM roles WHERE role_id=?", (role_id,)).fetchone()
        if not row:
            return None
        conn.execute("DELETE FROM user_roles WHERE role_id=?", (role_id,))
        conn.execute("DELETE FROM channel_overwrites WHERE role_id=?", (role_id,))
        conn.execute("DELETE FROM roles WHERE role_id=?", (role_id,))
        conn.commit()
    return row["name"]


def assign_role_checked(conn, lock, user_hash, role_id):
    """Assign a role if it exists (check + insert under one lock hold).
    Returns False for an unknown role."""
    with lock:
        if not conn.execute("SELECT 1 FROM roles WHERE role_id=?",
                            (role_id,)).fetchone():
            return False
        conn.execute("INSERT OR IGNORE INTO user_roles (user_hash, role_id) VALUES (?, ?)",
                     (user_hash, role_id))
        conn.commit()
    return True


def unassign_role(conn, lock, user_hash, role_id):
    with lock:
        conn.execute("DELETE FROM user_roles WHERE user_hash=? AND role_id=?",
                     (user_hash, role_id))
        conn.commit()


def set_channel_topic(conn, lock, cid, topic):
    with lock:
        conn.execute("UPDATE channels SET topic=? WHERE id=?", (topic, cid))
        conn.commit()


def delete_channel_overwrite(conn, lock, cid, rid):
    """Delete one channel overwrite row. No commit: the caller commits
    after the whole overwrite loop (matching the original)."""
    with lock:
        conn.execute("DELETE FROM channel_overwrites "
                     "WHERE channel_id=? AND role_id=?", (cid, rid))


def set_channel_overwrite(conn, lock, cid, rid, perms):
    """Upsert one channel overwrite row. No commit: the caller commits
    after the whole overwrite loop (matching the original)."""
    with lock:
        conn.execute("INSERT INTO channel_overwrites "
                     "(channel_id, role_id, perms) VALUES (?, ?, ?) "
                     "ON CONFLICT(channel_id, role_id) "
                     "DO UPDATE SET perms=excluded.perms", (cid, rid, perms))


def commit(conn, lock):
    """Commit the connection (for callers that stage statements across
    several store calls, like the channel-overwrite loop)."""
    with lock:
        conn.commit()

# ----------------------------------------------------------------------------------
# H5 — tail (dispatch, boot, avatars, blobs, receipts, term)
# ----------------------------------------------------------------------------------

def attachment_channels(conn, lock, fname):
    """Channels holding a visible, non-deleted message with this attachment."""
    with lock:
        return conn.execute(
            "SELECT DISTINCT m.channel_id FROM attachments a "
            "JOIN messages m ON m.msg_id=a.msg_id "
            "WHERE a.path=? AND m.deleted_at IS NULL", (fname,)).fetchall()


def set_avatar_path(conn, lock, viewer, fname):
    with lock:
        conn.execute("UPDATE users SET avatar_path=? WHERE dest_hash=?", (fname, viewer))
        conn.commit()


def blob_path(conn, lock, digest):
    """One blobs row (path) by digest, or None."""
    with lock:
        return conn.execute("SELECT path FROM blobs WHERE id=?",
                            (digest,)).fetchone()


def set_channel_manifest(conn, lock, cid, manifest_json):
    with lock:
        conn.execute("UPDATE channels SET manifest=? WHERE id=?",
                     (manifest_json, cid))
        conn.commit()


def list_channel_name_kind(conn, lock):
    with lock:
        return conn.execute("SELECT name, kind FROM channels ORDER BY name").fetchall()


def channel_id_by_name(conn, lock, name):
    """One channels row (id) by NOCASE name, or None."""
    with lock:
        return conn.execute("SELECT id FROM channels WHERE name=? COLLATE NOCASE",
                            (name,)).fetchone()


def channel_by_name(conn, lock, name):
    """One channels row (id, kind, created, topic) by NOCASE name, or None."""
    with lock:
        return conn.execute("SELECT id, kind, created, topic FROM channels "
                            "WHERE name=? COLLATE NOCASE", (name,)).fetchone()


def channel_name_taken(conn, lock, name, exclude_id):
    """True if another channel already carries this NOCASE name."""
    with lock:
        return conn.execute("SELECT 1 FROM channels WHERE name=? COLLATE NOCASE "
                            "AND id<>?", (name, exclude_id)).fetchone() is not None


def rename_channel(conn, lock, new, cid):
    with lock:
        conn.execute("UPDATE channels SET name=? WHERE id=?", (new, cid))
        conn.commit()


def mark_read(conn, lock, msg_id, cid, viewer, ts):
    """Mark a channel read up to one message. Returns the message id, or
    None if the message is not in the channel."""
    with lock:
        row = conn.execute("SELECT id FROM messages WHERE msg_id=? AND channel_id=?",
                           (msg_id, cid)).fetchone()
        if not row:
            return None
        conn.execute("INSERT INTO receipts (channel_id, user_hash, last_id, ts) "
                     "VALUES (?, ?, ?, ?) "
                     "ON CONFLICT(channel_id, user_hash) DO UPDATE SET "
                     "last_id=MAX(receipts.last_id, excluded.last_id), ts=excluded.ts",
                     (cid, viewer, row["id"], ts))
        conn.commit()
    return row["id"]


def list_attachment_paths(conn, lock):
    with lock:
        return conn.execute("SELECT DISTINCT path FROM attachments").fetchall()


def save_guild(conn, lock, guild_id, name, node_hash, delivery_hash, prop_hash):
    with lock:
        conn.execute("INSERT OR REPLACE INTO guilds "
                     "(id, name, node_hash, delivery_hash, prop_hash) "
                     "VALUES (?, ?, ?, ?, ?)",
                     (guild_id, name, node_hash, delivery_hash, prop_hash))
        conn.commit()
