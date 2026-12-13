#!/usr/bin/env python3
"""sHades hermes-agent bot — a guild member that answers chat with Hermes.

Two lanes, one identity:

* **Guild chat** (primary): dials the hub's node destination over TCP,
  identifies with its LXMF identity, joins the guild, then polls each
  enabled channel. A message containing the trigger (default "!hermes")
  is answered IN the channel via the guild API (post_v1). Uses the
  repo's own GuildAPI client (guild_api.py) — the same wire the Kivy
  client speaks. Hub discovery: `hub_tcp` config ("host:port"), or
  "auto" (read the TCPServerInterface port from the hub's rns config).
* **DMs**: the standing LXMF delivery lane — any peer that can reach
  the bot's lxmf.delivery destination DMs it directly.

Policy core (allowlist, cooldown, trigger parsing, argv building,
dispatch) is import-light so tests/test_hermes_bot.py runs on stdlib
alone, matching this repo's "pure stdlib, no mesh" test philosophy.

Security: hermes runs with tool access as the bot's user. Channel and
DM access are gated: DMs deny everyone until allowlisted (admin.txt
seed); channels only answer messages that carry the trigger prefix and
only in configured channels. Without a TTY hermes cannot approve tools
interactively (unapproved use fails closed); --run-budget/--max-turns
bound every session at creation.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections import deque

REPLY_CAP_DEFAULT = 4000
COOLDOWN_DEFAULT = 15
RUN_BUDGET_DEFAULT = 900          # wall-clock cap per hermes run (seconds)
MAX_TURNS_DEFAULT = 12
ANNOUNCE_INTERVAL_S = 300
HERMES_TIMEOUT_PAD_S = 60
BOT_LISTEN_PORT_DEFAULT = 6667      # this bot's own TCPServerInterface (DM lane)
POLL_S_DEFAULT = 6
TRIGGER_DEFAULT = "!hermes"

HELP_TEXT = """Hermes bot — I answer chat with the hermes-agent on this node.
In channels: prefix your question with %s
In DMs: /help (this text), /new (fresh conversation), anything else goes to hermes."""


# ── config ────────────────────────────────────────────────────────────────

DEFAULT_CONFIG = {
    "display_name": "Hermes",
    # DM lane
    "allow": [],                  # 32-hex lxmf.delivery hashes
    "seed_admins_from": "~/.sHades/admin.txt",
                                  # same file sHades.py boots from (one hash
                                  # per line, '#' comments); missing -> no-op
    "allow_all": False,
    "cooldown_s": COOLDOWN_DEFAULT,
    "run_budget_s": RUN_BUDGET_DEFAULT,
    "max_turns": MAX_TURNS_DEFAULT,
    "reply_cap": REPLY_CAP_DEFAULT,
    "hermes_bin": "",             # empty = auto-resolve (which + install paths)
    "announce_interval_s": ANNOUNCE_INTERVAL_S,
    "listen_port": BOT_LISTEN_PORT_DEFAULT,   # own TCPServerInterface (DM lane)
    # guild lane
    "guild_enable": True,
    "hub_tcp": "199.231.189.136:29221",
                                  # the official sHades community hub (the same
                                  # DEFAULT_HUB_ADDRESS kivy_client ships with)
    "guild_node_hash": "",        # optional; empty = auto-discover from announces
    "channels": ["general"],
    "trigger": TRIGGER_DEFAULT,
    "poll_s": POLL_S_DEFAULT,
    "invite_code": "",
}


def is_user_hash(h):
    return isinstance(h, str) and len(h) == 32 and \
        all(c in "0123456789abcdef" for c in h.lower())


def load_config(path):
    cfg = dict(DEFAULT_CONFIG)
    if os.path.exists(path):
        try:
            with open(path) as f:
                data = json.load(f)
            if isinstance(data, dict):
                cfg.update({k: v for k, v in data.items() if k in DEFAULT_CONFIG})
        except (OSError, ValueError):
            pass                                   # corrupt config -> defaults
    if not isinstance(cfg["allow"], list):
        cfg["allow"] = []
    seed = cfg.get("seed_admins_from")
    if isinstance(seed, str) and seed:
        seed = os.path.expanduser(seed)
        if os.path.isfile(seed):
            try:
                with open(seed) as f:
                    cfg["allow"] = cfg["allow"] + [ln.strip() for ln in f]
            except OSError:
                pass
    seen, allow = set(), []
    for h in cfg["allow"]:
        if not is_user_hash(h):
            continue
        h = h.lower()
        if h not in seen:
            seen.add(h)
            allow.append(h)
    cfg["allow"] = allow
    chans = cfg["channels"] if isinstance(cfg["channels"], list) else []
    cfg["channels"] = [str(c).lstrip("#").strip() for c in chans if str(c).strip()]
    cfg["channels"] = cfg["channels"] or list(DEFAULT_CONFIG["channels"])
    return cfg


def is_allowed(peer_hash, cfg):
    if cfg.get("allow_all"):
        return True
    return peer_hash in cfg["allow"]


def parse_hub_tcp(text):
    """Validate the hub address ('host:port'). Returns it or None."""
    if not text or ":" not in str(text):
        return None
    host, port = str(text).rsplit(":", 1)
    if not host or not port.isdigit():
        return None
    return "%s:%s" % (host, port)


# ── rate limiting ─────────────────────────────────────────────────────────

class RateLimiter:
    """Per-key cooldown: one hermes run per cooldown_s, everyone else waits."""

    def __init__(self, cooldown_s):
        self.cooldown_s = cooldown_s
        self.last = {}

    def check(self, key, now=None):
        now = time.monotonic() if now is None else now
        prev = self.last.get(key, 0 - self.cooldown_s)
        wait = self.cooldown_s - (now - prev)
        if wait > 0:
            return False, wait
        self.last[key] = now
        return True, 0


# ── text shaping ──────────────────────────────────────────────────────────

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07")


def strip_ansi(text):
    return ANSI_RE.sub("", text or "")


def cap_reply(text, cap):
    text = strip_ansi(text).strip()
    if len(text) > cap:
        text = text[:cap - 1].rstrip() + "…"
    return text


def extract_trigger(text, trigger):
    """'!hermes how do X' -> 'how do X'; None when the message is not for us.
    The trigger may lead the message or appear anywhere in it."""
    text = (text or "").strip()
    if not trigger:
        return None
    low = text.lower()
    idx = low.find(trigger.lower())
    if idx < 0:
        return None
    rest = text[idx + len(trigger):].strip()
    return rest or None


# ── sessions + hermes invocation ─────────────────────────────────────────

def session_name(peer_key, gen=1):
    name = "sHades-" + re.sub(r"[^A-Za-z0-9]", "", peer_key)[:12]
    return name if gen <= 1 else "%s-%d" % (name, gen)


def build_argv(session, cfg, query_path="-"):
    """hermes chat invocation. Named sessions are resumed flag-free: hermes
    rejects creation overrides on --continue, so runtime is bounded by the
    bot's own wall-clock cap in run_hermes instead."""
    return ["hermes", "chat", "-Q", "--query-file", query_path,
            "--continue", session, "--create-if-missing"]


def resolve_hermes_bin(cfg_bin):
    """Absolute path to the hermes launcher. `hermes_bin` config wins; else
    shutil.which; else the standard install locations (a systemd service
    PATH does not include ~/.local/bin)."""
    if cfg_bin:
        if os.path.isfile(cfg_bin) and os.access(cfg_bin, os.X_OK):
            return cfg_bin
    found = shutil.which("hermes")
    if found:
        return found
    for cand in (os.path.expanduser("~/.local/bin/hermes"),
                 "/usr/local/bin/hermes",
                 "/usr/bin/hermes"):
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return cfg_bin or "hermes"


def run_hermes(message, session, cfg):
    """Run hermes with the message on stdin. Returns (reply, None) or (None, err)."""
    argv = build_argv(session, cfg)
    argv[0] = cfg.get("_hermes_bin") or "hermes"
    try:
        proc = subprocess.run(
            argv, input=message, capture_output=True, text=True,
            timeout=cfg["run_budget_s"] + HERMES_TIMEOUT_PAD_S,
            cwd=os.path.expanduser("~"))
    except subprocess.TimeoutExpired:
        return None, "hermes run exceeded its wall-clock cap; try a smaller ask."
    except OSError as e:
        return None, "hermes binary unavailable: %s" % e
    out = cap_reply(proc.stdout, cfg["reply_cap"])
    if proc.returncode != 0 and not out:
        err = strip_ansi(proc.stderr or "").strip().splitlines()
        return None, (err[-1] if err else "hermes failed (rc=%d)" % proc.returncode)
    return (out or "…"), None


# ── message handling (mesh-free core) ─────────────────────────────────────

class Bot:
    def __init__(self, cfg, runner=None):
        self.cfg = cfg
        self.runner = runner or run_hermes
        self.limiter = RateLimiter(cfg["cooldown_s"])
        self.sessions = {}            # key -> {"session": name, "gen": int}
        self.cursors = {}             # channel -> last seen msg_id (guild lane)
        self.own_hash = None          # set by main(); skip own channel posts

    def load_state(self, path):
        try:
            with open(path) as f:
                data = json.load(f)
            if isinstance(data, dict):
                ss = data.get("sessions")
                if isinstance(ss, dict):
                    self.sessions = {k: v for k, v in ss.items()
                                     if isinstance(k, str) and isinstance(v, dict)
                                     and "session" in v and isinstance(v.get("gen"), int)}
                cs = data.get("cursors")
                if isinstance(cs, dict):
                    self.cursors = {str(k): v for k, v in cs.items()
                                    if isinstance(v, (int, str))}
        except (OSError, ValueError):
            self.sessions, self.cursors = {}, {}

    def save_state(self, path):
        tmp = path + ".tmp"
        try:
            with open(tmp, "w") as f:
                json.dump({"sessions": self.sessions,
                           "cursors": self.cursors}, f, indent=1)
            os.replace(tmp, path)
        except OSError:
            pass

    def peer_state(self, key):
        st = self.sessions.setdefault(key, {"session": session_name(key), "gen": 1})
        return st

    def handle_dm(self, text, peer_hash):
        """DM lane. Returns the reply string, or None to send nothing."""
        text = (text or "").strip()
        if not is_allowed(peer_hash, self.cfg):
            return ("not authorized — ask the node owner to allowlist your "
                    "hash (admin.txt):\n" + peer_hash)
        if text in ("/help", "/start"):
            return HELP_TEXT % self.cfg["trigger"]
        if text == "/new":
            st = self.peer_state("dm:" + peer_hash)   # same key _run_for uses
            st["gen"] += 1
            st["session"] = session_name("dm:" + peer_hash, st["gen"])
            return "new conversation started (the old one is forgotten)."
        ok, wait = self.limiter.check("dm:" + peer_hash)
        if not ok:
            return "slow down — one request per %ds (%.0fs left)." % (
                self.cfg["cooldown_s"], wait)
        return self._run_for("dm:" + peer_hash, text)

    def handle_channel(self, channel, msg):
        """Guild lane: one /api/messages row. Returns (reply, None) — post it
        back into the same channel — or (None, *) to ignore."""
        content = (msg.get("content") or "").strip()
        author = msg.get("author_hash") or ""
        if self.own_hash and author == self.own_hash:
            return None, None
        question = extract_trigger(content, self.cfg["trigger"])
        if question is None:
            return None, None
        ok, _ = self.limiter.check("ch:" + channel)
        if not ok:
            return None, None                    # busy answering: skip quietly
        reply = self._run_for("ch:%s:%s" % (channel, author[:8]), question)
        return reply, None

    def _run_for(self, key, text):
        st = self.peer_state(key)
        reply, err = self.runner(text, st["session"], self.cfg)
        if err:
            return "hermes error: %s" % err
        return reply


# ── mesh (only reached from main) ─────────────────────────────────────────

def write_rns_config(rns_configdir, listen_port, hub_tcp=None):
    """AutoInterface (LAN DM lane) + own TCPServerInterface (direct dial) +
    a TCP Client Interface to the hub (guild lane), written BEFORE RNS init —
    interfaces added after init are invisible to the running instance.
    Shape matches sHades.py's config (RNS 1.1.3 requires the type= key)."""
    os.makedirs(rns_configdir, exist_ok=True)
    cfgfile = os.path.join(rns_configdir, "config")
    if os.path.exists(cfgfile):
        return
    with open(cfgfile, "w") as f:
        f.write("[reticulum]\n  enable_transport = no\n  share_instance = no\n\n"
                "[interfaces]\n"
                "  [[AutoInterface]]\n"
                "    type = AutoInterface\n"
                "    enabled = yes\n"
                "  [[TCPServerInterface]]\n"
                "    type = TCPServerInterface\n"
                "    enabled = yes\n"
                "    listen_ip = 0.0.0.0\n"
                "    listen_port = %d\n" % (listen_port or BOT_LISTEN_PORT_DEFAULT))
        if hub_tcp:
            host, port = hub_tcp.rsplit(":", 1)
            f.write("  [[TCP Client Interface]]\n"
                    "    type = TCPClientInterface\n"
                    "    enabled = yes\n"
                    "    target_host = %s\n"
                    "    target_port = %s\n" % (host, port))


def load_identity(path):
    """Persistent bot identity: a stable guild user hash across restarts."""
    import RNS                                # noqa: F401  (mesh-only)
    if os.path.isfile(path):
        return RNS.Identity.from_file(path)
    identity = RNS.Identity()
    identity.to_file(path)
    return identity


def dlog(msg):
    print(time.strftime("%F %T"), msg, flush=True)


def main():
    ap = argparse.ArgumentParser(description="sHades hermes-agent bot")
    # runtime state lives OUTSIDE the repo (identity key, sessions, cursors):
    # default ~/.sHades-bot — never commit it
    ap.add_argument("--storage", default=os.path.expanduser("~/.sHades-bot"))
    ap.add_argument("--config", default=None, help="config JSON (default <storage>/hermes_bot.json)")
    ap.add_argument("--rns-configdir", default=None, help="default <storage>/rns")
    args = ap.parse_args()

    os.makedirs(args.storage, exist_ok=True)
    cfg = load_config(args.config or os.path.join(args.storage, "hermes_bot.json"))
    cfg["_hermes_bin"] = resolve_hermes_bin(cfg.get("hermes_bin"))

    import RNS                                   # noqa: E402  (mesh-only)
    import LXMF                                  # noqa: E402
    from guild_api import GuildAPI               # noqa: E402  (repo client)

    hub_tcp = parse_hub_tcp(cfg["hub_tcp"])      # BEFORE rns init: the client
    rns_configdir = args.rns_configdir or os.path.join(args.storage, "rns")
    write_rns_config(rns_configdir, cfg["listen_port"], hub_tcp)
    reticulum = RNS.Reticulum(configdir=rns_configdir)   # noqa: F841
    time.sleep(1.0)

    identity = load_identity(os.path.join(args.storage, "identity"))
    router = LXMF.LXMRouter(identity=identity, storagepath=os.path.join(args.storage, "lxmf"))
    delivery = router.register_delivery_identity(identity, display_name=cfg["display_name"])
    own_hash = delivery.hash.hex()

    bot = Bot(cfg)
    bot.own_hash = own_hash
    bot.load_state(os.path.join(args.storage, "state.json"))
    inbox = deque()
    lock = threading.Condition()

    def on_delivery(lxm):
        with lock:
            inbox.append(lxm)
            lock.notify()

    router.register_delivery_callback(on_delivery)
    router.announce(delivery.hash)

    def announcer():
        while True:
            time.sleep(cfg["announce_interval_s"])
            try:
                router.announce(delivery.hash)
            except Exception:
                pass

    threading.Thread(target=announcer, daemon=True).start()

    def sender(peer_hash, reply):
        for _ in range(30):                       # wait for a path to the peer
            if RNS.Transport.has_path(bytes.fromhex(peer_hash)):
                break
            RNS.Transport.request_path(bytes.fromhex(peer_hash))
            time.sleep(0.5)
        nid = RNS.Identity.recall(bytes.fromhex(peer_hash))
        if nid is None:
            dlog("no identity for %s; reply dropped" % peer_hash[:8])
            return
        dest = RNS.Destination(nid, RNS.Destination.OUT, RNS.Destination.SINGLE,
                               "lxmf", "delivery")
        router.handle_outbound(LXMF.LXMessage(
            dest, delivery, reply, title="Hermes",
            desired_method=LXMF.LXMessage.DIRECT))

    def dm_worker():
        while True:
            with lock:
                while not inbox:
                    lock.wait()
                lxm = inbox.popleft()
            try:
                peer = lxm.source.hash.hex()
                text = lxm.content.decode("utf-8", "replace")
                dlog("dm from %s: %r" % (peer[:8], text[:80]))
                reply = bot.handle_dm(text, peer)
                bot.save_state(os.path.join(args.storage, "state.json"))
                if reply:
                    sender(peer, cap_reply(reply, cfg["reply_cap"]))
            except Exception as e:                # never let one DM kill the worker
                dlog("dm worker error: %r" % e)

    # ── guild lane ────────────────────────────────────────────────────────
    hub_tcp = parse_hub_tcp(cfg["hub_tcp"])

    def guild_worker():
        if cfg.get("guild_enable") and not hub_tcp:
            dlog("guild mode on but no hub address configured; DM lane only")
        if not hub_tcp:
            return
        host, port = hub_tcp.rsplit(":", 1)

        # node destination: explicit hash, else discover from announces on the
        # community transport (setup_sHades join flow: "auto-discover from the
        # hub's RNS announce"). An sHades hub answers /api/v1/whoami; foreign
        # NomadNet nodes on the transport do not.
        node_hash = cfg.get("guild_node_hash") or None
        if node_hash and not is_user_hash(node_hash):
            node_hash = None

        def discover(timeout_s=240):
            seen = deque(maxlen=24)              # candidate node dests to probe
            probed = set()

            class Discovery:
                # RNS registers only handlers carrying `aspect_filter`, and
                # fires them for announces whose name+identity hash matches it.
                aspect_filter = "nomadnetwork.node"

                @staticmethod
                def received_announce(destination_hash, announced_identity,
                                      app_data):
                    try:
                        h = destination_hash.hex()
                    except Exception:
                        return
                    if h in probed or h in seen:
                        return
                    name = ""
                    try:
                        name = (app_data or b"").decode("utf-8", "replace")
                    except Exception:
                        pass
                    seen.append(h)               # deque: oldest falls off
                    if "shades" in name.lower():
                        seen.append(h)           # re-append: probe it first

            handler = Discovery()
            RNS.Transport.register_announce_handler(handler)
            dlog("guild discovery: listening for the sHades node on %s (%ds)" % (hub_tcp, timeout_s))
            deadline = time.monotonic() + timeout_s
            found = None
            while time.monotonic() < deadline and not found:
                while seen and not found:
                    cand = seen.popleft()
                    if cand in probed:
                        continue
                    probed.add(cand)
                    nid = RNS.Identity.recall(bytes.fromhex(cand))
                    if nid is None:
                        continue
                    dlog("guild discovery: probing %s" % cand[:8])
                    try:
                        nd = RNS.Destination(nid, RNS.Destination.OUT,
                                             RNS.Destination.SINGLE,
                                             "nomadnetwork", "node")
                        lk = RNS.Link(nd)
                        for _ in range(60):
                            if lk.status == RNS.Link.ACTIVE:
                                break
                            time.sleep(0.1)
                        if lk.status != RNS.Link.ACTIVE:
                            lk.teardown()
                            continue
                        lk.identify(identity)
                        res = GuildAPI(reticulum, lk, log=dlog).whoami()
                        lk.teardown()
                        if isinstance(res, dict) and res.get("ok"):
                            found = cand
                            dlog("guild discovery: found sHades hub node %s" % cand)
                            break
                    except Exception as e:
                        dlog("guild discovery: probe %s failed: %r" % (cand[:8], e))
                if not found:
                    time.sleep(2.0)
            RNS.Transport.deregister_announce_handler(handler)
            return found

        if not node_hash:
            node_hash = discover()
        if not node_hash or not is_user_hash(node_hash):
            dlog("guild lane: no sHades hub found on %s; DM lane stays up" % hub_tcp)
            return
        dlog("guild lane: hub node %s" % node_hash)
        for _ in range(120):                     # path to the node destination
            if RNS.Transport.has_path(bytes.fromhex(node_hash)):
                break
            RNS.Transport.request_path(bytes.fromhex(node_hash))
            time.sleep(1.0)
        nid = RNS.Identity.recall(bytes.fromhex(node_hash))
        if nid is None:
            dlog("guild lane: hub identity not recalled")
            return
        node_dest = RNS.Destination(nid, RNS.Destination.OUT,
                                    RNS.Destination.SINGLE,
                                    "nomadnetwork", "node")
        link = RNS.Link(node_dest)
        for _ in range(100):
            if link.status == RNS.Link.ACTIVE:
                break
            time.sleep(0.1)
        if link.status != RNS.Link.ACTIVE:
            dlog("guild lane: link never active")
            return
        link.identify(identity)                  # /api/post needs an identity
        api = GuildAPI(reticulum, link, log=dlog)

        j = api.join(cfg.get("invite_code") or None)
        if j.get("ok"):
            dlog("guild join ok: %r" % (j.get("username") or j.get("status"),))
        else:
            dlog("guild join: %s (invite needed? set invite_code)" % j.get("error"))

        # learn the hub's channels (id + name) so a wrong "channels" config
        # surfaces instead of polling into "unknown channel" forever
        poll_channels = list(cfg["channels"])
        cl = api.channels_list()
        if isinstance(cl, dict) and cl.get("ok"):
            chans = cl.get("channels") or []
            entries = chans if isinstance(chans, list) else []
            dlog("hub channels: %s" % json.dumps(entries)[:400])
            id_by_name = {}
            for c in entries:
                if not isinstance(c, dict):
                    continue
                cid = c.get("id") or c.get("name")
                if isinstance(cid, str):
                    id_by_name[cid] = cid
                    if isinstance(c.get("name"), str):
                        id_by_name[c["name"].lstrip("#")] = cid
            known = [id_by_name[c] for c in poll_channels if c in id_by_name]
            if known:
                poll_channels = known
            else:
                dlog("configured channels %r not on this hub; polling none "
                     "until the config names a real channel" % (poll_channels,))
                poll_channels = []

        while True:
            for cid in poll_channels:
                cursor = bot.cursors.get(cid)
                r = api.messages(cid, since_id=cursor, limit=50)
                if not r.get("ok"):
                    if r.get("error") != "timeout":
                        dlog("poll %s failed: %s" % (cid, r.get("error")))
                    continue
                for row in r.get("messages") or []:
                    mid = row.get("msg_id")
                    if isinstance(mid, str):
                        bot.cursors[cid] = mid
                    try:
                        reply, _ = bot.handle_channel(cid, row)
                        if reply:
                            p = api.post_v1(cid, cap_reply(reply, cfg["reply_cap"]))
                            if not p.get("ok"):
                                dlog("post %s failed: %s" % (cid, p.get("error")))
                    except Exception as e:
                        dlog("channel handler error: %r" % e)
                bot.save_state(os.path.join(args.storage, "state.json"))
            time.sleep(cfg["poll_s"])

    dlog("hermes bot up as %s (%s); allow_all=%s, allowlisted=%d; guild=%s %s" % (
        cfg["display_name"], own_hash, cfg["allow_all"], len(cfg["allow"]),
        "on" if cfg.get("guild_enable") else "off", hub_tcp or "(no hub)"))
    threading.Thread(target=dm_worker, daemon=True).start()
    threading.Thread(target=dm_worker, daemon=True).start()
    threading.Thread(target=guild_worker, daemon=True).start()

    try:
        while True:
            time.sleep(60)
            router.announce(delivery.hash)        # keep DM paths fresh
    except KeyboardInterrupt:
        pass
    finally:
        bot.save_state(os.path.join(args.storage, "state.json"))
        router.exit_handler()


if __name__ == "__main__":
    main()
