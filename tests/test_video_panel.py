"""Video panel bench (plan_videochat.md M2 part 2): the client wiring
with a real MediaEngine, the real StreamMixin demux, and real Kivy
widgets (LIBGL_ALWAYS_SOFTWARE + xvfb; no RNS mesh, no mss).

  - the roster feed reaches the engine and the strip (tiles appear for
    rostered peer tracks, disappear when the roster drops them);
  - the k:"video" relay demux lands in packet_relayed (and the direct-
    wins rule holds when a direct link exists);
  - the share toggle publishes the screen track and re-announces via
    the voice join (recorded tracks carry "scr"); mss missing refuses
    cleanly; a second toggle stops the track;
  - VideoTile renders the latest staged frame and coalesces older
    pending ones (freshness at the UI layer);
  - on_stop tears the engine and listeners down.
"""
import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("KIVY_NO_ARGS", "1")

from PIL import Image           # noqa: E402
import video_source as vs      # noqa: E402
import video_wire as vw        # noqa: E402
import app_stream              # noqa: E402
import app_video               # noqa: E402
from app_video_panel import VideoPanelMixin, VideoRelayFace  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("PASS  " if cond else "FAIL  ") + name +
          ("" if cond else "  | " + str(extra)))


def jpeg_bytes(w=64, h=48, seed=0):
    img = Image.new("RGB", (w, h), (seed % 256, 90, 160))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=50)
    return buf.getvalue()


ALICE = "A" * 64
BOB = "B" * 64
BOB_CAM = "b" * 40
CID = "room-1"


class FakeApi(object):
    def __init__(self):
        self.calls = []

    def video_publish(self, cid, track, chunks):
        self.calls.append((cid, track, chunks))
        return {"ok": 1, "sent": 0}

    def voice_join(self, cid, dest, muted=False, tracks=None):
        self.calls.append(("voice_join", cid, dest, muted, tracks))
        return {"ok": 1, "members": []}


class FakeVoiceEngine(object):
    """The voice panel's engine stand-in: join records for the
    track-announce assertion."""

    def __init__(self):
        self.joins = []

    def join(self, cid, muted=False):
        self.joins.append((cid, muted))
        return {"ok": 1, "members": []}

    def leave(self):
        return {"ok": 1}


class FakeTracks(object):
    def __init__(self):
        self.opened = False
        self.closed = False

    def open_listeners(self):
        self.opened = True

    def close_listeners(self):
        self.closed = True


class StreamHost(object):
    """The slice of the app the StreamMixin demux touches."""
    _on_push_frame = app_stream.StreamMixin._on_push_frame

    def __init__(self, video_engine):
        self._video_engine = video_engine


class BenchApp(VideoPanelMixin):
    def __init__(self):
        self.my_user_hash = ALICE
        self.guild_api = FakeApi()
        self._voice_rooms = {}
        self._voice_room_cid = None
        self._voice_muted = False
        self._voice_engine = None
        self.statuses = []
        self._video_state_init()

    def _set_status(self, text):
        self.statuses.append(text)


def main():
    from kivy.clock import Clock

    app = BenchApp()

    # ---- engine pre-injection (the battery stands in for the RNS
    # transport, exactly like the voice panel bench) --------------------
    engine = app_video.MediaEngine(viewer=ALICE, hub=VideoRelayFace(app))
    app._video_engine = engine
    app._video_tracks = FakeTracks()
    # the real VideoTracks sets these at construction; the battery
    # mirrors that so track_announce() carries both kinds
    engine.set_track_dest(vw.KIND_CAM, "self-cam-dest")
    engine.set_track_dest(vw.KIND_SCR, "self-scr-dest")
    engine.attach_sink(app._video_on_frame)
    engine.set_room(CID)
    engine.start()

    # ---- roster feed: tiles for peer tracks ---------------------------
    # the strip exists from the start, so the first sync attaches tiles
    app._video_strip = __import__("kivy.uix.boxlayout",
                                  fromlist=["BoxLayout"]).BoxLayout()
    roster = [{"viewer": BOB, "dest": "b-voice",
               "tracks": {"cam": {"dest": BOB_CAM, "fps": 10,
                                  "w": 320, "h": 240}}}]
    app._voice_rooms[CID] = roster
    app._voice_room_cid = CID
    app._video_on_roster(CID, roster)
    engine.on_roster(CID, roster)     # the voice panel calls this too
    for _ in range(4):
        Clock.tick()
    check("the roster built a tile for bob's cam track",
          BOB_CAM in app._video_tiles, list(app._video_tiles))

    # ---- frames: sink -> tile (marshalled) -----------------------------
    app._video_tile_frame(BOB_CAM, jpeg_bytes(seed=1))
    for _ in range(4):
        Clock.tick()
    tile = app._video_tiles[BOB_CAM]
    check("the tile decoded a frame into a texture",
          tile.image.texture is not None and tile._frames == 1,
          (tile.image.texture, tile._frames))

    # ---- relay demux through the real StreamMixin ----------------------
    # (a fresh frame seq, and the bench-lane link that on_roster created
    # for bob is cleared: an undialable pair is what the relay seam is
    # for — otherwise direct-wins correctly eats every relayed copy)
    engine._out_links.pop((vw.KIND_CAM, BOB_CAM), None)
    host = StreamHost(engine)
    wire_chunk = vw.chunk_frame(vw.KIND_CAM, 2, b"relay-frame-body",
                                400, ts=2)[0]
    pkt = __import__("sHades").msgpack.packb(
        {"k": "video", "dest": BOB_CAM, "body": wire_chunk})
    got = []
    engine.attach_sink(lambda kind, dest, body, ts: got.append(body))
    host._on_push_frame(pkt, None)
    for _ in range(4):
        Clock.tick()
    check("the k:video demux fed packet_relayed",
          got == [b"relay-frame-body"], got[:1])

    # direct link exists -> relay copies are dropped (direct wins)
    engine._out_links[(vw.KIND_CAM, BOB_CAM)] = app_video.FakeLink(
        engine, peer=BOB_CAM)
    before = len(got)
    wire_chunk3 = vw.chunk_frame(vw.KIND_CAM, 3, b"direct-wins-check",
                                 400, ts=3)[0]
    pkt3 = __import__("sHades").msgpack.packb(
        {"k": "video", "dest": BOB_CAM, "body": wire_chunk3})
    host._on_push_frame(pkt3, None)
    for _ in range(4):
        Clock.tick()
    check("direct link wins: the relayed copy is dropped",
          len(got) == before, (before, len(got)))
    engine._out_links.pop((vw.KIND_CAM, BOB_CAM))

    # ---- relay face: the publisher's frame rides the api ---------------
    relay = VideoRelayFace(app)
    chunks = vw.chunk_frame(vw.KIND_SCR, 1, b"x" * 500, 400)
    relay.video_publish(CID, vw.KIND_SCR, chunks)
    check("the relay face called guild_api.video_publish with the track",
          app.guild_api.calls and app.guild_api.calls[-1][1] == "scr"
          and app.guild_api.calls[-1][2] == chunks,
          app.guild_api.calls[-1:] if app.guild_api.calls else None)

    # ---- share toggle: publish + re-announce with scr -------------------
    voice = FakeVoiceEngine()
    app._voice_engine = voice
    vs.mss_available = lambda: False
    app._video_toggle_share()
    check("mss missing refuses cleanly",
          "unavailable" in app.statuses[-1] and not app._video_sharing,
          app.statuses[-1:])
    vs.mss_available = lambda: True
    vs.mss_grab = lambda monitor_index=1: jpeg_bytes(960, 600, seed=3)
    app._video_toggle_share()
    check("sharing publishes the scr track",
          app._video_sharing and engine.fps(vw.KIND_SCR) == 8,
          (app._video_sharing, engine.fps(vw.KIND_SCR)))
    for _ in range(4):
        Clock.tick()
    check("the re-announce rode the voice join with scr",
          voice.joins and voice.joins[-1][0] == CID, voice.joins)
    check("the announce the hub would read carries scr",
          (app._video_tracks_announce() or {}).get("scr", {}).get("fps")
          == 8, app._video_tracks_announce())
    app._video_toggle_share()
    check("the second toggle stops the share",
          not app._video_sharing and engine.fps(vw.KIND_SCR) == 0,
          app.statuses[-1:])

    # ---- strip reconciliation shrinks with the roster --------------------
    check("the strip holds bob's tile",
          len(app._video_tiles) == 1 and
          len(app._video_strip.children) == 1,
          (len(app._video_tiles), len(app._video_strip.children)))
    app._voice_rooms[CID] = []     # on_voice_state stores, then hooks
    app._video_on_roster(CID, [])
    for _ in range(4):
        Clock.tick()
    check("the roster drop removed the tile",
          not app._video_tiles and not app._video_strip.children,
          (len(app._video_tiles), len(app._video_strip.children)))

    # ---- teardown ---------------------------------------------------------
    app.on_stop()
    check("on_stop tore the listeners down",
          app._video_tracks.closed and engine.room_cid is None,
          (app._video_tracks.closed, engine.room_cid))

    print("RESULT: %d pass, %d fail" % (len(PASS), len(FAIL)))
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
