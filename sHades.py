#!/usr/bin/env python3
# sHades guild server — implements plan.md v2.2 (phases 1-6).
#
# One process, one RNS identity, three destinations:
#   lxmf.delivery      — members post to channels by messaging the guild (#channel first token)
#   lxmf.propagation   — mesh reachability (enable_propagation); guild-bound traffic rides
#                        the propagation network and is delivered locally on arrival
#   nomadnetwork.node  — the Micron chatroom UI + /api/* endpoints
#
# Every API call used here is verified against the installed stack:
#   rns 1.1.3 (/usr/local/lib/python3.10/dist-packages/RNS)
#   lxmf 0.9.4 (~/.local/lib/python3.10/site-packages/LXMF)
#   nomadnet 0.9.8 (~/.local/lib/python3.10/site-packages/nomadnet)
# See plan.md for file:line citations and tests/ for the verification suite.

import os
import re
import sys
import json
import time
import base64
import shutil
import argparse
import sqlite3
import hashlib
import secrets
import threading
import urllib.error
import urllib.request
import updater
import store
import llm_guard
import applet_grants
from collections import defaultdict, deque

import RNS
import LXMF
import governance_keys
from RNS.vendor import umsgpack as msgpack

# ----------------------------------------------------------------------------------
# Configuration
# ----------------------------------------------------------------------------------

DEFAULT_STORAGE = os.path.expanduser("~/.sHades")
GUILD_NAME      = "sHades Hub"

DEBUG           = False   # set via --debug; enables verbose attachment/ingest logging

MAX_CONTENT_LEN   = 2000          # per-message character cap (Discord-style)
MAX_ATTACHMENTS   = 4             # files per message
MAX_ATTACHMENT_SZ = 10 * 1024 * 1024   # 10 MB per attachment (payload law)
MAX_AVATAR_SZ     = 64 * 1024
RATE_MAX_POSTS    = 10            # per sender per channel
RATE_WINDOW_S     = 60
PAGE_SIZE         = 50
TOKEN_TTL_S       = 900
ATTACHMENT_EXT    = {"png", "jpg", "jpeg", "gif", "webp", "mp3", "ogg", "wav",
                     "flac", "mp4", "webm", "pdf", "txt"}

# Channel kinds: chat, a NomadNet micron "site", or a terminal stream.
# Defined in store.py; imported here so existing references keep working.
CHANNEL_KINDS = store.CHANNEL_KINDS

# Permission bitmask (U5). Guild-wide bits (MANAGE_*/ADMIN) live on roles;
# channel-scoped bits (VIEW/POST) live in channel_overwrites keyed by role
# (role_id 0 = @everyone). Missing @everyone row defaults to open reading
# and posting, which preserves pre-roles behaviour.
PERMS = {"VIEW": 1, "POST": 2, "MANAGE_MESSAGES": 4, "MANAGE_CHANNEL": 8,
         "MANAGE_ROLES": 16, "ADMIN": 32, "SITE_EDIT": 64}
PERM_ALL = 127
DEFAULT_CHANNEL_PERMS = PERMS["VIEW"] | PERMS["POST"]
_GUILD_MANAGE_BITS = (PERMS["MANAGE_MESSAGES"] | PERMS["MANAGE_CHANNEL"] |
                      PERMS["MANAGE_ROLES"] | PERMS["ADMIN"])

# Blobs + site resources (JSON API v1 phases 3-4): content-addressed media,
# uploaded once and referenced by id. Chunked get keeps memory bounded.
BLOB_CHUNK_DEFAULT = 256 * 1024   # /api/v1/blobs/get default slice
BLOB_CHUNK_MAX     = 1024 * 1024  # ... and hard cap per request
BLOB_UPLOAD_CHUNK  = 256 * 1024   # chunked-upload default slice; the server
# is what dictates chunk_size per session anyway
MAX_BLOB_SZ        = 10 * 1024 * 1024   # payloads max 10 MB (tay, v0.29-c)
BLOB_UPLOAD_IDLE_S = 600          # staged upload idle this long -> reaped
SITE_PATH_RE       = re.compile(r"^/[a-zA-Z0-9][a-zA-Z0-9._/\-]{0,127}$")
EXT_MIME           = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
                      "gif": "image/gif", "webp": "image/webp", "mp3": "audio/mpeg",
                      "ogg": "audio/ogg", "wav": "audio/wav", "flac": "audio/flac",
                      "mp4": "video/mp4", "webm": "video/webm", "pdf": "application/pdf",
                      "txt": "text/plain", "mu": "text/micron"}

# JSON API v1 stream state
EVENT_LOG_MAX     = 200    # per-channel event ring; a cursor older than this resyncs
STREAM_WAIT_S     = 4.0    # default long-poll wait (server side)
STREAM_WAIT_MAX   = 10.0   # hard cap on one poll's wait
SUB_TTL_S         = 120.0  # a subscription not polled for this long is dropped
TYPING_TTL_S      = 5.0    # a "typing" flag expires this long after its last ping

# Term channels (JSON API v1 phase 5): a guild console over the stream — a
# line-based REPL executed in-process. Never a pty, never a subprocess, never
# a shell: the command table below is the whole attack surface.
TERM_IDLE_S       = 300.0  # session closed after this much inactivity
TERM_MAX_PER_USER = 4      # concurrent sessions per user
TERM_MAX_TOTAL    = 32     # concurrent sessions guild-wide
TERM_MAX_INPUT    = 2000   # bytes per term/data payload
TERM_IN_RATE      = (30, 60)  # commands per window (uses rate_ok)

# ----------------------------------------------------------------------------------
# Globals (set up by run(); import-safe for unit tests)
# ----------------------------------------------------------------------------------

db        = None
db_lock   = threading.RLock()
router          = None
guild_delivery  = None            # lxmf.delivery destination
node_destination  = None          # nomadnetwork.node destination
guild_identity    = None
STORAGE         = None
GUILD_ID        = "main_guild"
ANNOUNCE_DELAY  = LXMF.LXMRouter.NODE_ANNOUNCE_DELAY

_tokens       = {}                # token -> (user_hash, scope, expires_at)
_tokens_lock  = threading.Lock()
_rate_windows = defaultdict(deque)  # (sender, channel) -> deque[timestamps]
_rate_lock    = threading.Lock()
MODERATORS    = set()             # canonical user hashes; seeded from moderators.txt at boot
ADMIN_USERS   = set()             # canonical user hashes; seeded from admin.txt at boot
NODE_REGISTRY = {}                # node_hash -> {address, port, last_seen}
NODE_REGISTRY_LOCK = threading.Lock()
# Presence is link-derived (v0.29): a user is online iff at least one of their
# guild links is ACTIVE. RNS monitors link health with its own keepalives and
# teardowns -- the "pings baked in" -- so no application-layer heartbeat runs
# on top. ONLINE_LINKS maps link_id -> user_hash, bound on every API request
# (the request's remote_identity is the proof of who is behind the link).
ONLINE_LINKS = {}                 # link_id -> user_hash
ONLINE_LINK_SPOT = {}             # link_id -> time of last identified request
ONLINE_LINKS_LOCK = threading.Lock()

# Stream state for the JSON API. One subscription per link: subscribing to a
# channel replaces whatever that link was streaming, which is what makes
# "only the active channel flows" a server-side rule rather than a convention.
EVENT_COND    = threading.Condition()   # guards EVENT_LOG and wakes stream pollers
EVENT_LOG     = {}                      # channel_id -> deque[(seq, event)], maxlen EVENT_LOG_MAX
EVENT_SEQ     = 0                       # single global sequence; cursors are per-channel views of it
SUBSCRIPTIONS = {}                      # link_id -> {user_hash, channel, cursor, at}
SUB_BY_USER   = {}                      # user_hash -> {channel, link_id, at}
SUB_LOCK      = threading.Lock()

# hub-side liveness refs: lets the reaper name why a client link died
HUB_SEEN_LINKS = {}
HUB_SEEN_LOCK = threading.Lock()
TYPING        = {}                      # channel_id -> {user_hash: expires_at}
TYPING_LOCK   = threading.Lock()

FIELD_ATTACHMENTS = LXMF.FIELD_FILE_ATTACHMENTS  # 0x05 — envelope ours (plan §14)

# P11 version bridge: the server knows its own version. Lockstep with
# buildozer.spec and kivy_client.APP_VERSION (tests/test_update_meta.py).
SERVER_VERSION = "0.36.85"

# ----------------------------------------------------------------------------------
# Database
# ----------------------------------------------------------------------------------

# Schema lives in store.py; this alias keeps sHades.SCHEMA working for
# callers (including the unit tests, which execute it directly).
SCHEMA = store.SCHEMA

# Storage lives in store.py (schema, connection, channel/sequence helpers).
# These aliases and wrappers bind the guild's module-global `db` at call
# time, so the rest of the server — and the unit tests, which assign
# sHades.db directly — keep calling the same names with the same signatures.
_migrate_schema = store.migrate_schema
open_db = store.open_db


def ensure_channel(name, kind="chat"):
    """Create a channel + its revision counter if needed. Returns channel id."""
    return store.ensure_channel(db, db_lock, GUILD_ID, name, kind, emit=_emit_event)


def channel_name(cid):
    return store.channel_name(db, cid)


def bump_seq(cid):
    return store.bump_seq(db, cid)


def get_seq(cid):
    return store.get_seq(db, cid)

# ----------------------------------------------------------------------------------
# Small helpers
# ----------------------------------------------------------------------------------

def hexstr(b):
    return RNS.hexrep(b, delimit=False)

def now():
    return time.time()


def dlog(msg):
    """Debug log — only prints when --debug is passed."""
    if DEBUG:
        print(f"[DEBUG] {msg}", flush=True)

# ----------------------------------------------------------------------------------
# Micron rendering (verified grammar: nomadnet/ui/textui/MicronParser.py, Browser.py)
# ----------------------------------------------------------------------------------

def page_header(bg="223"):
    # 3-hex colors only (Browser.py:1094-1096 ignores 6-digit); #!c=0 defeats the
    # 12h peer cache — mandatory on every dynamic page.
    return "#!c=0\n#!bg=%s\n" % bg

def esc_micron_text(s):
    """Escape a plain-text run. In text mode only \\ and ` are special (MicronParser
    make_output text branch); [ < { are literal there."""
    return s.replace("\\", "\\\\").replace("`", "\\`")

def fmt_time(ts):
    return time.strftime("%H:%M", time.localtime(ts))

_MD_TOKEN = re.compile(
    r"`(?P<code>[^`\n]{1,256})`"
    r"|(?P<bold>\*\*[^*\n]{1,256}\*\*)"
    r"|(?P<under>__[^_\n]{1,256}__)"
    r"|\[(?P<label>[^\]\n]{1,128})\]\((?P<target>[^)\s]{1,256})\)"
    r"|(?P<italic>\*[^*\n]{1,256}\*)"
)
_LINK_TARGET = re.compile(r"^(/[a-zA-Z0-9/._-]{1,128}|[0-9a-f]{32}(/[a-zA-Z0-9/._-]{0,128})?)$")

def md_to_micron_line(line):
    """Translate the message markdown subset to Micron; escape everything else.
    Subset: **bold**, *italic*, __underline__, `code`, [label](target).
    Single-pass token scan: independent per-rule finditer() passes would eat each
    other's delimiters (e.g. the italic rule pairing '**'s closing asterisk with
    a later opening one). Leftmost token wins; code content renders inert."""
    out = []
    pos = 0
    for m in _MD_TOKEN.finditer(line):
        out.append(esc_micron_text(line[pos:m.start()]))
        g = m.lastgroup
        if g == "code":
            out.append("`F8a8" + esc_micron_text(m.group("code")) + "`f")
        elif g == "bold":
            out.append("`!" + esc_micron_text(m.group("bold")[2:-2]) + "!`")
        elif g == "under":
            out.append("`_" + esc_micron_text(m.group("under")[2:-2]) + "_`")
        elif g == "italic":
            out.append("`*" + esc_micron_text(m.group("italic")[1:-1]) + "*`")
        else:  # link
            target = m.group("target")
            if _LINK_TARGET.match(target):
                # Micron link form: `[label`target] (backtick-separated; link parse
                # happens in formatting mode, i.e. always after a backtick)
                out.append("`[" + esc_micron_text(m.group("label")) + "`" + target + "]")
            else:
                out.append(esc_micron_text(m.group(0)))
        pos = m.end()
    out.append(esc_micron_text(line[pos:]))
    return "".join(out)

def render_content(content):
    """Line-start escapes are decided from the ORIGINAL line's first character
    (translated output legitimately begins with formatting backticks)."""
    out = []
    for l in (content or "").split("\n"):
        rendered = md_to_micron_line(l)
        if l and l[0] in ">-#`<\\{":
            rendered = "\\" + rendered
        out.append(rendered)
    return "\n".join(out)

def get_username(author_hash):
    return store.get_username(db, db_lock, author_hash)

def username_fragment(author_hash):
    """§5 rendering rule: linked username when the user registered a profile node,
    otherwise a BOLD plain name. (A micron link cannot be nested inside a bold
    formatting run — the parser would break — so links render unbolded.)"""
    row = store.user_row(db, db_lock, author_hash)
    name = (row["username"] if row else None) or ("user-" + author_hash[:6])
    if row and row["profile_node"] and re.match(r"^[0-9a-f]{32}$", row["profile_node"]):
        # bare 32-hex target = that node's home page (Browser.py parse_url)
        return "`[" + esc_micron_text(name) + "`" + row["profile_node"] + "]"
    return "`!" + esc_micron_text(name) + "!`"

# ----------------------------------------------------------------------------------
# CSRF tokens: every mutating PAGE action requires a server-issued one-time token.
# A message containing a micron link can otherwise perform actions as whoever clicks
# it (link field constants carry the attacker's values). Tokens are minted per page
# render, bound to (viewer, scope), consumed on use — a forger can craft step-1 links
# but never step-2 (the token is only ever rendered to the requester).
# API endpoints are not forgeable from micron links: the browser submits
# field_/var_-prefixed keys, while api handlers read unprefixed keys (plan §14).
# ----------------------------------------------------------------------------------

def issue_token(user, scope, ttl=TOKEN_TTL_S):
    token = secrets.token_hex(16)
    with _tokens_lock:
        cutoff = now()
        for t in [t for t, v in _tokens.items() if v[2] < cutoff]:
            del _tokens[t]
        _tokens[token] = (user, scope, now() + ttl)
    return token

def check_token(user, scope, token):
    if not token:
        return False
    with _tokens_lock:
        v = _tokens.get(token)
        if v and v[0] == user and v[1] == scope and v[2] >= now():
            del _tokens[token]
            return True
    return False

# ----------------------------------------------------------------------------------
# Rate limiting + moderation
# ----------------------------------------------------------------------------------

def rate_ok(sender, channel_id, max_posts=None, window_s=None):
    key = (sender, channel_id)
    max_posts = max_posts if max_posts is not None else RATE_MAX_POSTS
    window_s = window_s if window_s is not None else RATE_WINDOW_S
    with _rate_lock:
        w = _rate_windows[key]
        cutoff = now() - window_s
        while w and w[0] < cutoff:
            w.popleft()
        if len(w) >= max_posts:
            return False
        w.append(now())
        return True

def is_banned(sender):
    return store.is_banned(db, db_lock, sender)

def can_delete(viewer, row):
    """Author or guild moderator (plan §7)."""
    return viewer is not None and (row["author_hash"] == viewer or is_moderator(viewer))

def ban_user(user, reason="", by=None):
    store.ban_user(db, db_lock, user, reason, by)

def unban_user(user):
    store.unban_user(db, db_lock, user)

def is_muted(sender):
    return store.is_muted(db, db_lock, sender)

def mute_user(user, reason="", by=None):
    store.mute_user(db, db_lock, user, reason, by)

def unmute_user(user):
    store.unmute_user(db, db_lock, user)

def load_moderators(path):
    """moderators.txt: one canonical (lxmf.delivery) user hash per line, '#' comments.
    The file is the boot-time source of truth; MODERATORS is the live set."""
    MODERATORS.clear()
    if os.path.isfile(path):
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and re.match(r"^[0-9a-f]{32}$", line):
                    MODERATORS.add(line)
    return len(MODERATORS)

def load_admins(path):
    """admin.txt: same format as moderators.txt. ADMIN_USERS is the live
    set; boot seeding also assigns the Admin role to every hash here."""
    ADMIN_USERS.clear()
    if os.path.isfile(path):
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and re.match(r"^[0-9a-f]{32}$", line):
                    ADMIN_USERS.add(line)
    return len(ADMIN_USERS)

def is_moderator(user):
    """Guild-wide moderator check: any role carrying MANAGE_MESSAGES or
    ADMIN, or the legacy MODERATORS set (moderators.txt, kept for backward
    compatibility with existing deployments and tests)."""
    if user is None:
        return False
    if user in MODERATORS:
        return True
    if has_role_perm(user, PERMS["MANAGE_MESSAGES"] | PERMS["ADMIN"]):
        return True
    # a community-wide delegation of the moderator capability counts
    return has_delegated_perm(user, store.DELEGATION_SCOPE_ALL,
                              PERMS["MANAGE_MESSAGES"])

def has_role_perm(user, bits):
    """Guild-wide: does any of the user's roles carry any of `bits`?
    The legacy MODERATORS set (moderators.txt without roles) counts as
    carrying MANAGE_MESSAGES and MANAGE_CHANNEL."""
    if user is None:
        return False
    if user in MODERATORS and bits & (PERMS["MANAGE_MESSAGES"] |
                                      PERMS["MANAGE_CHANNEL"]):
        return True
    return store.user_has_role_perm(db, db_lock, user, bits)

def _effective_perms(user_hash, channel_id, base):
    """The union: base + each of the user's roles' perms + each role's
    per-channel overwrite. The admin short-circuit lives in has_perm."""
    return store.effective_perms(db, db_lock, user_hash, channel_id, base)

def _announce_post_ok(user_hash, channel_id):
    """kind=='announce' POST gate (P8): moderators/admins always; everyone
    else only with an EXPLICIT POST grant -- an @everyone overwrite row
    carrying POST, a role perm, or a role overwrite. The open channel
    default confers VIEW here, never POST."""
    if is_moderator(user_hash):
        return True
    if user_hash is None:
        return False
    base = store.channel_base_perms(db, db_lock, channel_id)
    perms = _effective_perms(user_hash, channel_id,
                             base if base is not None else 0)
    return (perms & PERMS["POST"]) != 0

def has_delegated_perm(user, channel_id, bit):
    """Does a live delegation certificate give `user` this bit here?

    Three conditions, all checked at USE time, not only at issue time:
      - the certificate is unrevoked and unexpired;
      - its scope covers this channel (that channel, or "*");
      - the delegator STILL holds the bit — a certificate can never
        confer more than the delegating identity controls right now
        (MODERATION.md §15). The delegator's authority is read from
        their ROLES only: a delegate cannot re-delegate what they were
        given, so delegation chains cannot form.
    """
    if user is None or not bit:
        return False
    scopes = []
    if channel_id:
        scopes.append(channel_id)
    scopes.append(store.DELEGATION_SCOPE_ALL)
    for scope in scopes:
        for row in store.delegation_find(db, db_lock, user, scope):
            if not (row["bits"] & bit):
                continue
            if not has_role_perm(row["delegator"], bit):
                continue        # the delegator no longer holds it
            return True
    return False


def has_perm(user, channel_id, bit):
    """Effective permission for one channel. VIEW/POST = the @everyone
    overwrite (or the open default) UNION each of the user's roles' own
    perms UNION each role's per-channel overwrite. Guild-wide bits
    (MANAGE_*/ADMIN) delegate to the user's roles; ADMIN short-circuits."""
    if user is None:
        return False
    if has_delegated_perm(user, channel_id, bit):
        return True
    if has_trust_perm(user, channel_id, bit):
        return True
    if bit & _GUILD_MANAGE_BITS:
        return has_role_perm(user, bit)
    base = store.channel_base_perms(db, db_lock, channel_id)
    is_admin = store.user_has_role_perm(db, db_lock, user, PERMS["ADMIN"])
    perms = _effective_perms(user, channel_id,
                             base if base is not None else DEFAULT_CHANNEL_PERMS)
    if is_admin:
        return True
    return (perms & bit) != 0

def page_can_view(user, channel_id):
    """Anonymous NomadNet readers see only channels whose @everyone
    overwrite (or the open default) grants VIEW; identified readers take
    their role grants. has_perm itself rejects user=None, which is what
    makes the anonymous lane a separate question. (tay fork tier-1)"""
    if user is not None:
        return has_perm(user, channel_id, PERMS["VIEW"])
    base = store.channel_base_perms(db, db_lock, channel_id)
    perms = base if base is not None else DEFAULT_CHANNEL_PERMS
    return bool(perms & PERMS["VIEW"])

def attachment_visible(viewer, fname):
    """A stored attachment is readable only through a visible, non-deleted
    message. Serving a hash-keyed file with no message linkage would let
    anyone with a node link pull every stored blob by name (or after its
    message was deleted). (tay fork tier-1)"""
    rows = store.attachment_channels(db, db_lock, fname)
    return any(page_can_view(viewer, row["channel_id"]) for row in rows)

def _ensure_role(name, perms, position=0, color=None):
    """Create a role if missing (boot seeding / role editor). Returns id."""
    return store.ensure_role(db, db_lock, name, perms, position, color)

def _assign_role(user_hash, role_id):
    store.assign_role(db, db_lock, user_hash, role_id)

FOUNDER_ROLE_NAME = "Founder"

def _maybe_founder(viewer):
    """Grant the Founder role to the first member of a server (the creator).

    tay: "add roles. first person into a server (the creator) should be
    able to add/delete channels and have founder role." The Founder role
    carries every permission bit, so add/delete channels (and role
    management) flow through the existing U5 gates with no new gates.
    Called after every users upsert; grants exactly once, when this
    upsert created the users table's first row — no later registration
    can ever reach it, and existing deployments with members are never
    touched.
    """
    if store.count_users(db, db_lock) != 1:
        return
    rid = _ensure_role(FOUNDER_ROLE_NAME, PERM_ALL, position=200, color="FB8")
    _assign_role(viewer, rid)
    _audit(viewer, "role.founder", None, "first member granted Founder")

def load_role_seeds(storage):
    """Boot-time role seeding (U5): admin.txt hashes get the Admin role
    (ADMIN + all manage bits), moderators.txt hashes the Moderator role
    (MANAGE_MESSAGES|MANAGE_CHANNEL). Same one-hash-per-line format as
    moderators.txt; '#' comments allowed."""
    admin_id = _ensure_role("Admin", PERM_ALL, position=100, color="F8a8")
    mod_id = _ensure_role("Moderator",
                          PERMS["MANAGE_MESSAGES"] | PERMS["MANAGE_CHANNEL"],
                          position=50, color="8a8")
    for fname, role_id in (("admin.txt", admin_id), ("moderators.txt", mod_id)):
        path = os.path.join(storage, fname)
        if not os.path.isfile(path):
            continue
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and \
                        re.match(r"^[0-9a-f]{32}$", line):
                    _assign_role(line, role_id)

def _reap_stale_nodes():
    """Presence sweep (v0.29): derive presence from link liveness.

    A binding whose link is no longer in RNS.Transport.active_links is
    dropped; directory entries for users with no live link go with them
    (the node is unreachable). Presence transitions fire exactly once --
    comparing the derived online set around the prune -- and stream as
    guild-wide presence events. Previously every client had to re-register
    every 4 seconds so an 8s timer could guess liveness; RNS keepalives
    and teardowns already do that job."""
    before = set(online_users())
    active = {l.link_id for l in list(RNS.Transport.active_links)
              if l.status == RNS.Link.ACTIVE}
    # Presence is traffic, not status: a link the request dispatcher
    # identified recently is live even when its RNS status snapshot
    # reads STALE (short keepalive on fast links, traffic gaps) -- the
    # 10 Hz relay frames keep the spot warm for voice speakers. The
    # grace only extends links the hub knows as real link objects
    # (HUB_SEEN_LINKS): a presence entry with no known object is a
    # synthetic bind, and absence from active_links is that link's
    # death -- the v0.29 contract pinned by test_streams, where the
    # death transition must fire on the same reap, not after a grace.
    with ONLINE_LINKS_LOCK:
        with HUB_SEEN_LOCK:
            fresh = {lid for lid in list(ONLINE_LINKS)
                     if lid in HUB_SEEN_LINKS
                     and time.time() - ONLINE_LINK_SPOT.get(lid, 0.0)
                     < VOICE_RNS_STALE_GRACE_S}
        active |= fresh
        vanished = [HUB_SEEN_LINKS.pop(lid) for lid in list(HUB_SEEN_LINKS)
                    if lid not in active]
        for l in list(RNS.Transport.active_links):
            if l.link_id in active:
                HUB_SEEN_LINKS[l.link_id] = l
    for l in vanished:
        try:
            RNS.log("hub link vanished: status=%s reason=%s" % (
                l.status, l.teardown_reason), RNS.LOG_NOTICE)
        except Exception:
            pass
    with ONLINE_LINKS_LOCK:
        pruned = [lid for lid in list(ONLINE_LINKS) if lid not in active]
        for lid in pruned:
            l = HUB_SEEN_LINKS.get(lid)
            raw = None
            in_tl = False
            try:
                for tl in list(RNS.Transport.active_links):
                    if tl.link_id == lid:
                        in_tl = True
                        raw = getattr(tl, "status", None)
                        break
            except Exception as e:
                RNS.log("presence prune diag failed: %s" % e,
                        RNS.LOG_ERROR)
        for lid in pruned:
            ONLINE_LINKS.pop(lid, None)
        live_users = set(ONLINE_LINKS.values())
    with SUB_LOCK:
        for lid in [lid for lid in SUBSCRIPTIONS if lid not in active]:
            s = SUBSCRIPTIONS.pop(lid)
            cur = SUB_BY_USER.get(s["user_hash"])
            if cur and cur.get("link_id") == lid:
                del SUB_BY_USER[s["user_hash"]]
    with NODE_REGISTRY_LOCK:
        stale = [h for h, e in list(NODE_REGISTRY.items())
                 if e.get("user_hash") not in live_users]
        if stale:
            for h in stale:
                del NODE_REGISTRY[h]
                RNS.log("dropped node %s (link down)" % h[:12], RNS.LOG_NOTICE)
    # Voice rooms: a member without a live link is out of the room (the
    # roster ride the event ring, so callers see the change on push).
    voice_touched = []
    with VOICE_ROOMS_LOCK:
        for cid, members in list(VOICE_ROOMS.items()):
            for v in [v for v in members if v not in live_users]:
                members.pop(v, None)
                voice_touched.append(cid)
                RNS.log("voice reaper: %s lost in %s" % (v[:12], cid[:8]),
                        RNS.LOG_NOTICE)
            if cid in VOICE_ROOMS and not VOICE_ROOMS[cid]:
                del VOICE_ROOMS[cid]
    after = set(online_users())
    for cid in sorted(set(voice_touched)):
        try:
            RNS.log("voice reaper: member without live link dropped (%s)"
                    % cid[:8], RNS.LOG_NOTICE)
            _voice_emit_roster(cid, "left")
        except Exception as e:
            RNS.log("voice roster push failed: %s" % e, RNS.LOG_ERROR)
    if after != before:
        _emit_event(None, "presence", {"users": _presence_payload()},
                    guild_wide=True)
    return stale

def _node_reaper():
    while True:
        time.sleep(1.0)
        try:
            _reap_stale_nodes()
        except Exception as e:
            RNS.log("node reaper error: %s" % e, RNS.LOG_ERROR)
        try:
            if BLOB_UPLOADS:
                _reap_stale_uploads()
        except Exception as e:
            RNS.log("upload reaper error: %s" % e, RNS.LOG_ERROR)
        try:
            if _update_maybe_tick():
                pass
        except Exception as e:
            RNS.log("update tick error: %s" % e, RNS.LOG_ERROR)
        try:
            if ATT_RAM:
                _att_ram_sweep()
        except Exception as e:
            RNS.log("att RAM reaper error: %s" % e, RNS.LOG_ERROR)

def online_users():
    """The active user list, derived from guild link liveness (v0.29).

    A user is online iff at least one of their guild links is in
    RNS.Transport.active_links (RNS Link.ACTIVE -- keepalives and teardown
    monitor the link natively). ONLINE_LINKS binds link_id -> user_hash on
    every API request; the remote_identity on the request is the proof of
    who is behind the link, so a binding cannot be forged.

    Keyed by canonical user hash (the lxmf.delivery destination hash) so the
    result joins directly against messages.author_hash / members.member_hash.
    A user with several registered nodes keeps only their most recent entry.

    Returns {user_hash: {user_hash, username, node_hash, last_seen}}.
    """
    with ONLINE_LINKS_LOCK:
        live_users = set(ONLINE_LINKS.values())
    with NODE_REGISTRY_LOCK:
        entries = [(e.get("user_hash"), h, e.get("last_seen", 0.0))
                   for h, e in NODE_REGISTRY.items()
                   if e.get("user_hash") in live_users]
    users = {}
    for user_hash, node_hash, last_seen in entries:
        prev = users.get(user_hash)
        if prev is None or last_seen > prev["last_seen"]:
            users[user_hash] = {"user_hash": user_hash, "node_hash": node_hash,
                                "last_seen": last_seen,
                                "username": get_username(user_hash)}
    return users

# ----------------------------------------------------------------------------------
# Attachments (content-addressed on disk; one request handler per file, the
# nomadnet/Node.py register_files pattern)
# ----------------------------------------------------------------------------------

def safe_ext(name, mime):
    m = re.search(r"\.([a-zA-Z0-9]{1,8})$", name or "")
    if m and m.group(1).lower() in ATTACHMENT_EXT:
        return m.group(1).lower()
    mm = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "audio/mpeg": "mp3"}
    return mm.get((mime or "").lower(), "bin")

def store_attachment(name, mime, data, by=None):
    if not isinstance(data, (bytes, bytearray)) or not data:
        return None
    if len(data) > MAX_ATTACHMENT_SZ:
        return None
    digest = hashlib.sha256(data).hexdigest()[:32]
    fname = f"{digest}.{safe_ext(name, mime)}"
    if _attachment_mode() == "ephemeral":
        # P2: the message row persists, the attachment bytes live in
        # the RAM registry until the TTL; the /file/attachments/<fname>
        # handler below stays registered so remote fetches route and
        # land in the RAM branch (serve + att/get resolve RAM-first).
        _att_ram_put(digest, bytes(data), str(name)[:128],
                     str(mime)[:64], by)
    else:
        adir = os.path.join(STORAGE, "attachments")
        os.makedirs(adir, exist_ok=True)
        path = os.path.join(adir, fname)
        try:
            if not os.path.exists(path):
                with open(path, "wb") as f:
                    f.write(data)
        except Exception as e:
            RNS.log(f"store_attachment write failed for {fname}: {e}",
                    RNS.LOG_ERROR)
            return None
    dlog(f"store_attachment: name={name!r} mime={mime!r} size={len(data)} fname={fname}")
    if node_destination is not None:
        node_destination.register_request_handler(
            "/file/attachments/" + fname, serve_attachment_file,
            allow=RNS.Destination.ALLOW_ALL, auto_compress=32_000_000)
        dlog(f"store_attachment: registered handler /file/attachments/{fname}")
    return fname

def serve_attachment_file(path, data, request_id, link_id, remote_identity, requested_at):
    fname = path.rsplit("/", 1)[-1]
    dlog(f"serve_attachment_file: requested fname={fname!r}")
    if not re.match(r"^[0-9a-f]{32}\.[a-z0-9]{1,8}$", fname):
        dlog(f"serve_attachment_file: invalid fname {fname!r}")
        return b"not found"
    if not attachment_visible(viewer_of(remote_identity), fname):
        dlog(f"serve_attachment_file: gated {fname!r}")
        return b"not found"
    entry = _att_ram_get(fname.split(".")[0])
    if entry is not None:
        blob = bytes(entry["bytes"])
        dlog(f"serve_attachment_file: served {fname} from RAM "
             f"({len(blob)} bytes)")
        return blob
    fpath = os.path.join(STORAGE, "attachments", fname)
    if os.path.isfile(fpath):
        with open(fpath, "rb") as f:
            blob = f.read()
        dlog(f"serve_attachment_file: served {fname} ({len(blob)} bytes)")
        return blob
    dlog(f"serve_attachment_file: file not found {fpath}")
    return b"not found"

# ----------------------------------------------------------------------------------
# Ingest (plan §4): both LXMF delivery and page compose converge here.
# One transaction: user placeholder, message row, attachments, members, seq bump.
# ----------------------------------------------------------------------------------

_last_post_at = {}              # user_hash -> ts of last accepted post (slowmode)
_last_post_lock = threading.Lock()

def _slow_ok(user_hash, seconds):
    """Slowmode gate: True if the user may post now (and records the
    post). Uses its own lock so it never deadlocks with db_lock."""
    t = now()
    with _last_post_lock:
        last = _last_post_at.get(user_hash, 0.0)
        if t - last < seconds:
            return False
        _last_post_at[user_hash] = t
    return True

def ingest(channel_id, author_hash, content, ts=None, attachments=None):
    dlog(f"ingest: channel={channel_id[:12]} author={author_hash[:12]} content_len={len(content or '')} attachments={len(attachments or [])}")
    if is_banned(author_hash):
        return None
    if is_muted(author_hash):
        return None  # muted: post silently dropped
    _kind_row = store.channel_row(db, db_lock, channel_id)
    _chn_kind = _kind_row["kind"] if _kind_row else "chat"
    if _chn_kind == "announce":
        # P8: announcements only -- explicit grants (or mods); the open
        # default never confers POST on an announce channel
        if not _announce_post_ok(author_hash, channel_id):
            RNS.log("ingest: announce POST denied for %s in %s"
                    % (author_hash[:12], channel_id[:12]), RNS.LOG_WARNING)
            return None
    elif not has_perm(author_hash, channel_id, PERMS["POST"]):
        RNS.log("ingest: POST denied for %s in %s" % (author_hash[:12],
                                                      channel_id[:12]),
                RNS.LOG_WARNING)
        return None  # no POST permission in this channel
    # guild-wide slowmode (admin setting): one post per N seconds per user
    slow = 0
    try:
        slow = int(_cfg_get("slowmode", "0") or 0)
    except (TypeError, ValueError):
        slow = 0
    if slow > 0 and not _slow_ok(author_hash, slow) \
            and not has_role_perm(author_hash, PERMS["ADMIN"]):
        RNS.log("ingest: slowmode drop for %s" % author_hash[:12],
                RNS.LOG_DEBUG)
        return None
    content = (content or "").strip()
    if not content and not attachments:
        dlog("ingest: empty content and no attachments, rejecting")
        return None
    if len(content) > MAX_CONTENT_LEN:
        content = content[:MAX_CONTENT_LEN]
    ts = ts if isinstance(ts, (int, float)) and ts > 0 else now()
    msg_id = hexstr(RNS.Identity.full_hash(
        f"{channel_id}|{author_hash}|{ts}|{content}".encode()))
    att_meta = []
    if store.message_exists(db, db_lock, msg_id):
        dlog(f"ingest: duplicate msg_id {msg_id[:12]}")
        return None  # duplicate
    att_rows = []
    for idx, att in enumerate((attachments or [])[:MAX_ATTACHMENTS]):
        try:
            name, mime, blob = att
        except Exception:
            dlog(f"ingest: malformed attachment at idx {idx}, skipping")
            continue
        fname = store_attachment(str(name)[:128], str(mime)[:64],
                                 blob, by=author_hash)
        if fname:
            dlog(f"ingest: stored attachment idx={idx} name={name} fname={fname}")
            att_rows.append((idx, str(name)[:128], str(mime)[:64], len(blob), fname))
            att_meta.append({"name": str(name)[:128], "mime": str(mime)[:64],
                             "size": len(blob), "path": "/file/attachments/" + fname})
        else:
            dlog(f"ingest: store_attachment returned None for idx={idx} name={name}")
    if not store.ingest_insert(db, db_lock, msg_id, channel_id, ts, author_hash,
                               content, att_rows):
        return None  # duplicate raced in
    # Parse and record @mentions
    mentioned_hashes = []
    for m in re.finditer(r"(?<![a-zA-Z0-9_.\-])@([a-zA-Z0-9_.\-]{2,32})(?![a-zA-Z0-9_.\-])", content):
        uname = m.group(1)
        mh = store.get_user_by_username(db, db_lock, uname)
        if mh and mh != author_hash:  # don't mention yourself
            mentioned_hashes.append(mh)
    if mentioned_hashes:
        store.insert_mentions(db, db_lock, msg_id, channel_id, author_hash,
                              mentioned_hashes, ts)
        # Emit mention events to each mentioned user's private stream
        for mh in mentioned_hashes:
            _emit_event(f"mentions:{mh}", "mention", {
                "msg_id": msg_id, "channel_id": channel_id, "ts": ts,
                "author_hash": author_hash, "username": get_username(author_hash),
                "content": content,
            })
    RNS.log(f"ingest #{channel_name(channel_id)} msg {msg_id[:12]} from {author_hash[:12]}",
            RNS.LOG_DEBUG)
    # Stream event: subscribers of this channel get the full message row.
    _emit_event(channel_id, "msg", {"msg": {
        "msg_id": msg_id, "channel_id": channel_id, "ts": ts,
        "author_hash": author_hash, "username": get_username(author_hash),
        "content": content, "edited_at": None, "deleted_at": None,
        "attachments": att_meta, "reactions": [],
    }})
    return msg_id

def extract_channel(content):
    """Leading '#channel' token → (channel_id, body). No prefix → general."""
    m = re.match(r"^\s*#([a-zA-Z0-9_\-]{1,32})[ \t]?\n?", content or "")
    if m:
        return ensure_channel(m.group(1)), (content or "")[m.end():].lstrip()
    return ensure_channel("general"), (content or "")

# ----------------------------------------------------------------------------------
# LXMF delivery callback (verified: fires per accepted inbound LXM, LXMRouter.py:1805)
# ----------------------------------------------------------------------------------

def on_message(lxm):
    try:
        sender = hexstr(lxm.source_hash)
        content = lxm.content
        if isinstance(content, bytes):
            content = content.decode("utf-8", "replace")
        channel_id, body = extract_channel(content)
        if not rate_ok(sender, channel_id):
            RNS.log(f"rate limit: dropping post from {sender[:12]}", RNS.LOG_DEBUG)
            return
        attachments = []
        fields = getattr(lxm, "fields", None) or {}
        env = fields.get(FIELD_ATTACHMENTS)
        if isinstance(env, list):
            for entry in env[:MAX_ATTACHMENTS]:
                if isinstance(entry, (list, tuple)) and len(entry) == 3:
                    attachments.append(entry)
        ingest(channel_id, sender, body, ts=lxm.timestamp, attachments=attachments)
    except Exception as e:
        RNS.log(f"on_message error: {e}", RNS.LOG_ERROR)

# ----------------------------------------------------------------------------------
# Page renderers (plan §6). Handler signature verified:
# response_generator(path, data, request_id, link_id, remote_identity, requested_at)
# data carries browser fields as "field_<name>" / "var_<name>".
# ----------------------------------------------------------------------------------

PAGE_ROUTES = {}   # filled by @route at import time
API_ROUTES  = {}

def route(path):
    """Register a page handler.

    The handler is wrapped: a page that raises must NOT answer with
    nothing (the client renders that as 'no response' and nobody learns
    why). It renders the error instead -- the page says what failed, and
    the log keeps the traceback.
    """
    def deco(fn):
        # RNS dispatches on the handler's SIGNATURE ARITY: it inspects
        # len(parameters) and calls the handler with 5 or 6 positional
        # args. A wrapper with *args/**kwargs has 2 parameters, so RNS
        # calls neither branch and sends NO response at all -- every page
        # silently vanishes. The wrapper must therefore carry the same
        # six-argument signature as the page handlers.
        def guarded(path, data, request_id, link_id, remote_identity,
                    requested_at):
            try:
                return fn(path, data, request_id, link_id, remote_identity,
                          requested_at)
            except Exception as e:
                RNS.log("page %s failed: %r" % (path, e), RNS.LOG_ERROR)
                try:
                    msg = esc_micron_text(str(e)[:200]) or "unknown error"
                except Exception:
                    msg = "unknown error"
                return (page_header() + "> This page failed\n\n"
                        "c" + msg + "\n").encode("utf-8")
        guarded.__name__ = getattr(fn, "__name__", "page")
        PAGE_ROUTES[path] = guarded
        return fn
    return deco

def _page_path_variants(path):
    """The spellings of a page path that must all resolve.

    RNS request handlers match paths byte for byte, so the hub answers
    "/page/sHades/x.mu" and not "/page/SHades/x.mu". Clients and older
    pages disagree about the case of the "sHades" segment, and a link
    that misses its handler looks exactly like an offline hub. Register
    the lowercase form, the canonical capitalised form and the fully
    lowercased path.
    """
    variants = []
    lower = path.lower()
    for cand in (lower, path):
        if cand not in variants:
            variants.append(cand)
    if lower.startswith("/page/shades/"):
        cap = "/page/SHades/" + lower[len("/page/shades/"):]
        if cap not in variants:
            variants.append(cap)
    # the file segment capitalised too ("/page/Index.mu")
    head, sep, tail = lower.rpartition("/")
    if sep and tail.endswith(".mu"):
        fname = tail[:-3]
        cap_file = head + sep + fname.capitalize() + ".mu"
        if cap_file not in variants:
            variants.append(cap_file)
    return variants


def api_route(path):
    def deco(fn):
        API_ROUTES[path] = fn
        return fn
    return deco

def viewer_of(remote_identity):
    if remote_identity is None:
        return None
    # Canonical user key = the LXMF delivery hash derived from the identified
    # identity — the SAME hash their LXMF posts carry as source_hash. A link
    # identifies with the raw identity (hash of the public key), while LXMF
    # attributes messages to the lxmf.delivery destination hash; deriving one
    # from the other makes page-compose and client-post attributions converge.
    return hexstr(RNS.Destination(
        remote_identity, RNS.Destination.OUT, RNS.Destination.SINGLE,
        "lxmf", "delivery").hash)

def get_data(data, name, default=None):
    if not isinstance(data, dict):
        return default
    return data.get("field_" + name, data.get("var_" + name, default))

PAGE_IDENTITY_REQUIRED = (page_header() + "> Identification needed for this action\n-\n"
    "cReading is open, but posting and settings need your identity.\n"
    "cIn NomadNet: enable 'identify on connect' for this node\n"
    "cin your directory, or simply post via LXMF instead\n"
    "c(message the guild address with a #channel first token).")

def msg_row_json(row):
    atts = store.message_attachments(db, db_lock, row["msg_id"])
    rx = store.message_reactions(db, db_lock, row["msg_id"])
    summary = {}
    for r in rx:
        e = summary.setdefault(r["emoji"],
                               {"emoji": r["emoji"], "count": 0, "users": []})
        e["count"] += 1
        if len(e["users"]) < 32:
            e["users"].append(r["user_hash"])
    return {
        "id": row["id"], "msg_id": row["msg_id"], "channel_id": row["channel_id"],
        "ts": row["ts"], "author_hash": row["author_hash"],
        "username": get_username(row["author_hash"]),
        "content": "" if row["deleted_at"] else row["content"],
        "edited_at": row["edited_at"], "deleted_at": row["deleted_at"],
        "attachments": [{"name": a["name"], "mime": a["mime"], "size": a["size"],
                         "path": "/file/attachments/" + a["path"]} for a in atts],
        "reactions": list(summary.values()),
    }

@route("/page/index.mu")
def page_index(path, data, request_id, link_id, remote_identity, requested_at):
    out = [page_header()]
    out.append(f"> {GUILD_NAME}\n")
    out.append("`F8a8Reticulum-native chat`f  `[AI chat`:/page/sHades/llm.mu]"
               "  `[Settings`:/page/sHades/settings.mu]\n")
    out.append("-\n")
    out.append("> Channels\n")
    chans = store.list_channel_names(db, db_lock)
    viewer = viewer_of(remote_identity)
    # anonymous / insufficient-VIEW lanes never even see the channel names
    chans = [c for c in chans if page_can_view(viewer, c["id"])]
    for c in chans:
        out.append("`[#" + esc_micron_text(c["name"]) +
                   "`:/page/sHades/channel.mu`channel=" + c["id"] + "]\n")
    if not chans:
        out.append("cNo channels yet.\n")
    return "".join(out).encode("utf-8")

@route("/page/sHades/channel.mu")
def page_channel(path, data, request_id, link_id, remote_identity, requested_at):
    cid = get_data(data, "channel")
    chan = store.channel_row(db, db_lock, cid)
    if not chan:
        return (page_header() + "> Unknown channel\n"
                "cPick one from `[Channels`:/page/index.mu]\n").encode("utf-8")
    viewer = viewer_of(remote_identity)
    if not page_can_view(viewer, cid):
        return (page_header() + "> Channel unavailable\n").encode("utf-8")
    out = [page_header()]
    out.append("> #" + esc_micron_text(chan["name"]) + "\n")
    out.append("-\n")
    # live subframe: auto-refresh partial (verified partial grammar + parse_url)
    out.append("`{:/page/sHades/messages.mu`8`channel=" + chan["id"] + "}\n")
    out.append("-\n")
    token = issue_token(viewer, f"post:{chan['id']}") if viewer else ""
    out.append("`B333`<msg`>`b  `[Send`:/page/sHades/update.mu`msg|channel=" +
               chan["id"] + "|token=" + token + "]\n")
    out.append("`[Channels`:/page/index.mu]  ")
    out.append("`[Members`:/page/sHades/members.mu`channel=" + chan["id"] + "]\n")
    return "".join(out).encode("utf-8")

@route("/page/sHades/messages.mu")
def page_messages(path, data, request_id, link_id, remote_identity, requested_at):
    cid = get_data(data, "channel")
    before = get_data(data, "before")
    viewer = viewer_of(remote_identity)
    chan = store.channel_row(db, db_lock, cid)
    if not chan:
        return b"cUnknown channel."
    if before and str(before).isdigit():
        rows = store.channel_messages(db, db_lock, cid, int(before), PAGE_SIZE)
    else:
        rows = store.channel_messages(db, db_lock, cid, None, PAGE_SIZE)
    oldest = rows[-1]["id"] if rows else None
    total_before = (store.count_messages_before(db, db_lock, cid, oldest)
                    if oldest else 0)
    if not page_can_view(viewer, cid):
        return (page_header() + "> Channel unavailable\n").encode("utf-8")
    rows = list(reversed(rows))  # newest last, Discord order
    out = []
    for r in rows:
        out.append(username_fragment(r["author_hash"]))
        out.append(" `F555" + fmt_time(r["ts"]) + "`f")
        if r["edited_at"]:
            out.append(" `F555(edited)`f")
        out.append("\n")
        if r["deleted_at"]:
            out.append("`F555<message deleted>`f\n")
        else:
            out.append(render_content(r["content"]) + "\n")
            atts = store.message_attachments(db, db_lock, r["msg_id"])
            for a in atts:
                out.append("`F8a8[attachment]`f `[Download " + esc_micron_text(a["name"]) +
                           "`/file/attachments/" + a["path"] + "]\n")
            if viewer and (viewer == r["author_hash"] or is_moderator(viewer)):
                # owner (or mod) controls: one-time tokens minted per render (§7)
                dt = issue_token(viewer, f"del:{r['msg_id']}")
                if viewer == r["author_hash"]:
                    et = issue_token(viewer, f"edit:{r['msg_id']}")
                    out.append("`F555`[edit`:/page/sHades/edit.mu`msg=" + r["msg_id"] +
                               "|token=" + et + "]`f")
                    out.append(" ")
                out.append("`F555`[del`:/page/sHades/delete.mu`msg=" + r["msg_id"] +
                           "|token=" + dt + "]`f")
                out.append("\n")
        out.append("\n")
    if total_before > 0 and oldest:
        out.append("`[Load older`:/page/sHades/messages.mu`channel=" + cid +
                   "|before=" + str(oldest) + "]\n")
    if not rows:
        out.append("cNo messages yet. Say something.\n")
    return "".join(out).encode("utf-8")

@route("/page/sHades/update.mu")
def page_update(path, data, request_id, link_id, remote_identity, requested_at):
    viewer = viewer_of(remote_identity)
    if viewer is None:
        return PAGE_IDENTITY_REQUIRED.encode("utf-8")
    cid = get_data(data, "channel")
    body = get_data(data, "msg") or ""
    token = get_data(data, "token") or ""
    chan = store.channel_row(db, db_lock, cid)
    if not chan or not isinstance(body, str) or not body.strip():
        return (page_header() + "> Nothing to send\ncEmpty message.\n").encode("utf-8")
    if not check_token(viewer, f"post:{cid}", token):
        return (page_header() + "> Expired form\n"
                "cReload the channel and try again (one-time token).\n").encode("utf-8")
    if not rate_ok(viewer, cid):
        return (page_header() + "> Slow down\ncRate limit: "
                f"{RATE_MAX_POSTS} posts / {RATE_WINDOW_S}s.\n").encode("utf-8")
    ingest(cid, viewer, body)
    return page_messages(path, {"var_channel": cid},
                         request_id, link_id, remote_identity, requested_at)

@route("/page/sHades/edit.mu")
def page_edit(path, data, request_id, link_id, remote_identity, requested_at):
    viewer = viewer_of(remote_identity)
    if viewer is None:
        return PAGE_IDENTITY_REQUIRED.encode("utf-8")
    msg_id = get_data(data, "msg") or ""
    row = store.message_by_msg_id(db, db_lock, msg_id)
    if not row or row["deleted_at"] or row["author_hash"] != viewer:
        return (page_header() + "> Not allowed\ncYou can only edit your own messages.\n"
                ).encode("utf-8")
    token = issue_token(viewer, f"edit:{msg_id}")
    out = [page_header()]
    out.append("> Edit message\n-\n")
    out.append("Current (micron literal block):\n`=\n")
    out.append(esc_micron_text(row["content"]) + "\n`=\n-\n")
    # Field defaults are single-line in Micron; type the replacement below.
    out.append("Replacement message:\n`B333`<content`>`b\n")
    out.append("`[Save`:/page/sHades/save_edit.mu`msg=" + msg_id + "|token=" + token + "]\n")
    out.append("`[Cancel`:/page/sHades/channel.mu`channel=" + row["channel_id"] + "]\n")
    return "".join(out).encode("utf-8")

@route("/page/sHades/save_edit.mu")
def page_save_edit(path, data, request_id, link_id, remote_identity, requested_at):
    viewer = viewer_of(remote_identity)
    if viewer is None:
        return PAGE_IDENTITY_REQUIRED.encode("utf-8")
    msg_id = get_data(data, "msg") or ""
    token = get_data(data, "token") or ""
    content = get_data(data, "content") or ""
    row = store.message_by_msg_id(db, db_lock, msg_id)
    if not row or row["author_hash"] != viewer:
        return (page_header() + "> Not allowed\n").encode("utf-8")
    if not check_token(viewer, f"edit:{msg_id}", token):
        return (page_header() + "> Expired form\ncReload and retry.\n").encode("utf-8")
    if not isinstance(content, str) or not content.strip():
        return (page_header() + "> Empty edit\ncUse delete instead.\n").encode("utf-8")
    store.save_message_edit(db, db_lock, msg_id,
                            content.strip()[:MAX_CONTENT_LEN], row["content"],
                            now(), row["channel_id"])
    return page_messages(path, {"var_channel": row["channel_id"]},
                         request_id, link_id, remote_identity, requested_at)

@route("/page/sHades/delete.mu")
def page_delete(path, data, request_id, link_id, remote_identity, requested_at):
    viewer = viewer_of(remote_identity)
    if viewer is None:
        return PAGE_IDENTITY_REQUIRED.encode("utf-8")
    msg_id = get_data(data, "msg") or ""
    row = store.message_by_msg_id(db, db_lock, msg_id)
    if not row or row["deleted_at"] or not can_delete(viewer, row):
        return (page_header() + "> Not allowed\n"
                "cOnly the author or a guild moderator can delete this.\n").encode("utf-8")
    token = issue_token(viewer, f"del:{msg_id}")
    out = [page_header()]
    out.append("> Delete message\n-\n")
    out.append(render_content(row["content"]) + "\n-\n")
    out.append("`[Confirm delete`:/page/sHades/do_delete.mu`msg=" + msg_id +
               "|token=" + token + "]\n")
    out.append("`[Cancel`:/page/sHades/channel.mu`channel=" + row["channel_id"] + "]\n")
    return "".join(out).encode("utf-8")

@route("/page/sHades/do_delete.mu")
def page_do_delete(path, data, request_id, link_id, remote_identity, requested_at):
    viewer = viewer_of(remote_identity)
    if viewer is None:
        return PAGE_IDENTITY_REQUIRED.encode("utf-8")
    msg_id = get_data(data, "msg") or ""
    token = get_data(data, "token") or ""
    row = store.message_by_msg_id(db, db_lock, msg_id)
    if not row or not page_can_view(viewer, row["channel_id"]):
        return (page_header() + "> Not allowed\n").encode("utf-8")
    if not can_delete(viewer, row):
        return (page_header() + "> Not allowed\n").encode("utf-8")
    if not check_token(viewer, f"del:{msg_id}", token):
        return (page_header() + "> Expired form\ncReload and retry.\n").encode("utf-8")
    store.soft_delete_message(db, db_lock, msg_id, now(), row["channel_id"])
    return page_messages(path, {"var_channel": row["channel_id"]},
                         request_id, link_id, remote_identity, requested_at)

@route("/page/sHades/members.mu")
def page_members(path, data, request_id, link_id, remote_identity, requested_at):
    cid = get_data(data, "channel")
    chan = store.channel_row(db, db_lock, cid)
    if not chan:
        return b"cUnknown channel."
    rows = store.channel_members(db, db_lock, cid)
    viewer = viewer_of(remote_identity)
    if not page_can_view(viewer, cid):
        return (page_header() + "> Channel unavailable\n").encode("utf-8")
    online = online_users()
    out = [page_header()]
    out.append("> Members of #" + esc_micron_text(chan["name"]) + "\n-\n")
    # Presence is link-derived (v0.29): everyone with a live link is here;
    # the presence keeper prunes the list the moment a link dies.
    out.append("`!Online now`!  `F555" + str(len(online)) +
               " online (guild-wide)`f\n")
    if online:
        for u in sorted(online.values(), key=lambda u: u["username"].lower()):
            # "+" and not "*"/"_": those are Micron formatting controls, so
            # inside a formatting run they toggle style instead of printing.
            out.append("`F2a2+`f " + username_fragment(u["user_hash"]))
            if u["user_hash"] == viewer:
                out.append(" `F555(you)`f")
            out.append("\n")
    else:
        out.append("`F555(nobody online)`f\n")
    out.append("\n`!Channel history`!\n")
    for r in rows:
        out.append(("`F2a2+`f " if r["member_hash"] in online else "  ") +
                   username_fragment(r["member_hash"]) +
                   " `F555last post " + fmt_time(r["last_post"]) + "`f")
        if is_moderator(viewer) and r["member_hash"] != viewer:
            bt = issue_token(viewer, f"ban:{r['member_hash']}")
            out.append(" `F555`[ban`:/page/sHades/do_ban.mu`member=" +
                       r["member_hash"] + "|token=" + bt + "]`f")
            if is_muted(r["member_hash"]):
                ut = issue_token(viewer, f"unmute:{r['member_hash']}")
                out.append(" `F555`[unmute`:/page/sHades/do_unmute.mu`member=" +
                           r["member_hash"] + "|token=" + ut + "]`f")
            else:
                mt = issue_token(viewer, f"mute:{r['member_hash']}")
                out.append(" `F555`[mute`:/page/sHades/do_mute.mu`member=" +
                           r["member_hash"] + "|token=" + mt + "]`f")
        out.append("\n")
    out.append("`[Back`:/page/sHades/channel.mu`channel=" + chan["id"] + "]\n")
    if is_moderator(viewer):
        out.append("`[Moderation`:/page/sHades/mod.mu]\n")
    return "".join(out).encode("utf-8")

def _require_mod(viewer):
    return viewer is not None and is_moderator(viewer)

@route("/page/sHades/mod.mu")
def page_mod(path, data, request_id, link_id, remote_identity, requested_at):
    viewer = viewer_of(remote_identity)
    if viewer is None:
        return PAGE_IDENTITY_REQUIRED.encode("utf-8")
    if not _require_mod(viewer):
        return (page_header() + "> Not a moderator\ncAsk a guild operator to add your\n"
                "chash to moderators.txt on the guild host.\n").encode("utf-8").replace(
                    b"chash", b"hash")
    rows = store.list_banned(db, db_lock)
    out = [page_header()]
    out.append("> Moderation\n-\n")
    out.append("You are a guild moderator.\n\n")
    out.append("`!Banned users`\n")
    if not rows:
        out.append("`F555(none)`f\n")
    for r in rows:
        name = r["username"] or ("user-" + r["dest_hash"][:6])
        ut = issue_token(viewer, f"unban:{r['dest_hash']}")
        out.append(esc_micron_text(name) + " `F555" + fmt_time(r["at"]) + "`f " +
                   "`[unban`:/page/sHades/do_unban.mu`member=" + r["dest_hash"] +
                   "|token=" + ut + "]\n")
    out.append("\n`!How to ban`\n")
    out.append("`F555Open a channel's Members page; mods see a [ban] link next to each poster.`f\n")
    out.append("`[Back to guild`:/page/index.mu]\n")
    return "".join(out).encode("utf-8")

@route("/page/sHades/do_ban.mu")
def page_do_ban(path, data, request_id, link_id, remote_identity, requested_at):
    viewer = viewer_of(remote_identity)
    if viewer is None:
        return PAGE_IDENTITY_REQUIRED.encode("utf-8")
    if not _require_mod(viewer):
        return (page_header() + "> Not a moderator\n").encode("utf-8")
    member = get_data(data, "member") or ""
    token = get_data(data, "token") or ""
    if not re.match(r"^[0-9a-f]{32}$", member):
        return (page_header() + "> Bad member hash\n").encode("utf-8")
    if not check_token(viewer, f"ban:{member}", token):
        return (page_header() + "> Expired form\ncReload and retry.\n").encode("utf-8")
    ban_user(member, reason=f"banned by {viewer[:12]}")
    RNS.log(f"moderation: {viewer[:12]} banned {member[:12]}", RNS.LOG_NOTICE)
    return page_mod(path, data, request_id, link_id, remote_identity, requested_at)

@route("/page/sHades/do_unban.mu")
def page_do_unban(path, data, request_id, link_id, remote_identity, requested_at):
    viewer = viewer_of(remote_identity)
    if viewer is None:
        return PAGE_IDENTITY_REQUIRED.encode("utf-8")
    if not _require_mod(viewer):
        return (page_header() + "> Not a moderator\n").encode("utf-8")
    member = get_data(data, "member") or ""
    token = get_data(data, "token") or ""
    if not check_token(viewer, f"unban:{member}", token):
        return (page_header() + "> Expired form\ncReload and retry.\n").encode("utf-8")
    unban_user(member)
    RNS.log(f"moderation: {viewer[:12]} unbanned {member[:12]}", RNS.LOG_NOTICE)
    return page_mod(path, data, request_id, link_id, remote_identity, requested_at)

@route("/page/sHades/do_mute.mu")
def page_do_mute(path, data, request_id, link_id, remote_identity, requested_at):
    viewer = viewer_of(remote_identity)
    if viewer is None:
        return PAGE_IDENTITY_REQUIRED.encode("utf-8")
    if not _require_mod(viewer):
        return (page_header() + "> Not a moderator\n").encode("utf-8")
    member = get_data(data, "member") or ""
    token = get_data(data, "token") or ""
    if not re.match(r"^[0-9a-f]{32}$", member):
        return (page_header() + "> Bad member hash\n").encode("utf-8")
    if not check_token(viewer, f"mute:{member}", token):
        return (page_header() + "> Expired form\ncReload and retry.\n").encode("utf-8")
    mute_user(member, reason=f"muted by {viewer[:12]}")
    RNS.log(f"moderation: {viewer[:12]} muted {member[:12]}", RNS.LOG_NOTICE)
    return page_mod(path, data, request_id, link_id, remote_identity, requested_at)

@route("/page/sHades/do_unmute.mu")
def page_do_unmute(path, data, request_id, link_id, remote_identity, requested_at):
    viewer = viewer_of(remote_identity)
    if viewer is None:
        return PAGE_IDENTITY_REQUIRED.encode("utf-8")
    if not _require_mod(viewer):
        return (page_header() + "> Not a moderator\n").encode("utf-8")
    member = get_data(data, "member") or ""
    token = get_data(data, "token") or ""
    if not check_token(viewer, f"unmute:{member}", token):
        return (page_header() + "> Expired form\ncReload and retry.\n").encode("utf-8")
    unmute_user(member)
    RNS.log(f"moderation: {viewer[:12]} unmuted {member[:12]}", RNS.LOG_NOTICE)
    return page_mod(path, data, request_id, link_id, remote_identity, requested_at)

@route("/page/sHades/settings.mu")
def page_settings(path, data, request_id, link_id, remote_identity, requested_at):
    viewer = viewer_of(remote_identity)
    if viewer is None:
        return PAGE_IDENTITY_REQUIRED.encode("utf-8")
    row = store.user_row(db, db_lock, viewer)
    username = (row["username"] if row and row["username"] else "")
    profile_node = (row["profile_node"] if row and row["profile_node"] else "")
    token = issue_token(viewer, f"settings:{viewer}")
    out = [page_header()]
    out.append("> Settings\n-\n")
    out.append("Username (shown in chat):\n")
    out.append("`B333`<username`" + esc_micron_text(username) + ">`b\n\n")
    out.append("Profile node hash (32 hex chars, optional — makes your name clickable):\n")
    out.append("`B333`<profile_node`" + esc_micron_text(profile_node) + ">`b\n\n")
    if has_role_perm(viewer, PERMS["ADMIN"]):
        # the AI chat's OpenAI-compatible endpoint lives here so endpoint
        # config is discoverable in settings, not buried on the chat page
        cfg = _llm_cfg()
        out.append("-\n> AI model endpoint (admin)\n")
        out.append("OpenAI-compatible base URL (llama.cpp: "
                   "http://127.0.0.1:8080/v1):\n")
        out.append("`B333`<llm_base_url`" + esc_micron_text(cfg["base_url"])
                   + ">`b\n\n")
        out.append("Model name:\n")
        out.append("`B333`<llm_model`" + esc_micron_text(cfg["model"])
                   + ">`b\n\n")
        out.append("System prompt:\n")
        out.append("`B333`<llm_system_prompt`" + esc_micron_text(cfg["system"])
                   + ">`b\n\n")
        out.append("API token (optional -- blank for a local llama.cpp "
                   "server):\n")
        out.append("`B333`<llm_api_key`" + esc_micron_text(cfg["api_key"])
                   + ">`b\n\n")
        ctoken = issue_token(viewer, "llmcfg:" + viewer)
        out.append("`[Save endpoint`:/page/sHades/llm_config.mu`token="
                   + ctoken + "]\n\n")
        out.append("`[AI model providers`:/page/sHades/llm_providers.mu]"
                   " — profiles with a health check and model listing\n")
        if cfg["profile"]:
            out.append("`F555Profile "
                       + esc_micron_text(cfg["profile"])
                       + " is active; these values are the fallback."
                       "`f\n\n")
    out.append("`[Save`:/page/sHades/save_settings.mu`token=" + token + "]\n")
    out.append("`[Back`:/page/index.mu]\n")
    return "".join(out).encode("utf-8")

@route("/page/sHades/save_settings.mu")
def page_save_settings(path, data, request_id, link_id, remote_identity, requested_at):
    viewer = viewer_of(remote_identity)
    if viewer is None:
        return PAGE_IDENTITY_REQUIRED.encode("utf-8")
    token = get_data(data, "token") or ""
    username = (get_data(data, "username") or "").strip()
    profile_node = (get_data(data, "profile_node") or "").strip()
    if not check_token(viewer, f"settings:{viewer}", token):
        return (page_header() + "> Expired form\ncReload settings and retry.\n").encode("utf-8")
    if not username or not re.match(r"^[A-Za-z0-9_\-\. ]{2,32}$", username):
        return (page_header() + "> Invalid username\n"
                "c2-32 chars: letters, digits, space, _ - .\n").encode("utf-8")
    if profile_node and not re.match(r"^[0-9a-fA-F]{32}$", profile_node):
        return (page_header() + "> Invalid profile node hash\nc32 hex characters.\n"
                ).encode("utf-8")
    profile_node = profile_node.lower() if profile_node else None
    if store.register_user(db, db_lock, viewer, username, profile_node, now(),
                           FOUNDER_ROLE_NAME, PERM_ALL):
        return (page_header() + "> Username taken\ncPick another one.\n").encode("utf-8")
    out = [page_header()]
    out.append("> Saved\n-\n")
    out.append("Username: `!" + esc_micron_text(username) + "!`\n")
    if profile_node:
        out.append("Profile: `[your node`" + profile_node + "]\n")
    out.append("`[Back to guild`:/page/index.mu]\n")
    return "".join(out).encode("utf-8")

# ----------------------------------------------------------------------------------
# LLM chat (llamacpp web UI port): the hub is the ONLY party that talks HTTP.
# It proxies a configured OpenAI-compatible endpoint (llama.cpp's server speaks
# the same /chat/completions contract, OpenAI included) and renders each
# viewer's conversation as Micron pages: llm.mu is the shell (prompt field +
# send link + live partial), llm_live.mu re-renders the thread every
# LLM_REFRESH_S so tokens appear as they stream. Threads persist per viewer
# under STORAGE/llm/<hash>.json; the in-flight draft lives in RAM only.
# Same laws as every page action: CSRF token (§7), rate_ok, esc_micron_text
# on everything model- or user-supplied (render_content owns the markdown
# subset and escapes line-starts; links only survive _LINK_TARGET).
# ----------------------------------------------------------------------------------

LLM_REFRESH_S     = 2      # live partial refresh interval baked into llm.mu
LLM_TIMEOUT_S     = 180    # HTTP deadline for one completion request
LLM_MAX_TURNS     = 40     # thread cap (oldest trimmed before the request)
LLM_DRAFT_TAIL    = 1600   # characters of the streaming draft shown while busy
LLM_STATE = {}             # viewer -> {"draft","busy","cancel","error"}
LLM_STATE_LOCK = threading.Lock()

# plan_ai.md stage 1 (Hermes port): the harness grows the hub-side pieces
# that fit without client changes -- a context chain with an injection scan,
# curated memory driven by the model through a tool, and a searchable
# transcript. The model reaches memory/search_history through an OpenAI
# tool-calling loop (capped iterations); a viewer never gains access they
# did not already have (search is scoped to their OWN transcript, guild
# memory writes are admin-only), and every model-authored write passes
# llm_guard's strict scan before it lands.
LLM_AGENTS_FILE      = "AGENTS.md"  # guild-level harness rules, admin-authored
LLM_CONTEXT_FILE_MAX = 8192         # per-context-file char cap
LLM_SOUL_MAX         = 4096         # per-viewer persona cap
LLM_MEMORY_MAX       = 65536        # per-memory-store cap (user + guild each)
LLM_MAX_TOOL_ITERS   = 4            # tool loop cap before the reply is cut
LLM_TOOL_RESULT_MAX  = 2400         # chars of one tool result handed back

# plan_ai.md stage 2: skills (procedural memory as authored files) and a
# rolling summary. Skills live in STORAGE/llm/skills/<name>/SKILL.md with
# optional frontmatter; the prompt carries the INDEX only and the model
# loads a body on demand via the fetch_skill tool. The summary compresses
# older turns once the thread outgrows LLM_COMPRESS_AT, keeping the recent
# tail verbatim.
LLM_SKILL_BODY_MAX    = 8192        # per-skill body cap
LLM_SKILL_INDEX_MAX   = 16          # skills listed in the prompt index
LLM_SKILL_DESC_MAX    = 140         # chars of description in the index
LLM_COMPRESS_AT       = 30          # turns before older ones are summarized
LLM_KEEP_RECENT       = 10          # turns kept verbatim after compression
LLM_SUMMARY_MAX       = 4000        # chars of the rolling summary
LLM_NAME_RE = re.compile(r"^[a-zA-Z0-9_\-]{1,48}$")


def _llm_state_default():
    return {"draft": "", "busy": False, "cancel": False, "error": "",
            "notes": []}

LLM_UNCONFIGURED = ("`F855`!model not configured!`\n"
                    "cAn admin must set the endpoint on this page's"
                    " config section (llm_base_url / llm_model).\n")

def _llm_cfg():
    """Effective endpoint config (plan_ai.md §4): the ACTIVE provider
    profile when one exists, else the legacy llm_* server_config keys
    (pre-profile hubs keep working untouched). models_url defaults to
    {base_url}/models; system prompt stays a guild-wide setting."""
    system = (_cfg_get("llm_system_prompt")
              or "You are a helpful assistant inside the sHades guild.")
    try:
        prof = store.llm_provider_active(db, db_lock)
    except Exception:
        prof = None
    if prof:
        base = (prof["base_url"] or "http://127.0.0.1:8080/v1").rstrip("/")
        return {"base_url": base,
                "api_key": prof["api_key"] or "",
                "model": prof["model"] or "",
                "system": system,
                "auth_type": prof["auth_type"] or "api_key",
                "models_url": (prof["models_url"] or base
                               + "/models").rstrip("/"),
                "profile": prof["name"]}
    base = (_cfg_get("llm_base_url")
            or "http://127.0.0.1:8080/v1").rstrip("/")
    return {"base_url": base,
            "api_key": _cfg_get("llm_api_key") or "",
            "model": _cfg_get("llm_model") or "",
            "system": system,
            "auth_type": "api_key",
            "models_url": (base + "/models"),
            "profile": ""}


LLM_PROVIDER_NAME_RE = re.compile(r"^[a-zA-Z0-9_\-]{1,32}$")


def _llm_provider_probe(cfg, timeout=10):
    """Health check / model listing (plan_ai.md §4): GET {models_url} and
    parse the OpenAI /models shape -> (ok, [model ids]) or (False, error).
    auth_type 'none' sends no Authorization header."""
    headers = {"Accept": "application/json"}
    if cfg.get("api_key") and cfg.get("auth_type", "api_key") != "none":
        headers["Authorization"] = "Bearer " + cfg["api_key"]
    try:
        req = urllib.request.Request(cfg["models_url"], headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        ids = [m.get("id") for m in (data.get("data") or [])
               if isinstance(m, dict) and m.get("id")]
        return True, ids
    except Exception as e:
        return False, "probe failed: %s" % e

def _llm_viewer_digest(viewer):
    # keyed by a hash of the canonical viewer hash: the raw hash would be
    # fine too, but the short digest keeps filenames uniform and bound
    return hashlib.sha256(viewer.encode("utf-8")).hexdigest()[:32]


def _llm_dir():
    d = os.path.join(STORAGE, "llm")
    os.makedirs(d, exist_ok=True)
    return d


def _llm_thread_path(viewer, sid=None):
    """The thread file for one session of one member.

    Sessions live in their own file, so switching sessions shows that
    session's conversation and nothing else. The pre-session layout was
    one file per member; that file is adopted by the default session the
    first time it is needed, so an existing conversation survives.
    """
    base = _llm_viewer_digest(viewer)
    if not sid:
        sid = _llm_session_active(viewer)
    if sid == store.DEFAULT_SESSION:
        legacy = os.path.join(_llm_dir(), base + ".json")
        path = os.path.join(_llm_dir(), base + "-" + sid + ".json")
        if not os.path.exists(path) and os.path.exists(legacy):
            try:
                os.replace(legacy, path)
            except OSError:
                pass
        return path
    return os.path.join(_llm_dir(), base + "-" + sid + ".json")


def _llm_session_active(viewer):
    """The member's active session id (the default session if none)."""
    try:
        return store.llm_session_active(db, db_lock, viewer)
    except Exception:
        return store.DEFAULT_SESSION


def _llm_session_list(viewer):
    try:
        return store.llm_session_list(db, db_lock, viewer)
    except Exception:
        return []


def _llm_session_row(viewer, sid):
    for row in _llm_session_list(viewer):
        if row.get("sid") == sid:
            return row
    return None


def _llm_agents_path():
    """Guild-level harness rules (plan_ai.md §2), admin-authored."""
    return os.path.join(_llm_dir(), LLM_AGENTS_FILE)


def _llm_soul_path(viewer):
    """Per-viewer persona file (Hermes' SOUL.md, user-authored)."""
    return os.path.join(_llm_dir(), _llm_viewer_digest(viewer) + ".soul.md")


def _llm_memory_path(viewer):
    """Per-viewer curated memory (Hermes' MEMORY.md, model-written)."""
    return os.path.join(_llm_dir(), _llm_viewer_digest(viewer) + ".memory.md")


def _llm_guild_memory_path():
    return os.path.join(_llm_dir(), "MEMORY.md")


def _llm_read_file(path, cap):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read(cap + 1)
    except OSError:
        return ""


# -- skills (plan_ai.md §1): SKILL.md files under STORAGE/llm/skills/<name>/ --

def _llm_skills_root():
    d = os.path.join(_llm_dir(), "skills")
    os.makedirs(d, exist_ok=True)
    return d


def _llm_skill_path(name):
    # name is regex-validated before this is called: no traversal
    return os.path.join(_llm_skills_root(), name, "SKILL.md")


def _llm_parse_skill(text):
    """Split a SKILL.md into (name, description, body). Optional YAML
    frontmatter carries just those two keys; without it the name comes
    from the directory and the description stays empty."""
    if not text.startswith("---"):
        return "", "", text.strip()
    meta, i = {}, 1
    lines = text.split("\n")
    while i < len(lines) and lines[i].strip() != "---":
        key, sep, val = lines[i].partition(":")
        if sep:
            meta[key.strip().lower()] = val.strip()
        i += 1
    body = "\n".join(lines[i + 1:]) if i < len(lines) else ""
    return meta.get("name", ""), meta.get("description", ""), body.strip()


def _llm_skill_index():
    """[(name, description)] for every STORAGE/llm/skills/*/SKILL.md,
    sorted, descriptions capped, at most LLM_SKILL_INDEX_MAX entries.
    Malformed or empty skills are skipped silently."""
    out = []
    try:
        names = sorted(os.listdir(_llm_skills_root()))
    except OSError:
        return out
    for entry in names:
        if not LLM_NAME_RE.match(entry):
            continue
        text = _llm_read_file(_llm_skill_path(entry), LLM_SKILL_BODY_MAX)
        if not text.strip():
            continue
        name, desc, _body = _llm_parse_skill(text)
        if desc:
            out.append((name or entry, desc[:LLM_SKILL_DESC_MAX]))
        else:
            out.append((name or entry, ""))
        if len(out) >= LLM_SKILL_INDEX_MAX:
            break
    return out


def _llm_skills_prompt_block():
    """## Skills index block, or '' when no skills exist. Bodies are NOT
    in the prompt: the model fetches one via the fetch_skill tool."""
    index = _llm_skill_index()
    if not index:
        return ""
    lines = ["## Skills", "",
             "Procedural playbooks loadable on demand with the fetch_skill",
             "tool -- the index below is all you carry until you fetch one:", ""]
    for name, desc in index:
        lines.append("- %s%s" % (name, (": " + desc) if desc else ""))
    lines.append("")
    lines.append("When a task matches a skill, fetch it before answering.")
    return "\n".join(lines)

def _llm_thread_load(viewer, sid=None):
    try:
        with open(_llm_thread_path(viewer, sid), encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("turns"), list):
            return data
    except Exception:
        pass
    return {"turns": []}

def _llm_thread_save(viewer, thread, sid=None):
    path = _llm_thread_path(viewer, sid)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(thread, f)
    os.replace(tmp, path)

def _llm_state(viewer):
    """Locked state accessor. NEVER call while already holding
    LLM_STATE_LOCK -- threading.Lock is not reentrant (v0.36.27 receipt:
    page_llm deadlocked exactly that way); inside a locked region touch
    LLM_STATE[viewer] directly via _llm_state_default()."""
    with LLM_STATE_LOCK:
        return LLM_STATE.setdefault(viewer, _llm_state_default())

def _llm_context_files(viewer):
    """One discovery walk (plan_ai.md §2): the guild AGENTS.md (admin-
    authored -- a scan hit BLOCKS it) then the viewer's soul file (user-
    authored -- flagged but loaded). Each file is read capped; status is
    loaded / truncated / blocked / flagged."""
    out = []
    for label, path, cap, user_authored in (
            ("AGENTS.md", _llm_agents_path(), LLM_CONTEXT_FILE_MAX, False),
            ("SOUL.md", _llm_soul_path(viewer), LLM_SOUL_MAX, True)):
        text = _llm_read_file(path, cap)
        if not text.strip():
            continue
        status = "truncated" if len(text) > cap else "loaded"
        findings = llm_guard.scan_for_threats(text, scope="context")
        if findings:
            status = "flagged" if user_authored else "blocked"
        out.append({"label": label, "text": text, "status": status,
                    "findings": findings})
    return out


def _llm_memory_snapshot(viewer):
    """Curated memory blocks for the prompt: the viewer's own store first
    (most specific), then the shared guild store. Empty stores skip."""
    blocks = []
    for label, path in (("user memory", _llm_memory_path(viewer)),
                        ("guild memory", _llm_guild_memory_path())):
        text = _llm_read_file(path, LLM_MEMORY_MAX)
        if text.strip():
            blocks.append("### %s\n\n%s" % (label, text.strip()))
    return "\n\n".join(blocks)


LLM_SANDBOX_PROMPT = """## Sandbox

You have a real Linux-like sandbox and it runs on the member's OWN client
(the hub only relays your calls -- it never runs code itself).

Drive it with the sandbox_exec tool. Three ways in:

- script: put a WHOLE SCRIPT in 'script' and it runs as a shell script in
  the box. THIS is how you run code you wrote: write the script, send it,
  read the output. Never ask the member to run it, and never tell them it
  has to be compiled.
- cmd + args: run one of the built-in commands
  ls, cat, head, tail, wc, grep, sed, find, mkdir, rm, cp, mv, touch, du,
  df, echo, pwd, env, date, uname, whoami, which, usage, write, append,
  run, sh, python, test, [, seq
- sandbox_program: send a WebAssembly program (WAT text or base64 wasm)
  that exports '_start'. Use this ONLY for something the commands cannot
  do -- ordinary scripts never need compiling.

The working directory PERSISTS between calls: it is the sandbox's only
filesystem, so a file you write is still there on the next call. Treat it
exactly like a shell's working directory.

Writing and running a script (do this, do not ask the member to):

1. sandbox_exec with script='...'   the script runs in the box
   (or: write <name> <content> to create a file, then run <name>)
2. read the stdout that comes back

python <name> executes a file as Python, but ONLY as its own tool call:
cmd='python', args=['<name>']. The word python does NOT work inside a
script -- the box cannot start a second module from a script. Write the
file in one call, then run python on it in the next.

The script language is bash-like: ; && || | > >> and quoted arguments,
variables (NAME=value, $NAME, ${NAME}), arithmetic ($((expr))), command
substitution ($(cmd)), if/elif/else/fi, for/do/done, while/do/done and
functions (name() { ... }). A pipeline stage is one of the built-in
commands: there is no separate shell process, so no external programs
and no globbing.

python is MicroPython (the latest, compiled to WebAssembly): the usual
pure-Python standard library works (json, re, os, math, time, ...). There
is no pip and no apt -- the sandbox has no network and no package
manager, so nothing can be installed.

Backends: the sandbox has two, and you choose per call with backend:

- wasi (the default): the box described above -- the toolbox commands and
  MicroPython, fast and small.
- linux: a FULL emulated minimal Linux (v86, a real kernel and a real
  userland) for when you need ordinary Linux tools. It is much slower and
  its disk can be kept between calls (persistence) or reset each time.
  Use it for package managers, compilers and anything else the toolbox
  does not have. It only works on a client that has the Linux runtime
  installed: if a linux call reports the backend is not ready, that
  member's client does not have it -- fall back to wasi and say so.

Never tell the member that a script has to be compiled to WebAssembly, and
never ask them to copy anything into the sandbox themselves: write the file
with write and run it with run or python. You have the tools -- use them.

You CAN run code here, and you can run Python. Do not say that you cannot
run scripts, that you have no sandbox, or that a script needs compiling --
that is only true if a tool call FAILS. When a call fails, quote the
tool's error text back to the member word for word (it names the real
reason: no client attached, the endpoint refusing tool calls, a missing
command, a timeout) and then say what you would do next. Never guess at a
reason you were not given."""


def _llm_system_messages(cfg, viewer, thread=None):
    """cfg['system'] + the rolling summary + the context chain + the frozen
    memory snapshot + the skills index. Blocked context files are replaced
    by a marker naming the findings; flagged ones load with the marker
    attached (Hermes' context rules). Built ONCE per generate() call, so a
    memory tool write mid-loop never retro-injects into the in-flight
    request."""
    msgs = [{"role": "system", "content": cfg["system"]},
            {"role": "system", "content": LLM_SANDBOX_PROMPT}]
    summary = ((thread or {}).get("summary") or "").strip()
    if summary:
        msgs.append({"role": "system", "content":
                     "## Earlier conversation (summary)\n\n" + summary})
    for f in _llm_context_files(viewer):
        if f["status"] == "blocked":
            msgs.append({"role": "system", "content":
                         "## %s\n\n[blocked by the injection scan: %s]"
                         % (f["label"], ", ".join(f["findings"][:4]))})
            continue
        head = "## " + f["label"]
        if f["status"] == "flagged":
            head += (" [flagged by the injection scan: %s]"
                     % ", ".join(f["findings"][:4]))
        elif f["status"] == "truncated":
            head += " [truncated]"
        msgs.append({"role": "system", "content": head + "\n\n" + f["text"]})
    mem = _llm_memory_snapshot(viewer)
    if mem:
        msgs.append({"role": "system", "content":
                     "## Memory\n\n" + mem + "\n\n(Frozen snapshot taken "
                     "for this request; use the memory tool to persist "
                     "anything new.)"})
    skills = _llm_skills_prompt_block()
    if skills:
        msgs.append({"role": "system", "content": skills})
    return msgs


def _llm_memory_apply(viewer, operations, is_admin):
    """Hermes-shaped batch memory write. add appends a '§'-separated entry;
    patch/remove need old_text to occur EXACTLY ONCE in the store. target
    'guild' is admin-only; every model-authored payload passes llm_guard's
    strict scan first. Returns {"ok", "results":[...]} (one per op)."""
    results = []
    ok = True
    for op in (operations or [])[:8]:
        if not isinstance(op, dict):
            results.append({"ok": False, "error": "operation must be an object"})
            ok = False
            continue
        action = op.get("action")
        target = op.get("target") or "memory"
        if action not in ("add", "patch", "remove"):
            results.append({"ok": False,
                            "error": "action must be add|patch|remove"})
            ok = False
            continue
        if target not in ("memory", "guild"):
            results.append({"ok": False,
                            "error": "target must be memory|guild"})
            ok = False
            continue
        if target == "guild" and not is_admin:
            results.append({"ok": False, "error": "guild memory is admin-only"})
            ok = False
            continue
        content = str(op.get("content") or "")
        old_text = str(op.get("old_text") or "")
        if action != "remove" and not content.strip():
            results.append({"ok": False, "error": "content required"})
            ok = False
            continue
        threat = llm_guard.first_threat_message(content or old_text,
                                                scope="strict")
        if threat:
            results.append({"ok": False, "error": threat})
            ok = False
            continue
        path = (_llm_guild_memory_path() if target == "guild"
                else _llm_memory_path(viewer))
        text = _llm_read_file(path, LLM_MEMORY_MAX)
        if action == "add":
            if len(text) + len(content) > LLM_MEMORY_MAX:
                results.append({"ok": False, "error": "memory store full"})
                ok = False
                continue
            body = content.strip()
            text = (text.rstrip("\n") + "\n\n§\n\n" + body + "\n"
                    if text.strip() else body + "\n")
        else:
            if not old_text.strip():
                results.append({"ok": False,
                                "error": "old_text required for %s" % action})
                ok = False
                continue
            n = text.count(old_text)
            if n != 1:
                results.append({"ok": False, "error":
                                "old_text must occur exactly once (found %d)" % n})
                ok = False
                continue
            text = text.replace(old_text,
                                "" if action == "remove" else content)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
        results.append({"ok": True})
    return {"ok": ok, "results": results}


def _llm_code_is_wasm(code, lang):
    """Is this text really a WebAssembly module?

    The model used to hand a bash script over with lang='wat' (a
    sensible guess -- the schema mentions wat), and the client died
    with "could not compile the WAT program: expected at least one
    module field". A WAT module always opens with '(' and a module
    field; anything else is a script.
    """
    text = str(code or "").strip()
    if not text:
        return False
    if lang == "wasm_b64":
        # base64 wasm: the alphabet is base64 and it decodes
        try:
            import base64
            base64.b64decode(text, validate=True)
            return True
        except Exception:
            return False
    # a WAT module starts with '(' -- '(module', '(; comment', ...
    if not text.startswith("("):
        return False
    # a shebang is a script no matter what
    if text.startswith("#!"):
        return False
    return True


def _llm_tool_schemas():
    """OpenAI function schemas for the harness tools (plan_ai.md §3)."""
    return [
        {"type": "function", "function": {
            "name": "memory",
            "description": ("Persist or edit durable facts worth remembering "
                            "across conversations. target 'memory' = this "
                            "member's own notes; target 'guild' = shared "
                            "guild notes (admins only). Batch operations."),
            "parameters": {"type": "object", "properties": {
                "operations": {"type": "array", "items": {"type": "object",
                    "properties": {
                        "action": {"type": "string",
                                   "enum": ["add", "patch", "remove"]},
                        "target": {"type": "string",
                                   "enum": ["memory", "guild"]},
                        "content": {"type": "string"},
                        "old_text": {"type": "string"}},
                    "required": ["action"]}}},
                "required": ["operations"]}}},
        {"type": "function", "function": {
            "name": "fetch_skill",
            "description": ("Load a procedural playbook (a 'skill') by name "
                            "from the guild's skill index. Fetch the skill "
                            "whose description matches the task before "
                            "answering."),
            "parameters": {"type": "object", "properties": {
                "name": {"type": "string",
                         "description": "skill name from the Skills index"}},
                "required": ["name"]}}},
        {"type": "function", "function": {
            "name": "sandbox_exec",
            "description": ("Work in YOUR sandbox -- the member's own "
                            "client-side WASI box (a writable working "
                            "directory, stdout/stderr captured back to you, "
                            "CPU/memory bounded). EITHER name a COMMAND "
                            "(cmd='ls' | 'cat' | 'head' | 'tail' | 'wc' | "
                            "'grep' | 'sed' | 'find' | 'mkdir' | 'rm' | "
                            "'cp' | 'mv' | 'touch' | 'du' | 'df' | 'echo' | "
                            "'pwd' | 'env' | 'date' | 'uname' | 'whoami' | "
                            "'which' | 'usage' | 'write' | 'append' | 'run' "
                            "| 'sh' | 'python', with args: a list of strings) "
                            "OR pass a whole SCRIPT in 'script' and it is "
                            "run as a shell script in that same box. To run "
                            "code you wrote, send the script -- never "
                            "compile it, and never ask the member to run it. "
                            "The working directory persists between calls, "
                            "so state you write stays there."),
            "parameters": {"type": "object", "properties": {
                "cmd": {"type": "string",
                        "description": "a toolbox command name"},
                "args": {"type": "array", "items": {"type": "string"},
                         "description": "arguments for the command"},
                "script": {"type": "string",
                           "description": "a shell script to run in the "
                                          "sandbox (bash-like: ; && | > >>, "
                                          "variables, for/if/while)"},
                "backend": {"type": "string",
                            "description": "'wasi' (default) or 'linux' -- "
                                           "the emulated minimal Linux"}},
                "required": []}}},
        {"type": "function", "function": {
            "name": "sandbox_program",
            "description": ("Run a WebAssembly PROGRAM in YOUR sandbox -- "
                            "the member's own client-side WASI box. Send "
                            "WebAssembly text (lang 'wat') or a base64 wasm "
                            "module (lang 'wasm_b64'); the module must "
                            "export '_start'. Use this ONLY for something "
                            "the sandbox commands cannot do: ordinary "
                            "scripts never need compiling."),
            "parameters": {"type": "object", "properties": {
                "code": {"type": "string",
                         "description": "the program (WAT text or base64 "
                                        "wasm)"},
                "lang": {"type": "string",
                         "description": "wat (default) or wasm_b64"},
                "timeout_s": {"type": "integer",
                              "description": "optional wall-clock leash"}},
                "required": ["code"]}}},
        {"type": "function", "function": {
            "name": "search_history",
            "description": ("Full-text search over this member's OWN past "
                            "AI-chat turns. Use it to recall earlier "
                            "decisions, snippets or facts from this "
                            "conversation history."),
            "parameters": {"type": "object", "properties": {
                "query": {"type": "string",
                          "description": 'words and "quoted phrases"; '
                                         "implicit AND"}},
                "required": ["query"]}}},
    ]


def _llm_exec_tool(viewer, name, args_json, is_admin):
    """Run one model tool call; ALWAYS returns a JSON string (the tool
    message content) -- the model never sees a traceback. Failures come
    back as {"ok": false, "error": ...}."""
    try:
        args = json.loads(args_json or "{}")
        if not isinstance(args, dict):
            raise ValueError("arguments must be a JSON object")
    except ValueError as e:
        return json.dumps({"ok": False,
                           "error": "bad arguments: %s" % e})
    if name == "memory":
        out = _llm_memory_apply(viewer, args.get("operations"), is_admin)
    elif name == "fetch_skill":
        sname = str(args.get("name") or "").strip()
        if not LLM_NAME_RE.match(sname):
            out = {"ok": False, "error": "invalid skill name"}
        else:
            text = _llm_read_file(_llm_skill_path(sname),
                                  LLM_SKILL_BODY_MAX)
            if not text.strip():
                out = {"ok": False, "error": "unknown skill: %s" % sname}
            else:
                _n, _d, body = _llm_parse_skill(text)
                out = {"ok": True, "name": sname, "body": body}
    elif name == "sandbox_program":
        # a raw WebAssembly program in the member's client-side sandbox
        out = _llm_sandbox_request(
            viewer, str(args.get("code") or ""), str(args.get("lang") or "wat"))
    elif name == "sandbox_exec":
        # the execution environment is the member's CLIENT: the hub
        # relays the request and waits for the client's answer
        cmd = str(args.get("cmd") or "").strip()
        cmd_args = args.get("args")
        if isinstance(cmd_args, str):
            cmd_args = [cmd_args]
        elif not isinstance(cmd_args, list):
            cmd_args = []
        cmd_args = [str(a) for a in cmd_args[:64]]
        backend = str(args.get("backend") or "").strip().lower()
        script = str(args.get("script") or "")
        code = str(args.get("code") or "")
        lang = str(args.get("lang") or "").strip().lower()
        # A script is a SCRIPT, not a WebAssembly module. The model used
        # to hand a bash script over as `code`, which went down the raw
        # wasm path and died with "could not compile the WAT program".
        # The language the model claims is not enough -- a bash script
        # sent with lang='wat' is still a script, so the TEXT decides.
        if code and not cmd and not _llm_code_is_wasm(code, lang):
            script = script or code
            code = ""
            lang = ""
        if script and not cmd:
            out = _llm_sandbox_request(
                viewer, "", "", cmd="", args=[], backend=backend,
                script=script)
        elif backend and backend not in ("wasi", "linux"):
            out = {"ok": False,
                   "error": "unknown sandbox backend %r (use 'wasi' or "
                            "'linux')" % backend}
        elif not cmd and not code:
            out = {"ok": False,
                   "error": "sandbox_exec needs a cmd ('ls', 'cat', 'write', "
                            "'run', 'sh', 'python', ...) or a script to run"}
        else:
            out = _llm_sandbox_request(
                viewer, code, lang or "wat",
                cmd=cmd, args=cmd_args, backend=backend)
    elif name == "search_history":
        try:
            hits = store.llm_turn_search(db, db_lock, viewer,
                                         str(args.get("query") or "")[:256])
        except Exception as e:
            out = {"ok": False, "error": "search failed: %s" % e}
        else:
            for h in hits:
                h["content"] = (h.get("content") or "")[:200]
            out = {"ok": True, "hits": hits}
    else:
        out = {"ok": False, "error": "unknown tool: %s" % name}
    return _llm_tool_result_json(out)


def _llm_tool_result_json(out):
    """Serialize one tool result for the model. The tool message must stay
    VALID JSON even when a field is huge (a chatty run's 64 KiB stdout, a
    long skill body): slicing the SERIALIZED text cuts a string in half
    and hands the model broken JSON -- the model then sees a malformed
    result exactly when a script was most productive. Shrink the largest
    string field instead, with a marker naming what was cut; only complete
    strings are ever assigned, so the output is always parseable."""
    text = json.dumps(out)
    if len(text) <= LLM_TOOL_RESULT_MAX:
        return text
    d = json.loads(text)

    # pre-pass: an ABSURD string (a full 64 KiB stdout) cannot fit even
    # head-first; cap it so the loop below keeps a useful HEAD instead of
    # degrading the whole result to the last-resort scalars
    def _cap_all(o):
        if isinstance(o, dict):
            for k, v in list(o.items()):
                if isinstance(v, str) and len(v) > 1600:
                    o[k] = v[:1200] + "\n[...truncated %d chars]" % (len(v) - 1200)
                else:
                    _cap_all(v)
        elif isinstance(o, list):
            for i, v in enumerate(o):
                if isinstance(v, str) and len(v) > 1600:
                    o[i] = v[:1200] + "\n[...truncated %d chars]" % (len(v) - 1200)
                else:
                    _cap_all(v)

    _cap_all(d)
    for _ in range(12):
        longest, path = "", None
        stack = [(d, [])]
        while stack:
            obj, p = stack.pop()
            if isinstance(obj, str):
                if len(obj) > len(longest):
                    longest, path = obj, p
            elif isinstance(obj, dict):
                for k, v in obj.items():
                    stack.append((v, p + [k]))
            elif isinstance(obj, list):
                for i, v in enumerate(obj):
                    stack.append((v, p + [i]))
        if path is None or len(longest) <= 64:
            break
        overflow = len(json.dumps(d)) - LLM_TOOL_RESULT_MAX
        keep = max(0, len(longest) - overflow - 40)
        parent = d
        try:
            for k in path[:-1]:
                parent = parent[k]
            cut = (longest[:keep] if keep else "") + \
                "\n[...truncated %d chars]" % (len(longest) - keep)
            parent[path[-1]] = cut
        except Exception:
            break
        text = json.dumps(d)
        if len(text) <= LLM_TOOL_RESULT_MAX:
            return text
    # last resort: keep only the small scalar verdict fields
    safe = {"ok": bool(out.get("ok")) if isinstance(out, dict) else False,
            "error": "tool result was too large to hand back whole"}
    if isinstance(out, dict):
        for k, v in out.items():
            if isinstance(v, (bool, int, float)) or \
                    (isinstance(v, str) and len(v) <= 160):
                safe.setdefault(k, v)
    return json.dumps(safe)


def _llm_turn_persist(viewer, role, content, ts, sid=None):
    """Durable transcript row (search_history's corpus). DB failures never
    break the chat: the JSON thread file remains the live state."""
    if db is None:
        return
    if sid is None:
        sid = _llm_session_active(viewer)
    try:
        store.llm_turn_add(db, db_lock, viewer, role, content[:20000], ts, sid)
    except Exception as e:
        RNS.log("llm turn persist failed: %s" % e, RNS.LOG_DEBUG)


class _LLMToolsUnsupported(Exception):
    """The endpoint refused a request that carried tools (HTTP 400/404/422)."""


# the first client build that can run the harness sandbox FROM the AI
# chat page: the sandbox landed client-side in v0.36.42, but a client
# that unsubscribed from the guild stream on a micron site channel was
# unreachable, and that stopped at v0.36.50
SANDBOX_MIN_CLIENT_VERSION = "0.36.50"

LLM_CLIENT_VERS = {}   # viewer -> the build of the client that last ran
"""the member's sandbox. A member whose client is old sees the version in
the tool result and in the status page, so a missing command has an
explanation."""

LLM_TOOLS_STATE = {"ok": None, "at": 0.0, "detail": ""}
"""Whether the endpoint accepts tool calls: None = not tried yet, True =
supported, False = refused (the model then has no way to run anything, and
the status page says so)."""


def _llm_call(idx, tc_id, name, arguments):
    return {"id": tc_id or "call_%d" % idx, "type": "function",
            "function": {"name": name or "", "arguments": arguments or ""}}


def _llm_openai_chat(cfg, messages, state, stream=True, use_tools=True):
    """One POST to {base_url}/chat/completions. Streaming folds content
    deltas into state['draft'] (the user-visible tail) and assembles
    tool_calls from delta fragments; non-streaming reads choices[0].message.
    Returns (content, tool_calls) with tool_calls in the OpenAI shape.
    Raises on transport failure; honors state['cancel'] between chunks."""
    body = {"model": cfg["model"], "messages": messages}
    if use_tools:
        body["tools"] = _llm_tool_schemas()
    if stream:
        body["stream"] = True
    headers = {"Content-Type": "application/json"}
    if cfg["api_key"] and cfg.get("auth_type", "api_key") != "none":
        headers["Authorization"] = "Bearer " + cfg["api_key"]
    req = urllib.request.Request(cfg["base_url"] + "/chat/completions",
                                 data=json.dumps(body).encode("utf-8"),
                                 headers=headers)
    try:
        resp = urllib.request.urlopen(req, timeout=LLM_TIMEOUT_S)
    except urllib.error.HTTPError as e:
        if use_tools and e.code in (400, 404, 422):
            LLM_TOOLS_STATE.update({"ok": False, "at": now(),
                                    "detail": "HTTP %s" % e.code})
            raise _LLMToolsUnsupported(str(e.code))
        raise
    if use_tools:
        LLM_TOOLS_STATE.update({"ok": True, "at": now(), "detail": ""})
    content = []
    calls = {}
    with resp:
        if not stream:
            data = json.loads(resp.read().decode("utf-8", "replace"))
            msg = ((data.get("choices") or [{}])[0].get("message") or {})
            for i, tc in enumerate(msg.get("tool_calls") or []):
                fn = tc.get("function") or {}
                calls[i] = _llm_call(i, tc.get("id"), fn.get("name"),
                                     fn.get("arguments"))
            return (msg.get("content") or "",
                    [calls[i] for i in sorted(calls)])
        for raw in resp:
            with LLM_STATE_LOCK:
                if state["cancel"]:
                    break
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                break
            try:
                chunk = json.loads(payload)
                delta = ((chunk.get("choices") or [{}])[0]
                         .get("delta") or {})
            except Exception:
                continue
            piece = delta.get("content") or ""
            if piece:
                content.append(piece)
                with LLM_STATE_LOCK:
                    state["draft"] += piece
            for tc in delta.get("tool_calls") or []:
                idx = tc.get("index", 0)
                slot = calls.setdefault(idx, {"id": "", "name": "",
                                              "arguments": ""})
                if tc.get("id"):
                    slot["id"] = tc["id"]
                fn = tc.get("function") or {}
                if fn.get("name"):
                    slot["name"] = fn["name"]
                if fn.get("arguments"):
                    slot["arguments"] += fn["arguments"]
    return ("".join(content),
            [_llm_call(i, calls[i]["id"], calls[i]["name"],
                       calls[i]["arguments"]) for i in sorted(calls)])


_COMPRESS_PROMPT = ("Compress this conversation excerpt into a dense summary "
                    "for an assistant: decisions made, facts, names, open "
                    "threads. Keep it under 400 words. Output only the "
                    "summary.")


def _llm_maybe_compress(cfg, viewer, thread, state, sid=None):
    """Rolling summary (plan_ai.md §6): once the thread outgrows
    LLM_COMPRESS_AT turns, everything except the recent tail is summarized
    into thread['summary'] (merged with the prior summary) and dropped.
    The summary rides the system prompt as '## Earlier conversation'.
    Runs non-streaming WITHOUT tools before the reply generation; any
    failure leaves the thread untouched -- compression must never break
    the reply path."""
    turns = thread.get("turns") or []
    if len(turns) < LLM_COMPRESS_AT:
        return False
    old, recent = turns[:-LLM_KEEP_RECENT], turns[-LLM_KEEP_RECENT:]
    if not old:
        return False
    msgs = [{"role": "system", "content": _COMPRESS_PROMPT}]
    prior = (thread.get("summary") or "").strip()
    if prior:
        msgs.append({"role": "system",
                     "content": "## Summary so far\n\n" + prior})
    msgs += [{"role": t["role"], "content": t["content"]} for t in old]
    try:
        summary, tool_calls = _llm_openai_chat(cfg, msgs, state,
                                               stream=False, use_tools=False)
    except Exception:
        return False
    if tool_calls or not (summary or "").strip():
        return False
    merged = ((prior + "\n\n" if prior else "")
              + summary.strip())[:LLM_SUMMARY_MAX]
    thread["summary"] = merged
    thread["turns"] = recent
    _llm_thread_save(viewer, thread, sid)
    return True


def _llm_generate(viewer, sid=None):
    """Worker thread: run the tool loop for the stored thread, then append
    the assistant turn. Compression runs first when the thread outgrew its
    cap; iteration 1 of the loop streams (the live draft); tool iterations
    ride non-streaming requests. Every exit path clears busy so the shell
    unblocks.

    The session is captured ONCE: a member who switches sessions while
    the model is thinking must not have the reply land in the new one."""
    state = _llm_state(viewer)
    if sid is None:
        sid = _llm_session_active(viewer)
    try:
        cfg = _llm_cfg()
        if not cfg["model"]:
            raise RuntimeError("llm_model is not configured")
        is_admin = _llm_admin(viewer)
        thread = _llm_thread_load(viewer, sid)
        _llm_maybe_compress(cfg, viewer, thread, state, sid)
        turns = thread["turns"][-LLM_MAX_TURNS:]
        messages = _llm_system_messages(cfg, viewer, thread)
        messages += [{"role": t["role"], "content": t["content"]}
                     for t in turns]
        reply = ""
        no_tools = False
        for iteration in range(LLM_MAX_TOOL_ITERS):
            stream = iteration == 0
            try:
                content, tool_calls = _llm_openai_chat(
                    cfg, messages, state, stream=stream,
                    use_tools=not no_tools)
            except _LLMToolsUnsupported:
                # the endpoint does not speak tools: degrade once and let
                # the model answer without them rather than fail the turn
                no_tools = True
                content, tool_calls = _llm_openai_chat(
                    cfg, messages, state, stream=stream, use_tools=False)
            if not tool_calls:
                reply = content
                break
            messages.append({"role": "assistant", "content": content or "",
                             "tool_calls": tool_calls})
            names = ", ".join(sorted({tc["function"]["name"]
                                      for tc in tool_calls}))
            with LLM_STATE_LOCK:
                state["draft"] += "\n[harness: using %s]" % names
            for tc in tool_calls:
                result = _llm_exec_tool(viewer,
                                        tc["function"]["name"],
                                        tc["function"]["arguments"],
                                        is_admin)
                messages.append({"role": "tool",
                                 "tool_call_id": tc.get("id") or "call_0",
                                 "content": result})
        else:
            reply = (content or "") + "\n\n[tool iteration cap reached]"
        # the sandbox's output arrived while this turn ran: keep it in
        # the thread the member reads (and in the model's context -- the
        # model should see what its command printed)
        with LLM_STATE_LOCK:
            state = LLM_STATE.get(viewer)
            notes = list(state.get("notes") or []) if state else []
            if state is not None:
                state["notes"] = []
        for note in notes:
            thread["turns"].append(note)
        thread["turns"].append({"role": "assistant", "content": reply,
                                "ts": now()})
        _llm_thread_save(viewer, thread, sid)
        _llm_turn_persist(viewer, "assistant", reply, now(), sid)
        with LLM_STATE_LOCK:
            state["draft"] = ""
            state["busy"] = False
            state["error"] = ""
        RNS.log("llm: reply for %s (%d chars)" % (viewer[:12], len(reply)),
                RNS.LOG_DEBUG)
    except Exception as e:
        with LLM_STATE_LOCK:
            state["busy"] = False
            state["error"] = "model request failed: %s" % e
        RNS.log("llm generate failed for %s: %s" % (viewer[:12], e),
                RNS.LOG_ERROR)

def _llm_admin(viewer):
    return viewer is not None and has_role_perm(viewer, PERMS["ADMIN"])

@route("/page/sHades/llm.mu")
def page_llm(path, data, request_id, link_id, remote_identity, requested_at):
    viewer = viewer_of(remote_identity)
    if viewer is None:
        return PAGE_IDENTITY_REQUIRED.encode("utf-8")
    out = [page_header()]
    out.append("> AI chat\n-\n")
    cfg = _llm_cfg()
    out.append("`F8a8model`f " + (esc_micron_text(cfg["model"]) or
               "`F555(not configured)`f") + "\n")
    if cfg["profile"]:
        out.append("`F555profile: " + esc_micron_text(cfg["profile"])
                   + "`f\n")
    # the session this chat is talking to (a member may have several)
    sid = _llm_session_active(viewer)
    srow = _llm_session_row(viewer, sid) or {}
    sname = srow.get("name") or sid
    n_sessions = len(_llm_session_list(viewer))
    out.append("`F8a8session`f " + esc_micron_text(sname) +
               " `F555(" + str(n_sessions) + " session(s))`f\n")
    # the live subframe: the thread re-renders itself every LLM_REFRESH_S,
    # which is what makes a streamed reply appear token by token
    out.append("`{:/page/sHades/llm_live.mu`%d}\n" % LLM_REFRESH_S)
    out.append("-\n")
    token = issue_token(viewer, "llm:" + viewer)
    out.append("`B333`<prompt`>`b  `[Send`:/page/sHades/llm_send.mu"
               "`prompt|token=" + token + "]\n")
    ntoken = issue_token(viewer, "llmnew:" + viewer)
    out.append("`[New chat`:/page/sHades/llm_new.mu`token=" + ntoken + "]")
    stoken = issue_token(viewer, "llmsess:" + viewer)
    out.append("  `[Sessions`:/page/sHades/llm_sessions.mu]  "
               "`[New session`:/page/sHades/llm_session_new.mu`token="
               + stoken + "]")
    out.append("  `[Harness status`:/page/sHades/llm_status.mu]\n")
    with LLM_STATE_LOCK:
        busy = LLM_STATE.get(viewer, _llm_state_default())["busy"]
    if busy:
        stoken = issue_token(viewer, "llmstop:" + viewer)
        out.append("  `[Stop`:/page/sHades/llm_stop.mu`token=" + stoken + "]")
    out.append("\n`[Channels`:/page/index.mu]\n")
    if _llm_admin(viewer):
        # endpoint config lives in settings; keep it discoverable here
        out.append("`F555[Endpoint config`:/page/sHades/settings.mu]\n")
    return "".join(out).encode("utf-8")

LLM_SANDBOX_REQS = {}     # req_id -> {"viewer", "event", "result"}
LLM_SANDBOX_LOCK = threading.Lock()
LLM_SANDBOX_TIMEOUT_S = 60   # how long the hub waits for the client


def _llm_sandbox_request(viewer, code, lang="wat", cmd="", args=None,
                        backend="", script=""):
    """Ask the member's CLIENT to run code in ITS sandbox.

    The harness's execution environment is client-side: the hub never
    executes model-supplied code, it only relays the request to the
    client that is watching (through the guild's event stream) and waits
    for the answer. No client attached -> a clean error, never a silent
    success."""
    req_id = secrets.token_hex(8)
    done = threading.Event()
    with LLM_SANDBOX_LOCK:
        LLM_SANDBOX_REQS[req_id] = {"viewer": viewer, "event": done,
                                    "result": None,
                                    "req": {"req_id": req_id, "code": code,
                                            "lang": lang, "cmd": cmd or "",
                                            "args": list(args or []),
                                            "backend": backend or "",
                                            "script": script or ""}}
    cid = None
    with SUB_LOCK:
        for sub in SUBSCRIPTIONS.values():
            if sub.get("user_hash") == viewer:
                cid = sub.get("channel")
                break
    if not cid:
        with LLM_SANDBOX_LOCK:
            LLM_SANDBOX_REQS.pop(req_id, None)
        try:
            with ONLINE_LINKS_LOCK:
                linked = any(uh == viewer for uh in ONLINE_LINKS.values())
        except Exception:
            linked = False
        if linked:
            return {"ok": False,
                    "error": "this member's client is connected to the guild "
                             "but is not watching any channel, so the "
                             "sandbox cannot reach it -- the client must "
                             "stay subscribed to the guild stream (client "
                             "build %s or newer)" % SANDBOX_MIN_CLIENT_VERSION}
        return {"ok": False,
                "error": "no client is attached for this member -- the "
                         "sandbox runs on the client, so the model cannot "
                         "execute anything right now"}
    _emit_event(cid, "sandbox_exec",
                {"req_id": req_id, "code": code, "lang": lang,
                 "cmd": cmd or "", "args": list(args or []),
                 "backend": backend or "", "script": script or ""})
    RNS.log("sandbox request %s sent to %s (cmd=%s)"
            % (req_id[:8], viewer[:12], cmd or "program"), RNS.LOG_NOTICE)
    # the member sees the request leave for the client, so "sent but
    # never started" is distinguishable from "never arrived"
    _llm_sandbox_note(viewer, req_id,
                      "sent to your client: " + (cmd or "a program"),
                      "sent")
    started = time.time()
    answered = done.wait(LLM_SANDBOX_TIMEOUT_S)
    RNS.log("sandbox request %s answered=%s after %.1fs"
            % (req_id[:8], answered, time.time() - started), RNS.LOG_NOTICE)
    with LLM_SANDBOX_LOCK:
        entry = LLM_SANDBOX_REQS.pop(req_id, None)
    if not answered or not entry or entry.get("result") is None:
        return {"ok": False, "error": "the client sandbox did not answer "
                                      "within %ds" % LLM_SANDBOX_TIMEOUT_S}
    return entry["result"]


@route("/page/sHades/llm_sessions.mu")
def page_llm_sessions(path, data, request_id, link_id, remote_identity,
                      requested_at):
    """The member's own harness sessions: each is a separate conversation
    with its own thread and its own transcript slice. Only this member's
    sessions are listed."""
    viewer = viewer_of(remote_identity)
    if viewer is None:
        return PAGE_IDENTITY_REQUIRED.encode("utf-8")
    out = [page_header()]
    out.append("> AI sessions\n-\n")
    rows = _llm_session_list(viewer)
    if not rows:
        out.append("cNo sessions yet. The chat creates one for you.\n")
    else:
        try:
            counts = store.llm_session_turn_counts(db, db_lock, viewer)
        except Exception:
            counts = {}
        active = _llm_session_active(viewer)
        for row in rows:
            sid = row.get("sid") or ""
            name = row.get("name") or sid
            n = counts.get(sid, 0)
            when = fmt_time(row.get("updated") or 0)
            mark = " `F8a8(active)`f" if sid == active else ""
            out.append("- `" + esc_micron_text(name) + "` `F555" + when +
                       " - " + str(n) + " turn(s)`f" + mark + "\n")
            tok = issue_token(viewer, "llmsess:" + viewer)
            out.append("  `[open`:/page/sHades/llm_session_open.mu`sid=" +
                       sid + "|token=" + tok + "]  "
                       "`[delete`:/page/sHades/llm_session_delete.mu`sid=" +
                       sid + "|token=" + tok + "]\n")
    tok = issue_token(viewer, "llmsess:" + viewer)
    out.append("-\n")
    out.append("`[New session`:/page/sHades/llm_session_new.mu`token=" +
               tok + "]  `[Back to the chat`:/page/sHades/llm.mu]\n")
    return "".join(out).encode("utf-8")


@route("/page/sHades/llm_session_new.mu")
def page_llm_session_new(path, data, request_id, link_id, remote_identity,
                         requested_at):
    """Start a new session and make it the active one."""
    viewer = viewer_of(remote_identity)
    if viewer is None:
        return PAGE_IDENTITY_REQUIRED.encode("utf-8")
    token = get_data(data, "token") or ""
    if not check_token(viewer, "llmsess:" + viewer, token):
        return (page_header() + "> Expired form\n"
                "cReload the sessions page and retry.\n").encode("utf-8")
    name = (get_data(data, "name") or "").strip()[:60]
    try:
        store.llm_session_create(db, db_lock, viewer, name)
    except Exception as e:
        return (page_header() + "> Could not start a session\n"
                "c" + esc_micron_text(str(e)[:120]) + "\n").encode("utf-8")
    return page_llm(path, data, request_id, link_id, remote_identity,
                    requested_at)


@route("/page/sHades/llm_session_open.mu")
def page_llm_session_open(path, data, request_id, link_id, remote_identity,
                          requested_at):
    """Switch to one of the member's sessions."""
    viewer = viewer_of(remote_identity)
    if viewer is None:
        return PAGE_IDENTITY_REQUIRED.encode("utf-8")
    token = get_data(data, "token") or ""
    if not check_token(viewer, "llmsess:" + viewer, token):
        return (page_header() + "> Expired form\n"
                "cReload the sessions page and retry.\n").encode("utf-8")
    sid = (get_data(data, "sid") or "").strip()
    try:
        ok = store.llm_session_activate(db, db_lock, viewer, sid)
    except Exception:
        ok = False
    if not ok:
        return (page_header() + "> No such session\n"
                "cIt belongs to another member, or it was deleted.\n"
                ).encode("utf-8")
    return page_llm(path, data, request_id, link_id, remote_identity,
                    requested_at)


@route("/page/sHades/llm_session_delete.mu")
def page_llm_session_delete(path, data, request_id, link_id, remote_identity,
                            requested_at):
    """Delete one of the member's sessions. The durable transcript stays:
    it is what search_history recalls from."""
    viewer = viewer_of(remote_identity)
    if viewer is None:
        return PAGE_IDENTITY_REQUIRED.encode("utf-8")
    token = get_data(data, "token") or ""
    if not check_token(viewer, "llmsess:" + viewer, token):
        return (page_header() + "> Expired form\n"
                "cReload the sessions page and retry.\n").encode("utf-8")
    sid = (get_data(data, "sid") or "").strip()
    try:
        deleted = store.llm_session_delete(db, db_lock, viewer, sid)
    except Exception:
        deleted = False
    if deleted:
        # the thread file goes with it; the transcript rows stay
        try:
            os.remove(_llm_thread_path(viewer, sid))
        except OSError:
            pass
    return page_llm_sessions(path, data, request_id, link_id, remote_identity,
                             requested_at)


@route("/page/sHades/llm_status.mu")
def page_llm_status(path, data, request_id, link_id, remote_identity,
                    requested_at):
    """What the harness currently knows: the active provider profile, the
    skills it can fetch, the curated memory it carries, and how much
    transcript it can recall. Visibility for the owner -- the applet and
    harness features are invisible otherwise.

    Never renders the API token (only whether one is set)."""
    viewer = viewer_of(remote_identity)
    if viewer is None:
        return PAGE_IDENTITY_REQUIRED.encode("utf-8")
    out = [page_header()]
    out.append("> AI harness status\n-\n")
    cfg = _llm_cfg()
    out.append("provider profile: `!" +
               (esc_micron_text(cfg["profile"]) or "legacy config") + "!`\n")
    out.append("model: `" + (esc_micron_text(cfg["model"]) or
                             "(not configured)") + "`\n")
    out.append("endpoint: " + esc_micron_text(cfg["base_url"]) + "\n")
    out.append("auth: " + cfg["auth_type"] +
               (", token set" if cfg["api_key"] else ", no token") + "\n")
    out.append("-\n> Skills (fetched on demand)\n")
    index = _llm_skill_index()
    if index:
        for name, desc in index:
            out.append("- `" + esc_micron_text(name) + "`" +
                       (": " + esc_micron_text(desc) if desc else "") + "\n")
    else:
        out.append("c none yet -- drop SKILL.md files under the hub's "
                   "storage llm/skills/<name>/\n")
    out.append("-\n> Memory\n")
    mem = _llm_memory_snapshot(viewer)
    out.append("your notes: " + ("present" if mem else "empty") + "\n")
    guild_mem = _llm_read_file(_llm_guild_memory_path(), LLM_MEMORY_MAX)
    out.append("guild notes: " +
               ("present" if guild_mem.strip() else "empty") + "\n")
    try:
        with db_lock:
            rows = db.execute("SELECT COUNT(*) AS n FROM llm_turns"
                              " WHERE viewer=?", (viewer,)).fetchone()
        out.append("your transcript: %d turn(s) searchable\n"
                   % int(rows["n"] if rows else 0))
    except Exception:
        out.append("your transcript: unavailable\n")
    out.append("-\n> Sandbox\n")
    out.append("runs on YOUR client (a WASI box); the hub only relays the "
               "model's calls -- it never runs the code\n")
    out.append("commands: `ls` `cat` `head` `tail` `wc` `grep` `sed` "
               "`find` `mkdir` `rm` `cp` `mv` `touch` `du` `df` `echo` "
               "`pwd` `env` `date` `uname` `whoami` `which` `write` "
               "`append` `run` `sh` `python`\n")
    out.append("the working directory persists between calls, so the model "
               "can build up files\n")
    out.append("-\n> Running code\n")
    out.append("hub version: " + esc_micron_text(SERVER_VERSION) + "\n")
    # a page render has a 15 s budget on the client, so every lookup here
    # is lock-free or best-effort: a diagnostic must never be the reason
    # a page fails to load
    cver = LLM_CLIENT_VERS.get(viewer) or ""
    out.append("client build that last ran code: " +
               (esc_micron_text(cver) if cver else "(none yet)") + "\n")
    ok = LLM_TOOLS_STATE.get("ok")
    if ok is True:
        out.append("tools: the endpoint accepts tool calls\n")
    elif ok is False:
        out.append("`F855tools: this endpoint REFUSES tool calls"
                   " (HTTP " + esc_micron_text(
                       str(LLM_TOOLS_STATE.get("detail") or "?")) + ")"
                   " -- the model cannot call anything, so it cannot run "
                   "scripts either.`f\n")
    else:
        out.append("tools: not tested yet (the model has not been asked "
                   "to call one)\n")
    attached = False
    linked = False
    try:
        # a copy, not the lock: the page must not wait on the stream
        for sub in list(SUBSCRIPTIONS.values()):
            if isinstance(sub, dict) and sub.get("user_hash") == viewer:
                attached = True
                break
    except Exception:
        pass
    try:
        # a live link is not the same as a subscription: the sandbox
        # relay reaches the client through the guild stream, so a client
        # that is connected but not watching a channel is still
        # unreachable -- and the member must be told WHICH it is
        with ONLINE_LINKS_LOCK:
            linked = any(uh == viewer for uh in ONLINE_LINKS.values())
    except Exception:
        pass
    if attached:
        out.append("sandbox client: attached (your client runs the code)\n")
    elif linked:
        out.append("`F855sandbox client: connected but NOT subscribed -- "
                   "your client is linked to the guild but is not watching "
                   "a channel, so the sandbox cannot reach it. Client build "
                   + SANDBOX_MIN_CLIENT_VERSION + " or newer stays "
                   "subscribed on a micron page.`f\n")
    else:
        out.append("`F855sandbox client: NOT attached -- the sandbox runs on "
                   "your own client, so the model cannot run code until the "
                   "client is watching the guild (client build "
                   + SANDBOX_MIN_CLIENT_VERSION + " or newer).`f\n")
    out.append("-\n> Sessions\n")
    rows = _llm_session_list(viewer)
    sid = _llm_session_active(viewer)
    srow = _llm_session_row(viewer, sid) or {}
    out.append("sessions: %d (active: %s)\n"
               % (len(rows), esc_micron_text(srow.get("name") or sid)))
    out.append("`[Sessions`:/page/sHades/llm_sessions.mu]\n")
    out.append("-\n")
    out.append("`[Back to the chat`:/page/sHades/llm.mu]  "
               "`[Channels`:/page/index.mu]\n")
    if _llm_admin(viewer):
        out.append("`[AI model providers`:/page/sHades/llm_providers.mu]\n")
    return "".join(out).encode("utf-8")


@route("/page/sHades/llm_live.mu")
def page_llm_live(path, data, request_id, link_id, remote_identity,
                  requested_at):
    viewer = viewer_of(remote_identity)
    if viewer is None:
        return b"cIdentification required for the AI chat."
    state = _llm_state(viewer)
    with LLM_STATE_LOCK:
        draft, busy, error = state["draft"], state["busy"], state["error"]
    cfg = _llm_cfg()
    if not cfg["model"]:
        return LLM_UNCONFIGURED.encode("utf-8")
    thread = _llm_thread_load(viewer)
    out = []
    if error:
        out.append("`F855`!" + esc_micron_text(error[:200]) + "!`\n")
    if not thread["turns"] and not busy:
        out.append("cNo conversation yet. Type a prompt below and [Send].\n")
    for t in thread["turns"][-LLM_MAX_TURNS:]:
        if t.get("role") == "user":
            out.append("`F8a8you`f `F555" + fmt_time(t.get("ts", 0)) + "`f\n")
            out.append(render_content(t.get("content") or "") + "\n\n")
        else:
            out.append("`!assistant`! `F555" + fmt_time(t.get("ts", 0))
                       + "`f\n")
            out.append(render_content(t.get("content") or "") + "\n\n")
    if busy:
        out.append("`F8a8assistant is thinking`f\n")
        if draft:
            out.append(esc_micron_text(draft[-LLM_DRAFT_TAIL:]) + "\n")
        out.append("`F8a8_|_`f\n")
    return "".join(out).encode("utf-8")

@route("/page/sHades/llm_send.mu")
def page_llm_send(path, data, request_id, link_id, remote_identity,
                  requested_at):
    viewer = viewer_of(remote_identity)
    if viewer is None:
        return PAGE_IDENTITY_REQUIRED.encode("utf-8")
    prompt = (get_data(data, "prompt") or "").strip()
    token = get_data(data, "token") or ""
    state = _llm_state(viewer)
    if not check_token(viewer, "llm:" + viewer, token):
        return (page_header() + "> Expired form\n"
                "cReload the chat and retry (one-time token).\n"
                ).encode("utf-8")
    with LLM_STATE_LOCK:
        busy = state["busy"]
    if busy:
        return (page_header() + "> Still generating\n"
                "cWait for the current reply, or [Stop] it first.\n"
                ).encode("utf-8")
    if not prompt:
        return (page_header() + "> Nothing to send\n"
                "cType a prompt first.\n").encode("utf-8")
    if not rate_ok(viewer, "_llm"):
        return (page_header() + "> Slow down\n"
                "cRate limit: too many prompts per minute.\n").encode("utf-8")
    if not _llm_cfg()["model"]:
        return (page_header() + LLM_UNCONFIGURED).encode("utf-8")
    sid = _llm_session_active(viewer)
    thread = _llm_thread_load(viewer, sid)
    thread["turns"].append({"role": "user",
                            "content": prompt[:MAX_CONTENT_LEN], "ts": now()})
    thread["turns"] = thread["turns"][-LLM_MAX_TURNS:]
    _llm_thread_save(viewer, thread, sid)
    _llm_turn_persist(viewer, "user", prompt[:MAX_CONTENT_LEN], now(), sid)
    with LLM_STATE_LOCK:
        state["draft"] = ""
        state["busy"] = True
        state["cancel"] = False
        state["error"] = ""
    threading.Thread(target=_llm_generate, args=(viewer, sid),
                     daemon=True).start()
    # Return the full chat shell, NOT the bare llm_live snapshot: the
    # snapshot has no auto-refresh partial, so "assistant is thinking"
    # would sit frozen until the user navigated away (v0.36.29 receipt:
    # send -> static thinking page -> Back to see the reply). The shell's
    # 2s live partial resolves the thinking state into the streamed reply
    # in place, and the composer is right there for the next prompt.
    return page_llm(path, data, request_id, link_id, remote_identity,
                    requested_at)

@route("/page/sHades/llm_new.mu")
def page_llm_new(path, data, request_id, link_id, remote_identity,
                 requested_at):
    viewer = viewer_of(remote_identity)
    if viewer is None:
        return PAGE_IDENTITY_REQUIRED.encode("utf-8")
    token = get_data(data, "token") or ""
    if not check_token(viewer, "llmnew:" + viewer, token):
        return (page_header() + "> Expired form\n"
                "cReload the chat and retry.\n").encode("utf-8")
    # the DB transcript (llm_turns) survives a new chat on purpose: it is
    # the durable record search_history recalls from, not the live thread
    with LLM_STATE_LOCK:
        state = LLM_STATE.get(viewer)
        if state is not None:
            state["draft"] = ""
            state["busy"] = False
            state["error"] = ""
    try:
        os.remove(_llm_thread_path(viewer))
    except OSError:
        pass
    return page_llm(path, data, request_id, link_id, remote_identity,
                    requested_at)

@route("/page/sHades/llm_stop.mu")
def page_llm_stop(path, data, request_id, link_id, remote_identity,
                  requested_at):
    viewer = viewer_of(remote_identity)
    if viewer is None:
        return PAGE_IDENTITY_REQUIRED.encode("utf-8")
    token = get_data(data, "token") or ""
    if not check_token(viewer, "llmstop:" + viewer, token):
        return (page_header() + "> Expired form\n"
                "cReload the chat and retry.\n").encode("utf-8")
    with LLM_STATE_LOCK:
        LLM_STATE.setdefault(viewer, _llm_state_default())["cancel"] = True
    return page_llm(path, data, request_id, link_id, remote_identity,
                    requested_at)

@route("/page/sHades/llm_config.mu")
def page_llm_config(path, data, request_id, link_id, remote_identity,
                    requested_at):
    viewer = viewer_of(remote_identity)
    if viewer is None:
        return PAGE_IDENTITY_REQUIRED.encode("utf-8")
    token = get_data(data, "token") or ""
    if not _llm_admin(viewer):
        return (page_header() + "> Not allowed\n"
                "cOnly guild admins can change the model endpoint.\n"
                ).encode("utf-8")
    if not check_token(viewer, "llmcfg:" + viewer, token):
        return (page_header() + "> Expired form\n"
                "cReload the chat and retry.\n").encode("utf-8")
    for key in ("llm_base_url", "llm_model", "llm_system_prompt",
                "llm_api_key"):
        val = get_data(data, key)
        if isinstance(val, str):
            _cfg_set(key, val.strip()[:512])
    _audit(viewer, "llm.config", None, "model=%s" %
           (_cfg_get("llm_model") or "(unset)"))
    # the form lives in settings now; land the admin back there
    return page_settings(path, data, request_id, link_id, remote_identity,
                         requested_at)

# Provider profiles (plan_ai.md §4): the admin UI. The active profile
# shadows the legacy llm_* keys; a blank token on save keeps the stored one
# so re-saving a profile never wipes its credential.
def _llm_providers_gate(viewer):
    if viewer is None:
        return PAGE_IDENTITY_REQUIRED.encode("utf-8")
    if not _llm_admin(viewer):
        return (page_header() + "> Not allowed\n"
                "cOnly guild admins can manage model providers.\n"
                ).encode("utf-8")
    return None


@route("/page/sHades/llm_providers.mu")
def page_llm_providers(path, data, request_id, link_id, remote_identity,
                       requested_at):
    viewer = viewer_of(remote_identity)
    denied = _llm_providers_gate(viewer)
    if denied is not None:
        return denied
    out = [page_header()]
    out.append("> AI model providers\n-\n")
    cfg = _llm_cfg()
    out.append("active: `!" + esc_micron_text(cfg["profile"] or "legacy")
               + "!`  model: `F8a8"
               + (esc_micron_text(cfg["model"]) or "(not configured)")
               + "`f\n-\n")
    token = issue_token(viewer, "llmprov:" + viewer)
    for p in store.llm_provider_list(db, db_lock):
        out.append("`!" + esc_micron_text(p["name"]) + "!` "
                   + esc_micron_text(p["base_url"]) + "\n")
        out.append("model: " + (esc_micron_text(p["model"]) or "(unset)")
                   + "  auth: " + p["auth_type"]
                   + "  token: " + ("set" if p["key_len"] else "none")
                   + ("  `F8a8*active*`f" if p["active"] else "") + "\n")
        acts = []
        if not p["active"]:
            acts.append("`[activate`:/page/sHades/llm_providers_activate.mu"
                        "`name=" + p["name"] + "|token=" + token + "]")
        acts.append("`[test`:/page/sHades/llm_providers_test.mu"
                    "`name=" + p["name"] + "|token=" + token + "]")
        acts.append("`[delete`:/page/sHades/llm_providers_delete.mu"
                    "`name=" + p["name"] + "|token=" + token + "]")
        out.append("  " + "  ".join(acts) + "\n-\n")
    out.append("Add or update a profile:\n")
    out.append("`B333`<prov_name`>`b name (a-z 0-9 _ -)\n")
    out.append("`B333`<prov_base_url`>`b base URL (e.g. llama.cpp "
               "http://127.0.0.1:8080/v1)\n")
    out.append("`B333`<prov_models_url`>`b models URL (blank = base + "
               "/models)\n")
    out.append("`B333`<prov_model`>`b model\n")
    out.append("`B333`<prov_auth_type`>`b auth: api_key or none\n")
    out.append("`B333`<prov_api_key`>`b API token (blank keeps the stored "
               "one)\n")
    out.append("`[Save provider`:/page/sHades/llm_providers_save.mu"
               "`token=" + token + "]\n")
    out.append("`[Settings`:/page/sHades/settings.mu]  "
               "`[Channels`:/page/index.mu]\n")
    return "".join(out).encode("utf-8")


@route("/page/sHades/llm_providers_save.mu")
def page_llm_providers_save(path, data, request_id, link_id, remote_identity,
                            requested_at):
    viewer = viewer_of(remote_identity)
    denied = _llm_providers_gate(viewer)
    if denied is not None:
        return denied
    if not check_token(viewer, "llmprov:" + viewer, get_data(data, "token") or ""):
        return (page_header() + "> Expired form\n"
                "cReload the providers page and retry.\n").encode("utf-8")
    name = (get_data(data, "prov_name") or "").strip()
    if not LLM_PROVIDER_NAME_RE.match(name):
        return (page_header() + "> Invalid profile name\n"
                "c1-32 chars: a-z 0-9 _ -.\n").encode("utf-8")
    base_url = (get_data(data, "prov_base_url") or "").strip()[:512]
    models_url = (get_data(data, "prov_models_url") or "").strip()[:512]
    auth_type = (get_data(data, "prov_auth_type") or "api_key").strip()
    if auth_type not in ("api_key", "none"):
        auth_type = "api_key"
    api_key = (get_data(data, "prov_api_key") or "").strip()[:512]
    model = (get_data(data, "prov_model") or "").strip()[:256]
    if not base_url:
        base_url = "http://127.0.0.1:8080/v1"
    if not api_key:
        existing = store.llm_provider_get(db, db_lock, name)
        if existing:
            api_key = existing["api_key"] or ""
    store.llm_provider_add(db, db_lock, name, base_url, models_url,
                           auth_type, api_key, model)
    _audit(viewer, "llm.provider.save", name, "model=%s auth=%s"
           % (model or "(unset)", auth_type))
    return page_llm_providers(path, data, request_id, link_id,
                              remote_identity, requested_at)


@route("/page/sHades/llm_providers_activate.mu")
def page_llm_providers_activate(path, data, request_id, link_id,
                                remote_identity, requested_at):
    viewer = viewer_of(remote_identity)
    denied = _llm_providers_gate(viewer)
    if denied is not None:
        return denied
    name = get_data(data, "name") or ""
    if not check_token(viewer, "llmprov:" + viewer,
                       get_data(data, "token") or ""):
        return (page_header() + "> Expired form\n"
                "cReload the providers page and retry.\n").encode("utf-8")
    if not LLM_PROVIDER_NAME_RE.match(name) or not store.llm_provider_get(
            db, db_lock, name):
        return (page_header() + "> Unknown profile\n").encode("utf-8")
    store.llm_provider_set_active(db, db_lock, name)
    _audit(viewer, "llm.provider.activate", name, None)
    return page_llm_providers(path, data, request_id, link_id,
                              remote_identity, requested_at)


@route("/page/sHades/llm_providers_test.mu")
def page_llm_providers_test(path, data, request_id, link_id, remote_identity,
                            requested_at):
    viewer = viewer_of(remote_identity)
    denied = _llm_providers_gate(viewer)
    if denied is not None:
        return denied
    name = get_data(data, "name") or ""
    if not check_token(viewer, "llmprov:" + viewer,
                       get_data(data, "token") or ""):
        return (page_header() + "> Expired form\n"
                "cReload the providers page and retry.\n").encode("utf-8")
    prof = (store.llm_provider_get(db, db_lock, name)
            if LLM_PROVIDER_NAME_RE.match(name) else None)
    if not prof:
        return (page_header() + "> Unknown profile\n").encode("utf-8")
    base = (prof["base_url"] or "http://127.0.0.1:8080/v1").rstrip("/")
    cfg = {"models_url": (prof["models_url"] or base + "/models").rstrip("/"),
           "api_key": prof["api_key"] or "",
           "auth_type": prof["auth_type"] or "api_key"}
    ok, result = _llm_provider_probe(cfg)
    out = [page_header()]
    out.append("> Test " + esc_micron_text(name) + "\n-\n")
    if ok:
        out.append("`F8a8reachable`f — " + str(len(result))
                   + " model(s) listed:\n")
        for mid in result[:10]:
            out.append("- " + esc_micron_text(str(mid)) + "\n")
        if len(result) > 10:
            out.append("c…and " + str(len(result) - 10) + " more.\n")
    else:
        out.append("`F855`!" + esc_micron_text(str(result)[:300]) + "!`\n")
    out.append("`[Back to providers`:/page/sHades/llm_providers.mu]\n")
    return "".join(out).encode("utf-8")


@route("/page/sHades/llm_providers_delete.mu")
def page_llm_providers_delete(path, data, request_id, link_id,
                              remote_identity, requested_at):
    viewer = viewer_of(remote_identity)
    denied = _llm_providers_gate(viewer)
    if denied is not None:
        return denied
    name = get_data(data, "name") or ""
    if not check_token(viewer, "llmprov:" + viewer,
                       get_data(data, "token") or ""):
        return (page_header() + "> Expired form\n"
                "cReload the providers page and retry.\n").encode("utf-8")
    if not LLM_PROVIDER_NAME_RE.match(name) or not store.llm_provider_get(
            db, db_lock, name):
        return (page_header() + "> Unknown profile\n").encode("utf-8")
    store.llm_provider_delete(db, db_lock, name)
    _audit(viewer, "llm.provider.delete", name, None)
    return page_llm_providers(path, data, request_id, link_id,
                              remote_identity, requested_at)


AI_HARNESS_INDEX_MU = (
    "#!c=0\n"
    "> AI harness\n"
    "-\n"
    "The guild's AI chat: the hub proxies an OpenAI-compatible\n"
    "endpoint (llama.cpp's server speaks the same contract) and\n"
    "streams the reply into the live thread below.\n"
    "-\n"
    "`{:/page/sHades/llm_live.mu`2}\n"
    "-\n"
    "`[Open the AI chat`:/page/sHades/llm.mu]  "
    "`[Sessions`:/page/sHades/llm_sessions.mu]  "
    "`[Back to channels`:/page/index.mu]\n"
)

def _ensure_ai_harness_channel():
    """tay: the AI harness ships as a default site channel on every
    install -- fresh boots AND existing hubs (ensure_channel is
    idempotent, NOCASE by name). The site's /index.mu is seeded ONLY
    when absent, so an admin who customized the page is never
    clobbered; handler registration rides the same path as
    _seed_default_site (request handlers live only in RAM -- the boot
    re-registration loop covers everything already on disk)."""
    cid = ensure_channel("ai-harness", kind="site")
    if not cid:
        return
    fpath = _site_file_path(cid, "index.mu")
    if fpath is None or os.path.isfile(fpath):
        return
    try:
        os.makedirs(os.path.dirname(fpath), exist_ok=True)
        with open(fpath, "wb") as f:
            f.write(AI_HARNESS_INDEX_MU.encode("utf-8"))
    except OSError as e:
        RNS.log(f"ai-harness seed failed {cid}: {e}", RNS.LOG_ERROR)
        return
    if node_destination is not None:
        node_destination.register_request_handler(
            f"/file/sites/{cid}/index.mu", serve_site_file,
            allow=RNS.Destination.ALLOW_ALL, auto_compress=32_000_000)
    RNS.log(f"ai-harness channel seeded: {cid}", RNS.LOG_INFO)

# ----------------------------------------------------------------------------------
# API endpoints (plan §14 groundwork): msgpack in/out, UNPREFIXED keys.
# Unreachable from forged micron links (browser submits field_/var_ keys only).
# Auth = link identity (remote_identity). /api/messages implements the §8 delta
# protocol: since_id for new rows, since_ts for edits/deletes.
# ----------------------------------------------------------------------------------

def api_error(msg, code=0):
    return msgpack.packb({"ok": 0, "error": msg, "code": code})

def wrap_api(fn):
    def handler(path, data, request_id, link_id, remote_identity, requested_at):
        viewer = viewer_of(remote_identity)
        if viewer is None:
            return api_error("identified link required", 401)
        # v0.29: every identified request binds presence -- this link belongs
        # to this user until the link dies (the presence keeper prunes it).
        if link_id:
            with ONLINE_LINKS_LOCK:
                if link_id not in ONLINE_LINKS or \
                        ONLINE_LINKS[link_id] != viewer:
                    RNS.log("presence bind: link %s -> user %s"
                            " via %s" % (_pretty_lid(link_id),
                             viewer[:12], path), RNS.LOG_NOTICE)
                ONLINE_LINK_SPOT[link_id] = time.time()
                ONLINE_LINKS[link_id] = viewer
        try:
            if not isinstance(data, dict):
                return api_error("dict payload required", 400)
            return fn(viewer, data)
        except Exception as e:
            RNS.log(f"api error {path}: {e}", RNS.LOG_ERROR)
            return api_error("internal error", 500)
    return handler

@api_route("/api/state")
@wrap_api
def api_state(viewer, data):
    cid = data.get("channel")
    if not store.channel_exists(db, db_lock, cid):
        return api_error("unknown channel", 404)
    seq = get_seq(cid)
    row = store.latest_message_stamp(db, db_lock, cid)
    return msgpack.packb({"ok": 1, "seq": seq,
                          "last": row["msg_id"] if row else None,
                          "last_ts": row["mt"] if row else 0.0})

@api_route("/api/messages")
@wrap_api
def api_messages(viewer, data):
    cid = data.get("channel")
    if not has_perm(viewer, cid, PERMS["VIEW"]):
        return api_error("view permission required", 403)
    res = store.fetch_messages(db, db_lock, cid, data.get("since_id"),
                               data.get("since_ts"), data.get("before"),
                               data.get("limit", PAGE_SIZE))
    if res is None:
        return api_error("unknown channel", 404)
    seq, new_rows, upd_rows = res
    return msgpack.packb({
        "ok": 1, "seq": seq,
        "messages": [msg_row_json(r) for r in new_rows],
        "updates": [{"msg_id": r["msg_id"],
                     "content": "" if r["deleted_at"] else r["content"],
                     "edited_at": r["edited_at"], "deleted_at": r["deleted_at"]}
                    for r in upd_rows],
    })

@api_route("/api/post")
@wrap_api
def api_post(viewer, data):
    cid = data.get("channel")
    content = data.get("content")
    atts = data.get("attachments") or []
    if not isinstance(atts, list):
        atts = []
    dlog(f"api_post: viewer={viewer[:12]} channel={cid} content_len={len(content or '')} attachments={len(atts)}")
    if not store.channel_exists(db, db_lock, cid):
        return api_error("unknown channel", 404)
    if not isinstance(content, str):
        return api_error("empty content", 400)
    # A message may be attachment-only (no text); require at least one.
    if not content.strip() and not atts:
        return api_error("empty content", 400)
    if not rate_ok(viewer, cid):
        return api_error("rate limited", 429)
    msg_id = ingest(cid, viewer, content, attachments=atts[:MAX_ATTACHMENTS])
    if msg_id is None:
        dlog(f"api_post: ingest rejected for channel={cid}")
        return api_error("rejected", 400)
    dlog(f"api_post: ingest ok msg_id={msg_id[:12]}")
    # Return stored attachment metadata so the client knows it's server-stored.
    _atts = store.message_attachments(db, db_lock, msg_id)
    att_row = _atts[0] if _atts else None
    resp = {"ok": 1, "msg_id": msg_id}
    if att_row:
        dlog(f"api_post: attachment metadata name={att_row['name']} path={att_row['path']}")
        resp["attachment"] = {
            "name": att_row["name"],
            "mime": att_row["mime"],
            "size": att_row["size"],
            "path": "/file/attachments/" + att_row["path"],
        }
    return msgpack.packb(resp)

def _mutate_msg(viewer, data, action):
    msg_id = data.get("msg")
    err, channel_id, seq, event = store.mutate_message(
        db, db_lock, msg_id, viewer, action, data.get("content"),
        MAX_CONTENT_LEN, now())
    if err == "unknown message":
        return api_error("unknown message", 404)
    if err == "not your message":
        return api_error("not your message", 403)
    if err == "empty content":
        return api_error("empty content", 400)
    _emit_event(channel_id, action, event)
    return msgpack.packb({"ok": 1, "seq": seq})

@api_route("/api/edit")
@wrap_api
def api_edit(viewer, data):
    return _mutate_msg(viewer, data, "edit")

@api_route("/api/delete")
@wrap_api
def api_delete(viewer, data):
    return _mutate_msg(viewer, data, "delete")

@api_route("/api/register")
@wrap_api
def api_register(viewer, data):
    username = (data.get("username") or "").strip()
    profile_node = (data.get("profile_node") or "").strip()
    # join gate (U6b): with the 'code' policy a member must present a
    # valid invite code (/api/v1/join) before they can claim a username.
    # Existing members (already registered) are never locked out.
    if _registration_policy() == "code" and not _has_joined(viewer):
        return api_error("join code required", 403)
    if not re.match(r"^[A-Za-z0-9_\-\. ]{2,32}$", username):
        return api_error("invalid username", 400)
    if profile_node and not re.match(r"^[0-9a-fA-F]{32}$", profile_node):
        return api_error("invalid profile node hash", 400)
    if store.register_user(db, db_lock, viewer, username,
                           profile_node.lower() or None, now(),
                           FOUNDER_ROLE_NAME, PERM_ALL):
        return api_error("username taken", 409)
    row = store.user_row(db, db_lock, viewer)
    return msgpack.packb({
        "ok": 1, "user_hash": viewer,
        "username": row["username"] if row else get_username(viewer),
        "profile_node": row["profile_node"] if row else None,
    })

@api_route("/api/register_node")
@wrap_api
def api_register_node(viewer, data):
    """Client registers its node destination with the guild index (v0.29: a
    ONE-SHOT directory write at connect, and on reconnect).

    Presence is NOT this call: presence is link liveness (the guild derives
    it from RNS.Transport.active_links, where RNS keepalives and teardowns
    already monitor health). data: {node_hash} — the RNS destination hash of
    the member's nomadnetwork/node. This network is cryptographically
    addressed: members reach a node by hash (Identity.recall + RNS.Link),
    never by ip:port — that pair is TCP-hub transport config, not a
    directory concern. If an older client still sends address/port they are
    ignored. The node_hash is what profiles and the node index join on.

    The user identity is taken from the *identified link* the request arrived
    on (viewer = the lxmf.delivery hash derived from the requester's identity),
    NOT from anything in the payload. A client-supplied identity could be
    forged — one client could report a victim as online, or claim a name that
    isn't theirs — whereas the link identity is bound by the RNS handshake.
    """
    node_hash = (data.get("node_hash") or "").strip().lower()
    if not node_hash or not re.match(r"^[0-9a-f]{32}$", node_hash):
        return api_error("invalid node_hash", 400)
    before = set(online_users())
    with NODE_REGISTRY_LOCK:
        NODE_REGISTRY[node_hash] = {
            "last_seen": now(),
            "user_hash": viewer,
        }
    # A first register (or a re-register after a prune) changes the online
    # set — streamers get a guild-wide presence event so member lists live.
    _emit_presence_if_changed(before)
    return msgpack.packb({"ok": 1})

@api_route("/api/lookup_node")
@wrap_api
def api_lookup_node(viewer, data):
    """Look up a node by hash. The hash is the address (RNS is
    cryptographically addressed); the registry row exists to join the node
    destination to the user who runs it and to state that it is registered.
    data: {node_hash}
    Returns: {ok, node_hash, user_hash, last_seen} or
             {ok: 0, error: "node not found"}
    """
    node_hash = (data.get("node_hash") or "").strip().lower()
    if not node_hash:
        return api_error("node_hash required", 400)
    with NODE_REGISTRY_LOCK:
        entry = NODE_REGISTRY.get(node_hash)
    if not entry:
        return msgpack.packb({"ok": 0, "error": "node not found"})
    return msgpack.packb({"ok": 1, "node_hash": node_hash,
                          "user_hash": entry.get("user_hash"),
                          "last_seen": entry.get("last_seen")})

@api_route("/api/nodes")
@wrap_api
def api_nodes(viewer, data):
    """List all registered nodes (for directory browsing)."""
    with NODE_REGISTRY_LOCK:
        nodes = {k: v for k, v in NODE_REGISTRY.items()}
    return msgpack.packb({"ok": 1, "nodes": nodes})

@api_route("/api/presence")
@wrap_api
def api_presence(viewer, data):
    """The active user list (v0.29: link-derived presence).

    Being able to make a request has always been strictly necessary but never
    sufficient: presence follows the link, not the traffic. A user is online
    iff their link to the guild is in RNS.Transport.active_links; the link
    identity binds it to a user. A client that vanishes drops off when its
    link dies (RNS teardown), within at most the keeper's 1s sweep, and fires
    a presence event for every streamer when it does.

    Returns {ok, mode: "link", users: [{user_hash, username, node_hash,
    last_seen}], now}.
    """
    users = online_users()
    return msgpack.packb({
        "ok": 1,
        "mode": "link",
        "users": sorted(users.values(), key=lambda u: u["username"].lower()),
        "now": now(),
    })

@api_route("/api/avatar")
@wrap_api
def api_avatar(viewer, data):
    blob = data.get("avatar")
    if not isinstance(blob, (bytes, bytearray)):
        return api_error("avatar bytes required", 400)
    if len(blob) > MAX_AVATAR_SZ:
        return api_error("avatar too large", 413)
    adir = os.path.join(STORAGE, "avatars")
    os.makedirs(adir, exist_ok=True)
    fname = viewer + ".img"
    with open(os.path.join(adir, fname), "wb") as f:
        f.write(blob)
    store.set_avatar_path(db, db_lock, viewer, fname)
    return msgpack.packb({"ok": 1})

@api_route("/api/avatar_get")
@wrap_api
def api_avatar_get(viewer, data):
    uh = data.get("user") or viewer
    row = store.user_avatar_path(db, db_lock, uh)
    if not row or not row["avatar_path"]:
        return msgpack.packb({"ok": 1, "avatar": None})
    fpath = os.path.join(STORAGE, "avatars", row["avatar_path"])
    if not os.path.isfile(fpath):
        return msgpack.packb({"ok": 1, "avatar": None})
    with open(fpath, "rb") as f:
        return msgpack.packb({"ok": 1, "avatar": f.read()})

# ----------------------------------------------------------------------------------
# JSON API v1 (msgpack /api/* stays for the legacy client; v1 speaks JSON).
# Same transport as every other endpoint: RNS Link requests on nomadnetwork.node,
# auth = identified link identity. RNS wraps request/response payloads in its own
# internal msgpack envelope, but the payload itself passes through opaquely — so
# the wire format the API sees is plain JSON (utf-8), never HTML/HTTP.
#
# Stream model: one subscription per link (subscribing replaces), cursor = last
# event seq seen, long-poll wait capped at STREAM_WAIT_MAX. Event kinds:
#   msg / edit / del   — channel events (from ingest/_mutate_msg)
#   typing             — channel event (transitions only, TTL TYPING_TTL_S)
#   presence           — guild-wide event, fanned into every channel's ring
#   site_patch         — reserved for site-channel resource updates
# ----------------------------------------------------------------------------------

def _json_resp(d):
    return json.dumps(d).encode("utf-8")

def _json_args(data):
    """Accept JSON bytes/str payloads; tolerate a plain dict (tests, clients
    that let RNS msgpack-encode a dict). Anything else is a bad request."""
    if isinstance(data, (bytes, bytearray)):
        try:
            args = json.loads(data.decode("utf-8"))
        except Exception:
            return None
    elif isinstance(data, str):
        try:
            args = json.loads(data)
        except Exception:
            return None
    elif isinstance(data, dict):
        args = data
    else:
        return None
    return args if isinstance(args, dict) else None

def wrap_json_api(fn):
    """v1 handlers are fn(viewer, args, link_id) -> dict; the wrapper turns the
    dict into a JSON response and maps every failure to {ok:0, error, code}."""
    def handler(path, data, request_id, link_id, remote_identity, requested_at):
        viewer = viewer_of(remote_identity)
        if viewer is None:
            return _json_resp({"ok": 0, "error": "identified link required", "code": 401})
        # v0.29: every identified request binds presence -- this link belongs
        # to this user until the link dies (the presence keeper prunes it).
        if link_id:
            with ONLINE_LINKS_LOCK:
                if link_id not in ONLINE_LINKS or \
                        ONLINE_LINKS[link_id] != viewer:
                    RNS.log("presence bind: link %s -> user %s"
                            " via %s" % (_pretty_lid(link_id),
                             viewer[:12], path), RNS.LOG_NOTICE)
                ONLINE_LINK_SPOT[link_id] = time.time()
                ONLINE_LINKS[link_id] = viewer
        args = _json_args(data)
        if args is None:
            return _json_resp({"ok": 0, "error": "invalid JSON payload", "code": 400})
        try:
            resp = fn(viewer, args, link_id)
        except Exception as e:
            RNS.log(f"api v1 error {path}: {e}", RNS.LOG_ERROR)
            resp = {"ok": 0, "error": "internal error", "code": 500}
        return _json_resp(resp)
    return handler

# ---- stream internals -------------------------------------------------------------

def _emit_event(channel_id, kind, data, guild_wide=False):
    """Append an event to the rings that should carry it. A single global
    EVENT_SEQ keeps cursors ordered; each channel's deque is a window over
    that channel's events (plus, for guild-wide events only, a copy for every
    channel that currently has a subscriber — presence must reach everyone,
    while a channel's own events never leak into another channel's stream)."""
    global EVENT_SEQ
    with SUB_LOCK:
        subscribed = {s["channel"] for s in SUBSCRIPTIONS.values()}
    if guild_wide:
        targets = subscribed
    else:
        targets = {channel_id} if channel_id else set()
    if not targets:
        RNS.log("emit %s dropped: no targets (guild_wide=%s, ch=%s)"
                % (kind, guild_wide, channel_id), RNS.LOG_NOTICE)
        return  # nobody is streaming; presence history is served on demand
    with EVENT_COND:
        EVENT_SEQ += 1
        ev = {"seq": EVENT_SEQ, "kind": kind, "ts": now(), "data": data}
        for cid in targets:
            ring = EVENT_LOG.setdefault(cid, deque(maxlen=EVENT_LOG_MAX))
            ring.append((EVENT_SEQ, ev))
        EVENT_COND.notify_all()
    RNS.log("emit %s seq %d targets %d" % (kind, ev["seq"], len(targets)),
            RNS.LOG_DEBUG)
    # v0.28 push: hand each event to its subscribers directly. Runs after
    # the cond block releases -- the sender never holds the event lock.
    for cid in targets:
        try:
            _push_stream(cid)
        except Exception as e:
            RNS.log("stream push failed: %s" % e, RNS.LOG_ERROR)

def _push_stream(cid):
    """v0.28 push: deliver the subscribed channel's new events down the
    link the moment they exist, instead of holding them for the client's
    long-poll. RNS links are full duplex; RNS.Packet(link, bytes) sends a
    raw frame over an established link and the client's packet callback
    receives it. The poll endpoint stays for one-shot gap recovery.
    """
    with SUB_LOCK:
        subs = [(lid, s["cursor"], s.get("user_hash")) for lid, s in SUBSCRIPTIONS.items()
                if s["channel"] == cid]
    for lid, cursor, user_hash in subs:
        if not has_perm(user_hash, cid, PERMS["VIEW"]):
            # a revoked or never-granted VIEW must not keep a live push
            # flowing down the link (tay fork tier-1)
            _drop_subscription(lid)
            continue
        events, head, reset = _stream_collect(cid, cursor)
        # v0.31 ticket protocol: the push frame carries REFERENCES, never
        # bodies. The frame rides a raw RNS.Packet with the 500-byte link
        # MTU; a single serialized message row (say 400 chars of content,
        # or any message plus attachment metadata) crossed that line and
        # the push died with "packet size of X exceeds mtu of 500" -- the
        # receipt is in the operator console, twice. The event log and
        # the long-poll endpoint are untouched: they serve on the
        # request/resource path, which chunks. The ticket says "seq is
        # now N on this channel"; the client delta-fetches immediately.
        # Bounded by construction: k + cid + seq + reset + a typing
        # snapshot capped at eight identities always packs under MTU.
        # The ticket carries REFERENCES, never bodies -- a message row
        # blew the 500-byte link MTU. A sandbox_exec request is a
        # different animal: the client is PUSH-ONLY (its 45 s tick is a
        # zero-wait poll that only touches the subscription), so an event
        # that is not in the frame is never seen at all. The sandbox
        # request was therefore never delivered and the hub waited out
        # its full timeout -- the "it hangs" symptom. So the frame
        # carries the sandbox request itself, while it fits; the client
        # pulls it over the request path when it does not.
        sandbox_events = [ev for ev in events
                          if ev.get("kind") == "sandbox_exec"]
        frame = {"k": "stream", "channel": cid, "seq": head,
                 "reset": reset, "ticket": True,
                 "typing": _typing_snapshot(cid)[:8]}
        if sandbox_events:
            frame["events"] = sandbox_events
            pending = [str(ev.get("data", {}).get("req_id") or "")
                       for ev in sandbox_events]
            frame["sandbox"] = pending[0]
        out_cursor = cursor
        packed = msgpack.packb(frame, raw=False)
        if len(packed) > 480 and "events" in frame:
            # too big for the link MTU: keep the ticket, drop the bodies
            # and let the client pull the request over the request path
            # (which has no MTU ceiling)
            frame.pop("events", None)
            frame["sandbox"] = str(sandbox_events[0]
                                   .get("data", {}).get("req_id") or "")
            packed = msgpack.packb(frame, raw=False)
        sent = False
        for link in list(RNS.Transport.active_links):
            if link.link_id == lid and link.status == RNS.Link.ACTIVE:
                try:
                    RNS.Packet(link, packed).send()
                    sent = True
                except Exception as e:
                    RNS.log("stream push to link failed: %s" % e,
                            RNS.LOG_ERROR)
                break
        with SUB_LOCK:
            s = SUBSCRIPTIONS.get(lid)
            if s and s["channel"] == cid:
                if sent:
                    s["cursor"] = out_cursor   # mirror the poll's advance
                s["at"] = now()                # push keeps the sub alive

def _emit_presence_if_changed(before):
    """Emit a guild-wide presence event when the online set changed."""
    if set(online_users()) != before:
        _emit_event(None, "presence", {"users": _presence_payload()}, guild_wide=True)

def _purge_subs():
    """Drop subscriptions that have not been polled within SUB_TTL_S — the
    server-side stand-in for link teardown, which request handlers can't see."""
    cutoff = now() - SUB_TTL_S
    with SUB_LOCK:
        dead = [lid for lid, s in SUBSCRIPTIONS.items() if s["at"] < cutoff]
    for lid in dead:
        _drop_subscription(lid)

def _drop_subscription(link_id):
    """Remove one subscription by link id, including its per-user index.
    Lock owner: callers must not hold SUB_LOCK. (tay fork tier-1)"""
    with SUB_LOCK:
        sub = SUBSCRIPTIONS.pop(link_id, None)
        if sub:
            cur = SUB_BY_USER.get(sub["user_hash"])
            if cur and cur.get("link_id") == link_id:
                del SUB_BY_USER[sub["user_hash"]]
    return sub

def _stream_collect(cid, cursor):
    """(events after cursor, head seq, gap?) for one channel's ring.
    A gap means the ring rotated past the client's cursor: it must resync."""
    with EVENT_COND:
        head = EVENT_SEQ
        ring = EVENT_LOG.get(cid)
        if not ring:
            return [], head, cursor < head
        oldest = ring[0][0]
        if cursor < oldest - 1:
            return [], head, True
        return [ev for seq, ev in ring if seq > cursor], head, False

def _typing_snapshot(cid):
    cutoff = now()
    with TYPING_LOCK:
        return [{"user_hash": uh, "username": get_username(uh)}
                for uh, exp in TYPING.get(cid, {}).items() if exp >= cutoff]

def _active_channels_by_user():
    with SUB_LOCK:
        return {uh: s["channel"] for uh, s in SUB_BY_USER.items()
                if now() - s["at"] <= SUB_TTL_S}

def _presence_payload():
    """online_users() enriched with the channel each user is streaming."""
    active = _active_channels_by_user()
    return [dict(u, active_channel=active.get(u["user_hash"]))
            for u in sorted(online_users().values(),
                            key=lambda x: x["username"].lower())]

# ---- channels ---------------------------------------------------------------------

@api_route("/api/v1/channels/list")
@wrap_json_api
def api_v1_channels_list(viewer, data, link_id):
    chans = store.list_channels(db, db_lock)
    # VIEW permission: channels the viewer cannot read are absent entirely
    chans = [c for c in chans if has_perm(viewer, c["id"], PERMS["VIEW"])]
    for c in chans:
        if c["kind"] == "announce":
            # P8: the composer's truth rides the read the client already
            # fetches (the site-edit verdict shape)
            c["can_post"] = bool(_announce_post_ok(viewer, c["id"]))
        else:
            c["can_post"] = bool(has_perm(viewer, c["id"], PERMS["POST"]))
        last_id = _receipt_last_id(c["id"], viewer)
        c["unread"] = _unread_count(c["id"], last_id)
    return {"ok": 1, "channels": chans}

@api_route("/api/v1/channels/reorder")
@wrap_json_api
def api_v1_channels_reorder(viewer, data, link_id):
    """Persist the channel list order (drag result). {order: [cid, ...]} must
    list EVERY channel exactly once; the position column is rewritten in one
    transaction. Needs MANAGE_CHANNEL (guild-wide) — ADMIN carries it."""
    if not has_role_perm(viewer, PERMS["MANAGE_CHANNEL"]):
        return {"ok": 0, "error": "manage channel permission required", "code": 403}
    order = data.get("order")
    if not isinstance(order, list) or not order \
            or not all(isinstance(c, str) for c in order) \
            or len(set(order)) != len(order):
        return {"ok": 0, "error": "order must be a unique cid list", "code": 400}
    if not store.reorder_channels(db, db_lock, order):
        return {"ok": 0, "error": "order must cover every channel exactly once",
                "code": 400}
    # every subscriber sees the new order through their own channel's stream
    _audit(viewer, "channel.reorder", None, "channels=%d" % len(order))
    _emit_event(None, "channels_changed", {"order": order}, guild_wide=True)
    return {"ok": 1, "order": order}

def _create_channel_txn(viewer, name, kind, manifest=None):
    """Shared channel creation (API + slash command). Returns
    (cid, None) or (None, error)."""
    name = (name or "").strip()
    kind = (kind or "chat").strip().lower()
    if not re.match(r"^[a-zA-Z0-9_\-]{1,32}$", name):
        return None, "invalid channel name"
    if kind not in CHANNEL_KINDS:
        return None, "kind must be one of: " + ", ".join(CHANNEL_KINDS)
    if kind in ("site", "term") and not is_moderator(viewer):
        return None, "moderator required to create site/term channels"
    if manifest is not None and not isinstance(manifest, dict):
        return None, "manifest must be an object"
    manifest_json = json.dumps(manifest)[:4096] if manifest else "{}"
    cid = hexstr(RNS.Identity.full_hash(f"{GUILD_ID}:{name}".encode()))
    cid, err = store.create_channel(db, db_lock, cid, name, kind,
                                    manifest_json, now())
    if err:
        return None, err
    if kind == "site":
        # outside db_lock: the seed is a file write + handler registration
        _seed_default_site(cid)
    _audit(viewer, "channel.create", cid, "%s (%s)" % (name, kind))
    return cid, None

@api_route("/api/v1/channels/create")
@wrap_json_api
def api_v1_channels_create(viewer, data, link_id):
    cid, err = _create_channel_txn(viewer, data.get("name"), data.get("kind") or "chat",
                                   data.get("manifest"))
    if err:
        return {"ok": 0, "error": err,
                "code": 403 if "moderator" in err else (409 if "exists" in err else 400)}
    kind = (data.get("kind") or "chat").strip().lower()
    manifest = data.get("manifest")
    return {"ok": 1, "channel": {"id": cid, "name": (data.get("name") or "").strip(),
                                 "kind": kind if kind in CHANNEL_KINDS else "chat",
                                 "manifest": manifest or {}, "seq": 0}}

@api_route("/api/v1/channels/info")
@wrap_json_api
def api_v1_channels_info(viewer, data, link_id):
    cid = data.get("channel")
    r = store.channel_row(db, db_lock, cid)
    if not r:
        return {"ok": 0, "error": "unknown channel", "code": 404}
    seq = get_seq(cid)
    try:
        manifest = json.loads(r["manifest"] or "{}")
    except Exception:
        manifest = {}
    return {"ok": 1, "channel": {"id": r["id"], "name": r["name"], "kind": r["kind"],
                                 "manifest": manifest, "created": r["created"],
                                 "topic": r["topic"], "seq": seq}}

# ---- stream -----------------------------------------------------------------------

@api_route("/api/v1/applets/key")
@wrap_json_api
def api_applets_key(viewer, data, link_id):
    """The applet-grant PUBLIC verify key (asymmetric v2 signing).

    The handler MUST carry the wrap_json_api six-argument signature: RNS
    dispatches response generators on arity (Link.py calls only 5- or
    6-parameter handlers) and this endpoint once sat unwrapped with two
    parameters — never called, so no client could ever fetch the key and
    every applet showed 'unavailable' while every battery (which drives
    handlers directly) stayed green.

    Signing is Ed25519 now: the hub holds the private seed
    (server_config applet_signing_key) and never serves it; members hold
    only the public verify key, so possessing the client-side key cannot
    mint a grant. Any identified member may hold the public key — the
    grant scope (page+viewer), the registry filter and the user's own
    approval floor still bound what an applet may do."""
    return {"ok": 1, "key": applet_grants.public_key(
        applet_grants.ensure_secret(_cfg_get, _cfg_set))}

def _llm_sandbox_note(viewer, req_id, text, phase="log"):
    """Land one line of the CLIENT-side sandbox's output in the harness
    thread.

    The sandbox runs on the member's client, so its output has to come
    back over the wire to be visible at all. Without this a stuck run
    is silent: the model waits, the member waits, and nothing says
    whether the request ever reached the client. The line goes to the
    live draft (visible at once in the chat), to the shared state (so
    the turn's thread save keeps it) and to the durable transcript.
    """
    text = str(text or "").strip()
    if not text:
        return
    stamp = now()
    line = "[sandbox %s] %s" % (phase, text)
    with LLM_STATE_LOCK:
        state = LLM_STATE.get(viewer)
        if state is not None:
            state["draft"] += "\n" + line
            notes = state.setdefault("notes", [])
            notes.append({"role": "user", "content": line[:4000],
                          "ts": stamp})
    try:
        _llm_turn_persist(viewer, "tool", line[:20000], stamp)
    except Exception as e:
        RNS.log("sandbox note persist failed: %r" % (e,), RNS.LOG_DEBUG)
    RNS.log("sandbox %s (%s): %s" % (phase, req_id[:8], text[:200]),
            RNS.LOG_DEBUG)


@api_route("/api/v1/llm/sandbox_pull")
@wrap_json_api
def api_llm_sandbox_pull(viewer, data, link_id):
    """The client pulls a sandbox request that did not fit in the push
    frame. The push lane rides a 500-byte link MTU, so a request with a
    program in it cannot travel that way; the request path has no such
    ceiling. Only the member who issued the request may pull it."""
    req_id = str(data.get("req_id") or "")
    with LLM_SANDBOX_LOCK:
        entry = LLM_SANDBOX_REQS.get(req_id)
        if not entry or entry.get("viewer") != viewer:
            return {"ok": 0, "error": "unknown sandbox request", "code": 404}
        req = dict(entry.get("req") or {})
    return {"ok": 1, "request": req}


@api_route("/api/v1/llm/sandbox_progress")
@wrap_json_api
def api_llm_sandbox_progress(viewer, data, link_id):
    """The client streams the sandbox's output while it runs."""
    req_id = str(data.get("req_id") or "")
    text = str(data.get("text") or "")[:8000]
    phase = str(data.get("phase") or "log")[:16]
    with LLM_SANDBOX_LOCK:
        entry = LLM_SANDBOX_REQS.get(req_id)
        if not entry or entry.get("viewer") != viewer:
            return {"ok": 0, "error": "unknown sandbox request", "code": 404}
    _llm_sandbox_note(viewer, req_id, text, phase)
    return {"ok": 1}


@api_route("/api/v1/llm/sandbox_result")
@wrap_json_api
def api_llm_sandbox_result(viewer, data, link_id):
    """The client answers a sandbox_exec request. The sandbox is the
    CLIENT's; the hub only relays the answer back to the model."""
    req_id = str(data.get("req_id") or "")
    payload = data.get("result")
    if not isinstance(payload, dict):
        payload = data
    with LLM_SANDBOX_LOCK:
        entry = LLM_SANDBOX_REQS.get(req_id)
        if not entry or entry.get("viewer") != viewer:
            return {"ok": 0, "error": "unknown sandbox request", "code": 404}
        try:
            exit_code = int(payload.get("exit_code") or 0)
        except (TypeError, ValueError):
            exit_code = 0
        entry["result"] = {
            "ok": bool(payload.get("ok")),
            "stdout": str(payload.get("stdout") or "")[:65536],
            "stderr": str(payload.get("stderr") or "")[:65536],
            "exit_code": exit_code,
            "trapped": bool(payload.get("trapped")),
            "error": str(payload.get("error") or "")[:400],
            "files": (payload.get("files") or [])[:200],
            "client_version": str(payload.get("client_version") or "")[:32],
        }
        cver = entry["result"].get("client_version")
        if cver:
            with LLM_STATE_LOCK:
                LLM_CLIENT_VERS[viewer] = cver
        entry["event"].set()
    return {"ok": 1}


@api_route("/api/v1/stream/subscribe")
@wrap_json_api
def api_v1_stream_subscribe(viewer, data, link_id):
    cid = data.get("channel")
    chan = store.channel_row(db, db_lock, cid)
    if not chan:
        return {"ok": 0, "error": "unknown channel", "code": 404}
    if not has_perm(viewer, cid, PERMS["VIEW"]):
        return {"ok": 0, "error": "view permission required", "code": 403}
    _purge_subs()
    with EVENT_COND:
        head = EVENT_SEQ
    cursor = data.get("cursor")
    cursor = int(cursor) if isinstance(cursor, (int, float)) and cursor >= 0 else head
    # One subscription per link: this replaces whatever the link streamed before,
    # which is what makes "only the active channel flows" a server-side rule.
    with SUB_LOCK:
        old = SUBSCRIPTIONS.get(link_id)
        if old and old["user_hash"] == viewer:
            cur = SUB_BY_USER.get(viewer)
            if cur and cur.get("link_id") == link_id:
                del SUB_BY_USER[viewer]
        SUBSCRIPTIONS[link_id] = {"user_hash": viewer, "channel": cid,
                                  "cursor": cursor, "at": now()}
        SUB_BY_USER[viewer] = {"channel": cid, "link_id": link_id, "at": now()}
    return {"ok": 1, "channel": cid, "kind": chan["kind"],
            "seq": head, "cursor": cursor, "typing": _typing_snapshot(cid)}

@api_route("/api/v1/stream/poll")
@wrap_json_api
def api_v1_stream_poll(viewer, data, link_id):
    wait_s = data.get("timeout_s", STREAM_WAIT_S)
    try:
        wait_s = min(max(float(wait_s), 0.0), STREAM_WAIT_MAX)
    except (TypeError, ValueError):
        wait_s = STREAM_WAIT_S
    deadline = now() + wait_s
    while True:
        with SUB_LOCK:
            sub = SUBSCRIPTIONS.get(link_id)
        if not sub:
            return {"ok": 0, "error": "not subscribed", "code": 409}
        cid = sub["channel"]
        if sub["user_hash"] != viewer or not has_perm(viewer, cid, PERMS["VIEW"]):
            # identity swap on this link, or a permission revoke: the sub
            # must not outlive the VIEW grant (tay fork tier-1)
            _drop_subscription(link_id)
            return {"ok": 0, "error": "view permission required", "code": 403}
        cursor = sub["cursor"]
        pc = data.get("cursor")
        if isinstance(pc, (int, float)) and pc >= 0:
            cursor = int(pc)          # client override (reconnect/resync)
        events, head, reset = _stream_collect(cid, cursor)
        if events or reset or now() >= deadline:
            out_cursor = events[-1]["seq"] if events else (head if reset else cursor)
            with SUB_LOCK:
                s = SUBSCRIPTIONS.get(link_id)
                # don't clobber a newer subscription that raced us on this link
                if s and s["channel"] == cid:
                    s["cursor"] = out_cursor
                    s["at"] = now()
            if reset:
                return {"ok": 1, "channel": cid, "events": [], "cursor": head,
                        "seq": head, "reset": True}
            return {"ok": 1, "channel": cid, "events": events, "cursor": out_cursor,
                    "reset": False, "typing": _typing_snapshot(cid)}
        # Long-poll: sleep on the event condition in short slices so a
        # resubscribe from this link is honoured promptly.
        with EVENT_COND:
            EVENT_COND.wait(min(0.5, max(0.0, deadline - now())))

@api_route("/api/v1/stream/unsubscribe")
@wrap_json_api
def api_v1_stream_unsubscribe(viewer, data, link_id):
    with SUB_LOCK:
        sub = SUBSCRIPTIONS.pop(link_id, None)
        if sub:
            cur = SUB_BY_USER.get(sub["user_hash"])
            if cur and cur.get("link_id") == link_id:
                del SUB_BY_USER[sub["user_hash"]]
    return {"ok": 1}

# ---- voice rooms ------------------------------------------------------------------
#
# tay, 2026-11-23: the hub is the directory, never the relay. A voice room
# is a roster on the channel: who is in, each member's voice destination
# hash, mute flag, last refresh. Roster changes ride the event ring on the
# room's own channel (k:"voice_state"), so room members get pushed through
# the same path that carries chat. Audio frames link peer-to-peer between
# member voice destinations; this process never reads or forwards them.

VOICE_ROOMS = {}        # cid -> {viewer: {"dest": hex, "muted": bool, "at": ts}}
VOICE_ROOMS_LOCK = threading.RLock()
VOICE_ROOMS_SWEEP_S = 900.0   # no refreshes for this long -> dropped from rooms
VOICE_RNS_STALE_GRACE_S = 12.0  # STALE link still fed traffic -> stay live


def _voice_leave_all(viewer):
    """Remove a viewer from every room. Returns the touched channel ids."""
    touched = []
    with VOICE_ROOMS_LOCK:
        for cid, members in list(VOICE_ROOMS.items()):
            if viewer in members:
                members.pop(viewer, None)
                touched.append(cid)
                if not members:
                    del VOICE_ROOMS[cid]
    return touched


TRACK_KINDS = ("cam", "scr")


def _validated_tracks(tracks):
    """Optional video tracks on a voice join (plan_videochat.md): each
    of {"cam", "scr"} carries a track destination hash, an fps cap and
    frame bounds. Returns a clean dict, or None when nothing was asked.
    Unknown kinds or shapes raise ValueError -- a typo must fail
    loudly, not ride the roster."""
    if tracks in (None, "", {}):
        return None
    if not isinstance(tracks, dict):
        raise ValueError("tracks must be an object")
    out = {}
    for kind, t in tracks.items():
        if kind not in TRACK_KINDS or not isinstance(t, dict):
            raise ValueError("bad track kind %r" % (kind,))
        dest = t.get("dest")
        if not isinstance(dest, str) or len(dest) < 10 or len(dest) > 64:
            raise ValueError("bad track dest")
        try:
            fps = int(t.get("fps"))
            w = int(t.get("w"))
            h = int(t.get("h"))
        except (TypeError, ValueError):
            raise ValueError("bad track numbers")
        if not (1 <= fps <= 15) or not (16 <= w <= 1280) \
                or not (16 <= h <= 720):
            raise ValueError("track out of range")
        out[kind] = {"dest": dest, "fps": fps, "w": w, "h": h}
    return out or None


def _voice_room_roster(cid):
    with VOICE_ROOMS_LOCK:
        members = VOICE_ROOMS.get(cid, {})
        rows = []
        for v, m in members.items():
            row = {"viewer": v, "dest": m["dest"], "muted": m["muted"],
                   "at": m["at"]}
            if m.get("tracks"):
                row["tracks"] = m["tracks"]
            rows.append(row)
        return rows


def _voice_emit_roster(cid, reason="change"):
    RNS.log("voice roster %s: %s" % (cid[:8], reason), RNS.LOG_NOTICE)
    _emit_event(cid, "voice_state", {
        "channel": cid, "reason": reason,
        "members": _voice_room_roster(cid)}, guild_wide=False)


def _sweep_voice_rooms():
    cutoff = now() - VOICE_ROOMS_SWEEP_S
    touched = []
    with VOICE_ROOMS_LOCK:
        for cid, members in list(VOICE_ROOMS.items()):
            for v in [v for v, m in members.items() if m["at"] < cutoff]:
                members.pop(v, None)
                touched.append(cid)
            if cid in VOICE_ROOMS and not VOICE_ROOMS[cid]:
                del VOICE_ROOMS[cid]
    for cid in sorted(set(touched)):
        _voice_emit_roster(cid, "sweep")


@api_route("/api/v1/voice/join")
@wrap_json_api
def api_v1_voice_join(viewer, data, link_id):
    cid = data.get("channel")
    dest = data.get("dest") or ""
    muted = data.get("muted") or False
    chan = store.channel_row(db, db_lock, cid)
    if not chan:
        return {"ok": 0, "error": "unknown channel", "code": 404}
    if chan["kind"] != "voice":
        return {"ok": 0, "error": "channel is not a voice channel", "code": 400}
    if not dest or len(dest) < 10:
        # The roster hands out peer link targets; an empty one is useless.
        return {"ok": 0, "error": "dest required", "code": 400}
    try:
        tracks = _validated_tracks(data.get("tracks"))
    except ValueError as e:
        return {"ok": 0, "error": "bad tracks: %s" % e, "code": 400}
    if not has_perm(viewer, cid, PERMS["VIEW"]):
        return {"ok": 0, "error": "view permission required", "code": 403}
    _sweep_voice_rooms()
    touched = _voice_leave_all(viewer)
    for t in sorted(set(touched) - {cid}):
        RNS.log("voice join %s drops old room %s" % (viewer[:8], t[:8]),
                RNS.LOG_NOTICE)
    with VOICE_ROOMS_LOCK:
        entry = {"dest": dest, "muted": muted, "at": now()}
        if tracks:
            entry["tracks"] = tracks
        VOICE_ROOMS.setdefault(cid, {})[viewer] = entry
    for t in sorted(set(touched) - {cid}):
        _voice_emit_roster(t, "left")
    _voice_emit_roster(cid, "joined")
    return {"ok": 1, "channel": cid, "members": _voice_room_roster(cid)}


@api_route("/api/v1/voice/leave")
@wrap_json_api
def api_v1_voice_leave(viewer, data, link_id):
    touched = _voice_leave_all(viewer)
    for t in sorted(set(touched)):
        _voice_emit_roster(t, "left")
    return {"ok": 1, "left": sorted(set(touched))}


@api_route("/api/v1/voice/stop")
@wrap_json_api
def api_v1_voice_stop(viewer, data, link_id):
    """Moderator stop-stream (plan_videochat.md M4): the leave-room
    force. Rides the existing moderator powers (is_moderator); the
    roster push drops the member and every peer's engine tears their
    media links down — existing behavior, no new client machinery."""
    if not is_moderator(viewer):
        return {"ok": 0, "error": "moderator required", "code": 403}
    cid = data.get("channel")
    target = data.get("viewer") or ""
    chan = store.channel_row(db, db_lock, cid)
    if not chan:
        return {"ok": 0, "error": "unknown channel", "code": 404}
    if chan["kind"] != "voice":
        return {"ok": 0, "error": "channel is not a voice channel",
                "code": 400}
    with VOICE_ROOMS_LOCK:
        room = VOICE_ROOMS.get(cid) or {}
        if target not in room:
            return {"ok": 0, "error": "not in room", "code": 404}
        room.pop(target, None)
        if not room:
            VOICE_ROOMS.pop(cid, None)
    _voice_emit_roster(cid, "mod-stop")
    _audit(viewer, "mod.stop_stream", target, "channel=%s" % cid)
    return {"ok": 1, "channel": cid, "stopped": target}


@api_route("/api/v1/voice/rooms")
@wrap_json_api
def api_v1_voice_rooms(viewer, data, link_id):
    """Rail counts: one voice channel id per room, with member rosters."""
    _sweep_voice_rooms()
    with VOICE_ROOMS_LOCK:
        rooms = {cid: {"members": [m for m in [
            dict({"viewer": v}, **mm) for v, mm in members.items()]]}
            for cid, members in list(VOICE_ROOMS.items())}
    return {"ok": 1, "rooms": rooms}


def _push_voice(cid, sender_viewer, body):
    """Relay one speaker's voice frame to the room's other subscriber
    links. The engine's direct lane is peer-to-peer over RNS links; this
    fallback exists for probe-failed pairs that could never establish
    one. The frame is raw on the link (k="voice") because metadata
    events carry references, never bodies; voice is audio bytes by
    design and must not enter the event ring."""
    with VOICE_ROOMS_LOCK:
        sender_dest = ((VOICE_ROOMS.get(cid) or {})
                       .get(sender_viewer) or {}).get("dest")
    return _push_room_frame(cid, sender_viewer, sender_dest, "voice", body)


def _push_video(cid, sender_viewer, track, body):
    """One video chunk of a member's track to the room's other
    subscriber links — the _push_voice twin. The sender's track
    destination (not the voice dest) tags the frame, so the receiving
    engine keys its reassembler per (sender track dest, kind)."""
    with VOICE_ROOMS_LOCK:
        member = (VOICE_ROOMS.get(cid) or {}).get(sender_viewer)
        tdest = ((member or {}).get("tracks") or {}).get(track) or {}
        sender_dest = tdest.get("dest")
    return _push_room_frame(cid, sender_viewer, sender_dest, "video", body)


def _push_room_frame(cid, sender_viewer, sender_dest, ktag, body):
    """Shared fan-out for the voice and video relay lanes: resolve the
    room's other subscribers, gate each on VIEW, find their active link
    (or a freshly-identified one under the traffic grace), and transmit
    one raw msgpack frame tagged with the SENDER's destination hash."""
    with VOICE_ROOMS_LOCK:
        room = VOICE_ROOMS.get(cid) or {}
        targets = [v for v in room if v != sender_viewer]
    if not sender_dest or not targets:
        RNS.log("%s relay %s: empty (sender=%s room=%s targets=%s)"
                % (ktag, cid[:8], sender_viewer, sorted(room), targets),
                RNS.LOG_NOTICE)
        return 0
    frame = msgpack.packb({"k": ktag, "dest": sender_dest, "body": body})
    with SUB_LOCK:
        subs = [(lid, s["user_hash"])
                for lid, s in SUBSCRIPTIONS.items()
                if s["channel"] == cid and s["user_hash"] in targets]
    sent = 0
    seen_lids = set()
    for lid, uhash in subs:
        if not has_perm(uhash, cid, PERMS["VIEW"]):
            continue
        match = None
        for link in list(RNS.Transport.active_links):
            if link.link_id == lid and link.status == RNS.Link.ACTIVE:
                match = link
                break
        if match is None:
            # Same traffic grace as presence: a link the dispatcher
            # identified moments ago is deliverable even if its RNS
            # status snapshot reads STALE between the client's polls.
            with ONLINE_LINKS_LOCK:
                spot = ONLINE_LINK_SPOT.get(lid, 0.0)
            if time.time() - spot < VOICE_RNS_STALE_GRACE_S:
                for link in list(RNS.Transport.active_links):
                    if link.link_id == lid:
                        match = link
                        break
        if match is None:
            if lid not in seen_lids:
                seen_lids.add(lid)
                RNS.log("%s relay %s: sub %s/%s has NO active link"
                        % (ktag, cid[:8], uhash[:8], lid[:8]), RNS.LOG_NOTICE)
            continue
        if lid not in seen_lids:
            seen_lids.add(lid)
            itab = []
            for i in RNS.Transport.interfaces:
                itab.append("%s%s/%d" % (type(i).__name__,
                                         "/OUT" if getattr(i, "OUT", False)
                                         else "",
                                         len(getattr(i, "spawned_interfaces",
                                                     []) or [])))
            att = getattr(match, "attached_interface", None)
            att_is_spawned = any(
                att is s
                for i in RNS.Transport.interfaces
                for s in (getattr(i, "spawned_interfaces", None) or []))
            attin = any(att is i for i in RNS.Transport.interfaces)
            inpt = match.link_id in RNS.Transport.path_table
            RNS.log("%s relay %s: sub %s lid %s active -> send attin=%s"
                    " att_is_spawned=%s att_online=%s inpath=%s"
                    " active_links=%d itab=%s"
                    % (ktag, cid[:8], uhash[:8], lid[:8], attin,
                       att_is_spawned,
                       getattr(att, "online", "n/a"), inpt,
                       len(RNS.Transport.active_links), itab), RNS.LOG_NOTICE)
        try:
            iface = match.attached_interface
            if iface is None:
                RNS.log("%s relay %s: link %s has no attached iface"
                        % (ktag, cid[:8], lid[:8]), RNS.LOG_ERROR)
                continue
            pkt = RNS.Packet(match, frame)
            pkt.pack()
            RNS.Transport.transmit(iface, pkt.raw)
            sent += 1
        except Exception as e:
            RNS.log("%s relay to link failed: %s" % (ktag, e), RNS.LOG_ERROR)
    RNS.log("%s relay %s: room=%s subs=%d active=%d sent=%d"
            % (ktag, cid[:8], sorted(room), len(subs),
               len(RNS.Transport.active_links), sent), RNS.LOG_NOTICE)
    return sent


@api_route("/api/v1/voice/publish")
@wrap_json_api
def api_v1_voice_publish(viewer, data, link_id):
    """One speaker tick of relayed voice. Body is the speaker's own
    direct-form packet: two bytes of sequence, then a codec packet."""
    if not rate_ok(viewer, "_voice_pub", 900, 60):
        return {"ok": 0, "error": "rate limited", "code": 429}
    cid = data.get("channel")
    try:
        body = base64.b64decode(data.get("body") or "")
    except ValueError:
        return {"ok": 0, "error": "bad body", "code": 400}
    if not body or len(body) < 2:
        return {"ok": 0, "error": "empty body", "code": 400}
    with VOICE_ROOMS_LOCK:
        member = (VOICE_ROOMS.get(cid) or {}).get(viewer)
    if member is None:
        return {"ok": 0, "error": "not in room", "code": 404}
    n = _push_voice(cid, viewer, body)
    RNS.log("voice relay %s: %d links (%d bytes)"
            % (cid[:8], n, len(body)), RNS.LOG_DEBUG)
    return {"ok": 1, "sent": n}


VIDEO_CHUNK_MAX = 512          # a relay-lane wire packet (400 B payload + header)
VIDEO_FRAME_CHUNKS_MAX = 255   # the wire's chunk_cnt ceiling


VIDEO_FRAME_PARTS_MAX = 32
VIDEO_FRAME_ID_MAX = 64


@api_route("/api/v1/video/publish")
@wrap_json_api
def api_v1_video_publish(viewer, data, link_id):
    """One publisher tick of relayed video (plan_videochat.md): body is
    b64 msgpack of a LIST of wire packets — one frame's chunks, chunked
    for the 400-byte relay lane. The room and the sender's track
    destination resolve from the roster, never the payload; the hub
    fans each chunk out as a k:"video" raw push frame tagged with the
    sender's track dest. Rate gate is per FRAME (10 fps x small rooms
    sits far under it), not per chunk."""
    if not rate_ok(viewer, "_video_pub", 3600, 60):
        return {"ok": 0, "error": "rate limited", "code": 429}
    cid = data.get("channel")
    track = data.get("track")
    if track not in TRACK_KINDS:
        return {"ok": 0, "error": "bad track", "code": 400}
    try:
        blob = base64.b64decode(data.get("body") or "")
        chunks = msgpack.unpackb(blob, raw=False)
    except Exception:
        return {"ok": 0, "error": "bad body", "code": 400}
    # A frame too big for one request rides several (plan_videochat.md
    # §7): the parts are optional, and each part's body must still fit
    # the request MDU. The hub forwards the chunks as before -- every
    # chunk is self-describing, so the receiver's reassembler is
    # unchanged.
    frame_id = (data.get("frame_id") or "").strip()[:VIDEO_FRAME_ID_MAX]
    part = data.get("part")
    parts = data.get("parts")
    if frame_id or part is not None or parts is not None:
        if not frame_id or not isinstance(part, int) or \
                not isinstance(parts, int):
            return {"ok": 0, "error": "bad frame part", "code": 400}
        if parts < 1 or parts > VIDEO_FRAME_PARTS_MAX:
            return {"ok": 0, "error": "too many parts", "code": 400}
        if not (0 <= part < parts):
            return {"ok": 0, "error": "bad part index", "code": 400}
    if not isinstance(chunks, list) or not (1 <= len(chunks)
                                            <= VIDEO_FRAME_CHUNKS_MAX):
        return {"ok": 0, "error": "bad chunk list", "code": 400}
    for c in chunks:
        if not isinstance(c, (bytes, bytearray)) or \
                not (18 <= len(c) <= VIDEO_CHUNK_MAX):
            return {"ok": 0, "error": "bad chunk size", "code": 400}
    with VOICE_ROOMS_LOCK:
        member = (VOICE_ROOMS.get(cid) or {}).get(viewer)
    if member is None:
        return {"ok": 0, "error": "not in room", "code": 404}
    if not (member.get("tracks") or {}).get(track):
        return {"ok": 0, "error": "track not announced", "code": 400}
    sent = 0
    for c in chunks:
        sent += _push_video(cid, viewer, track, bytes(c))
    RNS.log("video relay %s: %s track %s -> %d links (%d chunks)"
            % (cid[:8], viewer[:8], track, sent, len(chunks)), RNS.LOG_DEBUG)
    return {"ok": 1, "sent": sent}


# ---- review records (plan_governance.md M1) -------------------------------
# A review case is a private, hash-chained record — not a chat message.
# MODERATION.md §5: cases carry evidence, independent assessments,
# participant counterstatements, and preserve dissent. §5.5: a case is
# confidential to its parties and the moderators.

REVIEW_MAX_TITLE = 120
REVIEW_MAX_SUMMARY = 2000
REVIEW_MAX_BODY = 4000
REVIEW_MAX_RATIONALE = 2000
REVIEW_MAX_OPEN_CASES = 64
REVIEW_EVENTS_RETURN = 256
_REVIEW_HASH_RE = re.compile(r"^[0-9a-f]{32}$")


def _review_case_row(case_id):
    return store.review_case_row(db, db_lock, case_id)


def _review_is_party(viewer, row):
    """The opener, the subject, an assessor and the moderators may read a
    case. Nobody else can — an allegation is not public by default."""
    if viewer is None or row is None:
        return False
    if viewer == row["opened_by"] or viewer == row["subject_hash"]:
        return True
    if is_moderator(viewer):
        return True
    for a in store.review_case_assessments(db, db_lock, row["case_id"]):
        if a["reviewer"] == viewer:
            return True
    return False


def _review_event(case_id, etype, actor, payload):
    """Append one chain event; returns its digest (or "" if the chain is
    full). The caller records the projection row."""
    ev = store.review_case_append_event(db, db_lock, case_id, etype, actor,
                                        json.dumps(payload, sort_keys=True))
    return ev[1] if ev else ""


# ---- charters (plan_governance.md M3) ---------------------------------------
# The charter is the community's published governance document: a chain of
# versions plus the explicit set of members who accepted each version
# (MODERATION.md §3.2). Publishing it confers NOTHING — the text is a
# document; only a code path grants a capability (MODERATION.md §15).

CHARTER_MAX_TITLE = 120
CHARTER_MAX_TEXT = 20000
CHARTER_MAX_SUMMARY = 500


def _charter_admin(viewer):
    """Charter publication and amendment are community-level acts: they
    need ADMIN. Acceptance is open to every member. Delegated
    stewardship arrives with M4's delegation certificates."""
    return has_role_perm(viewer, PERMS["ADMIN"])


def _charter_payload_text(payload):
    try:
        data = json.loads(payload)
    except Exception:
        return ""
    return data.get("text") if isinstance(data, dict) else ""


# ---- delegations and stewardship (plan_governance.md M4) -------------------
# A delegation certificate is explicit: the delegator, the delegate, the
# scope, the permission bits and an expiry. It confers nothing beyond
# what the delegator holds, it is visible to both parties, and it stops
# conferring the moment it is revoked, lapses, or the delegator loses
# the underlying authority (MODERATION.md §4.3, §15).

DELEGATION_MAX_EXPIRY_S = 90 * 24 * 3600
DELEGATION_PERM_NAMES = ("VIEW", "POST", "MANAGE_MESSAGES",
                         "MANAGE_CHANNEL", "MANAGE_ROLES", "ADMIN",
                         "SITE_EDIT")


def _delegation_bits(names):
    """(bits, error): the permission names a certificate may carry."""
    if not isinstance(names, list) or not names:
        return (0, "permissions required")
    bits = 0
    for name in names:
        key = str(name).strip().upper()
        if key not in PERMS:
            return (0, "unknown permission: %s" % key[:24])
        bits |= PERMS[key]
    return (bits, None)


# ---- the community signing key (plan_governance.md M5) ----------------------
# The community's key signs the community's records. It is separate from
# every participant's identity key, it is rotated and revoked through a
# signed transition chain, and a retired key's public key is kept so
# what it signed stays verifiable (SECURITY.md §13).


def _community_key_path():
    return os.path.join(STORAGE or ".", "community_key.bin")


def _community_private():
    """The active key's private half, or None. It lives in the guild's
    storage with 0600 — the same trust boundary as the hub's own RNS
    identity file."""
    try:
        with open(_community_key_path(), "rb") as fh:
            return fh.read()
    except OSError:
        return None


def _community_private_store(priv):
    path = _community_key_path()
    with open(path, "wb") as fh:
        fh.write(priv)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _community_key_ensure(viewer):
    """(key_id, private_bytes): the community's active key, creating the
    first one (self-signed genesis) if the community has none."""
    row = store.community_key_active(db, db_lock)
    priv = _community_private()
    if row is not None:
        return (row["key_id"], priv)
    priv, pub = governance_keys.generate_keypair()
    key_id = governance_keys.new_key_id()
    store.community_key_insert(db, db_lock, key_id, pub.hex(), viewer,
                               "initial community key")
    _community_private_store(priv)
    payload = json.dumps(
        {"key_id": key_id, "public_key": pub.hex()}, sort_keys=True)
    _community_key_transition("key.generated", viewer, payload, priv, key_id)
    return (key_id, priv)


def _community_key_transition(etype, actor, payload, signer_priv, signer_key):
    """Sign and append one transition event to the community's key chain."""
    seq, prev, ts = store.key_transition_prepare(db, db_lock, GUILD_ID)
    data = governance_keys.canonical_event_bytes(GUILD_ID, seq, ts, etype,
                                                 actor, payload, prev)
    signature = governance_keys.sign(signer_priv, data)
    store.key_transition_append(db, db_lock, GUILD_ID, seq, ts, prev, etype,
                                actor, payload, signature.hex(), signer_key)
    return seq


def _community_sign_payload(payload):
    """Sign a record's payload with the community's active key.
    Returns (signature_hex, signer_key_id) — empty when the community has
    no usable key (the record is then published unsigned, and says so)."""
    key_id, priv = _community_key_ensure("system")
    if key_id is None or priv is None:
        return ("", "")
    signature = governance_keys.sign(priv, payload.encode("utf-8"))
    return (signature.hex(), key_id)


def _community_sign_document(document):
    """Sign a published document with the community's active key. Returns
    (signer_key_id, public_key_hex, signature_hex) or (None, None, None)
    when the community has no usable key."""
    key_id, priv = _community_key_ensure("system")
    if key_id is None or priv is None:
        return (None, None, None)
    row = store.community_key_row(db, db_lock, key_id)
    if row is None:
        return (None, None, None)
    signature = governance_keys.sign(
        priv, governance_keys.canonical_document_bytes(document))
    return (key_id, row["public_key"], signature.hex())


@api_route("/api/v1/governance/key/status")
@wrap_json_api
def api_v1_governance_key_status(viewer, data, link_id):
    """The community's key state: the active key, every key it has had,
    and the signed transition chain with its verification verdict."""
    if not viewer:
        return {"ok": 0, "error": "authentication required", "code": 401}
    # the community has a key from the start: create the genesis one if
    # this community has never had a key
    _community_key_ensure("system")
    active = store.community_key_active(db, db_lock)
    rows = store.key_transitions(db, db_lock, GUILD_ID)
    ok, broken = store.key_transition_verify(db, db_lock, GUILD_ID)
    all_keys = [dict(r) for r in _community_keys_all()]
    return {
        "ok": 1,
        "community": GUILD_ID,
        "active_key": active["key_id"] if active is not None else None,
        "active_public_key": active["public_key"] if active is not None else None,
        "keys": all_keys,
        "transitions": [{"seq": t["seq"], "ts": t["ts"], "type": t["type"],
                         "actor": t["actor"], "payload": t["payload"],
                         "hash": t["event_hash"], "signer_key": t["signer_key"],
                         "signed": bool(t["signature"])} for t in rows],
        "chain_ok": 1 if ok else 0,
        "chain_broken_at": broken,
    }


def _community_keys_all():
    """Every key the community has had, with its state."""
    with db_lock:
        return db.execute(
            "SELECT key_id, public_key, state, created_at, created_by,"
            " state_changed_at, note FROM community_keys"
            " ORDER BY created_at").fetchall()


@api_route("/api/v1/governance/key/rotate")
@wrap_json_api
def api_v1_governance_key_rotate(viewer, data, link_id):
    """Rotate the community's key.

    The OLD key signs the retirement and the activation of the new key,
    so the transition chain proves the succession; the old key's public
    key is kept, so what it signed stays verifiable (SECURITY.md §13:
    historical verification is preserved where possible)."""
    if not viewer:
        return {"ok": 0, "error": "authentication required", "code": 401}
    if not has_role_perm(viewer, PERMS["ADMIN"]):
        return {"ok": 0, "error": "admin required", "code": 403}
    if not rate_ok(viewer, "_key_rotate", 5, 60):
        return {"ok": 0, "error": "rate limited", "code": 429}
    old = store.community_key_active(db, db_lock)
    old_priv = _community_private()
    if old is not None and old_priv is None:
        return {"ok": 0, "error": "the active key's private half is gone",
                "code": 409}
    priv, pub = governance_keys.generate_keypair()
    new_id = governance_keys.new_key_id()
    note = (data.get("note") or "").strip()[:200]
    store.community_key_insert(db, db_lock, new_id, pub.hex(), viewer,
                               note or "rotated in")
    payload = json.dumps({"key_id": new_id, "public_key": pub.hex(),
                          "note": note}, sort_keys=True)
    if old is None:
        _community_key_transition("key.generated", viewer, payload, priv,
                                  new_id)
    else:
        retire = json.dumps({"key_id": old["key_id"], "new_key": new_id},
                            sort_keys=True)
        _community_key_transition("key.retired", viewer, retire, old_priv,
                                  old["key_id"])
        _community_key_transition("key.activated", viewer, payload, old_priv,
                                  old["key_id"])
        store.community_key_set_state(db, db_lock, old["key_id"],
                                      store.KEY_STATE_RETIRED,
                                      "rotated out")
    _community_private_store(priv)
    _audit(viewer, "governance.key.rotate", new_id,
           "previous=%s" % (old["key_id"] if old is not None else "-"))
    return {"ok": 1, "key_id": new_id, "public_key": pub.hex(),
            "previous_key": old["key_id"] if old is not None else None}


@api_route("/api/v1/governance/key/revoke")
@wrap_json_api
def api_v1_governance_key_revoke(viewer, data, link_id):
    """Revoke a key — a compromised or retired one. The revocation is a
    signed transition event, so the history shows when and why a key
    stopped being trusted. The ACTIVE key cannot be revoked: rotate
    first, then revoke the old one."""
    if not viewer:
        return {"ok": 0, "error": "authentication required", "code": 401}
    if not has_role_perm(viewer, PERMS["ADMIN"]):
        return {"ok": 0, "error": "admin required", "code": 403}
    if not rate_ok(viewer, "_key_revoke", 10, 60):
        return {"ok": 0, "error": "rate limited", "code": 429}
    key_id = (data.get("key_id") or "").strip().lower()
    row = store.community_key_row(db, db_lock, key_id)
    if row is None:
        return {"ok": 0, "error": "no such key", "code": 404}
    active = store.community_key_active(db, db_lock)
    if active is not None and active["key_id"] == key_id:
        return {"ok": 0, "error": "rotate first: the active key cannot be"
                " revoked in place", "code": 409}
    reason = (data.get("reason") or "").strip()[:200]
    active_priv = _community_private()
    if active is None or active_priv is None:
        return {"ok": 0, "error": "no usable active key to sign with",
                "code": 409}
    payload = json.dumps({"key_id": key_id, "reason": reason}, sort_keys=True)
    _community_key_transition("key.revoked", viewer, payload, active_priv,
                              active["key_id"])
    store.community_key_set_state(db, db_lock, key_id,
                                  store.KEY_STATE_REVOKED, reason or "revoked")
    _audit(viewer, "governance.key.revoke", key_id, "reason=%s" % reason[:60])
    return {"ok": 1, "key_id": key_id}


@api_route("/api/v1/delegation/issue")
@wrap_json_api
def api_v1_delegation_issue(viewer, data, link_id):
    """Issue a delegation certificate.

    The delegator must hold every bit they delegate — a certificate can
    never grant more than the delegating identity controls
    (MODERATION.md §15). The certificate is visible to the delegate."""
    if not viewer:
        return {"ok": 0, "error": "authentication required", "code": 401}
    delegate = (data.get("delegate") or "").strip().lower()
    if not re.match(r"^[0-9a-f]{32}$", delegate):
        return {"ok": 0, "error": "delegate must be a 32-hex hash",
                "code": 400}
    if delegate == viewer:
        return {"ok": 0, "error": "cannot delegate to yourself", "code": 400}
    scope = (data.get("scope") or store.DELEGATION_SCOPE_ALL).strip()
    if scope != store.DELEGATION_SCOPE_ALL:
        if not re.match(r"^[0-9a-f]{32}$", scope):
            return {"ok": 0, "error": "scope must be '*' or a channel id",
                    "code": 400}
    bits, err = _delegation_bits(data.get("permissions"))
    if err:
        return {"ok": 0, "error": err, "code": 400}
    for name, bit in PERMS.items():
        if (bits & bit) and not has_role_perm(viewer, bit):
            return {"ok": 0, "error": "you do not hold %s" % name,
                    "code": 403}
    try:
        expires_in = int(data.get("expires_in") or 0)
    except (TypeError, ValueError):
        return {"ok": 0, "error": "bad expiry", "code": 400}
    if expires_in < 0 or expires_in > DELEGATION_MAX_EXPIRY_S:
        return {"ok": 0, "error": "bad expiry", "code": 400}
    expires_at = (now() + expires_in) if expires_in else 0
    note = (data.get("note") or "").strip()[:200]
    # the budget is charged only for work that is actually done: a
    # malformed request costs the identity nothing
    refusal = _budget_spend(viewer, "delegation", 2)
    if refusal is not None:
        return refusal
    cert_id = secrets.token_hex(16)
    issued = store.delegation_issue(db, db_lock, cert_id, viewer, delegate,
                                    scope, bits, expires_at, note)
    if issued is None:
        return {"ok": 0, "error": "could not issue", "code": 409}
    _audit(viewer, "delegation.issue", cert_id,
           "delegate=%s scope=%s bits=%d" % (delegate[:12], scope, bits))
    return {"ok": 1, "cert_id": cert_id, "delegate": delegate, "scope": scope,
            "bits": bits, "expires_at": expires_at,
            "permissions": [n for n in PERMS if bits & PERMS[n]]}


@api_route("/api/v1/delegation/revoke")
@wrap_json_api
def api_v1_delegation_revoke(viewer, data, link_id):
    """Revoke a certificate. The delegator, an admin, or the delegate
    themselves (renouncing) may do it. The capability stops at once."""
    if not viewer:
        return {"ok": 0, "error": "authentication required", "code": 401}
    cert_id = (data.get("cert_id") or "").strip().lower()
    row = store.delegation_row(db, db_lock, cert_id)
    if row is None:
        return {"ok": 0, "error": "no such certificate", "code": 404}
    is_party = viewer == row["delegator"] or viewer == row["delegate"]
    if not is_party and not has_role_perm(viewer, PERMS["ADMIN"]):
        return {"ok": 0, "error": "not your certificate", "code": 403}
    if row["state"] != "active":
        return {"ok": 0, "error": "certificate is not active", "code": 409}
    reason = (data.get("reason") or "").strip()[:200]
    revoked = store.delegation_revoke(db, db_lock, cert_id, viewer, reason)
    if revoked is None:
        return {"ok": 0, "error": "could not revoke", "code": 409}
    _audit(viewer, "delegation.revoke", cert_id,
           "delegate=%s reason=%s" % (row["delegate"][:12], reason[:40]))
    return {"ok": 1, "cert_id": cert_id}


@api_route("/api/v1/delegation/list")
@wrap_json_api
def api_v1_delegation_list(viewer, data, link_id):
    """The certificates the viewer is party to — the ones they issued and
    the ones issued to them — with each certificate's live state."""
    if not viewer:
        return {"ok": 0, "error": "authentication required", "code": 401}
    rows = store.delegation_list(db, db_lock, viewer, 64)
    out = []
    for r in rows:
        active, row = store.delegation_active(db, db_lock, r["cert_id"])
        ok, broken = store.delegation_verify(db, db_lock, r["cert_id"])
        out.append({"cert_id": r["cert_id"], "delegator": r["delegator"],
                    "delegate": r["delegate"], "scope": r["scope"],
                    "bits": r["bits"],
                    "permissions": [n for n in PERMS if r["bits"] & PERMS[n]],
                    "issued_at": r["issued_at"], "expires_at": r["expires_at"],
                    "state": r["state"], "active": 1 if active else 0,
                    "revoked_at": r["revoked_at"], "revoked_by": r["revoked_by"],
                    "note": r["note"], "chain_ok": 1 if ok else 0,
                    "chain_broken_at": broken})
    return {"ok": 1, "delegations": out}


@api_route("/api/v1/stewardship/declare")
@wrap_json_api
def api_v1_stewardship_declare(viewer, data, link_id):
    """Declare stewardship of a scope. Stewardship is declared, not
    assumed (MODERATION.md §4.1) — and declaring it grants nothing."""
    if not viewer:
        return {"ok": 0, "error": "authentication required", "code": 401}
    if not rate_ok(viewer, "_stewardship", 30, 60):
        return {"ok": 0, "error": "rate limited", "code": 429}
    scope = (data.get("scope") or "").strip()[:64]
    if not scope:
        return {"ok": 0, "error": "scope required", "code": 400}
    note = (data.get("note") or "").strip()[:200]
    store.steward_declare(db, db_lock, viewer, scope, viewer, note)
    _audit(viewer, "stewardship.declare", viewer, "scope=%s" % scope[:40])
    return {"ok": 1, "steward_id": viewer, "scope": scope}


@api_route("/api/v1/stewardship/revoke")
@wrap_json_api
def api_v1_stewardship_revoke(viewer, data, link_id):
    """Withdraw a stewardship declaration — by the steward, or by an
    admin."""
    if not viewer:
        return {"ok": 0, "error": "authentication required", "code": 401}
    steward_id = (data.get("steward_id") or "").strip().lower()
    if not re.match(r"^[0-9a-f]{32}$", steward_id):
        return {"ok": 0, "error": "steward_id must be a 32-hex hash",
                "code": 400}
    row = store.steward_row(db, db_lock, steward_id)
    if row is None:
        return {"ok": 0, "error": "no such declaration", "code": 404}
    if viewer != steward_id and not has_role_perm(viewer, PERMS["ADMIN"]):
        return {"ok": 0, "error": "not your declaration", "code": 403}
    store.steward_revoke(db, db_lock, steward_id, viewer)
    _audit(viewer, "stewardship.revoke", steward_id, "")
    return {"ok": 1, "steward_id": steward_id}


@api_route("/api/v1/stewardship/list")
@wrap_json_api
def api_v1_stewardship_list(viewer, data, link_id):
    """The community's stewardship declarations."""
    if not viewer:
        return {"ok": 0, "error": "authentication required", "code": 401}
    rows = store.steward_list(db, db_lock, 64)
    return {"ok": 1, "stewardships": [
        {"steward_id": r["steward_id"], "scope": r["scope"],
         "declared_by": r["declared_by"], "declared_at": r["declared_at"],
         "state": r["state"], "revoked_at": r["revoked_at"],
         "revoked_by": r["revoked_by"], "note": r["note"]} for r in rows]}


@api_route("/api/v1/charter/publish")
@wrap_json_api
def api_v1_charter_publish(viewer, data, link_id):
    """Publish the community's charter (version 0). The record is a
    chain: every later amendment appends a version."""
    if not viewer:
        return {"ok": 0, "error": "authentication required", "code": 401}
    if not _charter_admin(viewer):
        return {"ok": 0, "error": "admin required", "code": 403}
    if not rate_ok(viewer, "_charter_publish", 10, 60):
        return {"ok": 0, "error": "rate limited", "code": 429}
    title = (data.get("title") or "").strip()
    text = (data.get("text") or "").strip()
    if not title or len(title) > CHARTER_MAX_TITLE:
        return {"ok": 0, "error": "bad title", "code": 400}
    if not text or len(text) > CHARTER_MAX_TEXT:
        return {"ok": 0, "error": "bad text", "code": 400}
    charter_id = secrets.token_hex(16)
    payload = json.dumps({"text": text}, sort_keys=True)
    signature = _community_sign_payload(payload)
    published = store.charter_publish(db, db_lock, charter_id, title, text,
                                      viewer, GUILD_ID, payload,
                                      signature[0], signature[1])
    if published is None:
        return {"ok": 0, "error": "could not publish", "code": 409}
    version, head = published
    _audit(viewer, "charter.publish", charter_id,
           "version=%d title=%s" % (version, title[:40]))
    return {"ok": 1, "charter_id": charter_id, "version": version, "head": head}


@api_route("/api/v1/charter/amend")
@wrap_json_api
def api_v1_charter_amend(viewer, data, link_id):
    """Amend the charter: a new version is appended to the chain. The
    previous versions stay retrievable — the charter is a history, not a
    mutable document (MODERATION.md §3.2)."""
    if not viewer:
        return {"ok": 0, "error": "authentication required", "code": 401}
    if not _charter_admin(viewer):
        return {"ok": 0, "error": "admin required", "code": 403}
    if not rate_ok(viewer, "_charter_amend", 60, 60):
        return {"ok": 0, "error": "rate limited", "code": 429}
    charter_id = (data.get("charter_id") or "").strip().lower()
    row = store.charter_row(db, db_lock, charter_id)
    if row is None:
        return {"ok": 0, "error": "no such charter", "code": 404}
    text = (data.get("text") or "").strip()
    summary = (data.get("summary") or "").strip()[:CHARTER_MAX_SUMMARY]
    if not text or len(text) > CHARTER_MAX_TEXT:
        return {"ok": 0, "error": "bad text", "code": 400}
    payload = json.dumps({"text": text, "summary": summary}, sort_keys=True)
    signature = _community_sign_payload(payload)
    added = store.charter_append_version(db, db_lock, charter_id,
                                         "charter.amended", viewer, payload,
                                         signature[0], signature[1])
    if added is None:
        return {"ok": 0, "error": "charter is full", "code": 429}
    version, head = added
    _audit(viewer, "charter.amend", charter_id,
           "version=%d summary=%s" % (version, summary[:40]))
    return {"ok": 1, "charter_id": charter_id, "version": version, "head": head}


@api_route("/api/v1/charter/accept")
@wrap_json_api
def api_v1_charter_accept(viewer, data, link_id):
    """Accept a version of the charter. Acceptance is a member's own
    act: the accepted-by set is explicit, and accepting the same version
    again changes nothing."""
    if not viewer:
        return {"ok": 0, "error": "authentication required", "code": 401}
    if not rate_ok(viewer, "_charter_accept", 120, 60):
        return {"ok": 0, "error": "rate limited", "code": 429}
    charter_id = (data.get("charter_id") or "").strip().lower()
    row = store.charter_row(db, db_lock, charter_id)
    if row is None:
        return {"ok": 0, "error": "no such charter", "code": 404}
    version = data.get("version")
    if version is None:
        version = row["version_count"] - 1
    else:
        try:
            version = int(version)
        except (TypeError, ValueError):
            return {"ok": 0, "error": "bad version", "code": 400}
    if version < 0 or version >= row["version_count"]:
        return {"ok": 0, "error": "no such version", "code": 404}
    store.charter_accept(db, db_lock, charter_id, version, viewer,
                         row["head_hash"])
    _audit(viewer, "charter.accept", charter_id, "version=%d" % version)
    return {"ok": 1, "charter_id": charter_id, "version": version,
            "accepted": store.charter_accept_count(db, db_lock, charter_id,
                                                   version)}


@api_route("/api/v1/charter/get")
@wrap_json_api
def api_v1_charter_get(viewer, data, link_id):
    """The charter: its versions (each with its text and digest), the
    accepted-by set of a version, and the chain's verification verdict."""
    if not viewer:
        return {"ok": 0, "error": "authentication required", "code": 401}
    charter_id = (data.get("charter_id") or "").strip().lower()
    row = store.charter_row(db, db_lock, charter_id)
    if row is None:
        return {"ok": 0, "error": "no such charter", "code": 404}
    versions = store.charter_versions(db, db_lock, charter_id)
    ok, broken = store.charter_verify(db, db_lock, charter_id)
    want = data.get("version")
    accepts = []
    if want is not None:
        try:
            want = int(want)
        except (TypeError, ValueError):
            return {"ok": 0, "error": "bad version", "code": 400}
    else:
        want = row["version_count"] - 1
    if 0 <= want < len(versions):
        accepts = [{"member": a["member_hash"], "ts": a["ts"]}
                   for a in store.charter_accepts(db, db_lock, charter_id, want)]
    return {
        "ok": 1,
        "charter_id": charter_id,
        "title": row["title"],
        "community": row["community"],
        "created_by": row["created_by"],
        "created_at": row["created_at"],
        "head": row["head_hash"],
        "version_count": row["version_count"],
        "chain_ok": 1 if ok else 0,
        "chain_broken_at": broken,
        "current_version": row["version_count"] - 1,
        "versions": [{"version": v["version"], "ts": v["ts"],
                      "type": v["type"], "actor": v["actor"],
                      "text": _charter_payload_text(v["payload"]),
                      "summary": (json.loads(v["payload"]).get("summary")
                                  if v["type"] == "charter.amended" else ""),
                      "hash": v["event_hash"]}
                     for v in versions],
        "accepted_by": accepts,
    }


@api_route("/api/v1/charter/list")
@wrap_json_api
def api_v1_charter_list(viewer, data, link_id):
    """The community's charters, with their heads and version counts."""
    if not viewer:
        return {"ok": 0, "error": "authentication required", "code": 401}
    rows = store.charter_list(db, db_lock, 32)
    return {"ok": 1, "charters": [
        {"charter_id": r["charter_id"], "title": r["title"],
         "community": r["community"], "created_by": r["created_by"],
         "created_at": r["created_at"], "head": r["head_hash"],
         "version_count": r["version_count"]} for r in rows]}


# ---- resource budgets (plan_governance.md M6) ------------------------------
# Sybil resistance by COST, not by gate (SECURITY.md §7.3, §8). Each
# identity holds a token bucket per operation class; the bucket refills
# over time, so a legitimate newcomer is never blocked by someone else's
# burst, and an expensive operation costs proportionally more.
#
# bucket: (capacity, refill_per_s)
BUDGETS = {
    "review":     (30, 0.5),
    "casebook":   (20, 0.2),
    "upload":     (40, 0.5),
    "invite":     (10, 0.1),
    "delegation": (20, 0.2),
}


def _budget_spend(viewer, bucket, cost=1):
    """Charge an operation against the identity's budget.

    Returns None when the operation may proceed, or the refusal payload
    (a named reason and a retry-after)."""
    policy = BUDGETS.get(bucket)
    if policy is None:
        return {"ok": 0, "error": "budget not configured: %s" % bucket,
                "code": 500}
    capacity, refill = policy
    if capacity <= 0 or refill <= 0:
        # an unfunded budget is a configuration error, not a silent block
        return {"ok": 0, "error": "budget is not funded: %s" % bucket,
                "code": 500}
    allowed, retry = store.budget_spend(db, db_lock, viewer, bucket, cost,
                                        capacity, refill)
    if allowed:
        return None
    return {"ok": 0, "error": "budget exhausted: %s" % bucket, "code": 429,
            "bucket": bucket, "cost": cost,
            "retry_after": round(retry, 1) if retry is not None else None}


# ---- trust constellations (plan_governance.md M7) ---------------------------
# Trust is a set of CLAIMS, each from a named source, each verifiable —
# never a universal score (MODERATION.md §7.1, §7.4). The community's
# POLICY decides what a claim means: which kinds it recognizes, which
# sources it accepts, and what each claim grants.

TRUST_POLICY_ID = "trust_policy"


def _trust_policy_rules():
    """The community's current trust policy rules (empty when the
    community has published none)."""
    row = store.trust_policy_row(db, db_lock, TRUST_POLICY_ID)
    if row is None:
        return []
    try:
        rules = json.loads(row["rules"])
    except Exception:
        return []
    return rules if isinstance(rules, list) else []


def has_trust_perm(user, channel_id, bit):
    """Does a trust CLAIM grant this bit here?

    The policy decides, not a score: a claim counts when its kind is
    recognized, its source is accepted, its scope covers this channel,
    and it is active. Several claims never add up to a number — each one
    either grants the bit or it does not (MODERATION.md §7.1)."""
    if user is None or not bit:
        return False
    rules = _trust_policy_rules()
    if not rules:
        return False
    claims = store.trust_claims_for(db, db_lock, user, store.TRUST_MAX_CLAIMS)
    if not claims:
        return False
    for rule in rules:
        if not isinstance(rule, dict):
            continue
        bits = 0
        for name in rule.get("bits") or []:
            bit_value = PERMS.get(str(name).strip().upper())
            if bit_value:
                bits |= bit_value
        if not (bits & bit):
            continue
        scope = rule.get("scope") or "*"
        if scope not in ("*", channel_id):
            continue
        sources = rule.get("sources") or ["*"]
        for claim in claims:
            if claim["kind"] != (rule.get("kind") or ""):
                continue
            source = claim["source_hash"]
            source_community = claim["source_community"] or ""
            accepted = ("*" in sources or source in sources
                        or (source_community and source_community in sources))
            if accepted:
                return True
    return False


# ---- defensive exclusion (plan_governance.md M8) ---------------------------
# APPLICATION exclusion (the community's ban/mute) and TRANSPORT exclusion
# (this operator's own decision about traffic at its infrastructure) are
# different things and are never converted into one another
# (MODERATION.md §8.1-8.4, §15). A transport exclusion here is an
# OPERATOR statement: it says what THIS operator does, it is not a
# community decision, and it never springs from a ban.

TRANSPORT_EXCLUSION_FORMAT = "sHades-transport-exclusions-v1"


@api_route("/api/v1/exclusion/transport")
@wrap_json_api
def api_v1_exclusion_transport(viewer, data, link_id):
    """Record this OPERATOR's transport-level exclusion of a peer.

    This is an operator statement, not a community decision: it says
    what this operator does with traffic at its own infrastructure. It
    is signed, scoped, revocable, and attributable. A community ban
    never produces one (MODERATION.md §15)."""
    if not viewer:
        return {"ok": 0, "error": "authentication required", "code": 401}
    if not has_role_perm(viewer, PERMS["ADMIN"]):
        return {"ok": 0, "error": "admin required", "code": 403}
    if not rate_ok(viewer, "_transport_exclusion", 20, 60):
        return {"ok": 0, "error": "rate limited", "code": 429}
    peer = (data.get("peer") or "").strip().lower()
    if not re.match(r"^[0-9a-f]{32}$", peer):
        return {"ok": 0, "error": "peer must be a 32-hex hash", "code": 400}
    scope = (data.get("scope") or "transport").strip()[:32]
    reason = (data.get("reason") or "").strip()[:200]
    exclusion_id = secrets.token_hex(16)
    payload = json.dumps({"peer": peer, "scope": scope, "reason": reason},
                         sort_keys=True)
    signature = _community_sign_payload(payload)
    signer_row = (store.community_key_row(db, db_lock, signature[1])
                  if signature[1] else None)
    issued = store.transport_exclusion_issue(
        db, db_lock, exclusion_id, peer, scope, reason, viewer,
        signature[0], signature[1],
        signer_row["public_key"] if signer_row is not None else "")
    if issued is None:
        return {"ok": 0, "error": "could not record the exclusion",
                "code": 409}
    _audit(viewer, "exclusion.transport", exclusion_id,
           "peer=%s scope=%s" % (peer[:12], scope[:24]))
    # the cryptographic alternative to exclusion: this operator can
    # rotate its community key instead of excluding anyone
    active = store.community_key_active(db, db_lock)
    return {"ok": 1, "exclusion_id": exclusion_id, "head": issued[1],
            "kind": "operator.transport_exclusion",
            "community_decision": False,
            "renewal_alternative": {
                "community_key": active["key_id"] if active is not None
                else None,
                "rotate_endpoint": "/api/v1/governance/key/rotate",
                "note": "rotating the community key excludes no one",
            }}


@api_route("/api/v1/exclusion/transport/revoke")
@wrap_json_api
def api_v1_exclusion_transport_revoke(viewer, data, link_id):
    """Withdraw an operator's transport exclusion."""
    if not viewer:
        return {"ok": 0, "error": "authentication required", "code": 401}
    if not has_role_perm(viewer, PERMS["ADMIN"]):
        return {"ok": 0, "error": "admin required", "code": 403}
    exclusion_id = (data.get("exclusion_id") or "").strip().lower()
    row = store.transport_exclusion_row(db, db_lock, exclusion_id)
    if row is None:
        return {"ok": 0, "error": "no such exclusion", "code": 404}
    if row["state"] != "active":
        return {"ok": 0, "error": "exclusion is not active", "code": 409}
    reason = (data.get("reason") or "").strip()[:200]
    revoked = store.transport_exclusion_revoke(db, db_lock, exclusion_id,
                                               viewer, reason)
    if revoked is None:
        return {"ok": 0, "error": "could not revoke", "code": 409}
    _audit(viewer, "exclusion.transport.revoke", exclusion_id,
           "reason=%s" % reason[:60])
    return {"ok": 1, "exclusion_id": exclusion_id}


@api_route("/api/v1/exclusion/transport/list")
@wrap_json_api
def api_v1_exclusion_transport_list(viewer, data, link_id):
    """This operator's transport exclusions — each one labelled as an
    operator statement, never as a community decision."""
    if not viewer:
        return {"ok": 0, "error": "authentication required", "code": 401}
    rows = store.transport_exclusion_list(db, db_lock, 64)
    out = []
    for r in rows:
        ok, broken = store.transport_exclusion_verify(db, db_lock,
                                                      r["exclusion_id"])
        out.append({"exclusion_id": r["exclusion_id"],
                    "peer": r["peer_hash"],
                    "scope": r["scope"], "reason": r["reason"],
                    "issued_at": r["issued_at"], "issued_by": r["issued_by"],
                    "state": r["state"], "revoked_at": r["revoked_at"],
                    "signed": bool(r["signature"]),
                    "signer_key": r["signer_key"],
                    "kind": "operator.transport_exclusion",
                    "community_decision": False,
                    "chain_ok": 1 if ok else 0,
                    "chain_broken_at": broken})
    return {"ok": 1, "kind": "operator.transport_exclusion",
            "community_decision": False, "exclusions": out}


@api_route("/api/v1/exclusion/boundary")
@wrap_json_api
def api_v1_exclusion_boundary(viewer, data, link_id):
    """The boundary, stated by the hub itself: what application exclusion
    is, what transport exclusion is, and that no path converts one into
    the other. The cryptographic alternative (key rotation) is named
    alongside it (MODERATION.md §8.3, §9)."""
    if not viewer:
        return {"ok": 0, "error": "authentication required", "code": 401}
    # the community has a key from the start: the renewal alternative is
    # only real if there is a key to rotate
    _community_key_ensure("system")
    active = store.community_key_active(db, db_lock)
    transitions = store.key_transitions(db, db_lock, GUILD_ID)
    last_rotation = None
    for t in reversed(transitions):
        if t["type"] in ("key.retired", "key.activated", "key.generated"):
            last_rotation = {"type": t["type"], "ts": t["ts"],
                             "actor": t["actor"]}
            break
    return {
        "ok": 1,
        "application_exclusion": {
            "what": "the community's decision about a participant's"
                    " participation here",
            "mechanisms": ["ban", "mute"],
            "scope": "this community",
        },
        "transport_exclusion": {
            "what": "this operator's decision about traffic at its own"
                    " infrastructure",
            "kind": "operator.transport_exclusion",
            "community_decision": False,
            "scope": "this operator's infrastructure",
        },
        "automatic_conversion": {
            "community_ban_to_transport_blackhole": False,
            "note": "no path in the hub converts one into the other",
        },
        "cryptographic_alternative": {
            "community_key": active["key_id"] if active is not None else None,
            "last_transition": last_rotation,
            "endpoint": "/api/v1/governance/key/rotate",
        },
        "counts": {
            "application_bans": len(store.list_banned(db, db_lock)),
            "transport_exclusions": store.transport_exclusion_count(
                db, db_lock),
        },
    }


@api_route("/api/v1/trust/claim")
@wrap_json_api
def api_v1_trust_claim(viewer, data, link_id):
    """Record a trust claim about a participant (MODERATION.md §7.4).

    The claim names its source — the issuer — carries the community's
    signature over its content, and is verifiable against that source.
    It is not a score, and it grants nothing by itself: the community's
    policy decides what a claim of this kind means."""
    if not viewer:
        return {"ok": 0, "error": "authentication required", "code": 401}
    if not rate_ok(viewer, "_trust_claim", 60, 60):
        return {"ok": 0, "error": "rate limited", "code": 429}
    subject = (data.get("subject") or "").strip().lower()
    if not re.match(r"^[0-9a-f]{32}$", subject):
        return {"ok": 0, "error": "subject must be a 32-hex hash",
                "code": 400}
    kind = (data.get("kind") or "").strip()[:32]
    if not kind:
        return {"ok": 0, "error": "kind required", "code": 400}
    statement = (data.get("statement") or "").strip()
    if len(statement) > store.TRUST_MAX_STATEMENT:
        return {"ok": 0, "error": "statement too long", "code": 400}
    source_community = (data.get("source_community") or "").strip()[:64]
    claim_id = secrets.token_hex(16)
    payload = json.dumps({"subject": subject, "kind": kind,
                          "source": viewer,
                          "source_community": source_community,
                          "statement": statement}, sort_keys=True)
    signature = _community_sign_payload(payload)
    issued = store.trust_claim_issue(
        db, db_lock, claim_id, subject, viewer, source_community, kind,
        statement, signature[0], signature[1],
        store.community_key_row(db, db_lock, signature[1])["public_key"]
        if signature[1] else "")
    if issued is None:
        return {"ok": 0, "error": "could not record the claim", "code": 409}
    _audit(viewer, "trust.claim", claim_id,
           "subject=%s kind=%s" % (subject[:12], kind[:24]))
    return {"ok": 1, "claim_id": claim_id, "head": issued[1]}


@api_route("/api/v1/trust/withdraw")
@wrap_json_api
def api_v1_trust_withdraw(viewer, data, link_id):
    """Withdraw a claim. The source, the subject and an admin may do it;
    the withdrawal is an event in the claim's history, so the fact that a
    claim was made and withdrawn both remain visible."""
    if not viewer:
        return {"ok": 0, "error": "authentication required", "code": 401}
    claim_id = (data.get("claim_id") or "").strip().lower()
    row = store.trust_claim_row(db, db_lock, claim_id)
    if row is None:
        return {"ok": 0, "error": "no such claim", "code": 404}
    allowed = (viewer == row["source_hash"] or viewer == row["subject_hash"]
               or has_role_perm(viewer, PERMS["ADMIN"]))
    if not allowed:
        return {"ok": 0, "error": "not your claim", "code": 403}
    if row["state"] != "active":
        return {"ok": 0, "error": "claim is not active", "code": 409}
    reason = (data.get("reason") or "").strip()[:200]
    withdrawn = store.trust_claim_withdraw(db, db_lock, claim_id, viewer,
                                           reason)
    if withdrawn is None:
        return {"ok": 0, "error": "could not withdraw", "code": 409}
    _audit(viewer, "trust.withdraw", claim_id, "reason=%s" % reason[:60])
    return {"ok": 1, "claim_id": claim_id}


@api_route("/api/v1/trust/claims")
@wrap_json_api
def api_v1_trust_claims(viewer, data, link_id):
    """The claims about a participant: who stands behind them, and what
    kind each is. The statement text is visible to the source, the
    subject and admins only — a claim's substance is not a public
    record (MODERATION.md §13)."""
    if not viewer:
        return {"ok": 0, "error": "authentication required", "code": 401}
    subject = (data.get("subject") or "").strip().lower()
    if not re.match(r"^[0-9a-f]{32}$", subject):
        return {"ok": 0, "error": "subject must be a 32-hex hash",
                "code": 400}
    claims = store.trust_claims_for(db, db_lock, subject, store.TRUST_MAX_CLAIMS)
    is_party = has_role_perm(viewer, PERMS["ADMIN"]) or viewer == subject
    out = []
    for c in claims:
        visible = is_party or viewer == c["source_hash"]
        out.append({"claim_id": c["claim_id"], "subject": c["subject_hash"],
                    "source": c["source_hash"],
                    "source_community": c["source_community"],
                    "kind": c["kind"], "issued_at": c["issued_at"],
                    "signed": bool(c["signature"]),
                    "signer_key": c["signer_key"],
                    "statement": c["statement"] if visible else ""})
    return {"ok": 1, "subject": subject, "claims": out,
            "active_claims": len(claims)}


@api_route("/api/v1/trust/policy")
@wrap_json_api
def api_v1_trust_policy(viewer, data, link_id):
    """The community's trust policy: the rules it recognizes, the
    sources it accepts, and what each claim kind grants."""
    if not viewer:
        return {"ok": 0, "error": "authentication required", "code": 401}
    row = store.trust_policy_row(db, db_lock, TRUST_POLICY_ID)
    ok, broken = store.trust_policy_verify(db, db_lock, TRUST_POLICY_ID)
    versions = store.trust_policy_versions(db, db_lock, TRUST_POLICY_ID)
    return {
        "ok": 1,
        "policy_id": TRUST_POLICY_ID,
        "name": row["name"] if row is not None else "",
        "version": row["version"] if row is not None else 0,
        "rules": _trust_policy_rules(),
        "head": row["head_hash"] if row is not None else "",
        "chain_ok": 1 if ok else 0,
        "chain_broken_at": broken,
        "versions": [{"version": v["version"], "ts": v["ts"],
                      "actor": v["actor"], "hash": v["event_hash"],
                      "signed": bool(v["signature"])} for v in versions],
    }


@api_route("/api/v1/trust/policy/set")
@wrap_json_api
def api_v1_trust_policy_set(viewer, data, link_id):
    """Publish a trust policy version (admin only). The rules name the
    claim kinds the community recognizes, the sources it accepts, the
    permission bits each kind grants, and the scope they apply to."""
    if not viewer:
        return {"ok": 0, "error": "authentication required", "code": 401}
    if not has_role_perm(viewer, PERMS["ADMIN"]):
        return {"ok": 0, "error": "admin required", "code": 403}
    if not rate_ok(viewer, "_trust_policy", 20, 60):
        return {"ok": 0, "error": "rate limited", "code": 429}
    rules = data.get("rules")
    if not isinstance(rules, list) or not rules:
        return {"ok": 0, "error": "rules required", "code": 400}
    if len(rules) > store.TRUST_MAX_RULES:
        return {"ok": 0, "error": "too many rules", "code": 400}
    clean = []
    for rule in rules:
        if not isinstance(rule, dict):
            return {"ok": 0, "error": "bad rule", "code": 400}
        kind = str(rule.get("kind") or "").strip()[:32]
        if not kind:
            return {"ok": 0, "error": "rule kind required", "code": 400}
        bits = []
        for name in rule.get("bits") or []:
            key = str(name).strip().upper()
            if key not in PERMS:
                return {"ok": 0, "error": "unknown permission: %s" % key[:24],
                        "code": 400}
            bits.append(key)
        if not bits:
            return {"ok": 0, "error": "rule grants nothing", "code": 400}
        sources = [str(s).strip().lower() for s in (rule.get("sources") or
                                                    ["*"]) if str(s).strip()]
        if not sources:
            sources = ["*"]
        scope = str(rule.get("scope") or "*").strip()
        if scope != "*" and not re.match(r"^[0-9a-f]{32}$", scope):
            return {"ok": 0, "error": "bad scope", "code": 400}
        clean.append({"kind": kind, "bits": bits, "sources": sources,
                      "scope": scope})
    name = (data.get("name") or "trust policy").strip()[:120]
    payload = json.dumps({"rules": clean, "name": name}, sort_keys=True)
    signature = _community_sign_payload(payload)
    version, head = store.trust_policy_set(
        db, db_lock, TRUST_POLICY_ID, name, GUILD_ID,
        json.dumps(clean, sort_keys=True), viewer, payload, signature[0],
        signature[1])
    _audit(viewer, "trust.policy.set", TRUST_POLICY_ID,
           "version=%d rules=%d" % (version, len(clean)))
    return {"ok": 1, "version": version, "head": head, "rules": clean}


@api_route("/api/v1/governance/observatory")
@wrap_json_api
def api_v1_governance_observatory(viewer, data, link_id):
    """The administrative observatory (MODERATION.md §10).

    It OBSERVES: the community's identity, the network's shape, its
    stewardship, the human review records, its trust policy, its
    cryptographic state and its resource economics. It is read-only by
    default — it acts as a police station for nobody — and the
    sensitive sections (the full audit log, another identity's budget)
    are admin-only, so a member sees only what they could already see.
    """
    if not viewer:
        return {"ok": 0, "error": "authentication required", "code": 401}
    is_admin = has_role_perm(viewer, PERMS["ADMIN"])

    # ---- community identity --------------------------------------------
    with db_lock:
        guild = db.execute("SELECT id, name, node_hash, delivery_hash,"
                           " prop_hash FROM guilds LIMIT 1").fetchone()
    community = {"guild_id": guild["id"] if guild is not None else "",
                 "name": guild["name"] if guild is not None else "",
                 "node_hash": guild["node_hash"] if guild is not None else "",
                 "delivery_hash": guild["delivery_hash"]
                 if guild is not None else "",
                 "prop_hash": guild["prop_hash"] if guild is not None else ""}

    # ---- network ---------------------------------------------------------
    network = {"interfaces": 0, "active_links": 0, "known_paths": 0,
               "transport": "unavailable"}
    try:
        network["interfaces"] = len(RNS.Transport.interfaces)
        network["active_links"] = len(RNS.Transport.active_links)
        network["known_paths"] = len(RNS.Transport.path_table)
        network["transport"] = "available"
    except Exception as e:
        network["transport"] = "unavailable: %s" % (e,)[:80]

    # ---- stewardship -----------------------------------------------------
    with db_lock:
        delegations = db.execute(
            "SELECT COUNT(*) c FROM delegations WHERE state='active'"
        ).fetchone()["c"]
        stewards = db.execute(
            "SELECT COUNT(*) c FROM stewardships WHERE state='active'"
        ).fetchone()["c"]
    stewardship = {"active_delegations": delegations,
                   "active_stewardship_declarations": stewards}

    # ---- human review ----------------------------------------------------
    with db_lock:
        cases_open = db.execute(
            "SELECT COUNT(*) c FROM review_cases WHERE status='open'"
        ).fetchone()["c"]
        cases_total = db.execute(
            "SELECT COUNT(*) c FROM review_cases").fetchone()["c"]
        claims_total = db.execute(
            "SELECT COUNT(*) c FROM trust_claims WHERE state='active'"
        ).fetchone()["c"]
    human_review = {"open_cases": cases_open, "total_cases": cases_total,
                    "active_trust_claims": claims_total}

    # ---- trust ------------------------------------------------------------
    policy_row = store.trust_policy_row(db, db_lock, TRUST_POLICY_ID)
    policy_ok, policy_broken = store.trust_policy_verify(db, db_lock,
                                                         TRUST_POLICY_ID)
    trust = {"policy_version": policy_row["version"] if policy_row is not None
             else 0,
             "policy_head": policy_row["head_hash"] if policy_row is not None
             else "",
             "policy_chain_ok": 1 if policy_ok else 0,
             "policy_chain_broken_at": policy_broken,
             "rules": len(_trust_policy_rules())}

    # ---- cryptographic state ------------------------------------------------
    active_key = store.community_key_active(db, db_lock)
    key_ok, key_broken = store.key_transition_verify(db, db_lock, GUILD_ID)
    cryptographic = {
        "community_key": active_key["key_id"] if active_key is not None
        else None,
        "key_state": active_key["state"] if active_key is not None else None,
        "transition_chain_ok": 1 if key_ok else 0,
        "transition_chain_broken_at": key_broken,
    }

    # ---- resource economics ---------------------------------------------------
    with db_lock:
        budgets_used = db.execute(
            "SELECT COUNT(*) c FROM budget_buckets").fetchone()["c"]
    resources = {"buckets_in_use": budgets_used,
                 "policy": {name: {"capacity": cap, "refill_per_s": refill}
                            for name, (cap, refill) in BUDGETS.items()},
                 "your_budget": store.budget_state(
                     db, db_lock, viewer, "review", *BUDGETS["review"])}

    # ---- the logs ---------------------------------------------------------------
    moderation_log = store.public_moderation_log(
        db, db_lock, ("mod.banned", "mod.unbanned", "mod.muted", "mod.unmuted",
                      "review.case.create", "review.case.close",
                      "exclusion.transport"), 25)
    logs = {"moderation_log": [
        {"ts": r["ts"], "actor": r["actor"], "action": r["action"],
         "target": r["target"]} for r in moderation_log]}
    if is_admin:
        logs["audit_log"] = [{"ts": r["ts"], "actor": r["actor"],
                              "action": r["action"], "target": r["target"],
                              "detail": r["detail"]}
                             for r in store.list_audit(db, db_lock, 50)]

    return {
        "ok": 1,
        "read_only": True,
        "admin": is_admin,
        "community_identity": community,
        "network": network,
        "stewardship": stewardship,
        "human_review": human_review,
        "trust": trust,
        "cryptographic_state": cryptographic,
        "resource_economics": resources,
        "logs": logs,
        "sections": ["community_identity", "network", "stewardship",
                     "human_review", "trust", "cryptographic_state",
                     "resource_economics", "logs"],
    }


@api_route("/api/v1/governance/budget")
@wrap_json_api
def api_v1_governance_budget(viewer, data, link_id):
    """The viewer's own budgets: what is left, how fast it refills, and
    what each operation class costs. An admin may also refill another
    identity's bucket."""
    if not viewer:
        return {"ok": 0, "error": "authentication required", "code": 401}
    target = (data.get("identity") or "").strip().lower()
    if target and target != viewer:
        if not has_role_perm(viewer, PERMS["ADMIN"]):
            return {"ok": 0, "error": "admin required", "code": 403}
        if not re.match(r"^[0-9a-f]{32}$", target):
            return {"ok": 0, "error": "identity must be a 32-hex hash",
                    "code": 400}
        if (data.get("reset") or "").strip():
            bucket = (data.get("reset") or "").strip()
            if bucket not in BUDGETS:
                return {"ok": 0, "error": "no such budget", "code": 400}
            store.budget_reset(db, db_lock, target, bucket)
            _audit(viewer, "budget.reset", target, "bucket=%s" % bucket)
        who = target
    else:
        who = viewer
    buckets = [store.budget_state(db, db_lock, who, name, cap, refill)
               for name, (cap, refill) in sorted(BUDGETS.items())]
    return {"ok": 1, "identity": who, "buckets": buckets}


# ---- attributed automation (plan_governance.md M11) ------------------------
# Automation may ASSIST a review; it never decides one. A request that
# presents a signed grant IS an automation's action: it may contribute
# a suggestion, but every place a HUMAN decision is recorded refuses it
# (MODERATION.md §12, §4.4; SECURITY.md §16 Automation).

AUTOMATION_PAGE = "review"
AUTOMATION_SUGGEST_CAPABILITY = "review_suggest"


def _automation_grant(viewer, data, capability=AUTOMATION_SUGGEST_CAPABILITY):
    """The grant an automation is acting under, or None.

    The grant is the hub's own signed token (applet_grants): it binds a
    capability to a page and a viewer. Its fingerprint is recorded with
    the action, so the record names the automation AND the authority it
    acted under."""
    token = (data.get("grant") or "").strip()
    if not token:
        return None
    page = (data.get("page") or AUTOMATION_PAGE).strip()
    try:
        secret = applet_grants.ensure_secret(_cfg_get, _cfg_set)
        key = applet_grants.public_key(secret)
        ok, caps, reason = applet_grants.verify_grant(
            key, token, page, viewer, capability)
    except Exception as e:
        return {"ok": 0, "error": "grant could not be verified: %s" % (e,),
                "code": 403}
    if not ok:
        return {"ok": 0, "error": "grant refused: %s" % (reason or "invalid"),
                "code": 403}
    return {"ok": 1, "capability": capability, "page": page,
            "grant_fingerprint": applet_grants.public_key(secret)[:16],
            "capabilities": list(caps or [])}


def _refuse_automation(viewer, data, decision):
    """Refuse an automation where a human decision is recorded."""
    grant = _automation_grant(viewer, data)
    if grant is None:
        return None
    return {"ok": 0,
            "error": "an automation may not %s: a human decides that"
                     % decision,
            "code": 403, "automation": True}


@api_route("/api/v1/review/suggestion/add")
@wrap_json_api
def api_v1_review_suggestion_add(viewer, data, link_id):
    """An automation contributes a suggestion to a case.

    The suggestion names the automation and the grant it acted under,
    and it is stored apart from the assessments: it is an input to a
    human review, never a verdict (MODERATION.md §12)."""
    if not viewer:
        return {"ok": 0, "error": "authentication required", "code": 401}
    grant = _automation_grant(viewer, data)
    if grant is None:
        return {"ok": 0, "error": "a suggestion requires a valid grant",
                "code": 403}
    if grant.get("ok") != 1:
        return grant          # the grant was refused: say why
    case_id = (data.get("case_id") or "").strip().lower()
    row = _review_case_row(case_id)
    if row is None:
        return {"ok": 0, "error": "no such case", "code": 404}
    if not _review_is_party(viewer, row):
        return {"ok": 0, "error": "not a party to this case", "code": 403}
    if row["status"] != "open":
        return {"ok": 0, "error": "case is closed", "code": 409}
    kind = (data.get("kind") or "observation").strip()[:32]
    body = (data.get("body") or "").strip()
    if not body or len(body) > REVIEW_MAX_BODY:
        return {"ok": 0, "error": "bad body", "code": 400}
    if store.review_suggestion_count(db, db_lock, case_id) >= \
            store.REVIEW_MAX_SUGGESTIONS:
        return {"ok": 0, "error": "too many suggestions", "code": 429}
    suggestion_id = secrets.token_hex(16)
    added = store.review_suggestion_add(
        db, db_lock, suggestion_id, case_id, viewer,
        (data.get("automation_name") or "automation").strip()[:64],
        grant["grant_fingerprint"], grant["capability"], kind, body)
    if added is None:
        return {"ok": 0, "error": "could not record the suggestion",
                "code": 409}
    store.automation_action_record(
        db, db_lock, suggestion_id, viewer, grant["grant_fingerprint"],
        grant["capability"], "review.suggestion", case_id, kind)
    _audit(viewer, "review.suggestion.add", suggestion_id,
           "case=%s kind=%s grant=%s" % (case_id[:12], kind[:24],
                                         grant["grant_fingerprint"][:12]))
    return {"ok": 1, "suggestion_id": suggestion_id, "case_id": case_id,
            "head": added[1]}


@api_route("/api/v1/review/case/create")
@wrap_json_api
def api_v1_review_case_create(viewer, data, link_id):
    """Open a review case (MODERATION.md §5.1). The record is private to
    its parties and the moderators; the history is a hash chain."""
    if not viewer:
        return {"ok": 0, "error": "authentication required", "code": 401}
    refusal = _refuse_automation(viewer, data, "open a case")
    if refusal is not None:
        return refusal
    title = (data.get("title") or "").strip()
    summary = (data.get("summary") or "").strip()
    subject = (data.get("subject") or "").strip().lower()
    if not title or len(title) > REVIEW_MAX_TITLE:
        return {"ok": 0, "error": "bad title", "code": 400}
    if len(summary) > REVIEW_MAX_SUMMARY:
        return {"ok": 0, "error": "summary too long", "code": 400}
    if subject and not _REVIEW_HASH_RE.match(subject):
        return {"ok": 0, "error": "subject must be a 32-hex hash", "code": 400}
    open_cases = len(
        store.review_case_list(db, db_lock, REVIEW_MAX_OPEN_CASES, "open"))
    if open_cases >= REVIEW_MAX_OPEN_CASES:
        return {"ok": 0, "error": "too many open cases", "code": 429}
    # the budget IS the gate here (SECURITY.md §7.3: cost, not a flat
    # window) — the bucket's capacity and refill bound the burst. It is
    # charged only after the request is known to be well-formed.
    refusal = _budget_spend(viewer, "review", 1)
    if refusal is not None:
        return refusal
    case_id = secrets.token_hex(16)
    if not store.review_case_create(db, db_lock, case_id, title, summary,
                                    subject, viewer, GUILD_ID):
        return {"ok": 0, "error": "case exists", "code": 409}
    head = _review_event(case_id, "case.opened", viewer,
                         {"title": title, "subject": subject})
    _audit(viewer, "review.case.create", case_id,
           "subject=%s" % (subject or "-"))
    return {"ok": 1, "case_id": case_id, "head": head}


@api_route("/api/v1/review/case/get")
@wrap_json_api
def api_v1_review_case_get(viewer, data, link_id):
    """One case: its projection, its evidence, its assessments, the
    participant statements, and the chain (with a verification verdict)."""
    if not viewer:
        return {"ok": 0, "error": "authentication required", "code": 401}
    case_id = (data.get("case_id") or "").strip().lower()
    row = _review_case_row(case_id)
    if row is None:
        return {"ok": 0, "error": "no such case", "code": 404}
    if not _review_is_party(viewer, row):
        return {"ok": 0, "error": "not a party to this case", "code": 403}
    events = store.review_case_events(db, db_lock, case_id,
                                      REVIEW_EVENTS_RETURN)
    ok, broken = store.review_case_verify(db, db_lock, case_id)
    return {
        "ok": 1,
        "case_id": case_id,
        "title": row["title"],
        "summary": row["summary"],
        "subject": row["subject_hash"],
        "opened_by": row["opened_by"],
        "opened_at": row["opened_at"],
        "status": row["status"],
        "community": row["community"],
        "head": row["head_hash"],
        "chain_ok": 1 if ok else 0,
        "chain_broken_at": broken,
        "events": [{"seq": e["seq"], "ts": e["ts"], "type": e["type"],
                    "actor": e["actor"], "payload": e["payload"],
                    "prev": e["prev_hash"], "hash": e["event_hash"]}
                   for e in events],
        "evidence": [{"idx": e["idx"], "kind": e["kind"],
                      "by": e["submitted_by"], "ts": e["ts"],
                      "body": e["body"], "digest": e["digest"]}
                     for e in store.review_case_evidence(db, db_lock, case_id)],
        "assessments": [{"reviewer": a["reviewer"], "verdict": a["verdict"],
                         "rationale": a["rationale"], "ts": a["ts"]}
                        for a in store.review_case_assessments(db, db_lock,
                                                              case_id)],
        # automation's suggestions are an INPUT to the review, kept
        # apart from the human assessments (MODERATION.md §12)
        "suggestions": [{"suggestion_id": s["suggestion_id"],
                         "automation": s["automation_hash"],
                         "automation_name": s["automation_name"],
                         "grant": s["grant_fingerprint"],
                         "capability": s["capability"], "kind": s["kind"],
                         "body": s["body"], "ts": s["created_at"]}
                        for s in store.review_suggestions_for(
                            db, db_lock, case_id, store.REVIEW_MAX_SUGGESTIONS)],
        "statements": [{"participant": s["participant"], "body": s["body"],
                        "ts": s["ts"]}
                       for s in store.review_case_statements(db, db_lock,
                                                             case_id)],
    }


@api_route("/api/v1/review/evidence/add")
@wrap_json_api
def api_v1_review_evidence_add(viewer, data, link_id):
    """Attach evidence to a case (MODERATION.md §5.2: evidence is not
    interpretation). The evidence is recorded as an event with its own
    digest, so it can be re-checked later."""
    if not viewer:
        return {"ok": 0, "error": "authentication required", "code": 401}
    if not rate_ok(viewer, "_review_evidence", 120, 60):
        return {"ok": 0, "error": "rate limited", "code": 429}
    case_id = (data.get("case_id") or "").strip().lower()
    row = _review_case_row(case_id)
    if row is None:
        return {"ok": 0, "error": "no such case", "code": 404}
    if not _review_is_party(viewer, row):
        return {"ok": 0, "error": "not a party to this case", "code": 403}
    if row["status"] != "open":
        return {"ok": 0, "error": "case is closed", "code": 409}
    body = (data.get("body") or "").strip()
    kind = (data.get("kind") or "statement").strip()[:32]
    if not body or len(body) > REVIEW_MAX_BODY:
        return {"ok": 0, "error": "bad body", "code": 400}
    idx = len(store.review_case_evidence(db, db_lock, case_id))
    if idx >= store.REVIEW_MAX_EVIDENCE:
        return {"ok": 0, "error": "too much evidence", "code": 429}
    digest = store.review_event_hash(case_id, -1, 0, "evidence", viewer, body,
                                     "")
    store.review_evidence_add(db, db_lock, case_id, idx, kind, viewer, body,
                              digest)
    head = _review_event(case_id, "evidence.added", viewer,
                         {"idx": idx, "kind": kind, "digest": digest})
    return {"ok": 1, "idx": idx, "digest": digest, "head": head}


@api_route("/api/v1/review/assessment/add")
@wrap_json_api
def api_v1_review_assessment_add(viewer, data, link_id):
    """One reviewer's independent assessment (MODERATION.md §5.1-5.3).
    A second assessment by the same reviewer replaces the projection but
    appends another event, so a revised position and any earlier dissent
    remain in the history."""
    if not viewer:
        return {"ok": 0, "error": "authentication required", "code": 401}
    refusal = _refuse_automation(viewer, data, "assess a case")
    if refusal is not None:
        return refusal
    if not is_moderator(viewer):
        return {"ok": 0, "error": "moderator required", "code": 403}
    if not rate_ok(viewer, "_review_assess", 120, 60):
        return {"ok": 0, "error": "rate limited", "code": 429}
    case_id = (data.get("case_id") or "").strip().lower()
    row = _review_case_row(case_id)
    if row is None:
        return {"ok": 0, "error": "no such case", "code": 404}
    if row["status"] != "open":
        return {"ok": 0, "error": "case is closed", "code": 409}
    verdict = (data.get("verdict") or "").strip().lower()
    if verdict not in store.REVIEW_VERDICTS:
        return {"ok": 0, "error": "bad verdict", "code": 400}
    rationale = (data.get("rationale") or "").strip()
    if len(rationale) > REVIEW_MAX_RATIONALE:
        return {"ok": 0, "error": "rationale too long", "code": 400}
    head = _review_event(case_id, "assessment.added", viewer,
                         {"verdict": verdict})
    store.review_assessment_set(db, db_lock, case_id, viewer, verdict,
                                rationale, head)
    _audit(viewer, "review.assessment.add", case_id, "verdict=%s" % verdict)
    return {"ok": 1, "head": head}


@api_route("/api/v1/review/statement/add")
@wrap_json_api
def api_v1_review_statement_add(viewer, data, link_id):
    """The participant's response (MODERATION.md §5.4). The subject, the
    opener and the moderators may answer; nobody else may speak for
    someone who is not present."""
    if not viewer:
        return {"ok": 0, "error": "authentication required", "code": 401}
    if not rate_ok(viewer, "_review_statement", 60, 60):
        return {"ok": 0, "error": "rate limited", "code": 429}
    case_id = (data.get("case_id") or "").strip().lower()
    row = _review_case_row(case_id)
    if row is None:
        return {"ok": 0, "error": "no such case", "code": 404}
    if not _review_is_party(viewer, row):
        return {"ok": 0, "error": "not a party to this case", "code": 403}
    if row["status"] != "open":
        return {"ok": 0, "error": "case is closed", "code": 409}
    body = (data.get("body") or "").strip()
    if not body or len(body) > REVIEW_MAX_BODY:
        return {"ok": 0, "error": "bad body", "code": 400}
    head = _review_event(case_id, "statement.added", viewer, {})
    store.review_statement_set(db, db_lock, case_id, viewer, body, head)
    return {"ok": 1, "head": head}


@api_route("/api/v1/review/case/close")
@wrap_json_api
def api_v1_review_case_close(viewer, data, link_id):
    """Close a case with its outcome. The closing is an event like any
    other, and the record stays readable to its parties afterwards."""
    if not viewer:
        return {"ok": 0, "error": "authentication required", "code": 401}
    refusal = _refuse_automation(viewer, data, "close a case")
    if refusal is not None:
        return refusal
    if not is_moderator(viewer):
        return {"ok": 0, "error": "moderator required", "code": 403}
    case_id = (data.get("case_id") or "").strip().lower()
    row = _review_case_row(case_id)
    if row is None:
        return {"ok": 0, "error": "no such case", "code": 404}
    if row["status"] != "open":
        return {"ok": 0, "error": "case is already closed", "code": 409}
    outcome = (data.get("outcome") or "").strip().lower()
    if outcome not in ("upheld", "rejected", "escalated", "withdrawn"):
        return {"ok": 0, "error": "bad outcome", "code": 400}
    head = _review_event(case_id, "case.closed", viewer, {"outcome": outcome})
    store.review_case_status_set(db, db_lock, case_id, "closed")
    _audit(viewer, "review.case.close", case_id, "outcome=%s" % outcome)
    return {"ok": 1, "head": head}


CASEBOOK_FORMAT = "sHades-casebook-v1"
CASEBOOK_MAX_EVENTS = 512
CASEBOOK_MAX_BYTES = 512 * 1024


def _casebook_document(viewer, row, events):
    """The portable record (MODERATION.md §6.1): the case's fields, its
    chain verbatim, and the head that identifies it. `signature` is
    reserved for M5 (signed publication); until then the chain's head
    digest is what identifies the document."""
    doc = {
        "format": CASEBOOK_FORMAT,
        "case": {
            "case_id": row["case_id"],
            "title": row["title"],
            "summary": row["summary"],
            "subject": row["subject_hash"],
            "opened_by": row["opened_by"],
            "opened_at": row["opened_at"],
            "status": row["status"],
            "community": row["community"],
        },
        "events": [{"seq": e["seq"], "ts": e["ts"], "type": e["type"],
                    "actor": e["actor"], "payload": e["payload"],
                    "prev_hash": e["prev_hash"], "event_hash": e["event_hash"]}
                   for e in events],
        "head": row["head_hash"],
        "publisher": viewer,
        "published_at": now(),
        "signature": "",
        "signer_key": "",
        "signer_public_key": "",
    }
    # the community signs the document (the signature covers the document
    # without the signature fields themselves)
    signer_key, signer_pub, signature = _community_sign_document(doc)
    doc["signer_key"] = signer_key or ""
    doc["signer_public_key"] = signer_pub or ""
    doc["signature"] = signature or ""
    return doc


@api_route("/api/v1/review/casebook/export")
@wrap_json_api
def api_v1_review_casebook_export(viewer, data, link_id):
    """Export a case as a portable casebook. Only a party may export:
    a casebook carries the same confidentiality as the case."""
    if not viewer:
        return {"ok": 0, "error": "authentication required", "code": 401}
    case_id = (data.get("case_id") or "").strip().lower()
    row = _review_case_row(case_id)
    if row is None:
        return {"ok": 0, "error": "no such case", "code": 404}
    if not _review_is_party(viewer, row):
        return {"ok": 0, "error": "not a party to this case", "code": 403}
    events = store.review_case_events(db, db_lock, case_id, CASEBOOK_MAX_EVENTS)
    return {"ok": 1, "casebook": _casebook_document(viewer, row, events)}


@api_route("/api/v1/review/casebook/import")
@wrap_json_api
def api_v1_review_casebook_import(viewer, data, link_id):
    """Import a casebook from another community (MODERATION.md §6.2).

    The document's chain is verified HERE before anything is written: a
    broken chain is refused. A chain that diverges from the local one is
    reported as a conflict with both heads named — it is never merged
    silently (§6.3). The import is attributable to the importer, and the
    publisher named in the document is kept with the record."""
    if not viewer:
        return {"ok": 0, "error": "authentication required", "code": 401}
    doc = data.get("casebook")
    if not isinstance(doc, dict):
        return {"ok": 0, "error": "no casebook", "code": 400}
    if doc.get("format") != CASEBOOK_FORMAT:
        return {"ok": 0, "error": "unknown casebook format", "code": 400}
    raw_events = doc.get("events")
    if not isinstance(raw_events, list) or not raw_events:
        return {"ok": 0, "error": "no events", "code": 400}
    if len(raw_events) > CASEBOOK_MAX_EVENTS:
        return {"ok": 0, "error": "casebook too large", "code": 413}
    if len(json.dumps(doc)) > CASEBOOK_MAX_BYTES:
        return {"ok": 0, "error": "casebook too large", "code": 413}
    signature = str(doc.get("signature") or "")
    signer_key = str(doc.get("signer_key") or "")
    signer_pub = str(doc.get("signer_public_key") or "")
    if signature:
        if not signer_pub:
            return {"ok": 0, "error": "signed casebook without a public key",
                    "code": 400}
        try:
            sig_bytes = bytes.fromhex(signature)
            pub_bytes = bytes.fromhex(signer_pub)
        except ValueError:
            return {"ok": 0, "error": "bad signature encoding", "code": 400}
        if not governance_keys.verify(
                pub_bytes,
                governance_keys.canonical_document_bytes(doc), sig_bytes):
            return {"ok": 0, "error": "casebook signature does not verify",
                    "code": 400}
        known = store.community_key_row(db, db_lock, signer_key)
        if known is not None and known["state"] == store.KEY_STATE_REVOKED:
            return {"ok": 0, "error": "casebook is signed by a revoked key",
                    "code": 400}
    case_fields = doc.get("case") if isinstance(doc.get("case"), dict) else {}
    case_id = (case_fields.get("case_id") or "").strip().lower()
    if not re.match(r"^[0-9a-f]{32}$", case_id):
        return {"ok": 0, "error": "bad case id", "code": 400}
    events = []
    for i, e in enumerate(raw_events):
        if not isinstance(e, dict):
            return {"ok": 0, "error": "bad event", "code": 400}
        try:
            events.append({
                "seq": int(e["seq"]), "ts": float(e["ts"]),
                "type": str(e["type"])[:64], "actor": str(e["actor"])[:64],
                "payload": str(e["payload"])[:8000],
                "prev_hash": str(e.get("prev_hash") or "")[:64],
                "event_hash": str(e["event_hash"])[:64]})
        except (KeyError, TypeError, ValueError):
            return {"ok": 0, "error": "bad event", "code": 400}
        if events[-1]["seq"] != i:
            return {"ok": 0, "error": "events are not sequential", "code": 400}
    head = str(doc.get("head") or "")[:64]
    publisher = str(doc.get("publisher") or "")[:64]
    source_community = str(case_fields.get("community") or "")[:64]
    # verify the document's own chain before writing anything
    prev = ""
    for e in events:
        if (e["prev_hash"] or "") != prev:
            return {"ok": 0, "error": "casebook chain is broken",
                    "code": 400, "at": e["seq"]}
        expect = store.review_event_hash(case_id, e["seq"], e["ts"],
                                         e["type"], e["actor"], e["payload"],
                                         prev)
        if expect != e["event_hash"]:
            return {"ok": 0, "error": "casebook chain is broken",
                    "code": 400, "at": e["seq"]}
        prev = e["event_hash"]
    if head and prev != head:
        return {"ok": 0, "error": "casebook head does not match",
                "code": 400}
    # the budget is charged only after the document's chain and
    # signature have been verified — a document we refuse costs nothing
    refusal = _budget_spend(viewer, "casebook", 1 + len(events) // 16)
    if refusal is not None:
        return refusal
    status, detail = store.review_case_import(
        db, db_lock, case_id, case_fields, events, head or prev, publisher,
        source_community, GUILD_ID)
    if status == "conflict":
        _audit(viewer, "review.casebook.conflict", case_id,
               "local=%s remote=%s at=%s" % (detail["local_head"][:12],
                                             detail["remote_head"][:12],
                                             detail["diverged_at"]))
        return {"ok": 0, "error": "conflicting casebook", "code": 409,
                "conflict": detail}
    _audit(viewer, "review.casebook.import", case_id,
           "status=%s publisher=%s" % (status, publisher[:12] or "-"))
    return {"ok": 1, "status": status, "case_id": case_id, "detail": detail}


@api_route("/api/v1/review/case/list")
@wrap_json_api
def api_v1_review_case_list(viewer, data, link_id):
    """The cases the viewer may see: their own, plus the ones they
    assess. No global case list — a case is not public."""
    if not viewer:
        return {"ok": 0, "error": "authentication required", "code": 401}
    rows = store.review_case_list(db, db_lock, 64)
    out = []
    for r in rows:
        if _review_is_party(viewer, r):
            out.append({"case_id": r["case_id"], "title": r["title"],
                        "status": r["status"], "opened_by": r["opened_by"],
                        "opened_at": r["opened_at"],
                        "head": store.review_case_head(db, db_lock,
                                                       r["case_id"]),
                        "community": r["community"]})
    return {"ok": 1, "cases": out}


def _on_node_link_established(link):
    """Raw lane: a node link's packets are demuxed for voice-pub and
    video-pub (the relay fallbacks' low-overhead request-free lane)."""
    try:
        link.set_packet_callback(_on_link_voice_pub)
    except Exception as e:
        RNS.log("link packet callback failed: %s" % e, RNS.LOG_ERROR)


def _pretty_lid(lid):
    """prettyhexrep for real link ids; str ids (test lanes) pass through."""
    if isinstance(lid, bytes):
        return RNS.prettyhexrep(lid)
    return str(lid)


def _on_link_voice_pub(plaintext, packet=None):
    """One media tick of relayed voice (k:"voice-pub") or video
    (k:"video-pub", carrying the track name) as a raw link packet. A
    viewer is in at most one voice room (join leaves the others), so
    the room is resolved from the viewer, not carried in the frame: no
    channel field keeps the packet under the link MTU."""
    try:
        frame = msgpack.unpackb(plaintext, raw=False)
    except Exception:
        return
    if not isinstance(frame, dict):
        return
    ktag = frame.get("k")
    if ktag not in ("voice-pub", "video-pub"):
        return
    body = frame.get("body")
    if not isinstance(body, (bytes, bytearray)) or len(body) < 2:
        return
    link = packet.link if packet is not None else None
    viewer = ONLINE_LINKS.get(link.link_id) if link is not None else None
    if not viewer:
        return
    # Raw voice traffic is traffic: feed the same presence stamp the
    # dispatcher feeds on identified requests, so a speaker's relay
    # stream at 10Hz keeps its link live without any api calls.
    with ONLINE_LINKS_LOCK:
        ONLINE_LINK_SPOT[link.link_id] = time.time()
    with VOICE_ROOMS_LOCK:
        room = next((cid for cid, m in VOICE_ROOMS.items() if viewer in m),
                    None)
    if not room:
        return
    if ktag == "voice-pub":
        if not rate_ok(viewer, "_voice_pub", 900, 60):
            return
        n = _push_voice(room, viewer, body)
        RNS.log("voice pub %s from %s -> %d links (%d bytes)"
                % (room[:8], viewer[:8], n, len(body)), RNS.LOG_DEBUG)
        return
    track = frame.get("track")
    if track not in TRACK_KINDS:
        return
    if not rate_ok(viewer, "_video_pub", 3600, 60):
        return
    n = _push_video(room, viewer, track, body)
    RNS.log("video pub %s from %s track %s -> %d links (%d bytes)"
            % (room[:8], viewer[:8], track, n, len(body)), RNS.LOG_DEBUG)


# ---- typing -----------------------------------------------------------------------

@api_route("/api/v1/typing")
@wrap_json_api
def api_v1_typing(viewer, data, link_id):
    cid = data.get("channel")
    active = bool(data.get("active"))
    if not store.channel_exists(db, db_lock, cid):
        return {"ok": 0, "error": "unknown channel", "code": 404}
    if not has_perm(viewer, cid, PERMS["VIEW"]):
        return {"ok": 0, "error": "view permission required", "code": 403}
    with TYPING_LOCK:
        bucket = TYPING.setdefault(cid, {})
        was_active = bucket.get(viewer, 0) >= now()
        if active:
            bucket[viewer] = now() + TYPING_TTL_S
        elif viewer in bucket:
            del bucket[viewer]
    if active != was_active:
        # transitions only: a held-down typing ping refreshes the TTL silently
        _emit_event(cid, "typing", {"user_hash": viewer,
                                    "username": get_username(viewer),
                                    "active": active})
    return {"ok": 1}

# ---- presence ---------------------------------------------------------------------

@api_route("/api/v1/presence")
@wrap_json_api
def api_v1_presence(viewer, data, link_id):
    """Link-derived active users (v0.29) plus the channel each user is
    currently streaming."""
    return {"ok": 1, "mode": "link", "users": _presence_payload(), "now": now()}

# ---- blobs (phase 3): content-addressed image/media get+put ------------------------

def _blob_dir():
    return os.path.join(STORAGE, "blobs")

def _b64_decode(data):
    """Strict base64 (whitespace tolerated around the payload). None on error."""
    if not isinstance(data, str):
        return None
    try:
        blob = base64.b64decode(data.strip(), validate=True)
    except Exception:
        return None
    return blob or None

def _blob_fname(digest):
    """Find a stored blob by its 32-hex digest (ext is content-derived)."""
    if not re.match(r"^[0-9a-f]{32}$", digest or ""):
        return None
    bdir = _blob_dir()
    try:
        for fname in os.listdir(bdir):
            if fname.startswith(digest + "."):
                return fname
    except OSError:
        pass
    # P2 (ephemeral "attachments" mode): the bytes live in the RAM
    # registry, so the disk scan misses -- but the blobs metadata row
    # persists in both modes, and its path is exactly the fname the
    # serve paths (RAM-first, then disk) use.
    row = store.blob_path(db, db_lock, digest)
    if row and row["path"]:
        return row["path"]
    return None

# ---- ephemeral attachment mode (P2): RAM registry, disk untouched -------
# tay (plan_admin v1.1): the "attachments" config governs where blob
# bytes land. "saved" = today's law (content-addressed files on disk,
# DB carries only metadata). "ephemeral" = bytes live in this RAM
# registry keyed by digest {bytes, ts, name, mime, by}, TTL-swept by the
# 1 s reaper, hard-capped with LRU eviction; serve paths resolve
# RAM-first, then disk. Flipping back to "saved" restores disk commits
# for NEW uploads; existing stored blobs keep serving untouched.

ATT_RAM_TTL = 6 * 3600          # seconds an ephemeral blob lives
ATT_RAM_MAX_BYTES = 32 * 1024 * 1024
ATT_RAM = {}                    # digest -> {bytes, ts, name, mime, by}
ATT_RAM_LOCK = threading.Lock()


def _attachment_mode():
    """Live config read: every upload/commit checks the CURRENT value,
    so a flip binds on the next request with no restart."""
    try:
        return ("ephemeral" if _cfg_get("attachments", "saved")
                == "ephemeral" else "saved")
    except Exception:
        return "saved"


def _att_ram_sweep():
    """Drop TTL-expired RAM blobs; runs in the 1 s reaper loop."""
    try:
        deadline = now() - ATT_RAM_TTL
    except Exception:
        return 0
    with ATT_RAM_LOCK:
        stale = [k for k, v in ATT_RAM.items() if v["ts"] < deadline]
        for k in stale:
            del ATT_RAM[k]
    return len(stale)


def _att_ram_put(digest, blob, name, mime, by):
    """Insert an ephemeral blob, LRU-evicting to stay under the cap."""
    with ATT_RAM_LOCK:
        deadline = now() - ATT_RAM_TTL
        for k in [k for k, v in ATT_RAM.items() if v["ts"] < deadline]:
            del ATT_RAM[k]
        if digest not in ATT_RAM:
            while (sum(len(v["bytes"]) for v in ATT_RAM.values())
                   + len(blob) > ATT_RAM_MAX_BYTES and ATT_RAM):
                oldest = min(ATT_RAM, key=lambda k: ATT_RAM[k]["ts"])
                del ATT_RAM[oldest]
        ATT_RAM[digest] = {"bytes": bytearray(blob), "ts": now(),
                           "name": name, "mime": mime, "by": by}


def _att_ram_get(digest):
    """Return the entry (refreshing its LRU clock) or None."""
    with ATT_RAM_LOCK:
        v = ATT_RAM.get(digest)
        if v is not None:
            v["ts"] = now()
        return v


def _read_slice(fpath, offset, length):
    """Read one chunk of a file. Returns (total, chunk) or (None, None)."""
    try:
        total = os.path.getsize(fpath)
        with open(fpath, "rb") as f:
            f.seek(offset)
            chunk = f.read(length)
        return total, chunk
    except OSError:
        return None, None

def _chunk_params(data):
    """Common offset/length parsing for blob and site gets."""
    try:
        offset = int(data.get("offset", 0))
    except (TypeError, ValueError):
        offset = 0
    try:
        length = int(data.get("len", BLOB_CHUNK_DEFAULT))
    except (TypeError, ValueError):
        length = BLOB_CHUNK_DEFAULT
    offset = max(0, offset)
    length = min(max(1, length), BLOB_CHUNK_MAX)
    return offset, length

@api_route("/api/v1/blobs/put")
@wrap_json_api
def api_v1_blobs_put(viewer, data, link_id):
    """Upload one content-addressed blob. Returns {blob_id, size, path} —
    reference it from chat posts (attachments: [{blob_id}]) or site pages.
    Rate-limited like posting: 10 uploads / 60 s per user."""
    if not rate_ok(viewer, "_blobs"):
        return {"ok": 0, "error": "rate limited", "code": 429}
    blob = _b64_decode(data.get("data_b64"))
    if blob is None:
        return {"ok": 0, "error": "data_b64 must be valid base64", "code": 400}
    if len(blob) > MAX_ATTACHMENT_SZ:
        return {"ok": 0, "error": "blob too large", "code": 413}
    name = (data.get("name") or "").strip()[:128]
    mime = (data.get("mime") or "").strip()[:64]
    res = _blob_commit(blob, name, mime, by=viewer)
    if res is None:
        return {"ok": 0, "error": "storage failed", "code": 500}
    return res

@api_route("/api/v1/blobs/get")
@wrap_json_api
def api_v1_blobs_get(viewer, data, link_id):
    """Chunked blob read: {blob_id, offset?, len?} ->
    {data_b64, total, offset, eof}. len is capped at BLOB_CHUNK_MAX."""
    digest = (data.get("blob_id") or "").strip().lower()
    fname = _blob_fname(digest)
    if not fname:
        return {"ok": 0, "error": "unknown blob_id", "code": 404}
    offset, length = _chunk_params(data)
    entry = _att_ram_get(digest)
    if entry is not None:
        total = len(entry["bytes"])
        chunk = bytes(entry["bytes"][offset:offset + length])
    else:
        total, chunk = _read_slice(os.path.join(_blob_dir(), fname),
                                   offset, length)
        if total is None:
            return {"ok": 0, "error": "blob unreadable", "code": 500}
    return {"ok": 1, "blob_id": digest, "total": total, "offset": offset,
            "eof": offset + len(chunk) >= total,
            "data_b64": base64.b64encode(chunk).decode("ascii")}

@api_route("/api/v1/att/get")
@wrap_json_api
def api_v1_att_get(viewer, data, link_id):
    """Chunked attachment read: {path, offset?, len?} -> {data_b64,
    total, offset, eof}. The chunked-reader shape of /api/v1/blobs/get,
    keyed by the attachment's /file/attachments/<fname> path.

    Receipt: single-shot attachment fetches hold the entire payload on
    one link receipt with a 15s deadline; a real multi-MB attachment
    from a remote hub overruns the deadline and the embed spins with no
    error surfaced. Stored attachments carry no blob_id in their
    metadata (ingest copies the blob into the attachments dir), so a
    path-keyed slice endpoint is what the receive path can use."""
    fname = ((data.get("path") or "").rsplit("/", 1)[-1]).strip()
    if not re.match(r"^[0-9a-f]{32}\.[a-z0-9]{1,8}$", fname):
        return {"ok": 0, "error": "unknown path", "code": 404}
    if not attachment_visible(viewer, fname):
        return {"ok": 0, "error": "attachment unavailable", "code": 404}
    offset, length = _chunk_params(data)
    entry = _att_ram_get(fname.split(".")[0])
    if entry is not None:
        total = len(entry["bytes"])
        chunk = bytes(entry["bytes"][offset:offset + length])
    else:
        total, chunk = _read_slice(
            os.path.join(STORAGE, "attachments", fname), offset, length)
        if total is None:
            return {"ok": 0, "error": "attachment unreadable", "code": 404}
    return {"ok": 1, "path": "/file/attachments/" + fname, "total": total,
            "offset": offset, "eof": offset + len(chunk) >= total,
            "data_b64": base64.b64encode(chunk).decode("ascii")}

def serve_blob_file(path, data, request_id, link_id, remote_identity, requested_at):
    """Raw /file/blobs/<fname> handler (one per stored blob, attachments
    pattern). Path is the registration key; validate before touching disk.
    Unlike attachments there is no message linkage to gate on, so the
    gate is: an identified link, and nothing else. Anonymous fetches are
    refused. (Per-blob ACLs need blob<->message reference tracking; not
    built. The digest is a 256-bit capability for identified members.)"""
    if viewer_of(remote_identity) is None:
        return b"not found"
    fname = path.rsplit("/", 1)[-1]
    if not re.match(r"^[0-9a-f]{32}\.[a-z0-9]{1,8}$", fname):
        return b"not found"
    entry = _att_ram_get(fname.split(".")[0])
    if entry is not None:
        return bytes(entry["bytes"])
    fpath = os.path.join(_blob_dir(), fname)
    if os.path.isfile(fpath):
        with open(fpath, "rb") as f:
            return f.read()
    return b"not found"


def _blob_commit(blob, name, mime, by=None):
    """Content-address the blob, store it, register its /file/blobs handler
    and return the standard response dict. Shared by the legacy single-shot
    put and the chunked-upload finish; None on storage failure.

    Storage law (tay): files live native on disk as content-addressed
    <sha256>.<ext>; the database carries only name/mime/size/path metadata
    (blobs table), never bytes. Ephemeral "attachments" mode (P2) keeps
    the same law but holds the bytes in ATT_RAM under a TTL instead of
    the disk; serving resolves RAM-first, metadata persists normally."""
    digest = hashlib.sha256(blob).hexdigest()[:32]
    ext = safe_ext(name, mime)
    fname = f"{digest}.{ext}"
    if _attachment_mode() == "ephemeral":
        # P2: bytes stay in RAM under the same law (DB carries metadata
        # only, never bytes); no disk write. Serve paths resolve
        # RAM-first for the digest, while the /file/blobs/<fname>
        # handler below stays registered so remote fetches route and
        # land in the RAM branch -- until the TTL (or the admin flips
        # back to "saved").
        _att_ram_put(digest, blob, name, mime, by)
    else:
        bdir = _blob_dir()
        os.makedirs(bdir, exist_ok=True)
        fpath = os.path.join(bdir, fname)
        if not os.path.exists(fpath):
            try:
                with open(fpath, "wb") as f:
                    f.write(blob)
            except OSError as e:
                RNS.log(f"blob store failed for {fname}: {e}",
                        RNS.LOG_ERROR)
                return None
    if node_destination is not None:
        node_destination.register_request_handler(
            "/file/blobs/" + fname, serve_blob_file,
            allow=RNS.Destination.ALLOW_ALL, auto_compress=32_000_000)
    store.record_blob(db, db_lock, digest, name or fname,
                      EXT_MIME.get(ext, mime or "application/octet-stream"),
                      len(blob), fname, by)
    return {"ok": 1, "blob_id": digest, "size": len(blob),
            "mime": EXT_MIME.get(ext, mime or "application/octet-stream"),
            "name": name or fname, "path": "/file/blobs/" + fname}


# ---- chunked blob uploads (v0.29-c): max payload + automatic chunking ------
# tay: "The payload should be maximum of 10mb & automatically chunked,
# not timer based." The session is byte-offset addressed and every ack
# carries next_offset, so the sender is driven by data — never by a timer.

# upload_id -> {"path","name","mime","size","offset","user","ts"}
BLOB_UPLOADS = {}
BLOB_UPLOADS_LOCK = threading.Lock()


def _blob_staging_dir():
    return os.path.join(_blob_dir(), "staging")


def _reap_stale_uploads():
    """Drop staged uploads with no chunk activity for BLOB_UPLOAD_IDLE_S
    (hygiene for abandoned transfers; not part of the transfer mechanism)."""
    cutoff = now() - BLOB_UPLOAD_IDLE_S
    dead = []
    with BLOB_UPLOADS_LOCK:
        for uid, up in BLOB_UPLOADS.items():
            if up["ts"] < cutoff:
                dead.append((uid, up["path"]))
    for uid, path in dead:
        with BLOB_UPLOADS_LOCK:
            BLOB_UPLOADS.pop(uid, None)
        try:
            os.remove(path)
        except OSError:
            pass
    return [u for u, _ in dead]


@api_route("/api/v1/blobs/put/init")
@wrap_json_api
def api_v1_blobs_put_init(viewer, data, link_id):
    """Open a chunked upload session: {name, mime?, size} ->
    {ok, upload_id, chunk_size, size}. Rejects payloads above MAX_BLOB_SZ
    (10 MB) up front — named failure, no bytes moved."""
    if not rate_ok(viewer, "_blobs"):
        return {"ok": 0, "error": "rate limited", "code": 429}
    try:
        size = int(data.get("size", 0))
    except (TypeError, ValueError):
        size = -1
    if size <= 0:
        return {"ok": 0, "error": "size must be a positive int", "code": 400}
    if size > MAX_BLOB_SZ:
        return {"ok": 0, "error": "payload too large: limit is 10 MB",
                "code": 413}
    name = (data.get("name") or "").strip()[:128]
    mime = (data.get("mime") or "").strip()[:64]
    upload_id = os.urandom(16).hex()
    if _attachment_mode() == "ephemeral":
        # P2: staging stays in RAM too -- init/chunk touch no disk;
        # finish commits the assembled bytes per the mode AT THAT MOMENT
        staging = None
    else:
        sdir = _blob_staging_dir()
        os.makedirs(sdir, exist_ok=True)
        part = os.path.join(sdir, upload_id + ".part")
        with open(part, "wb"):
            pass
        staging = part
    with BLOB_UPLOADS_LOCK:
        BLOB_UPLOADS[upload_id] = {
            "path": staging, "mem": None if staging else bytearray(),
            "name": name, "mime": mime, "size": size,
            "offset": 0, "user": viewer, "ts": now(),
        }
    return {"ok": 1, "upload_id": upload_id, "chunk_size": BLOB_UPLOAD_CHUNK,
            "size": size}


@api_route("/api/v1/blobs/put/chunk")
@wrap_json_api
def api_v1_blobs_put_chunk(viewer, data, link_id):
    """Write one offset-addressed slice of a staged upload:
    {upload_id, offset, data_b64} -> {ok, received, next_offset, eof}.
    Rewriting the same offset is safe, so a retried request cannot corrupt
    the stream."""
    upload_id = (data.get("upload_id") or "").strip()
    with BLOB_UPLOADS_LOCK:
        up = BLOB_UPLOADS.get(upload_id)
    if not up:
        return {"ok": 0, "error": "unknown upload_id", "code": 404}
    if up["user"] != viewer:
        return {"ok": 0, "error": "not your upload", "code": 403}
    chunk = _b64_decode(data.get("data_b64"))
    if chunk is None:
        return {"ok": 0, "error": "data_b64 must be valid base64", "code": 400}
    try:
        offset = int(data.get("offset", -1))
    except (TypeError, ValueError):
        offset = -1
    if offset < 0 or offset > up["size"]:
        return {"ok": 0, "error": "offset out of range", "code": 400}
    if offset + len(chunk) > up["size"]:
        return {"ok": 0, "error": "chunk overruns declared size", "code": 400}
    refusal = _budget_spend(viewer, "upload", 1 + len(chunk) // 65536)
    if refusal is not None:
        return refusal
    if up.get("mem") is not None:
        with BLOB_UPLOADS_LOCK:
            cur = BLOB_UPLOADS.get(upload_id)
            if cur is None:
                return {"ok": 0, "error": "unknown upload_id", "code": 404}
            cur["mem"][offset:offset + len(chunk)] = chunk
        up = cur
    else:
        try:
            with open(up["path"], "r+b") as f:
                f.seek(offset)
                f.write(chunk)
        except OSError as e:
            RNS.log(f"blob chunk write failed ({up['name']}@{offset}): {e}",
                    RNS.LOG_ERROR)
            return {"ok": 0, "error": "storage failed", "code": 500}
    received = offset + len(chunk)
    with BLOB_UPLOADS_LOCK:
        if received > up["offset"]:
            up["offset"] = received
        up["ts"] = now()
    return {"ok": 1, "received": received, "next_offset": received,
            "eof": received >= up["size"], "size": up["size"]}


@api_route("/api/v1/blobs/put/finish")
@wrap_json_api
def api_v1_blobs_put_finish(viewer, data, link_id):
    """Commit a staged upload: {upload_id} -> same shape as blobs/put.
    Content-addresses the assembled bytes (sha256), so the returned
    blob_id is identical to a legacy single-shot put of the same payload."""
    upload_id = (data.get("upload_id") or "").strip()
    with BLOB_UPLOADS_LOCK:
        up = BLOB_UPLOADS.pop(upload_id, None)
    if not up:
        return {"ok": 0, "error": "unknown upload_id", "code": 404}
    if up["user"] != viewer:
        with BLOB_UPLOADS_LOCK:
            BLOB_UPLOADS[upload_id] = up
        return {"ok": 0, "error": "not your upload", "code": 403}
    if up["offset"] < up["size"]:
        return {"ok": 0, "error": "incomplete upload "
                f"({up['offset']}/{up['size']} bytes)", "code": 400,
                "received": up["offset"]}
    if up.get("mem") is not None:
        with BLOB_UPLOADS_LOCK:
            blob = bytes(up["mem"])
    else:
        try:
            with open(up["path"], "rb") as f:
                blob = f.read()
        except OSError as e:
            RNS.log(f"blob finish read failed ({up['name']}): {e}",
                    RNS.LOG_ERROR)
            return {"ok": 0, "error": "storage failed", "code": 500}
    if len(blob) != up["size"]:
        return {"ok": 0, "error": "staged bytes do not match declared size",
                "code": 400}
    res = _blob_commit(blob, up["name"], up["mime"], by=up["user"])
    try:
        if up.get("path"):
            os.remove(up["path"])
    except OSError:
        pass
    if res is None:
        return {"ok": 0, "error": "storage failed", "code": 500}
    return res


# ---- chat posts over v1 JSON (phase 3): inline or blob-referenced attachments ------

def _resolve_v1_attachments(atts):
    """v1 attachment entries: {name, mime, data_b64} (inline) or
    {name?, mime?, blob_id} (reference an earlier blobs/put upload).
    Returns (triples, error) — triples are the [name, mime, bytes] lists
    ingest() expects."""
    triples = []
    for att in (atts or [])[:MAX_ATTACHMENTS]:
        if not isinstance(att, dict):
            return None, "each attachment must be an object"
        name = (att.get("name") or "").strip()[:128]
        mime = (att.get("mime") or "").strip()[:64]
        if att.get("data_b64") is not None:
            blob = _b64_decode(att.get("data_b64"))
            if blob is None:
                return None, "attachment data_b64 must be valid base64"
        elif att.get("blob_id"):
            bid = (att.get("blob_id") or "").strip().lower()
            fname = _blob_fname(bid)
            if not fname:
                return None, "unknown blob_id: " + bid[:12]
            entry = _att_ram_get(bid)
            if entry is not None:
                blob = bytes(entry["bytes"])
                # the RAM registry carries the upload's original
                # metadata; prefer it over the content-derived fname
                name = name or (entry.get("name") or None)
                mime = mime or (entry.get("mime") or None)
            else:
                try:
                    with open(os.path.join(_blob_dir(), fname), "rb") as f:
                        blob = f.read()
                except OSError:
                    return None, "blob unreadable"
            ext = fname.rsplit(".", 1)[-1]
            mime = mime or EXT_MIME.get(ext, "application/octet-stream")
            name = name or fname
        else:
            return None, "attachment needs data_b64 or blob_id"
        if len(blob) > MAX_ATTACHMENT_SZ:
            return None, "attachment too large (max %d MB)" % (
                MAX_ATTACHMENT_SZ // (1024 * 1024),)
        triples.append([name or "attachment.bin", mime or "application/octet-stream", blob])
    return triples, None

@api_route("/api/v1/post")
@wrap_json_api
def api_v1_post(viewer, data, link_id):
    """JSON chat post: {channel, content, attachments?: [{data_b64|blob_id, ...}]}.
    Same ingest path as the msgpack /api/post (rate limit, moderation, ledger)."""
    cid = data.get("channel")
    content = data.get("content")
    if not store.channel_exists(db, db_lock, cid):
        return {"ok": 0, "error": "unknown channel", "code": 404}
    if not isinstance(content, str):
        return {"ok": 0, "error": "empty content", "code": 400}
    triples, err = _resolve_v1_attachments(data.get("attachments"))
    if err:
        return {"ok": 0, "error": err, "code": 400}
    if not content.strip() and not triples:
        return {"ok": 0, "error": "empty content", "code": 400}
    if not rate_ok(viewer, cid):
        return {"ok": 0, "error": "rate limited", "code": 429}
    msg_id = ingest(cid, viewer, content, attachments=triples)
    if msg_id is None:
        return {"ok": 0, "error": "rejected", "code": 400}
    atts = store.message_attachments(db, db_lock, msg_id)
    return {"ok": 1, "msg_id": msg_id,
            "attachments": [{"name": a["name"], "mime": a["mime"], "size": a["size"],
                             "path": "/file/attachments/" + a["path"]} for a in atts]}

# ---- site channels (phase 4): micron pages + media under a manifest ----------------

def _site_root():
    return os.path.join(STORAGE, "sites")

def _site_safe_rel(path):
    """Validate a site resource path. Returns the relative path (no leading
    slash) or None. Rejects traversal, backslashes and empty segments."""
    if not path or not SITE_PATH_RE.match(path):
        return None
    rel = path.lstrip("/")
    if not rel or ".." in rel.split("/") or any(not seg for seg in rel.split("/")):
        return None
    return rel

def _site_file_path(cid, rel):
    """Resolve a site resource only if it stays beneath this channel's root.
    commonpath, not realpath.startswith: a realpath prefix also matches
    sibling directories (sites/ab accepts sites/abc/x that startswith(root)),
    and differing drives raise ValueError on Windows. (tay fork tier-1)"""
    root = os.path.realpath(os.path.join(_site_root(), cid))
    path = os.path.realpath(os.path.join(root, rel))
    try:
        inside = os.path.commonpath((root, path)) == root
    except ValueError:
        inside = False
    if not inside:
        return None
    return path

# Starter page for fresh site channels (tay: creating a site used to
# leave the channel rendering "loading site..." forever, because no
# resource existed to fetch). Micron grammar per micron.py: heading
# lines start with '>', separators '-', directives '#!k=v', links
# [label`target]. Headings parse via micron.py:184.
DEFAULT_SITE_INDEX_MU = (
    "#!c=0\n"
    "> A fresh sHades site\n"
    "-\n"
    "This channel is a micron site. Pages live as site resources\n"
    "served from this guild; the default template at /index.mu\n"
    "stands in until you publish your own pages.\n"
    "-\n"
    "Quick micron form:\n"
    "`!bold!` `*italic*` `_underline_` `F8a8`code`f`\n"
    "[publish with site/put `/index.mu]\n"
)


def _seed_default_site(cid):
    """Seed a fresh site channel with the default template /index.mu,
    through the same storage path and handler registration as
    site/put. Best-effort: the channel row already committed, so a
    seed failure is logged, not fatal -- the client renders its
    empty-state page instead (that leg covers this branch)."""
    fpath = _site_file_path(cid, "index.mu")
    if fpath is None:
        return
    os.makedirs(os.path.dirname(fpath), exist_ok=True)
    try:
        with open(fpath, "wb") as f:
            f.write(DEFAULT_SITE_INDEX_MU.encode("utf-8"))
    except OSError as e:
        RNS.log(f"default site seed failed {cid}: {e}", RNS.LOG_ERROR)
        return
    if node_destination is not None:
        node_destination.register_request_handler(
            f"/file/sites/{cid}/index.mu", serve_site_file,
            allow=RNS.Destination.ALLOW_ALL, auto_compress=32_000_000)
    RNS.log(f"site channel seeded: {cid}/index.mu", RNS.LOG_INFO)

def _site_channel(cid):
    r = store.channel_row(db, db_lock, cid)
    return r if (r and r["kind"] == "site") else None

@api_route("/api/v1/site/put")
@wrap_json_api
def api_v1_site_put(viewer, data, link_id):
    """Store one site resource (micron page, image, audio, video).
    {channel, path, data_b64, mime?} -> registers /file/sites/<cid>/<path> and
    emits a site_patch event on the channel stream. P7b: moderator OR the
    caller carries the channel-scoped PERMS["SITE_EDIT"] (channel_overwrites).
    Wikipedia-style: the granted bits, not the moderator list, write the
    channel's wiki."""
    cid = data.get("channel")
    if not _site_channel(cid):
        return {"ok": 0, "error": "unknown or non-site channel", "code": 404}
    if not (is_moderator(viewer) or has_perm(viewer, cid, PERMS["SITE_EDIT"])):
        return {"ok": 0, "error": "site edit permission required", "code": 403}
    rel = _site_safe_rel(data.get("path"))
    if not rel:
        return {"ok": 0, "error": "invalid resource path", "code": 400}
    if not rate_ok(viewer, cid):
        return {"ok": 0, "error": "rate limited", "code": 429}
    blob = _b64_decode(data.get("data_b64"))
    if blob is None:
        return {"ok": 0, "error": "data_b64 must be valid base64", "code": 400}
    if len(blob) > MAX_ATTACHMENT_SZ:
        return {"ok": 0, "error": "resource too large", "code": 413}
    fpath = _site_file_path(cid, rel)
    if fpath is None:
        return {"ok": 0, "error": "invalid resource path", "code": 400}
    os.makedirs(os.path.dirname(fpath), exist_ok=True)
    try:
        with open(fpath, "wb") as f:
            f.write(blob)
    except OSError as e:
        RNS.log(f"site store failed {cid}/{rel}: {e}", RNS.LOG_ERROR)
        return {"ok": 0, "error": "storage failed", "code": 500}
    reg_path = f"/file/sites/{cid}/{rel}"
    if node_destination is not None:
        node_destination.register_request_handler(
            reg_path, serve_site_file,
            allow=RNS.Destination.ALLOW_ALL, auto_compress=32_000_000)
    ext = rel.rsplit(".", 1)[-1].lower() if "." in rel else ""
    mime = (data.get("mime") or "").strip()[:64] or EXT_MIME.get(ext, "application/octet-stream")
    _emit_event(cid, "site_patch", {"path": "/" + rel, "mime": mime, "size": len(blob)})
    return {"ok": 1, "channel": cid, "path": "/" + rel, "size": len(blob),
            "mime": mime, "file_path": reg_path}

@api_route("/api/v1/site/get")
@wrap_json_api
def api_v1_site_get(viewer, data, link_id):
    """Chunked site resource read: {channel, path, offset?, len?}."""
    cid = data.get("channel")
    if not _site_channel(cid):
        return {"ok": 0, "error": "unknown or non-site channel", "code": 404}
    if not has_perm(viewer, cid, PERMS["VIEW"]):
        return {"ok": 0, "error": "view permission required", "code": 403}
    rel = _site_safe_rel(data.get("path"))
    if not rel:
        return {"ok": 0, "error": "invalid resource path", "code": 400}
    fpath = _site_file_path(cid, rel)
    if fpath is None:
        return {"ok": 0, "error": "invalid resource path", "code": 400}
    # The read verdict rides the not-found response too (tay's device
    # receipt: an admin on an empty site had no widget anywhere). The
    # empty-state leg is the creation door; the viewer must know here
    # whether they may enter it.
    can_edit = is_moderator(viewer) or has_perm(viewer, cid, PERMS["SITE_EDIT"])
    offset, length = _chunk_params(data)
    total, chunk = _read_slice(fpath, offset, length)
    if total is None:
        return {"ok": 0, "error": "resource not found", "code": 404,
                "can_edit": bool(can_edit)}
    ext = rel.rsplit(".", 1)[-1].lower() if "." in rel else ""
    return {"ok": 1, "channel": cid, "path": "/" + rel, "total": total,
            "offset": offset, "eof": offset + len(chunk) >= total,
            "mime": EXT_MIME.get(ext, "application/octet-stream"),
            "can_edit": bool(can_edit),
            "data_b64": base64.b64encode(chunk).decode("ascii")}

@api_route("/api/v1/site/applet_manifest")
@wrap_json_api
def api_v1_site_applet_manifest(viewer, data, link_id):
    """The SIGNED applet manifest for a .wasm resource: {channel, path}.

    The hub signs the manifest's declared capabilities for THIS viewer
    (scope: the wasm path), so page bytes cannot widen their own
    permissions. A manifest that declares no registered capability is
    served UNSIGNED -- the client then refuses the applet (fail-closed).
    The hub never executes applet code; the client does."""
    cid = data.get("channel")
    if not _site_channel(cid):
        return {"ok": 0, "error": "unknown or non-site channel", "code": 404}
    if not has_perm(viewer, cid, PERMS["VIEW"]):
        return {"ok": 0, "error": "view permission required", "code": 403}
    rel = _site_safe_rel(data.get("path"))
    if not rel or not rel.lower().endswith(".wasm"):
        return {"ok": 0, "error": "invalid applet path", "code": 400}
    # Opt-in per channel (spec section 9.1, decided: DEFAULT OFF). A
    # channel's site manifest carries {"applets": true} to allow applets;
    # without it the hub signs nothing and the client refuses.
    try:
        row = store.channel_row(db, db_lock, cid)
        channel_manifest = json.loads((row or {}).get("manifest") or "{}")
    except Exception:
        channel_manifest = {}
    if not isinstance(channel_manifest, dict) or not channel_manifest.get(
            "applets"):
        return {"ok": 0, "error": "applets are disabled for this channel",
                "code": 403}
    # the manifest sits beside the module: foo.wasm -> foo.applet.json
    fpath = _site_file_path(cid, rel[:-5] + ".applet.json")
    if fpath is None or not os.path.isfile(fpath):
        return {"ok": 0, "error": "applet manifest not found", "code": 404}
    try:
        with open(fpath, encoding="utf-8") as f:
            manifest = json.load(f)
    except Exception:
        return {"ok": 0, "error": "applet manifest is not valid json",
                "code": 400}
    if not isinstance(manifest, dict):
        return {"ok": 0, "error": "applet manifest must be an object",
                "code": 400}
    secret = applet_grants.ensure_secret(_cfg_get, _cfg_set)
    try:
        signed = applet_grants.sign_manifest(secret, "/" + rel, viewer,
                                             manifest)
    except ValueError:
        signed = manifest        # no registered capability: served unsigned
    return {"ok": 1, "channel": cid, "path": "/" + rel, "manifest": signed}

@api_route("/api/v1/site/manifest")
@wrap_json_api
def api_v1_site_manifest(viewer, data, link_id):
    """Get a site channel's manifest: {channel} -> {manifest}."""
    cid = data.get("channel")
    r = store.channel_row(db, db_lock, cid)
    if not r or r["kind"] != "site":
        return {"ok": 0, "error": "unknown or non-site channel", "code": 404}
    try:
        manifest = json.loads(r["manifest"] or "{}")
    except Exception:
        manifest = {}
    return {"ok": 1, "channel": cid, "manifest": manifest}

@api_route("/api/v1/site/manifest_put")
@wrap_json_api
def api_v1_site_manifest_put(viewer, data, link_id):
    """Update a site manifest: {channel, manifest} — emits a site_patch
    event carrying the manifest so open clients re-theme. P7b: moderator OR
    the channel-scoped PERMS["SITE_EDIT"], same gate as site/put."""
    cid = data.get("channel")
    if not _site_channel(cid):
        return {"ok": 0, "error": "unknown or non-site channel", "code": 404}
    if not (is_moderator(viewer) or has_perm(viewer, cid, PERMS["SITE_EDIT"])):
        return {"ok": 0, "error": "site edit permission required", "code": 403}
    manifest = data.get("manifest")
    if not isinstance(manifest, dict):
        return {"ok": 0, "error": "manifest must be an object", "code": 400}
    store.set_channel_manifest(db, db_lock, cid, json.dumps(manifest)[:4096])
    _emit_event(cid, "site_patch", {"manifest": manifest})
    return {"ok": 1, "channel": cid, "manifest": manifest}

def serve_site_file(path, data, request_id, link_id, remote_identity, requested_at):
    """Raw /file/sites/<cid>/<rel> handler. The registration key IS the path,
    but re-validate anyway: the resolved file must stay inside sites/<cid>."""
    m = re.match(r"^/file/sites/([0-9a-f]{64})/(.+)$", path or "")
    if not m:
        return b"not found"
    cid, rel = m.group(1), m.group(2)
    if not _site_safe_rel("/" + rel):
        return b"not found"
    if not page_can_view(viewer_of(remote_identity), cid):
        return b"not found"
    fpath = _site_file_path(cid, rel)
    if fpath and os.path.isfile(fpath):
        with open(fpath, "rb") as f:
            return f.read()
    return b"not found"

# ---- term channels (phase 5): guild console sessions over the stream ---------------

TERM_SESSIONS = {}                     # session_id -> session dict
TERM_SESSIONS_LOCK = threading.Lock()
_GUILD_BOOT = now()                    # updated in run(); uptime command

_TERM_ANSI_RE = re.compile(
    r"\x1b\[[0-9;?]*[a-zA-Z]"                 # CSI sequences (ESC [ ... letter)
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?"    # OSC sequences (ESC ] ... BEL)
    r"|\x1b.")                                # remaining single-char escapes
_TERM_CTRL_RE = re.compile(r"[\x00-\x08\x0b-\x1c\x7f]")   # keep \t (09) and \n

def _term_sanitize(s):
    """Strip whole ANSI escape sequences first, then any other control
    characters. Keeps printable text and tabs only."""
    return _TERM_CTRL_RE.sub("", _TERM_ANSI_RE.sub("", s))

def _term_emit(session, text, clear=False):
    data = {"session": session["id"],
            "text": _term_sanitize(text)[:4000]}
    if clear:
        # structured clear (the client wipes its buffer) — never ANSI
        data["clear"] = True
    _emit_event(session["channel"], "term_data", data)

def _term_purge_idle():
    """Close sessions idle past TERM_IDLE_S. Called on every term request."""
    cutoff = now() - TERM_IDLE_S
    with TERM_SESSIONS_LOCK:
        dead = [sid for sid, s in TERM_SESSIONS.items() if s["last_seen"] < cutoff]
        for sid in dead:
            s = TERM_SESSIONS.pop(sid)
            _term_emit(s, "\r\n[session closed: idle]\r\n")
    return dead

def _term_prompt():
    return "\r\n> "

def _resolve_user(token):
    """32-hex hash passthrough, else exact-username (NOCASE) lookup."""
    token = (token or "").strip()
    if re.match(r"^[0-9a-f]{32}$", token):
        return token
    row = store.user_by_username(db, db_lock, token)
    return row["dest_hash"] if row else None

def _dispatch_command(viewer, line):
    """Run one console/slash command as `viewer`. Returns
    {"out": str, "clear": bool, "quit": bool} — no emission, no session side
    effects; the term console and /api/v1/command decide how to deliver.
    Moderator denials come back as plain output (Discord-style ephemeral)."""
    cmd, _, arg = line.strip().partition(" ")
    cmd = cmd.strip().lower()
    arg = arg.strip()
    out = ""
    if cmd == "":
        pass
    elif cmd in ("help", "?"):
        out = ("\r\n".join([
            "commands:",
            "  help                this list",
            "  who                 who is online (and where they are)",
            "  channels            channel index",
            "  msg <channel> <text>   post <text> to an existing channel",
            "  info <channel>      channel details",
            "  presence            the active user list",
            "  uptime              guild uptime",
            "  create <name> [kind]   new channel (site/term: moderator)",
            "  delete <channel>    delete a channel (moderator)",
            "  rename <channel> <name>   rename (moderator)",
            "  topic <channel> <text>    set the channel topic (moderator)",
            "  ban <user> / unban <user>        moderator",
            "  mute <user> / unmute <user>      moderator",
            "  clear               clear the terminal",
            "  quit                close this session",
        ]))
    elif cmd == "who":
        users = online_users()
        if not users:
            out = "nobody online"
        else:
            active = _active_channels_by_user()
            out = "\r\n".join(
                "  %s  node %s  in %s" % (
                    u["username"], u["node_hash"][:12],
                    channel_name(active.get(u["user_hash"], "")) or "-")
                for u in sorted(users.values(), key=lambda x: x["username"].lower()))
    elif cmd == "channels":
        rows = store.list_channel_name_kind(db, db_lock)
        out = "\r\n".join("  #%s (%s)" % (r["name"], r["kind"]) for r in rows) or "  (none)"
    elif cmd == "msg":
        chan, _, text = arg.partition(" ")
        chan = chan.lstrip("#").strip()
        text = text.strip()
        if not chan or not text:
            out = "usage: msg <channel> <text>"
        else:
            row = store.channel_id_by_name(db, db_lock, chan)
            if not row:
                out = "unknown channel: #%s" % chan
            elif not rate_ok(viewer, row["id"]):
                out = "rate limited"
            else:
                mid = ingest(row["id"], viewer, text)
                out = "posted to #%s" % chan if mid else "rejected"
    elif cmd == "info":
        chan = arg.lstrip("#").strip()
        row = store.channel_by_name(db, db_lock, chan)
        if not row:
            out = "unknown channel: #%s" % chan
        else:
            out = "  #%s  %s  seq %d%s" % (chan, row["kind"], get_seq(row["id"]),
                                           ("  topic: " + row["topic"])
                                           if row["topic"] else "")
    elif cmd == "presence":
        users = _presence_payload()
        out = "\r\n".join(
            "  %s%s" % (u["username"],
                       "  in " + channel_name(u["active_channel"])
                       if u.get("active_channel") else "")
            for u in users) or "  nobody online"
    elif cmd == "uptime":
        secs = int(now() - _GUILD_BOOT)
        out = "up %dd %dh %dm" % (secs // 86400, (secs % 86400) // 3600,
                                  (secs % 3600) // 60)
    elif cmd == "create":
        name, _, kind = arg.partition(" ")
        cid, err = _create_channel_txn(viewer, name.strip(), kind.strip().lower() or "chat")
        out = ("created #%s" % name.strip()) if cid else err
    elif cmd == "delete":
        chan = arg.lstrip("#").strip()
        row = store.channel_id_by_name(db, db_lock, chan)
        if not row:
            out = "unknown channel: #%s" % chan
        else:
            err, name = _delete_channel_txn(row["id"], viewer)
            out = "deleted #%s" % (name or chan) if not err else err
    elif cmd == "rename":
        chan, _, new = arg.partition(" ")
        new = new.strip()
        if not re.match(r"^[a-zA-Z0-9_\-\s]{1,32}$", chan) or \
                not re.match(r"^[a-zA-Z0-9_\-]{1,32}$", new):
            out = "usage: rename <channel> <newname>"
        else:
            row = store.channel_id_by_name(db, db_lock, chan.lstrip("#").strip())
            if not row:
                out = "unknown channel: #%s" % chan
            elif not has_perm(viewer, row["id"], PERMS["MANAGE_CHANNEL"]):
                out = "manage channel permission required"
            elif store.channel_name_taken(db, db_lock, new, row["id"]):
                out = "name already taken"
            else:
                store.rename_channel(db, db_lock, new, row["id"])
                _emit_event(row["id"], "channels_changed",
                            {"channel": new}, guild_wide=True)
                out = "renamed #%s -> #%s" % (chan, new)
    elif cmd == "topic":
        chan, _, text = arg.partition(" ")
        text = text.strip()[:200]
        row = store.channel_id_by_name(db, db_lock, chan.lstrip("#").strip())
        if not row:
            out = "unknown channel: #%s" % chan
        elif not has_perm(viewer, row["id"], PERMS["MANAGE_CHANNEL"]):
            out = "manage channel permission required"
        else:
            store.set_channel_topic(db, db_lock, row["id"], text or None)
            _emit_event(row["id"], "channels_changed",
                        {"channel": chan.lstrip("#").strip()},
                        guild_wide=True)
            out = ("topic set on #%s: %s" % (chan, text)) if text \
                else "topic cleared on #%s" % chan
    elif cmd in ("ban", "mute", "unban", "unmute"):
        target = _resolve_user(arg)
        if not is_moderator(viewer):
            out = "moderator required"
        elif not target:
            out = "unknown user: %s" % arg
        elif target == viewer:
            out = "cannot moderate yourself"
        else:
            name = get_username(target)
            if cmd == "ban":
                ban_user(target, "banned by %s" % viewer[:12])
            elif cmd == "mute":
                mute_user(target, "muted by %s" % viewer[:12], viewer)
            elif cmd == "unban":
                unban_user(target)
            else:
                unmute_user(target)
            out = "%s %s" % ({"ban": "banned", "mute": "muted",
                              "unban": "unbanned", "unmute": "unmuted"}[cmd], name)
    elif cmd == "clear":
        return {"out": "", "clear": True, "quit": False}
    elif cmd in ("quit", "exit"):
        return {"out": "[session closed]", "clear": False, "quit": True}
    else:
        out = "unknown command: %s (try help)" % cmd
    return {"out": out, "clear": False, "quit": False}

def _term_execute(session, line):
    """Console wrapper: run one command, emit output (+ prompt) as term_data."""
    res = _dispatch_command(session["user_hash"], line)
    if res["quit"]:
        with TERM_SESSIONS_LOCK:
            TERM_SESSIONS.pop(session["id"], None)
        _term_emit(session, "\r\n[session closed]")
        return
    if res["clear"]:
        _term_emit(session, "", clear=True)
        _term_emit(session, _term_prompt())
        return
    _term_emit(session, res["out"] + _term_prompt())

@api_route("/api/v1/term/open")
@wrap_json_api
def api_v1_term_open(viewer, data, link_id):
    """Open a console session on a term channel. {channel, rows?, cols?} ->
    {session}. The banner + prompt arrive as term_data stream events."""
    cid = data.get("channel")
    row = store.channel_row(db, db_lock, cid)
    if not row or row["kind"] != "term":
        return {"ok": 0, "error": "unknown or non-term channel", "code": 404}
    if not has_perm(viewer, cid, PERMS["VIEW"]):
        return {"ok": 0, "error": "view permission required", "code": 403}
    _term_purge_idle()
    with TERM_SESSIONS_LOCK:
        mine = sum(1 for s in TERM_SESSIONS.values() if s["user_hash"] == viewer)
        if mine >= TERM_MAX_PER_USER:
            return {"ok": 0, "error": "too many sessions", "code": 429}
        if len(TERM_SESSIONS) >= TERM_MAX_TOTAL:
            return {"ok": 0, "error": "guild session limit reached", "code": 429}
        sid = secrets.token_hex(12)
        TERM_SESSIONS[sid] = {
            "id": sid, "user_hash": viewer, "link_id": link_id, "channel": cid,
            "created": now(), "last_seen": now(), "rows": 24, "cols": 80, "line": "",
        }
    banner = ("sHades guild console\r\ntype 'help' for commands")
    _term_emit(TERM_SESSIONS[sid], banner + _term_prompt())
    return {"ok": 1, "session": sid, "channel": cid}

@api_route("/api/v1/term/data")
@wrap_json_api
def api_v1_term_data(viewer, data, link_id):
    """Feed console input: {session, data_b64}. Lines execute on newline;
    output rides term_data events on the channel stream."""
    with TERM_SESSIONS_LOCK:
        session = TERM_SESSIONS.get(data.get("session") or "")
    if not session:
        return {"ok": 0, "error": "unknown session", "code": 404}
    if session["user_hash"] != viewer:
        return {"ok": 0, "error": "not your session", "code": 403}
    raw = _b64_decode(data.get("data_b64"))
    if raw is None:
        return {"ok": 0, "error": "data_b64 must be valid base64", "code": 400}
    if len(raw) > TERM_MAX_INPUT:
        return {"ok": 0, "error": "input too long", "code": 400}
    if not rate_ok(viewer, "_term", *TERM_IN_RATE):
        return {"ok": 0, "error": "rate limited", "code": 429}
    _term_purge_idle()
    with TERM_SESSIONS_LOCK:
        if session["id"] not in TERM_SESSIONS:
            return {"ok": 0, "error": "session closed", "code": 404}
        session["last_seen"] = now()
        session["line"] += _term_sanitize(raw.decode("utf-8", "replace"))
    # Execute complete lines OUTSIDE the session lock: a command may close
    # the session (quit) and other handlers need the same lock.
    closed = False
    while "\n" in session["line"]:
        line, _, session["line"] = session["line"].partition("\n")
        _term_execute(session, line.rstrip("\r"))
        with TERM_SESSIONS_LOCK:
            if session["id"] not in TERM_SESSIONS:
                closed = True
                break
    return {"ok": 1, "closed": closed}

@api_route("/api/v1/term/resize")
@wrap_json_api
def api_v1_term_resize(viewer, data, link_id):
    with TERM_SESSIONS_LOCK:
        session = TERM_SESSIONS.get(data.get("session") or "")
    if not session:
        return {"ok": 0, "error": "unknown session", "code": 404}
    if session["user_hash"] != viewer:
        return {"ok": 0, "error": "not your session", "code": 403}
    try:
        session["rows"] = max(1, min(int(data.get("rows", 24)), 200))
        session["cols"] = max(1, min(int(data.get("cols", 80)), 500))
    except (TypeError, ValueError):
        return {"ok": 0, "error": "bad rows/cols", "code": 400}
    return {"ok": 1}

@api_route("/api/v1/term/close")
@wrap_json_api
def api_v1_term_close(viewer, data, link_id):
    with TERM_SESSIONS_LOCK:
        session = TERM_SESSIONS.pop(data.get("session") or "", None)
    if not session:
        return {"ok": 0, "error": "unknown session", "code": 404}
    if session["user_hash"] != viewer:
        # not ours: put it back rather than letting a stranger close it
        with TERM_SESSIONS_LOCK:
            TERM_SESSIONS.setdefault(session["id"], session)
        return {"ok": 0, "error": "not your session", "code": 403}
    _term_emit(session, "\r\n[session closed]")
    return {"ok": 1}

# ---- receipts, reactions, search (phase 6) -----------------------------------------

_EMOJI_RE = re.compile(r"^[a-z0-9_+\-]{1,16}$")
# Unicode emoji gate: BMP symbols (arrows/misc/dingbats incl 2705/2764) and
# supplementary-plane atoms (1F000-1FAFF), with variation selectors / ZWJs as
# joiners between-or-after atoms only. NOTE the 8-digit \U escapes: \u1F000
# in a regex class is five hex digits (\u1F00 + "00"), which silently widens
# the class to every codepoint below U+1FAF — accepted letters and punctuation.
_EMOJI_CORE_RE = re.compile(
    r"^(?:[\u2190-\u2BFF\U0001F000-\U0001FAFF]"
    r"(?:[\uFE0F\u200D]*[\u2190-\u2BFF\U0001F000-\U0001FAFF])*)"
    r"[\uFE0F\u200D]*$")
MAX_EMOJI_PER_MSG = 16   # distinct shortcodes/emoji per message

def _emoji_ok(emoji):
    """"+1" and friends; or unicode emoji atoms with ZWJ/VS joiners;
    byte-capped so nothing absurd reaches the PK column."""
    if _EMOJI_RE.match(emoji):
        return True
    return len(emoji.encode("utf-8")) <= 32 and bool(_EMOJI_CORE_RE.match(emoji))

def _receipt_last_id(cid, viewer):
    return store.receipt_last_id(db, db_lock, cid, viewer)

def _unread_count(cid, last_id):
    return store.unread_count(db, db_lock, cid, last_id)

@api_route("/api/v1/receipts")
@wrap_json_api
def api_v1_receipts(viewer, data, link_id):
    """Read watermarks. With msg_id: mark read up to that message (it must
    belong to the channel). Without: report {last_read_id, unread}."""
    cid = data.get("channel")
    if not store.channel_exists(db, db_lock, cid):
        return {"ok": 0, "error": "unknown channel", "code": 404}
    if not has_perm(viewer, cid, PERMS["VIEW"]):
        return {"ok": 0, "error": "view permission required", "code": 403}
    msg_id = data.get("msg_id")
    if msg_id:
        if store.mark_read(db, db_lock, msg_id, cid, viewer, now()) is None:
            return {"ok": 0, "error": "unknown message in channel", "code": 404}
    last_id = _receipt_last_id(cid, viewer)
    return {"ok": 1, "channel": cid, "last_read_id": last_id,
            "unread": _unread_count(cid, last_id)}

def _react_as(actor, msg_id, emoji):
    """Shared react path: the human /api/v1/react and the bot
    /api/v1/bots/react both toggle through here, passing the actor
    (human viewer, or a bot's owner). Validates, toggles the reaction
    as `actor` via the store, and emits kind "reaction". Returns a
    response dict."""
    if is_banned(actor):
        return {"ok": 0, "error": "banned", "code": 403}
    if is_muted(actor):
        return {"ok": 0, "error": "muted", "code": 403}
    emoji = (emoji or "").strip().lower() if isinstance(emoji, str) else ""
    if not _emoji_ok(emoji):
        return {"ok": 0, "error": "emoji must be an emoji or a shortcode (a-z0-9_+-)",
                "code": 400}
    row = store.message_by_msg_id(db, db_lock, msg_id)
    if not row:
        return {"ok": 0, "error": "unknown message", "code": 404}
    if not has_perm(actor, row["channel_id"], PERMS["VIEW"]):
        return {"ok": 0, "error": "view permission required", "code": 403}
    err, active, counts = store.toggle_reaction(db, db_lock, msg_id, actor, emoji,
                                                MAX_EMOJI_PER_MSG, now())
    if err:
        return {"ok": 0, "error": err, "code": 400}
    _emit_event(row["channel_id"], "reaction", {
        "msg_id": msg_id, "emoji": emoji, "user_hash": actor,
        "username": get_username(actor), "active": active, "counts": counts,
    })
    return {"ok": 1, "active": active, "counts": counts}


@api_route("/api/v1/react")
@wrap_json_api
def api_v1_react(viewer, data, link_id):
    """Toggle a reaction (one emoji per user per message). Emoji are unicode
    emoji characters (BMP symbols, supplementary plane, ZWJ composites) or
    legacy ASCII shortcodes ('+1', 'laugh', ...) for older rows."""
    return _react_as(viewer, data.get("msg"), data.get("emoji"))

@api_route("/api/v1/search")
@wrap_json_api
def api_v1_search(viewer, data, link_id):
    """Substring search over the ledger. {q, channel?, limit?} — deleted
    messages are excluded; LIKE wildcards in the query are escaped."""
    q = (data.get("q") or "").strip()
    if len(q) < 2:
        return {"ok": 0, "error": "query too short (min 2 chars)", "code": 400}
    try:
        limit = min(max(int(data.get("limit", 20)), 1), 50)
    except (TypeError, ValueError):
        limit = 20
    sql = ("SELECT * FROM messages WHERE deleted_at IS NULL AND content LIKE ? "
           "ESCAPE '\\' ")
    args = ["%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"]
    cid = data.get("channel")
    if cid:
        if not store.channel_exists(db, db_lock, cid):
            return {"ok": 0, "error": "unknown channel", "code": 404}
        if not has_perm(viewer, cid, PERMS["VIEW"]):
            return {"ok": 0, "error": "view permission required", "code": 403}
        sql += "AND channel_id=? "
        args.append(cid)
    else:
        # Filter before LIMIT (tay fork tier-1): trimming the first N
        # matches afterwards can return an empty page when hidden-channel
        # posts are newer than a visible match — and the trim also leaks
        # the mere existence of results it discarded.
        channel_ids = [r["id"] for r in store.list_channel_ids(db, db_lock)]
        visible = [ch for ch in channel_ids
                   if has_perm(viewer, ch, PERMS["VIEW"])]
        if not visible:
            return {"ok": 1, "query": q, "results": []}
        sql += "AND channel_id IN (%s) " % ",".join("?" for _ in visible)
        args.extend(visible)
    sql += "ORDER BY id DESC LIMIT ?"
    args.append(limit)
    rows = store.search_messages(db, db_lock, sql, args)
    return {"ok": 1, "query": q, "results": [msg_row_json(r) for r in rows]}

# ---- whoami + moderation + channel deletion (U3: context-menu backend) -------------

@api_route("/api/v1/whoami")
@wrap_json_api
def api_v1_whoami(viewer, data, link_id):
    """The requester's own identity as the guild sees it. The client uses
    this to show/hide moderator affordances (menus are a convenience —
    every action is still enforced server-side)."""
    rows = store.user_roles(db, db_lock, viewer)
    roles = [{"role_id": r["role_id"], "name": r["name"], "perms": r["perms"],
              "color": r["color"]} for r in rows]
    is_admin = any(r["perms"] & PERMS["ADMIN"] for r in roles)
    icon = _cfg_get("guild_icon", "") or None
    banner = _cfg_get("banner", "") or None
    user = store.user_row(db, db_lock, viewer)
    return {"ok": 1, "user_hash": viewer, "username": get_username(viewer),
            "profile_node": user["profile_node"] if user else None,
            "is_moderator": is_moderator(viewer) or is_admin,
            "is_admin": is_admin, "roles": roles,
            "guild": {"name": _cfg_get("guild_name", "") or GUILD_NAME,
                      "motd": _cfg_get("motd", "") or "",
                      "icon": icon, "banner": banner,
                      # P11 arrow 5: what this server runs + the toggle,
                      # so a client can offer to pull the release
                      "app_version": SERVER_VERSION,
                      "update_channel": _cfg_get(
                          "update_channel", "off")}}

# ---- mentions ---------------------------------------------------------------

@api_route("/api/v1/mentions")
@wrap_json_api
def api_v1_mentions(viewer, data, link_id):
    """Fetch mentions for the requesting user. Query params:
    limit (default 50), unread_only (bool), mark_read (list of mention IDs)."""
    limit = int(data.get("limit", 50))
    unread_only = data.get("unread_only", False)
    mark_read = data.get("mark_read") or []
    if mark_read:
        store.mark_mentions_read(db, db_lock, viewer, mark_read)
    rows = store.fetch_mentions(db, db_lock, viewer, limit=limit, unread_only=unread_only)
    out = []
    for r in rows:
        out.append({
            "id": r["id"],
            "msg_id": r["msg_id"],
            "channel_id": r["channel_id"],
            "author_hash": r["author_hash"],
            "author_name": get_username(r["author_hash"]),
            "ts": r["ts"],
            "read_at": r["read_at"],
            "content": r["content"][:200],
        })
    unread = store.unread_mention_count(db, db_lock, viewer)
    return {"ok": 1, "mentions": out, "unread": unread}

@api_route("/api/v1/mentions/read")
@wrap_json_api
def api_v1_mentions_read(viewer, data, link_id):
    """Mark mention IDs as read."""
    ids = data.get("ids") or []
    if not ids:
        return {"ok": 0, "error": "ids required", "code": 400}
    store.mark_mentions_read(db, db_lock, viewer, ids)
    return {"ok": 1}

def _register_mod_endpoint(path, verb, apply_fn):
    """Register one moderator-gated JSON endpoint. `apply_fn(viewer, target,
    reason)` performs the action; the gate, hash validation and audit log
    are shared."""
    @api_route(path)
    @wrap_json_api
    def handler(viewer, data, link_id):
        if not is_moderator(viewer):
            return {"ok": 0, "error": "moderator required", "code": 403}
        target = (data.get("user") or "").strip().lower()
        if not re.match(r"^[0-9a-f]{32}$", target):
            return {"ok": 0, "error": "user must be a 32-hex hash", "code": 400}
        if target == viewer:
            return {"ok": 0, "error": "cannot moderate yourself", "code": 400}
        reason = (data.get("reason") or "").strip()[:200]
        apply_fn(viewer, target, reason)
        RNS.log("moderation: %s %s %s" % (viewer[:12], verb, target[:12]),
                RNS.LOG_NOTICE)
        _audit(viewer, "mod.%s" % verb, target, reason)
        return {"ok": 1}

_register_mod_endpoint(
    "/api/v1/mod/ban", "banned",
    lambda viewer, target, reason: ban_user(
        target, reason or "banned by %s" % viewer[:12]))
_register_mod_endpoint(
    "/api/v1/mod/unban", "unbanned",
    lambda viewer, target, reason: unban_user(target))
_register_mod_endpoint(
    "/api/v1/mod/mute", "muted",
    lambda viewer, target, reason: mute_user(
        target, reason or "muted by %s" % viewer[:12], viewer))
_register_mod_endpoint(
    "/api/v1/mod/unmute", "unmuted",
    lambda viewer, target, reason: unmute_user(target))

def _audit(actor, action, target=None, detail=None):
    """Append one row to the audit log (U8). Every privileged mutation
    (ban/mute/delete/channel/role/config) lands here. Never raises — an
    audit failure must not break the action that was being audited."""
    store.audit(db, db_lock, actor, action, target, detail)

def _cfg_get(key, default=None):
    return store.config_get(db, db_lock, key, default)

def _cfg_set(key, value):
    store.config_set(db, db_lock, key, value)

def _cfg_all():
    return store.config_all(db, db_lock)

# Server settings the admin panel may change (U8). Everything else in
# server_config is server-internal.
SERVER_CONFIG_KEYS = {
    "guild_name": "sHades",
    "registration": "open",      # open | code
    "slowmode": "0",             # seconds between posts, 0 = off
    "motd": "",
    "guild_icon": "",            # empty = no icon; else a stored blob_id
    "banner": "",                # empty = no banner; else a stored blob_id
    "attachments": "saved",      # saved | ephemeral (P2: RAM-only bytes)
    "update_channel": "off",     # P11: off | github | rns
    "update_check_minutes": "360",  # P11: soft check interval; 0 = boot only
    "update_channel_peer": "",   # P11d: the pinned peer's node destination
                                 # hash (64-hex); the software channel's
                                 # trust anchor for serve and pull
    "update_channel_shapin": "",  # P11e: the admin-pinned artifact sha256
                                  # (64-hex); the pull's authority for what
                                  # bytes may run. Sourced out-of-band (the
                                  # release body, another admin). When set,
                                  # the serving peer is a courier only.
    "update_trusted_hub": "",     # P11f: the DISTRIBUTED hub's node dest
                                  # hash (64-hex) - the sole trusted
                                  # initiating update source. Any other hub
                                  # may be compromised; a non-trusted pull
                                  # needs the artifact pin to run at all.
}

# ---------------------------------------------------------------------- P11 updater

def _update_boot_guard(tree=None):
    """P11f failback: a DIRECT boot (no update_run parent, marker still
    set) restores the backup members BEFORE serving. The pending-version
    marker means: a swap was interrupted mid-flight (power loss, a
    process manager kill) or a previous update never proved its boot.
    The supervised path (SHADES_UPDATE_RUN=1, from update_run.py) owns
    its own rollback loop; the guard stands out of its way and covers
    every other boot."""
    root = tree or os.path.dirname(os.path.abspath(__file__))
    marker = os.path.join(root, "update_staging", "pending_version")
    if not os.path.isfile(marker):
        return None
    if (os.environ.get("SHADES_UPDATE_RUN") == "1"
            and tree is None):
        return None
    bdir = os.path.join(root, "update_backup")
    n = 0
    try:
        names = sorted(os.listdir(bdir))
    except OSError:
        names = []
    for name in names:
        src = os.path.join(bdir, name)
        if os.path.isfile(src):
            shutil.copy2(src, os.path.join(root, name))
            n += 1
    try:
        os.remove(marker)
    except OSError:
        pass
    updater._note(
        "rolled-back",
        "the previous update never confirmed its boot; restored %d "
        "backup members" % n)
    return n

_UPDATE_LOCK = threading.Lock()
_UPDATE_LAST = [0.0]
_BOOT_ARGV = []


def _update_worker():
    with _UPDATE_LOCK:
        try:
            tree = os.path.dirname(os.path.abspath(__file__))
            res = updater.check_and_apply(
                tree, SERVER_VERSION, _cfg_get,
                argv=(["sHades.py"] + _BOOT_ARGV), exec_restart=True,
                rns_fetch=_rns_pull)
            RNS.log("updater: %s" % (res,), RNS.LOG_INFO)
        except Exception as e:
            RNS.log("updater: failed: %s" % e, RNS.LOG_ERROR)


def _update_maybe_tick(force=False):
    """Called by the reaper loop and at boot; honours the toggle + interval."""
    ch = (_cfg_get("update_channel", "off") or "off").strip().lower()
    if ch == "off":
        return
    now_t = now()
    try:
        iv = int(_cfg_get("update_check_minutes", "360") or 0)
    except (TypeError, ValueError):
        iv = 360
    iv_s = max(iv, 1) * 60
    if not force and _UPDATE_LAST[0] and (now_t - _UPDATE_LAST[0]) < iv_s:
        return
    _UPDATE_LAST[0] = now_t
    if not _UPDATE_LOCK.acquire(False):
        return  # a worker is already out; its result answers next tick
    threading.Thread(target=_update_worker, daemon=True).start()


@api_route("/api/v1/update_status")
def api_v1_update_status(viewer, data, request_id, link_id,
                         remote_identity, requested_at):
    """P11: the updater's last verdict, admin-only read (the panel
    consumes this in chain 5)."""
    denied = _require_admin(viewer)
    if denied:
        return denied
    out = updater.get_status()
    out["channel"] = _cfg_get("update_channel", "off")
    out["interval"] = _cfg_get("update_check_minutes", "360")
    out["peer"] = _cfg_get("update_channel_peer", "")
    out["shapin"] = _cfg_get("update_channel_shapin", "")
    out["trusted"] = _cfg_get("update_trusted_hub", "")
    return out


# ------------------------------------------------------------------------ P11d
# The RNS software channel: tay's contingency, rncp's PATTERN on raw RNS
# primitives (no rncp code, no HTTP anywhere). A pinned peer's node
# destination hash rides admin_config update_channel_peer; the serve
# routes gate on an admin OR that pin; the pull side establishes an
# outbound link, identifies this server's own identity on it, requests
# serve_info + chunked bytes, verify's the sha, then hands
# {version, sha256, bundle_bytes, bundle_name} to the same P11a core
# the github channel uses. Each updated server serves its bundle, so
# one GitHub seed propagates through the mesh peer to peer.
_SERVE_CACHE = {"version": None, "path": None, "sha": None}
_SERVE_EXCLUDE = {"update_staging", "update_backup", "__pycache__",
                  "scratch_probes", ".git", "dist", "build", "bin",
                  ".buildozer", ".github"}
_SERVE_SKIP_EXT = (".pyc", ".log", ".sha256", ".tar.gz")


def _serve_peer_ok(viewer, remote_identity):
    """P11d gate: an admin, or the pin's identity identified on the link."""
    if _require_admin(viewer) is None:
        return True
    pin = (_cfg_get("update_channel_peer", "") or "").strip().lower()
    if not pin or remote_identity is None:
        return False
    try:
        return remote_identity.hash.hex() == pin
    except Exception:
        return False


def _build_update_bundle():
    """Tar this running tree (the swap members + their data files),
    name it sHades-server-<V>.tar.gz (the release-name contract),
    memoize (version, path, sha)."""
    if (_SERVE_CACHE["version"] == SERVER_VERSION
            and _SERVE_CACHE["path"]
            and os.path.isfile(_SERVE_CACHE["path"])):
        return _SERVE_CACHE["path"], _SERVE_CACHE["sha"]
    import tarfile
    import tempfile
    import hashlib
    tree = os.path.dirname(os.path.abspath(__file__))
    out = os.path.join(tempfile.mkdtemp(prefix="sHades-serve-"),
                       "sHades-server-%s.tar.gz" % SERVER_VERSION)
    with tarfile.open(out, "w:gz") as tf:
        for root, dirs, files in os.walk(tree):
            dirs[:] = sorted(d for d in dirs if d not in _SERVE_EXCLUDE)
            for fn in sorted(files):
                if fn.endswith(_SERVE_SKIP_EXT):
                    continue
                p = os.path.join(root, fn)
                tf.add(p, arcname=os.path.relpath(p, tree))
    b = open(out, "rb").read()
    _SERVE_CACHE.update(version=SERVER_VERSION, path=out,
                        sha=hashlib.sha256(b).hexdigest())
    return out, _SERVE_CACHE["sha"]


@api_route("/api/v1/update/serve_info")
def api_v1_update_serve_info(viewer, data, request_id, link_id,
                             remote_identity, requested_at):
    """P11d: the software channel's fingerprint. Returns this running
    tree's bundle name + version + sha256; the version gate rides the
    puller, the bytes ride serve_chunk with the same gate."""
    if not _serve_peer_ok(viewer, remote_identity):
        return {"ok": 0, "error": "peer not allowed", "code": 403}
    tree = os.path.dirname(os.path.abspath(__file__))
    for m in updater.TREE_MEMBERS:
        if not os.path.isfile(os.path.join(tree, m)):
            return {"ok": 0, "error": "serving tree incomplete: missing %s"
                    % m, "code": 500}
    bpath, sha = _build_update_bundle()
    return {"ok": 1, "version": SERVER_VERSION,
            "bundle_name": os.path.basename(bpath),
            "bundle_sha256": sha}


@api_route("/api/v1/update/serve_chunk")
def api_v1_update_serve_chunk(viewer, data, request_id, link_id,
                              remote_identity, requested_at):
    """P11d: chunked bundle read, the same shape as /api/v1/blobs/get."""
    if not _serve_peer_ok(viewer, remote_identity):
        return {"ok": 0, "error": "peer not allowed", "code": 403}
    bpath, _ = _build_update_bundle()
    offset, length = _chunk_params(data or {})
    total, chunk = _read_slice(bpath, offset, length)
    if total is None:
        return {"ok": 0, "error": "bundle unreadable", "code": 500}
    return {"ok": 1, "total": total, "offset": offset,
            "eof": offset + len(chunk) >= total,
            "data_b64": base64.b64encode(chunk).decode("ascii")}


def _rns_pull():
    """P11d pull: rncp's shape on raw RNS primitives. Link to the
    pinned peer (the 64-hex update_channel_peer), identify with this
    server's own identity, request serve_info -> serve_chunk slices,
    verify the sha, return the fetch dict for updater.check_and_apply.
    None on any refusal; verdicts ride the updater's status note."""
    import RNS
    import msgpack
    pin = (_cfg_get("update_channel_peer", "") or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", pin):
        updater._note("refused", "update_channel_peer is not a 64-hex pin")
        return None
    nid = RNS.Identity.recall(bytes.fromhex(pin))
    if nid is None:
        updater._note("no-bundle", "pinned peer's announce not heard yet")
        return None
    nd = RNS.Destination(nid, RNS.Destination.OUT, RNS.Destination.SINGLE,
                         "nomadnetwork", "node")
    link = RNS.Link(nd)
    for _ in range(200):
        if link.status == RNS.Link.ACTIVE:
            break
        time.sleep(0.1)
    if link.status != RNS.Link.ACTIVE:
        updater._note("no-bundle", "link to pinned peer never went ACTIVE")
        return None
    # identify so the serving gate sees this server as the trusted peer
    link.identify(node_destination.identity)

    def _req(path, data=None, timeout=30.0):
        receipt = link.request(path, data=data or {})
        deadline = time.time() + timeout
        while getattr(receipt, "response", None) is None \
                and time.time() < deadline:
            time.sleep(0.05)
        resp = getattr(receipt, "response", None)
        if resp is None:
            raise TimeoutError(path)
        return msgpack.unpackb(resp, raw=False)

    try:
        info = _req("/api/v1/update/serve_info")
        if not info.get("ok"):
            updater._note("no-bundle", "peer serve_info refused: %s"
                          % info.get("error"))
            return None
        cur = updater.parse_version(SERVER_VERSION)
        new = updater.parse_version(info.get("version") or "")
        if cur is None or new is None:
            updater._note("refused", "peer carried no parseable version")
            return None
        if new <= cur:
            updater._note("current",
                          "%s is the newest peer bundle" % info["version"])
            return None
        # P11e: the artifact pin outranks the wire. The admin pins the
        # sha out-of-band (the release body, another admin); a served
        # fingerprint that disagrees with it is refused BEFORE any
        # bytes move, and the assembled bytes are verified against the
        # PIN, never against the peer's own claim. Empty pin =
        # peer-only mode (integrity only; provenance rides the identity
        # pin, and the status line says so).
        shapin = (_cfg_get("update_channel_shapin", "") or
                  "").strip().lower()
        trusted = (_cfg_get("update_trusted_hub", "") or "").strip().lower()
        pin = (_cfg_get("update_channel_peer", "") or "").strip().lower()
        target_sha = shapin
        sha_source = "pin"
        if not shapin:
            target_sha = (info.get("bundle_sha256") or "").lower()
            # P11f tiers: the DISTRIBUTED hub (the sole trusted
            # initiating source) may act as the sha oracle by itself;
            # any other hub without the artifact pin stays peer-only.
            sha_source = ("trusted-hub" if trusted and pin == trusted
                          else "peer-only")
        elif (info.get("bundle_sha256") or "").lower() != shapin:
            updater._note("refused",
                          "peer bundle disagrees with the pinned "
                          "artifact sha")
            return None
        total = None
        parts = []
        offset = 0
        while True:
            res = _req("/api/v1/update/serve_chunk", {"offset": offset})
            if not res.get("ok"):
                updater._note("refused", "peer chunk refused: %s"
                              % res.get("error"))
                return None
            total = res["total"]
            parts.append(base64.b64decode(res["data_b64"]))
            offset += len(parts[-1])
            if res.get("eof") or offset >= total:
                break
        data = b"".join(parts)
        if len(data) != total:
            updater._note("refused", "bundle size disagree: %d of %d"
                          % (len(data), total))
            return None
        if not updater.verify_sha(data, target_sha):
            updater._note("refused",
                          "bundle bytes disagree with the %s sha"
                          % ("pinned artifact" if shapin else "peer's"))
            return None
        return {"version": info["version"],
                "sha256": target_sha,
                "sha_source": sha_source,
                "bundle_name": info["bundle_name"],
                "bundle_bytes": data}
    except Exception as e:
        updater._note("no-bundle", "peer fetch failed: %s" % e)
        return None


def _require_admin(viewer):
    """Admin gate for the panel endpoints (U8). ADMIN role only — the
    legacy moderator set is NOT enough here."""
    if not has_role_perm(viewer, PERMS["ADMIN"]):
        return {"ok": 0, "error": "admin required", "code": 403}
    return None

@api_route("/api/v1/admin/config")
@wrap_json_api
def api_v1_admin_config(viewer, data, link_id):
    """Read or change server settings. GET returns the current values;
    a POST with {key, value} changes one. Only SERVER_CONFIG_KEYS are
    writable — anything else is server-internal."""
    denied = _require_admin(viewer)
    if denied:
        return denied
    key = data.get("key")
    if key is None:
        cfg = dict(SERVER_CONFIG_KEYS)
        cfg.update(_cfg_all())
        cfg["guild_name"] = cfg.get("guild_name") or GUILD_NAME
        return {"ok": 1, "config": cfg}
    if key not in SERVER_CONFIG_KEYS:
        return {"ok": 0, "error": "unknown config key", "code": 400}
    if "value" not in data:
        return {"ok": 1, "config": {key: _cfg_get(key,
                                                  SERVER_CONFIG_KEYS[key])}}
    value = str(data.get("value") or "")[:2000]
    if key == "registration" and value not in ("open", "code"):
        return {"ok": 0, "error": "registration must be 'open' or 'code'",
                "code": 400}
    if key == "guild_icon" and value:
        # the icon rides the standard blob store: the value must resolve to
        # a committed blob (uploaded via blobs/put or the chunked flow)
        digest = value.strip().lower()
        if len(digest) > 32 or not re.match(r"^[0-9a-f]{32}$", digest) \
                or not _blob_fname(digest):
            return {"ok": 0, "error": "guild_icon must be a stored blob_id",
                    "code": 400}
        value = digest
    if key == "banner" and value:
        # P5: same shape as guild_icon -- the asset rides the standard
        # blob store; the config only references it
        digest = value.strip().lower()
        if len(digest) > 32 or not re.match(r"^[0-9a-f]{32}$", digest) \
                or not _blob_fname(digest):
            return {"ok": 0, "error": "banner must be a stored blob_id",
                    "code": 400}
        value = digest
    if key == "slowmode":
        try:
            secs = int(value)
        except ValueError:
            return {"ok": 0, "error": "slowmode must be an integer", "code": 400}
        if secs < 0 or secs > 3600:
            return {"ok": 0, "error": "slowmode must be 0-3600", "code": 400}
        value = str(secs)
    if key == "attachments" and value not in ("saved", "ephemeral"):
        return {"ok": 0, "error": "attachments must be 'saved' or "
                "'ephemeral'", "code": 400}
    old = _cfg_get(key, SERVER_CONFIG_KEYS[key])
    _cfg_set(key, value)
    _audit(viewer, "config.set", key, "%s -> %s" % (old, value))
    return {"ok": 1, "config": {key: value}}

@api_route("/api/v1/admin/audit")
@wrap_json_api
def api_v1_admin_audit(viewer, data, link_id):
    """Recent audit-log rows, newest first."""
    denied = _require_admin(viewer)
    if denied:
        return denied
    try:
        limit = int(data.get("limit", 100))
    except (TypeError, ValueError):
        limit = 100
    limit = max(1, min(limit, 500))
    rows = store.list_audit(db, db_lock, limit)
    return {"ok": 1, "entries": [
        {"ts": r["ts"], "actor": r["actor"], "action": r["action"],
         "target": r["target"], "detail": r["detail"]} for r in rows]}

@api_route("/api/v1/admin/mods")
@wrap_json_api
def api_v1_admin_mods(viewer, data, link_id):
    """Manage the whitelists. {op: list|add|remove|admin_add|admin_remove,
    user: <32-hex>}. moderators.txt and admin.txt stay the source of truth
    and are rewritten atomically; the live sets are updated to match.
    Adding a moderator does NOT make them an admin."""
    denied = _require_admin(viewer)
    if denied:
        return denied
    op = (data.get("op") or "list").lower()
    if op == "list":
        return {"ok": 1, "mods": sorted(MODERATORS),
                "admins": sorted(ADMIN_USERS)}
    target = (data.get("user") or "").strip().lower()
    if not re.match(r"^[0-9a-f]{32}$", target):
        return {"ok": 0, "error": "user must be a 32-hex hash", "code": 400}
    if op == "add":
        MODERATORS.add(target)
        _write_hash_file(os.path.join(STORAGE, "moderators.txt"),
                         sorted(MODERATORS))
        _audit(viewer, "mods.add", target)
    elif op == "remove":
        MODERATORS.discard(target)
        _write_hash_file(os.path.join(STORAGE, "moderators.txt"),
                         sorted(MODERATORS))
        _audit(viewer, "mods.remove", target)
    elif op == "admin_add":
        ADMIN_USERS.add(target)
        _write_hash_file(os.path.join(STORAGE, "admin.txt"),
                         sorted(ADMIN_USERS))
        _assign_role(target, _ensure_role("Admin", PERM_ALL, position=100,
                                          color="F8a8"))
        _audit(viewer, "admins.add", target)
    elif op == "admin_remove":
        ADMIN_USERS.discard(target)
        _write_hash_file(os.path.join(STORAGE, "admin.txt"),
                         sorted(ADMIN_USERS))
        _audit(viewer, "admins.remove", target)
    else:
        return {"ok": 0, "error": "op must be list|add|remove|admin_add|"
                                  "admin_remove", "code": 400}
    return {"ok": 1, "mods": sorted(MODERATORS), "admins": sorted(ADMIN_USERS)}

def _write_hash_file(path, hashes):
    """Atomically rewrite a one-hash-per-line whitelist file."""
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        for h in hashes:
            f.write(h + "\n")
    os.replace(tmp, path)

def _registration_policy():
    """'open' (default) or 'code' — whether a new member needs an invite
    code to register."""
    return (_cfg_get("registration", "open") or "open").strip().lower()

def _has_joined(user_hash):
    """True if this user is already in the guild for gate purposes: either
    they joined with a code, or they already registered a username (so
    turning the gate on never locks existing members out)."""
    return store.has_joined(db, db_lock, user_hash)

def _new_invite_code():
    """Short unambiguous code (Crockford-ish base32, no I/O/0/1)."""
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    raw = os.urandom(8)
    return "".join(alphabet[b % len(alphabet)] for b in raw)

@api_route("/api/v1/join")
@wrap_json_api
def api_v1_join(viewer, data, link_id):
    """Join gate (U6b). GET (no code) reports the state; POST {code} tries
    to join with an invite code. The policy is the `registration` server
    setting: 'open' (default — everybody may register) or 'code' (a valid
    invite code is required to register)."""
    policy = _registration_policy()
    if policy not in ("open", "code"):
        policy = "open"
    required = (policy == "code")
    joined = _has_joined(viewer)
    code = (data.get("code") or "").strip().upper()
    if not code:
        return {"ok": 1, "required": required, "joined": joined,
                "policy": policy}
    if not required:
        # open guild: joining is implicit, but still record it so the state
        # is consistent if the policy is tightened later. A channel-targeted
        # code still resolves its landing channel in an open guild.
        channel_id = store.record_join_open(db, db_lock, viewer, code, now())
        return {"ok": 1, "required": False, "joined": True, "policy": policy,
                "channel_id": channel_id}
    if not re.match(r"^[A-Z0-9]{6,16}$", code):
        return {"ok": 0, "error": "invalid code", "code": 400}
    err = store.redeem_invite(db, db_lock, viewer, code, now())
    if err == "invalid code":
        return {"ok": 0, "error": "invalid code", "code": 403}
    if err == "code expired":
        return {"ok": 0, "error": "code expired", "code": 403}
    if err == "code exhausted":
        return {"ok": 0, "error": "code exhausted", "code": 403}
    _audit(viewer, "join", None, "code=%s" % code)
    channel_id = store.invite_channel(db, db_lock, code)
    return {"ok": 1, "required": True, "joined": True, "policy": policy,
            "channel_id": channel_id}

@api_route("/api/v1/invites")
@wrap_json_api
def api_v1_invites(viewer, data, link_id):
    """Invite codes (admin only). {op: list|create|revoke, code?, label?,
    max_uses?, expires_in?} — max_uses 0 means unlimited, expires_in 0
    means never expires."""
    denied = _require_admin(viewer)
    if denied:
        return denied
    op = (data.get("op") or "list").lower()
    if op == "list":
        rows = store.list_invites(db, db_lock)
        return {"ok": 1, "invites": [
            {"code": r["code"], "label": r["label"], "created_at": r["created_at"],
             "expires_at": r["expires_at"], "max_uses": r["max_uses"],
             "uses": r["uses"], "created_by": r["created_by"],
             "channel_id": r["channel_id"] or None} for r in rows]}
    if op == "create":
        try:
            max_uses = int(data.get("max_uses", 0))
            expires_in = int(data.get("expires_in", 0))
        except (TypeError, ValueError):
            return {"ok": 0, "error": "max_uses/expires_in must be integers",
                    "code": 400}
        if max_uses < 0 or max_uses > 10000:
            return {"ok": 0, "error": "max_uses must be 0-10000", "code": 400}
        if expires_in < 0 or expires_in > 60 * 60 * 24 * 30:
            return {"ok": 0, "error": "expires_in must be 0-2592000", "code": 400}
        label = str(data.get("label") or "")[:64]
        # optional channel target: the joiner is told which channel to open
        channel = data.get("channel")
        if channel:
            if not store.channel_exists(db, db_lock, channel):
                return {"ok": 0, "error": "unknown channel", "code": 400}
        code = _new_invite_code()
        if store.invite_exists(db, db_lock, code):
            code = _new_invite_code()
        expires_at = (now() + expires_in) if expires_in else 0
        store.create_invite(db, db_lock, code, label, now(), expires_at,
                            max_uses, viewer, channel or None)
        _audit(viewer, "invite.create", code, label)
        return {"ok": 1, "code": code, "label": label, "max_uses": max_uses,
                "expires_at": expires_at, "channel_id": channel or None}
    if op == "revoke":
        code = (data.get("code") or "").strip().upper()
        if not re.match(r"^[A-Z0-9]{6,16}$", code):
            return {"ok": 0, "error": "invalid code", "code": 400}
        if not store.revoke_invite(db, db_lock, code):
            return {"ok": 0, "error": "unknown code", "code": 404}
        _audit(viewer, "invite.revoke", code)
        return {"ok": 1, "code": code}
    return {"ok": 0, "error": "op must be list|create|revoke", "code": 400}

def _delete_channel_txn(cid, viewer):
    """Shared channel deletion (API + slash command). Returns
    (error_or_None, name_or_None)."""
    if not has_perm(viewer, cid, PERMS["MANAGE_CHANNEL"]):
        return "manage channel permission required", None
    err, name = store.delete_channel_data(db, db_lock, cid)
    if err:
        return err, None
    with TERM_SESSIONS_LOCK:
        for sid in [s for s, t in TERM_SESSIONS.items() if t["channel"] == cid]:
            TERM_SESSIONS.pop(sid, None)
    cdir = os.path.join(_site_root(), cid)
    if os.path.isdir(cdir):
        shutil.rmtree(cdir, ignore_errors=True)
        # NOTE: per-file /file/sites/<cid>/... request handlers stay registered
        # on the destination (RNS 1.1.3 has no deregister); they now 404.
    _emit_event(cid, "channel_deleted",
                {"channel": cid, "name": name}, guild_wide=True)
    _audit(viewer, "channel.delete", cid, name)
    return None, name

@api_route("/api/v1/channels/delete")
@wrap_json_api
def api_v1_channels_delete(viewer, data, link_id):
    """Hard-delete a channel (moderator-gated; tightened to ADMIN in U5):
    messages, attachments rows, reactions, receipts, members, state — and
    site resources on disk. The last remaining channel cannot be deleted.
    Subscribers get a guild-wide channel_deleted event."""
    err, name = _delete_channel_txn(data.get("channel"), viewer)
    if err:
        return {"ok": 0, "error": err,
                "code": 403 if "permission required" in err or "moderator" in err
                else (404 if "unknown" in err else 400)}
    return {"ok": 1, "channel": data.get("channel"), "name": name}

@api_route("/api/v1/command")
@wrap_json_api
def api_v1_command(viewer, data, link_id):
    """Slash-command endpoint: runs the shared console dispatcher and returns
    the output ephemerally to the requester — nothing is posted to a channel."""
    line = data.get("input")
    if not isinstance(line, str) or not line.strip():
        return {"ok": 0, "error": "input required", "code": 400}
    if len(line) > TERM_MAX_INPUT:
        return {"ok": 0, "error": "input too long", "code": 400}
    if not rate_ok(viewer, "_term", *TERM_IN_RATE):
        return {"ok": 0, "error": "rate limited", "code": 429}
    # same input sanitisation as the term console: strip ANSI sequences and
    # control characters before anything reaches the dispatcher or ledger
    res = _dispatch_command(viewer, _term_sanitize(line.lstrip("/")))
    return {"ok": 1, "output": _term_sanitize(res["out"])[:4000],
            "clear": res["clear"], "quit": res["quit"]}

# ---- roles (U5): role CRUD, assignment, channel overwrites -------------------------

def _require_manage_roles(viewer):
    if not has_role_perm(viewer, PERMS["MANAGE_ROLES"] | PERMS["ADMIN"]):
        return {"ok": 0, "error": "manage roles permission required", "code": 403}
    return None

def _role_row(r):
    members = store.role_members(db, db_lock, r["role_id"])
    return {"role_id": r["role_id"], "name": r["name"], "color": r["color"],
            "position": r["position"], "perms": r["perms"],
            "members": [m["user_hash"] for m in members]}

@api_route("/api/v1/roles/list")
@wrap_json_api
def api_v1_roles_list(viewer, data, link_id):
    rows = store.list_roles(db, db_lock)
    return {"ok": 1, "roles": [_role_row(r) for r in rows]}

@api_route("/api/v1/roles/create")
@wrap_json_api
def api_v1_roles_create(viewer, data, link_id):
    denied = _require_manage_roles(viewer)
    if denied:
        return denied
    name = (data.get("name") or "").strip()
    if not re.match(r"^[A-Za-z0-9_\- ]{1,32}$", name):
        return {"ok": 0, "error": "invalid role name", "code": 400}
    perms = data.get("perms", 0)
    if not isinstance(perms, int) or perms < 0 or perms > PERM_ALL:
        return {"ok": 0, "error": "perms must be a bitmask 0-63", "code": 400}
    color = (data.get("color") or "").strip().upper()
    if color and not re.match(r"^[0-9A-F]{3}$", color):
        return {"ok": 0, "error": "color must be 3-hex", "code": 400}
    position = data.get("position", 0)
    try:
        position = max(0, min(int(position), 1000))
    except (TypeError, ValueError):
        position = 0
    role_id = store.create_role(db, db_lock, name, color or None, position, perms)
    if role_id is None:
        return {"ok": 0, "error": "role exists", "code": 409}
    return {"ok": 1, "role": {"role_id": role_id, "name": name, "perms": perms,
                              "color": color or None, "position": position}}

@api_route("/api/v1/messages/edits")
@wrap_json_api
def api_v1_message_edits(viewer, data, link_id):
    """Prior versions are visible only to viewers of this channel."""
    msg_id = data.get("msg")
    row = store.message_by_msg_id(db, db_lock, msg_id)
    if row is None or row["deleted_at"]:
        return {"ok": 0, "error": "message unavailable", "code": 404}
    if not has_perm(viewer, row["channel_id"], PERMS["VIEW"]):
        return {"ok": 0, "error": "view permission required", "code": 403}
    edits = store.message_edits(db, db_lock, msg_id)
    return {"ok": 1, "edits": [dict(r) for r in edits]}


@api_route("/api/v1/account/export")
@wrap_json_api
def api_v1_account_export(viewer, data, link_id):
    """Paginate this identity's own posts, including edits and tombstones."""
    try:
        after = max(0, int(data.get("after", 0)))
        limit = max(1, min(100, int(data.get("limit", 100))))
    except (TypeError, ValueError):
        return {"ok": 0, "error": "invalid cursor", "code": 400}
    rows = store.list_own_messages(db, db_lock, viewer, after, limit)
    messages = []
    for row in rows:
        msg = msg_row_json(row)
        msg["edits"] = [dict(e) for e in store.message_edits_asc(db, db_lock, row["msg_id"])]
        messages.append(msg)
    return {"ok": 1, "messages": messages,
            "next_after": rows[-1]["id"] if len(rows) == limit else None,
            "scope": "own guild posts and attachment metadata; no attachment bytes"}


@api_route("/api/v1/account/delete-posts")
@wrap_json_api
def api_v1_account_delete_posts(viewer, data, link_id):
    """Erase this identity's ledger text and references; retain tombstones."""
    if data.get("confirm") != "DELETE MY POSTS":
        return {"ok": 0, "error": "confirmation required", "code": 400}
    deleted_at = now()
    all_ids, channels, orphaned, orphaned_blobs = store.delete_own_posts(
        db, db_lock, viewer, deleted_at)
    for path in orphaned:
        if re.fullmatch(r"[0-9a-f]{32}\.[a-z0-9]{1,8}", path):
            for directory, name in (("attachments", path),
                                    ("previews", path + ".jpg")):
                try:
                    os.unlink(os.path.join(STORAGE, directory, name))
                except OSError:
                    pass
    for path in orphaned_blobs:
        if re.fullmatch(r"[0-9a-f]{32}\.[a-z0-9]{1,8}", path):
            try:
                os.unlink(os.path.join(_blob_dir(), path))
            except OSError:
                pass
    for cid in channels:
        _emit_event(cid, "posts_purged", {"author_hash": viewer})
    _audit(viewer, "account.delete_posts", None, "posts=%d" % len(all_ids))
    return {"ok": 1, "deleted": len(all_ids), "deleted_at": deleted_at,
            "scope": "ledger content, edit history, reactions and attachment references; "
                     "audit metadata and external backups may remain"}


@api_route("/api/v1/account/leave")
@wrap_json_api
def api_v1_account_leave(viewer, data, link_id):
    """Release registration and roles without silently deleting messages."""
    if data.get("confirm") != "LEAVE GUILD":
        return {"ok": 0, "error": "confirmation required", "code": 400}
    avatar_path = store.leave_guild(db, db_lock, viewer)
    with NODE_REGISTRY_LOCK:
        for node, record in list(NODE_REGISTRY.items()):
            if record.get("user_hash") == viewer:
                del NODE_REGISTRY[node]
    if viewer in MODERATORS:
        MODERATORS.discard(viewer)
        _write_hash_file(os.path.join(STORAGE, "moderators.txt"), sorted(MODERATORS))
    if viewer in ADMIN_USERS:
        ADMIN_USERS.discard(viewer)
        _write_hash_file(os.path.join(STORAGE, "admin.txt"), sorted(ADMIN_USERS))
    if avatar_path == viewer + ".img":
        try:
            os.unlink(os.path.join(STORAGE, "avatars", viewer + ".img"))
        except OSError:
            pass
    _audit(viewer, "account.leave")
    return {"ok": 1, "scope": "guild membership, roles and profile removed; posts remain "
            "unless deleted separately"}


@api_route("/api/v1/catchup")
@wrap_json_api
def api_v1_catchup(viewer, data, link_id):
    """Small per-channel summary after the member's own read watermark."""
    channels = store.list_channel_names(db, db_lock)
    result = []
    for channel in channels:
        cid = channel["id"]
        if not has_perm(viewer, cid, PERMS["VIEW"]):
            continue
        receipt = store.receipt_row(db, db_lock, cid, viewer)
        if receipt is None:
            continue
        last_id = receipt["last_id"]
        count = store.catchup_count(db, db_lock, cid, last_id, viewer)
        if not count:
            continue
        samples = store.catchup_samples(db, db_lock, cid, last_id, viewer)
        result.append({"channel": cid, "name": channel["name"], "count": count,
                       "recent": [{"username": get_username(r["author_hash"]),
                                   "content": r["content"][:100], "ts": r["ts"]}
                                  for r in reversed(samples)]})
    return {"ok": 1, "channels": result[:100]}


@api_route("/api/v1/moderation/public")
@wrap_json_api
def api_v1_moderation_public(viewer, data, link_id):
    """Read-only member log of moderation, omitting reasons and private config."""
    if not _has_joined(viewer):
        return {"ok": 0, "error": "guild membership required", "code": 403}
    try:
        limit = max(1, min(int(data.get("limit", 50)), 100))
    except (TypeError, ValueError):
        limit = 50
    actions = ("mod.muted", "mod.unmuted", "mod.banned", "mod.unbanned",
               "mods.add", "mods.remove", "admins.add", "admins.remove",
               "channel.delete", "role.assign", "role.unassign",
               "mod.stop_stream")
    rows = store.public_moderation_log(db, db_lock, actions, limit)
    return {"ok": 1, "entries": [
        {"ts": r["ts"], "actor": r["actor"], "action": r["action"],
         "target": r["target"]} for r in rows]}


@api_route("/api/v1/roles/delete")
@wrap_json_api
def api_v1_roles_delete(viewer, data, link_id):
    denied = _require_manage_roles(viewer)
    if denied:
        return denied
    role_id = data.get("role_id")
    name = store.delete_role(db, db_lock, role_id)
    if name is None:
        return {"ok": 0, "error": "unknown role", "code": 404}
    _audit(viewer, "role.delete", None, "role_id=%s" % role_id)
    return {"ok": 1, "role_id": role_id, "name": name}

@api_route("/api/v1/roles/assign")
@wrap_json_api
def api_v1_roles_assign(viewer, data, link_id):
    denied = _require_manage_roles(viewer)
    if denied:
        return denied
    role_id = data.get("role_id")
    target = _resolve_user(data.get("user"))
    if not target:
        return {"ok": 0, "error": "unknown user", "code": 404}
    if not store.assign_role_checked(db, db_lock, target, role_id):
        return {"ok": 0, "error": "unknown role", "code": 404}
    _audit(viewer, "role.assign", target, "role_id=%s" % role_id)
    return {"ok": 1, "role_id": role_id, "user": target}

@api_route("/api/v1/roles/unassign")
@wrap_json_api
def api_v1_roles_unassign(viewer, data, link_id):
    denied = _require_manage_roles(viewer)
    if denied:
        return denied
    role_id = data.get("role_id")
    target = _resolve_user(data.get("user"))
    if not target:
        return {"ok": 0, "error": "unknown user", "code": 404}
    store.unassign_role(db, db_lock, target, role_id)
    _audit(viewer, "role.unassign", target, "role_id=%s" % role_id)
    return {"ok": 1, "role_id": role_id, "user": target}

@api_route("/api/v1/channels/patch")
@wrap_json_api
def api_v1_channels_patch(viewer, data, link_id):
    """Channel settings: topic and permission overwrites. Needs
    MANAGE_CHANNEL (guild-wide) for topic, and for overwrites the caller
    must also carry MANAGE_CHANNEL; overwrites are {role_id: perms} with
    perms null deleting the row (falling back to the default)."""
    cid = data.get("channel")
    if not store.channel_exists(db, db_lock, cid):
        return {"ok": 0, "error": "unknown channel", "code": 404}
    if not has_perm(viewer, cid, PERMS["MANAGE_CHANNEL"]):
        return {"ok": 0, "error": "manage channel permission required", "code": 403}
    topic = data.get("topic")
    if topic is not None:
        store.set_channel_topic(db, db_lock, cid, str(topic).strip()[:200] or None)
        _emit_event(cid, "channels_changed", {"channel": channel_name(cid)},
                    guild_wide=True)
    overwrites = data.get("overwrites")
    if overwrites is not None:
        if not isinstance(overwrites, dict):
            return {"ok": 0, "error": "overwrites must be an object", "code": 400}
        for rid, perms in overwrites.items():
            try:
                rid = int(rid)
            except (TypeError, ValueError):
                return {"ok": 0, "error": "role_id must be an integer", "code": 400}
            if perms is None:
                store.delete_channel_overwrite(db, db_lock, cid, rid)
            else:
                if not isinstance(perms, int) or perms < 0 or perms > PERM_ALL:
                    return {"ok": 0, "error": "perms must be a bitmask 0-127",
                            "code": 400}
                store.set_channel_overwrite(db, db_lock, cid, rid, perms)
        store.commit(db, db_lock)
    return {"ok": 1, "channel": cid}

# ----------------------------------------------------------------------------------
# Boot (plan §9 skeleton — every call verified against the installed stack)
# ----------------------------------------------------------------------------------

def _iface_tick(debug):
    if not debug:
        return
    rows = []
    for i in RNS.Transport.interfaces:
        spw = getattr(i, "spawned_interfaces", None) or []
        rows.append("%s/on=%s" % (type(i).__name__,
                                  getattr(i, "online", None)))
        for s in spw:
            peer = ""
            try:
                peer = "%s:%s" % tuple(s.socket.getpeername())
            except Exception:
                pass
            rows[-1] += " [%s %s on=%s up=%s]" % (
                getattr(s, "name", "?"), peer,
                getattr(s, "online", None),
                getattr(s, "up", None))
    RNS.log("iface tick: %s" % (" | ".join(rows),), RNS.LOG_NOTICE)


def _announce_now():
    try:
        # LXMRouter.announce(destination_hash) announces the registered delivery
        # destination with the display-name app_data (LXMRouter.py:297-299)
        router.announce(guild_delivery.hash)
        router.announce_propagation_node()                 # delayed-thread announce
        node_destination.announce(app_data=GUILD_NAME.encode("utf-8"))  # Node.py:announce format
        RNS.log("Announced guild (delivery, propagation, node).", RNS.LOG_NOTICE)
        _iface_tick(os.environ.get("SHADES_VOICE_DEBUG") == "1")
    except Exception as e:
        RNS.log(f"announce error: {e}", RNS.LOG_ERROR)

def announce_all():
    time.sleep(ANNOUNCE_DELAY)
    _announce_now()


_VO_KEEPALIVE_INTERVAL = 3.0


def _hub_keepalive_loop():
    """Every 3s, ride each active link's interface with a KEEPALIVE-context
    probe packet. Two jobs: the raw bytes keep the TCP lanes past
    TCPInterface's idle watchdog (PROBE_AFTER=5, PROBES=12, INTERVAL=2,
    which otherwise tears idle conns down at ~31s), and at the RNS layer
    the packets are honest dead letters -- the hub is the responder side
    of these links, so only the client's own dog feeds the link. Presence
    gates on dispatcher bind stamps, never on this ping."""

    last_ping = {}

    while True:
        time.sleep(_VO_KEEPALIVE_INTERVAL)
        try:
            links = list(RNS.Transport.active_links)
        except Exception:
            continue
        now = time.time()
        for link in links:
            lid = link.link_id
            if now - last_ping.get(lid, 0.0) < _VO_KEEPALIVE_INTERVAL:
                continue
            last_ping[lid] = now
            try:
                iface = link.attached_interface
                if iface is None or not getattr(iface, "online", False):
                    continue
                # Answered by the initiator per the RNS link contract
                # (context=KEEPALIVE, data=0xFF; the client replies 0xFE).
                pkt = RNS.Packet(link, bytes([0xFF]),
                                 context=RNS.Packet.KEEPALIVE)
                pkt.pack()
                RNS.Transport.transmit(iface, pkt.raw)
            except Exception as e:
                RNS.log("link ping failed on %s: %s"
                        % (RNS.prettyhexrep(lid), e), RNS.LOG_DEBUG)


def run(argv=None):
    global db, router, guild_delivery, node_destination, guild_identity
    global STORAGE, GUILD_NAME, ANNOUNCE_DELAY

    parser = argparse.ArgumentParser(description="sHades guild server")
    parser.add_argument("--storage", default=DEFAULT_STORAGE)
    parser.add_argument("--name", default=GUILD_NAME)
    parser.add_argument("--announce-delay", type=float, default=LXMF.LXMRouter.NODE_ANNOUNCE_DELAY)
    parser.add_argument("--listen", default=None,
                        help="TCP listen address:port for direct client connections (e.g. 0.0.0.0:29221)")
    parser.add_argument("--rns-configdir", default=None,
                        help="Reticulum config dir (default: <storage>/rns)")
    parser.add_argument("--debug", action="store_true",
                        help="Enable verbose debug logging for attachments and ingest")
    args = parser.parse_args(argv)

    STORAGE = os.path.abspath(args.storage)
    # the bridge's snapshot load needs STORAGE; its module-end attempt
    # ran before this assignment and no-oped (see hermes_bridge)
    try:
        hermes_bridge._snapshot_load()
    except Exception:
        pass
    GUILD_NAME = args.name
    ANNOUNCE_DELAY = args.announce_delay
    DEBUG = args.debug
    os.makedirs(STORAGE, exist_ok=True)
    os.makedirs(os.path.join(STORAGE, "attachments"), exist_ok=True)
    os.makedirs(os.path.join(STORAGE, "avatars"), exist_ok=True)
    os.makedirs(os.path.join(STORAGE, "blobs"), exist_ok=True)
    os.makedirs(os.path.join(STORAGE, "sites"), exist_ok=True)

    global _GUILD_BOOT
    _GUILD_BOOT = now()

    db = open_db(os.path.join(STORAGE, "sHades.db"))

    # Applet capability grants (plan_ai.md stage 3): the hub-side signing
    # secret, generated once and persisted so grants survive restarts.
    applet_grants.ensure_secret(_cfg_get, _cfg_set)

    # Reticulum — RNS.initialize() does not exist in 1.1.3; construct the instance.
    # On first run, write our own config: standalone (share_instance = no, so the
    # guild never attaches to some other local instance's socket) + AutoInterface
    # for LAN discoverability. If --listen is given, also add a TCPServerInterface
    # so remote clients can connect directly by IP. If the config exists, it is
    # used untouched unless the listen setting changed.
    rns_configdir = args.rns_configdir or os.path.join(STORAGE, "rns")
    cfgfile = os.path.join(rns_configdir, "config")

    listen_host, listen_port = "0.0.0.0", 29221
    if args.listen:
        parts = args.listen.rsplit(":", 1)
        listen_host = parts[0] if len(parts) == 2 else "0.0.0.0"
        listen_port = int(parts[-1])

    def _config_matches():
        try:
            with open(cfgfile) as f:
                content = f.read()
            if args.listen:
                return ("listen_port = %d" % listen_port) in content and \
                       ("listen_ip = %s" % listen_host) in content
            return "AutoInterface" in content and "TCPServerInterface" not in content
        except Exception:
            return False

    if not os.path.exists(cfgfile) or not _config_matches():
        os.makedirs(rns_configdir, exist_ok=True)
        with open(cfgfile, "w") as f:
            f.write("[reticulum]\n"
                    "  enable_transport = no\n"
                    "  share_instance = no\n\n"
                    "[interfaces]\n")
            if args.listen:
                f.write("  [[TCPServerInterface]]\n"
                        "    type = TCPServerInterface\n"
                        "    enabled = yes\n"
                        "    listen_ip = %s\n"
                        "    listen_port = %d\n" % (listen_host, listen_port))
            else:
                f.write("  [[AutoInterface]]\n"
                        "    type = AutoInterface\n"
                        "    enabled = yes\n")
    _boot_loglevel = None
    try:
        _boot_loglevel = int(os.environ.get("SHADES_RNS_LOGLEVEL"))
    except (TypeError, ValueError):
        _boot_loglevel = None
    if _boot_loglevel is None:
        reticulum = RNS.Reticulum(configdir=rns_configdir)
    else:
        reticulum = RNS.Reticulum(configdir=rns_configdir,
                                  loglevel=_boot_loglevel)

    ipath = os.path.join(STORAGE, "identity")
    if os.path.exists(ipath):
        guild_identity = RNS.Identity.from_file(ipath)
    else:
        guild_identity = RNS.Identity()
        guild_identity.to_file(ipath)
        try:
            os.chmod(ipath, 0o600)
        except OSError:
            pass

    # LXMF router: ingest + propagation (mesh reachability)
    router = LXMF.LXMRouter(identity=guild_identity, storagepath=STORAGE)
    guild_delivery = router.register_delivery_identity(guild_identity, display_name=GUILD_NAME)
    router.register_delivery_callback(on_message)
    router.enable_propagation()

    # The chatroom node destination — what makes the guild browsable
    node_destination = RNS.Destination(
        guild_identity, RNS.Destination.IN, RNS.Destination.SINGLE,
        "nomadnetwork", "node")

    RNS.log("route-reg: PAGE_ROUTES=%d API_ROUTES=%d hermes_page=%d"
            % (len(PAGE_ROUTES), len(API_ROUTES),
               sum(1 for k in PAGE_ROUTES if "/Hermes/" in k)),
            RNS.LOG_NOTICE)
    for path, fn in PAGE_ROUTES.items():
        node_destination.register_request_handler(path, response_generator=fn,
                                                  allow=RNS.Destination.ALLOW_ALL)
        # RNS matches request-handler paths EXACTLY. A link written with
        # a different case than the registered route (e.g. /page/SHades/
        # vs /page/sHades/) resolves to no handler, and the client shows
        # "no response" after its timeout. Register the case variants so
        # a page answers however its path is spelled.
        for variant in _page_path_variants(path):
            if variant != path:
                node_destination.register_request_handler(
                    variant, response_generator=fn,
                    allow=RNS.Destination.ALLOW_ALL)
    for path, fn in API_ROUTES.items():
        node_destination.register_request_handler(path, response_generator=fn,
                                                  allow=RNS.Destination.ALLOW_ALL)
    RNS.log("route-reg: done, handlers=%d"
            % len(node_destination.request_handlers), RNS.LOG_NOTICE)

    # voice-pub raw lane: inbound node links get a packet callback for
    # one-packet voice frames (k="voice-pub"); the request lane's
    # /api/v1/voice/publish remains for clients without a link in hand
    node_destination.set_link_established_callback(_on_node_link_established)
    # re-register attachment files from previous runs
    paths = [r["path"] for r in store.list_attachment_paths(db, db_lock)]
    for fname in paths:
        node_destination.register_request_handler(
            "/file/attachments/" + fname, serve_attachment_file,
            allow=RNS.Destination.ALLOW_ALL, auto_compress=32_000_000)

    # re-register v1 blobs and site resources from previous runs (one handler
    # per file, the nomadnet Node.py register_files pattern). Also legacy
    # /file/attachments/ files: handlers live only in RAM from store time,
    # so a restart would otherwise strand every pre-restart attachment.
    # Directories (e.g. the chunked-upload staging dir) are not files and
    # get no handlers.
    bdir = os.path.join(STORAGE, "blobs")
    for fname in os.listdir(bdir):
        if os.path.isdir(os.path.join(bdir, fname)):
            continue
        node_destination.register_request_handler(
            "/file/blobs/" + fname, serve_blob_file,
            allow=RNS.Destination.ALLOW_ALL, auto_compress=32_000_000)
    adir = os.path.join(STORAGE, "attachments")
    if os.path.isdir(adir):
        for fname in os.listdir(adir):
            if not re.match(r"^[0-9a-f]{32}\.[a-z0-9]{1,8}$", fname):
                continue
            node_destination.register_request_handler(
                "/file/attachments/" + fname, serve_attachment_file,
                allow=RNS.Destination.ALLOW_ALL, auto_compress=32_000_000)
    sroot = os.path.join(STORAGE, "sites")
    for cid in os.listdir(sroot):
        cdir = os.path.join(sroot, cid)
        if not os.path.isdir(cdir):
            continue
        for root, _, files in os.walk(cdir):
            for fn in files:
                rel = os.path.relpath(os.path.join(root, fn), cdir)
                rel = rel.replace(os.sep, "/")
                node_destination.register_request_handler(
                    f"/file/sites/{cid}/{rel}", serve_site_file,
                    allow=RNS.Destination.ALLOW_ALL, auto_compress=32_000_000)

    ensure_channel("general")
    _ensure_ai_harness_channel()

    # Seed the moderator set from moderators.txt (boot-time source of truth).
    # Without this, MODERATORS stays empty and ban/mod paths never authorize.
    load_moderators(os.path.join(STORAGE, "moderators.txt"))
    # Admin whitelist (same format) — also drives the Admin role.
    load_admins(os.path.join(STORAGE, "admin.txt"))
    # Role seeding (U5): admin.txt -> Admin role, moderators.txt -> Moderator.
    load_role_seeds(STORAGE)

    node_hash     = hexstr(node_destination.hash)
    delivery_hash = hexstr(guild_delivery.hash)
    prop_hash     = hexstr(router.propagation_destination.hash)
    store.save_guild(db, db_lock, GUILD_ID, GUILD_NAME, node_hash, delivery_hash, prop_hash)
    # the community's signing key exists from boot: the community's
    # records (charters, casebooks, delegation certificates) are signed
    # with it, and its lifecycle is a signed transition chain
    try:
        _community_key_ensure("system")
    except Exception as e:
        RNS.log("community key: could not create the genesis key: %s" % e,
                RNS.LOG_ERROR)

    info = {"name": GUILD_NAME, "node_hash": node_hash,
            "delivery_hash": delivery_hash, "prop_hash": prop_hash,
            "storage": STORAGE}
    with open(os.path.join(STORAGE, "guild_info.json"), "w") as f:
        json.dump(info, f, indent=2)

    RNS.log(f"sHades guild '{GUILD_NAME}' active", RNS.LOG_NOTICE)
    RNS.log(f"  browse node : {node_hash}  (NomadNet: add as node)", RNS.LOG_NOTICE)
    RNS.log(f"  post via LXM: {delivery_hash}  (#channel first token)", RNS.LOG_NOTICE)
    RNS.log(f"  propagation : {prop_hash}", RNS.LOG_NOTICE)

    # Reap clients that miss two consecutive 4s announcements (8 s stale).
    threading.Thread(target=_node_reaper, daemon=True).start()
    global _BOOT_ARGV
    # tay's bare boot (2026-11-20): `python sHades.py` passes argv=None
    # here and list(None) crashed the hub right after the announce
    # banner on every bare boot since 0.36.21 (all CI boots passed
    # argv, so the bare path had no receipt). A bare boot restarts
    # bare instead of crashing.
    _BOOT_ARGV = list(argv) if argv is not None else []
    _update_maybe_tick(force=True)
    threading.Thread(target=announce_all, daemon=True).start()
    threading.Thread(target=_hub_keepalive_loop, daemon=True).start()
    try:
        while True:
            time.sleep(10)
            _announce_now()   # re-announce frequently so clients can discover us
    except KeyboardInterrupt:
        RNS.log("Shutting down.", RNS.LOG_NOTICE)

# ADR 0002: the hermes surface backend registers its own routes at
# import time (page routes for the micron shell, api routes for the
# agent-initiated command queue). Imported last: it needs the full
# route/decorator machinery (wrap_json_api and friends) to exist.
import hermes_bridge  # noqa: E402,F401

if __name__ == "__main__":
    # tay's boot (0.36.25 fold-4): the flags live in sys.argv, not in
    # the argv parameter - list(None) crashed AFTER the banner on
    # every boot (bare or flagged) since P11 chain 2, and a guard
    # alone would restart a flagged hub flagless. The entry feeds the
    # real CLI here so _BOOT_ARGV carries the flags through a restart.
    try:
        _update_boot_guard()  # P11f: an interrupted swap never serves
    except Exception as e:
        RNS.log("boot guard: %s" % e, RNS.LOG_ERROR)
    run(sys.argv[1:])
