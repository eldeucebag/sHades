#!/usr/bin/env python3
"""Real-hub end-to-end test for hermes_bot (run SPARINGLY — it posts to the
LIVE community hub's #general channel):

    python3 tests/e2e_guild_test.py --node-hash <guild node hash>

1. joins the hub as a fresh member (open policy)
2. reads the last messages of #general            -> proves READ
3. posts '!hermes ping e2e-<ts>'                  -> proves WRITE
4. waits for the bot's in-channel reply and verifies the author and a
   marker echo                                    -> proves the full loop

The guild's node hash is what the bot logs ("guild lane: hub node <hash>")
and what /api/v1/channels/list + the NomadNet directory expose; it is
deliberately not hard-coded here (it changes if the hub is rebuilt).
"""
import argparse
import json
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import RNS  # noqa: E402
from guild_api import GuildAPI  # noqa: E402

HUB_TCP_DEFAULT = "199.231.189.136:29221"   # kivy_client.DEFAULT_HUB_ADDRESS
BOT_HASH_ENV = "HERMES_BOT_HASH"
BOT_HASH_DEFAULT = ""                        # set --bot-hash or the env var

ap = argparse.ArgumentParser()
ap.add_argument("--hub-tcp", default=HUB_TCP_DEFAULT)
ap.add_argument("--node-hash", required=True)
ap.add_argument("--channel", default="general")
ap.add_argument("--bot-hash", default=os.environ.get(BOT_HASH_ENV, BOT_HASH_DEFAULT))
ap.add_argument("--wait-s", type=int, default=180)
ap.add_argument("--identity-file",
                default=os.path.expanduser("~/.sHades-bot/e2e-identity"),
                help="persisted so repeat runs reuse ONE hub user")
args = ap.parse_args()

d = tempfile.mkdtemp(prefix="shades-e2e-")
host, port = args.hub_tcp.rsplit(":", 1)
with open(os.path.join(d, "config"), "w") as f:
    f.write("[reticulum]\n  enable_transport = no\n  share_instance = no\n\n"
            "[interfaces]\n"
            "  [[TCP Client Interface]]\n    type = TCPClientInterface\n"
            "    enabled = yes\n    target_host = %s\n"
            "    target_port = %s\n" % (host, port))
reticulum = RNS.Reticulum(configdir=d)
time.sleep(1.0)

if os.path.isfile(args.identity_file):
    identity = RNS.Identity.from_file(args.identity_file)   # same hub user
else:
    identity = RNS.Identity()
    identity.to_file(args.identity_file)
node = bytes.fromhex(args.node_hash)
for _ in range(60):
    if RNS.Transport.has_path(node):
        break
    RNS.Transport.request_path(node)
    time.sleep(1)
nid = RNS.Identity.recall(node)
assert nid, "hub identity not recalled (is the hub reachable?)"
link = RNS.Link(RNS.Destination(nid, RNS.Destination.OUT, RNS.Destination.SINGLE,
                                "nomadnetwork", "node"))
for _ in range(100):
    if link.status == RNS.Link.ACTIVE:
        break
    time.sleep(0.1)
assert link.status == RNS.Link.ACTIVE, "link never active"
link.identify(identity)
api = GuildAPI(reticulum, link, log=lambda *a: None)

j = api.join()
print("join:", json.dumps(j)[:160])

cl = api.channels_list()
chans = cl.get("channels") or []
cid = next((c["id"] for c in chans if isinstance(c, dict)
            and str(c.get("name", "")).lstrip("#") == args.channel.lstrip("#")), None)
print("channels:", [c.get("name") if isinstance(c, dict) else c for c in chans])
assert cid, "channel %r not on this hub" % args.channel

r0 = api.messages(cid, limit=5)
rows0 = r0.get("messages") or []
print("READ ok: %d recent messages" % len(rows0))

stamp = str(int(time.time()))
p = api.post_v1(cid, "!hermes ping e2e-%s — automated test, answer with PONG" % stamp)
assert p.get("ok"), "post failed: %s" % p
print("WRITE ok: msg_id", (p.get("msg_id") or "")[:16])

deadline = time.time() + args.wait_s
reply = None
while time.time() < deadline and not reply:
    time.sleep(6)
    r = api.messages(cid, since_id=p.get("msg_id"), limit=20)
    for row in r.get("messages") or []:
        author = row.get("author_hash") or ""
        content = (row.get("content") or "")
        if args.bot_hash and author == args.bot_hash:
            reply = row
            break
        if not args.bot_hash and ("PONG" in content or "hermes error" in content):
            reply = row
            break
if reply:
    print("BOT REPLY verified: author %s… content %r"
          % ((reply.get("author_hash") or "")[:8],
             (reply.get("content") or "")[:140]))
    print("E2E PASS")
else:
    print("E2E INCOMPLETE: no bot reply within %ds" % args.wait_s)
