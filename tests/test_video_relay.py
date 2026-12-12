"""Video relay bench (plan_videochat.md M2 part 1): the hub's video
relay plane at handler level, no RNS links (RNS.Packet and
Transport.transmit are patched to capture the wire).

  - _push_video tags the relayed frame with the SENDER'S TRACK DEST and
    k:"video" (the shape the receiving engine keys its reassembler by);
  - _push_voice is byte-identical to its pre-refactor shape (k:"voice",
    voice dest) — the refactor must not move the voice wire;
  - the sender never receives its own frame; a subscriber without VIEW
    is skipped; subscribers with no active link are skipped;
  - /api/v1/video/publish gates: rate limit, bad track, bad body,
    chunk size bounds, not-in-room, track-not-announced;
  - the happy path fans every chunk out and answers sent=links*chunks;
  - the raw video-pub lane resolves room + track and feeds _push_video.
"""
import base64
import os
import sqlite3
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import sHades  # noqa: E402
import RNS     # noqa: E402

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("PASS  " if cond else "FAIL  ") + name +
          ("" if cond else "  | " + str(extra)))


base = tempfile.mkdtemp(prefix="shades_video_relay_")
sHades.STORAGE = base


def mkid():
    i = RNS.Identity()
    return i, sHades.hexstr(RNS.Destination(
        i, RNS.Destination.OUT, RNS.Destination.SINGLE,
        "lxmf", "delivery").hash)


a_ident, ALICE = mkid()
b_ident, BOB = mkid()

sHades.db = sqlite3.connect(os.path.join(base, "sHades.db"))
sHades.db.row_factory = sqlite3.Row
sHades.db.executescript(sHades.SCHEMA)
sHades._migrate_schema(sHades.db)
sHades.db.commit()
for uh, name in ((ALICE, "alice"), (BOB, "bob")):
    sHades.db.execute("INSERT INTO users (dest_hash, username, registered_at)"
                      " VALUES (?, ?, ?)", (uh, name, sHades.now()))
sHades.db.commit()
sHades.load_role_seeds(base)
everyone_role = sHades._ensure_role("everyone", sHades.PERMS["VIEW"])
sHades._assign_role(ALICE, everyone_role)
sHades._assign_role(BOB, everyone_role)
sHades.DEBUG = False

CID = sHades.store.ensure_channel(
    sHades.db, sHades.db_lock, "testguild", "Lounge", kind="voice")

# ---- capture the wire: patched Packet + transmit -----------------------
SENT = []


class FakePacket(object):
    def __init__(self, link, frame):
        self.link = link
        self.frame = frame
        self.raw = frame     # what Transport.transmit would put on the wire

    def pack(self):
        return self


class FakeIface(object):
    pass


class FakeLink(object):
    def __init__(self, lid):
        self.link_id = lid
        self.status = RNS.Link.ACTIVE
        self.attached_interface = FakeIface()


_real_packet = RNS.Packet
_real_transmit = RNS.Transport.transmit
_real_active = RNS.Transport.active_links


def fake_transmit(iface, raw):
    SENT.append(raw)


def install_wire():
    RNS.Packet = FakePacket
    RNS.Transport.transmit = fake_transmit
    RNS.Transport.active_links = [FakeLink("L1"), FakeLink("L2"),
                                  FakeLink("L3")]
    SENT.clear()


def uninstall_wire():
    RNS.Packet = _real_packet
    RNS.Transport.transmit = _real_transmit
    RNS.Transport.active_links = _real_active


def call(path, data, ident):
    payload = sHades.json.dumps(data).encode("utf-8")
    raw = sHades.API_ROUTES[path]("/api/v1/x", payload, "req-1", "L1",
                                  ident, sHades.now())
    return sHades.json.loads(raw.decode("utf-8"))


def wire_frames():
    out = []
    for raw in SENT:
        out.append(sHades.msgpack.unpackb(raw, raw=False))
    return out


def main():
    r = call("/api/v1/voice/join",
             {"channel": CID, "dest": "aa11bb22cc33dd44",
              "tracks": {"cam": {"dest": "a" * 40, "fps": 10,
                                 "w": 320, "h": 240}}}, a_ident)
    check("alice joins with a cam track", r.get("ok") == 1, r)
    call("/api/v1/voice/join",
         {"channel": CID, "dest": "bb22cc33dd44ee55"}, b_ident)

    install_wire()
    try:
        # ---- direct _push_video: the wire shape -------------------------
        sHades.SUBSCRIPTIONS["L2"] = {"user_hash": BOB, "channel": CID,
                                      "cursor": 0, "at": sHades.now()}
        n = sHades._push_video(CID, ALICE, "cam", b"chunk-1")
        frames = wire_frames()
        check("one subscriber link got the chunk", n == 1 and len(SENT) == 1,
              (n, len(SENT)))
        check("the relayed frame is k=video tagged with the track dest",
              frames and frames[0].get("k") == "video"
              and frames[0].get("dest") == "a" * 40
              and frames[0].get("body") == b"chunk-1", frames[:1])

        # ---- _push_voice is byte-identical to its pre-refactor shape ----
        SENT.clear()
        n = sHades._push_voice(CID, ALICE, b"voice-frame")
        frames = wire_frames()
        check("voice relay keeps k=voice + the voice dest",
              frames and frames[0].get("k") == "voice"
              and frames[0].get("dest") == "aa11bb22cc33dd44"
              and frames[0].get("body") == b"voice-frame", frames[:1])

        # ---- sender exclusion + VIEW gate -------------------------------
        sHades.SUBSCRIPTIONS["L1"] = {"user_hash": ALICE, "channel": CID,
                                      "cursor": 0, "at": sHades.now()}
        SENT.clear()
        sHades._push_video(CID, ALICE, "cam", b"chunk-2")
        check("the sender's own subscription is skipped",
              len(SENT) == 1, len(SENT))     # only L2 (bob)

        sHades.SUBSCRIPTIONS["L3"] = {"user_hash": "f" * 32,
                                      "channel": CID, "cursor": 0,
                                      "at": sHades.now()}
        SENT.clear()
        n = sHades._push_video(CID, ALICE, "cam", b"chunk-3")
        check("a non-member (no VIEW) subscriber is skipped",
              n == 1 and len(SENT) == 1, (n, len(SENT)))

        # ---- no active link: skipped, not crashed ------------------------
        fakes = RNS.Transport.active_links
        RNS.Transport.active_links = []
        SENT.clear()
        n = sHades._push_video(CID, ALICE, "cam", b"chunk-4")
        RNS.Transport.active_links = fakes
        check("a subscriber with no active link is skipped", n == 0, n)

        # ---- unknown track: the empty path -------------------------------
        n = sHades._push_video(CID, ALICE, "scr", b"chunk-5")
        check("an unannounced track relays nothing", n == 0, n)
        n = sHades._push_voice(CID, "nobody-here", b"chunk-6")
        check("a sender not in the room relays nothing", n == 0, n)

        # ---- the endpoint: gates ----------------------------------------
        r = call("/api/v1/video/publish",
                 {"channel": CID, "track": "leg", "body": "x"}, a_ident)
        check("bad track refused", r.get("code") == 400, r)
        r = call("/api/v1/video/publish",
                 {"channel": CID, "track": "cam", "body": "!!!not-b64"},
                 a_ident)
        check("bad body refused", r.get("code") == 400, r)
        good = sHades.msgpack.packb([b"a" * 20, b"b" * 20])
        b64 = base64.b64encode(good).decode("ascii")
        r = call("/api/v1/video/publish",
                 {"channel": "nope", "track": "cam", "body": b64}, a_ident)
        check("not-in-room refused", r.get("code") == 404, r)
        bad_chunk = sHades.msgpack.packb([b"a" * 20, b"x" * 900])
        r = call("/api/v1/video/publish",
                 {"channel": CID, "track": "cam",
                  "body": base64.b64encode(bad_chunk).decode("ascii")},
                 a_ident)
        check("oversized chunk refused", r.get("code") == 400, r)
        r = call("/api/v1/video/publish",
                 {"channel": CID, "track": "cam", "body": b64}, b_ident)
        check("a member without the track announced is refused",
              r.get("code") == 400, r)
        # rate limit: 3600 frames / 60s per viewer; pre-fill the window
        # (the endpoint consumed a few tokens in the gate checks above)
        with sHades._rate_lock:
            w = sHades._rate_windows[(ALICE, "_video_pub")]
            w.extend([sHades.now()] * 3600)
        r = call("/api/v1/video/publish",
                 {"channel": CID, "track": "cam", "body": b64}, a_ident)
        check("the frame-rate gate trips", r.get("code") == 429, r)
        r = call("/api/v1/video/publish",
                 {"channel": CID, "track": "cam",
                  "body": base64.b64encode(
                      sHades.msgpack.packb([b"z" * 20])).decode("ascii")},
                 b_ident)
        check("the gate is per viewer (bob is not rate-limited by alice)",
              r.get("code") != 429, r)

        # ---- raw video-pub lane ------------------------------------------
        sHades._rate_windows.clear()
        sHades.VOICE_ROOMS[CID] = {
            ALICE: {"dest": "aa11bb22cc33dd44", "muted": False,
                    "at": sHades.now(),
                    "tracks": {"cam": {"dest": "a" * 40, "fps": 10,
                                       "w": 320, "h": 240}}},
            BOB: {"dest": "bb22cc33dd44ee55", "muted": False,
                  "at": sHades.now()}}
        # ONLINE_LINKS binds the node link id -> viewer (the trust anchor)
        sHades.ONLINE_LINKS["node-link-alice"] = ALICE
        pkt = type("P", (), {"link": type("L", (), {
            "link_id": "node-link-alice"})()})()
        raw = sHades.msgpack.packb({"k": "video-pub", "track": "cam",
                                    "body": b"raw-chunk"})
        SENT.clear()
        sHades._on_link_voice_pub(raw, pkt)
        frames = wire_frames()
        check("the raw video-pub lane fans out via _push_video",
              len(SENT) == 1 and frames[0].get("k") == "video"
              and frames[0].get("dest") == "a" * 40, frames[:1])
        raw = sHades.msgpack.packb({"k": "video-pub", "track": "nope",
                                    "body": b"raw-chunk"})
        SENT.clear()
        sHades._on_link_voice_pub(raw, pkt)
        check("the raw lane refuses an unknown track", len(SENT) == 0,
              len(SENT))
        raw = sHades.msgpack.packb({"k": "voice-pub", "body": b"raw-voice"})
        SENT.clear()
        sHades._on_link_voice_pub(raw, pkt)
        frames = wire_frames()
        check("the raw voice lane still works after the demux split",
              len(SENT) == 1 and frames[0].get("k") == "voice",
              frames[:1])
    finally:
        uninstall_wire()

    print("RESULT: %d pass, %d fail" % (len(PASS), len(FAIL)))
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
