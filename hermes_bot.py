#!/usr/bin/env python3
"""sHades hermes-agent bot — a standalone LXMF peer that answers DMs with Hermes.

Architecture (mirrors the sHades guild conventions):
  * Own RNS instance in its own configdir (share_instance = no) + AutoInterface,
    so it is a first-class node on the mesh, exactly like sHades.py and the
    integ-test peers. An optional TCPServerInterface can be added with --listen.
  * Own LXMRouter + lxmf.delivery destination, announced as a normal peer
    (display name configurable, default "Hermes"). Anyone on the mesh can DM it.
  * Every inbound DM is answered by running `hermes chat -Q --query-file -`
    with a per-peer persistent session (--continue sHades-<hash8>), so each
    peer keeps its own conversation across messages. /new starts over.

Mesh-unsafe bits (RNS/LXMF imports, router setup, announce loop) live inside
main(); the policy core (allowlist, rate limit, ANSI strip, argv building,
command dispatch) is import-light so tests/test_hermes_bot.py can exercise it
on stdlib alone, matching the repo's "pure stdlib, no mesh" test philosophy.

Security: hermes runs with tool access as the bot's user. The default config
allows nobody (allow_all false, allow empty) — every DM gets a "not authorized"
notice until you add peer hashes to "allow" or set "allow_all" true. Without a
TTY hermes cannot interactively approve tools, so unapproved tool use fails
closed; --run-budget/--max-turns bound every session at creation.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
from collections import deque

REPLY_CAP_DEFAULT = 4000
COOLDOWN_DEFAULT = 15          # seconds between hermes runs per peer
RUN_BUDGET_DEFAULT = 300       # hermes --run-budget at session creation
MAX_TURNS_DEFAULT = 12         # hermes --max-turns at session creation
ANNOUNCE_INTERVAL_S = 300
HERMES_TIMEOUT_PAD_S = 60      # wall-clock cap = run_budget + pad

HELP_TEXT = """Hermes bot — I answer DMs with the hermes-agent on this node.
Commands:
  /help   this text
  /new    start a fresh conversation (forgets prior context)
Anything else goes to hermes. Long tasks can take a few minutes."""


# ── config ────────────────────────────────────────────────────────────────

DEFAULT_CONFIG = {
    "display_name": "Hermes",
    "allow": [],                  # 32-hex lxmf.delivery hashes
    "seed_admins_from": os.path.expanduser("~/.sHades/admin.txt"),
                                  # same file sHades.py boots from (one hash per
                                  # line, '#' comments); missing file -> no-op
    "allow_all": False,
    "cooldown_s": COOLDOWN_DEFAULT,
    "run_budget_s": RUN_BUDGET_DEFAULT,
    "max_turns": MAX_TURNS_DEFAULT,
    "reply_cap": REPLY_CAP_DEFAULT,
    "announce_interval_s": ANNOUNCE_INTERVAL_S,
    "listen_port": None,          # optional TCPServerInterface port
}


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
    return cfg


def is_user_hash(h):
    return isinstance(h, str) and len(h) == 32 and \
        all(c in "0123456789abcdef" for c in h.lower())


def is_allowed(peer_hash, cfg):
    if cfg.get("allow_all"):
        return True
    return peer_hash in cfg["allow"]


# ── rate limiting ─────────────────────────────────────────────────────────

class RateLimiter:
    """Per-peer cooldown: one hermes run per cooldown_s, everyone else waits."""

    def __init__(self, cooldown_s):
        self.cooldown_s = cooldown_s
        self.last = {}

    def check(self, peer_hash, now=None):
        now = time.monotonic() if now is None else now
        prev = self.last.get(peer_hash, 0 - self.cooldown_s)
        wait = self.cooldown_s - (now - prev)
        if wait > 0:
            return False, wait
        self.last[peer_hash] = now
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


# ── sessions + hermes invocation ─────────────────────────────────────────

def session_name(peer_hash, gen=1):
    name = "sHades-" + peer_hash[:8]
    return name if gen <= 1 else "%s-%d" % (name, gen)


def build_argv(session, created, cfg, query_path="-"):
    """hermes chat invocation. Overrides (--run-budget/--max-turns) are legal
    only at session creation; a resume inherits the launch settings."""
    argv = ["hermes", "chat", "-Q", "--query-file", query_path,
            "--continue", session, "--create-if-missing"]
    if created:
        argv += ["--run-budget", str(cfg["run_budget_s"]),
                 "--max-turns", str(cfg["max_turns"])]
    return argv


def run_hermes(message, session, created, cfg):
    """Run hermes with the message on stdin. Returns (reply, None) or (None, err)."""
    argv = build_argv(session, created, cfg)
    try:
        proc = subprocess.run(
            argv, input=message, capture_output=True, text=True,
            timeout=cfg["run_budget_s"] + 60, cwd=os.path.expanduser("~"))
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
        self.sessions = {}            # peer_hash -> {"session": name, "gen": int}

    def load_sessions(self, path):
        try:
            with open(path) as f:
                data = json.load(f)
            if isinstance(data, dict):
                self.sessions = {k: v for k, v in data.items()
                                 if is_user_hash(k) and isinstance(v, dict)
                                 and "session" in v and isinstance(v.get("gen"), int)}
        except (OSError, ValueError):
            self.sessions = {}

    def save_sessions(self, path):
        tmp = path + ".tmp"
        try:
            with open(tmp, "w") as f:
                json.dump(self.sessions, f, indent=1)
            os.replace(tmp, path)
        except OSError:
            pass

    def peer_state(self, peer_hash):
        st = self.sessions.setdefault(peer_hash, {"session": session_name(peer_hash), "gen": 1})
        return st

    def handle_message(self, text, peer_hash):
        """Returns the reply string, or None to send nothing."""
        text = (text or "").strip()
        if not is_allowed(peer_hash, self.cfg):
            return "not authorized — ask the node owner to allowlist your hash:\n" + peer_hash
        if text in ("/help", "/start"):
            return HELP_TEXT
        if text == "/new":
            st = self.peer_state(peer_hash)
            st["gen"] += 1
            st["session"] = session_name(peer_hash, st["gen"])
            return "new conversation started (the old one is forgotten)."
        ok, wait = self.limiter.check(peer_hash)
        if not ok:
            return "slow down — one request per %ds (%.0fs left)." % (
                self.cfg["cooldown_s"], wait)
        st = self.peer_state(peer_hash)
        created = st.get("gen_started") != st["gen"]
        reply, err = self.runner(text, st["session"], created, self.cfg)
        st["gen_started"] = st["gen"]
        if err:
            return "hermes error: %s" % err
        return reply


# ── mesh (only reached from main) ─────────────────────────────────────────

def write_rns_config(rns_configdir, listen_port):
    os.makedirs(rns_configdir, exist_ok=True)
    cfgfile = os.path.join(rns_configdir, "config")
    if os.path.exists(cfgfile):
        return
    with open(cfgfile, "w") as f:
        f.write("[reticulum]\n  enable_transport = no\n  share_instance = no\n\n"
                "[interfaces]\n")
        if listen_port:
            # same shape sHades.py writes: `type` is mandatory in RNS 1.1.3
            f.write("  [[TCPServerInterface]]\n"
                    "    type = TCPServerInterface\n"
                    "    enabled = yes\n"
                    "    listen_ip = 0.0.0.0\n"
                    "    listen_port = %d\n" % listen_port)
        else:
            f.write("  [[AutoInterface]]\n"
                    "    type = AutoInterface\n"
                    "    enabled = yes\n")


def main():
    ap = argparse.ArgumentParser(description="sHades hermes-agent bot")
    ap.add_argument("--storage", default=os.path.join(os.path.expanduser("~"), "reti", "hermes-bot"))
    ap.add_argument("--config", default=None, help="config JSON (default <storage>/hermes_bot.json)")
    ap.add_argument("--rns-configdir", default=None, help="default <storage>/rns")
    ap.add_argument("--listen", type=int, default=None, help="extra TCPServerInterface port")
    args = ap.parse_args()

    os.makedirs(args.storage, exist_ok=True)
    cfg = load_config(args.config or os.path.join(args.storage, "hermes_bot.json"))
    if args.listen:
        cfg["listen_port"] = args.listen

    import RNS                                   # noqa: E402  (mesh-only)
    import LXMF                                  # noqa: E402

    rns_configdir = args.rns_configdir or os.path.join(args.storage, "rns")
    write_rns_config(rns_configdir, cfg.get("listen_port"))
    reticulum = RNS.Reticulum(configdir=rns_configdir)   # noqa: F841
    time.sleep(1.0)

    identity = RNS.Identity()
    router = LXMF.LXMRouter(identity=identity, storagepath=os.path.join(args.storage, "lxmf"))
    delivery = router.register_delivery_identity(identity, display_name=cfg["display_name"])

    bot = Bot(cfg)
    bot.load_sessions(os.path.join(args.storage, "sessions.json"))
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
        lxm = LXMF.LXMessage(dest, delivery, reply, title="Hermes",
                             desired_method=LXMF.LXMessage.DIRECT)
        router.handle_outbound(lxm)

    def worker():
        while True:
            with lock:
                while not inbox:
                    lock.wait()
                lxm = inbox.popleft()
            try:
                peer = lxm.source.hash.hex()
                text = lxm.content.decode("utf-8", "replace")
                dlog("dm from %s: %r" % (peer[:8], text[:80]))
                reply = bot.handle_message(text, peer)
                bot.save_sessions(os.path.join(args.storage, "sessions.json"))
                if reply:
                    sender(peer, cap_reply(reply, cfg["reply_cap"]))
            except Exception as e:                # never let one DM kill the worker
                dlog("worker error: %r" % e)

    def dlog(msg):
        print(time.strftime("%F %T"), msg, flush=True)

    dlog("hermes bot up as %s (%s); allow_all=%s, allowlisted=%d" % (
        cfg["display_name"], delivery.hash.hex(), cfg["allow_all"], len(cfg["allow"])))
    threading.Thread(target=worker, daemon=True).start()
    threading.Thread(target=worker, daemon=True).start()

    try:
        while True:
            time.sleep(60)
            router.announce(delivery.hash)        # keep paths fresh like the guild reaper expects
    except KeyboardInterrupt:
        pass
    finally:
        bot.save_sessions(os.path.join(args.storage, "sessions.json"))
        router.exit_handler()


if __name__ == "__main__":
    main()
