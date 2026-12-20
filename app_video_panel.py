"""Video tiles on voice channels + the track publisher
(plan_videochat.md M2 part 2 + M3).

Mixin for the client app, mirroring app_voice_panel's shape:

- one MediaEngine per app session (app_video.py; kivy-free), created at
  voice join; the voice join carries its track announce through the
  voice HubGate's tracks hook (one join request, voice engine
  untouched);
- the roster push feeds engine.on_roster via the voice panel's
  on_voice_state (the _video_on_roster hook);
- relayed frames ride the guild link as k:"video" push frames
  (app_stream demux) into engine.packet_relayed — direct links win;
- the publisher's relay face is guild_api.video_publish (one request
  per frame, the endpoint's per-frame rate gate);
- desktop capture rides video_source: ScreenSource for the screen
  track (mss), CameraSource for the camera track (OpenCV) — both
  optional runtime imports, a missing wheel is a named refusal, never
  an import crash (the client import-cleanliness law);
- the strip is the video control surface while in-call: it appears at
  voice join with a control row (camera / screen publish toggles, a
  live-muted tap per published track) above the tiles;
- self-view: this session's published tracks stage their own encoded
  frames into their own tiles (keyed by the session's track dests),
  so a publisher sees what it sends;
- per-track mute: engine.set_track_paused stops the frames but keeps
  the roster announce — peers' tiles hold the last frame;
- received frames land in VideoTile widgets (a PiP-style strip on the
  root overlay — texture swaps marshalled to the UI thread, latest
  frame wins, older pending frames dropped at render).

This is the only video file that touches widgets; the engine, wire and
transport stay Kivy-free for the batteries.
"""
import io
import threading

import video_wire as vw

KIND_NAMES = {0: "cam", 1: "scr"}      # video_wire.KIND_* -> roster names

GREEN = [0.30, 0.85, 0.42, 1]          # live track (VoiceRow's tokens)
DIM = [0.55, 0.55, 0.55, 1]

# per-kind publish presets — the plan's measured capture rows
VIDEO_PRESETS = {
    vw.KIND_CAM: {"fps": 10, "w": 320, "h": 240, "label": "camera",
                  "short": "cam"},
    vw.KIND_SCR: {"fps": 8, "w": 960, "h": 600, "label": "screen share",
                  "short": "scr"},
}


class VideoRelayFace(object):
    """The publisher's hub face: one video_publish call per frame
    (chunks list) through the guild api."""

    def __init__(self, app):
        self.app = app

    def video_publish(self, cid, kind, chunks):
        api = getattr(self.app, "guild_api", None)
        if api is None:
            return None
        return api.video_publish(cid, KIND_NAMES.get(kind, "cam"), chunks)


class VideoTile(object):
    """One peer's video tile: decodes jpeg bytes into a Kivy texture on
    the UI thread, rendering the LATEST frame and dropping older
    pending ones (video wants freshness, not completeness). The label
    row carries a stop tap: a press stops RECEIVING this stream
    (engine.deny_dest); a stopped stream's tile offers "get" to
    resume (engine.allow_dest)."""

    def __init__(self, sender_dest, label="", on_stop=None):
        from kivy.uix.image import Image
        from kivy.uix.boxlayout import BoxLayout
        from kivy.uix.label import Label
        from kivy.graphics import Color, Rectangle

        self.sender_dest = sender_dest
        self._pending = None
        self._scheduled = False
        self._frames = 0
        self._on_stop = on_stop
        self.stopped = False

        self.box = BoxLayout(orientation="vertical", size_hint=(None, None),
                             size=(160, 132), padding=[2, 2, 2, 2])
        with self.box.canvas.before:
            self._bg = Color(0, 0, 0, 0.55)
            self._bg_rect = Rectangle(pos=self.box.pos,
                                      size=self.box.size)
        self.box.bind(pos=self._sync_bg, size=self._sync_bg)
        self.image = Image(allow_stretch=True, keep_ratio=False)
        self.box.add_widget(self.image)
        row = BoxLayout(orientation="horizontal", size_hint_y=None,
                        height=14)
        self.label = Label(text=label[:18], font_size="10sp",
                           size_hint_x=1, color=(1, 1, 1, 0.9))
        row.add_widget(self.label)
        self.stop_tap = None
        if on_stop is not None:
            try:
                from client_widgets import _MiniTap
                self.stop_tap = _MiniTap(
                    text="x", color=(1, 1, 1, 0.55),
                    size_hint_x=None, width=18,
                    cb=lambda down: self._on_stop(self.sender_dest)
                    if self._on_stop else None)
                row.add_widget(self.stop_tap)
            except Exception:
                self.stop_tap = None
        self.box.add_widget(row)

    def _sync_bg(self, w, _value):
        self._bg_rect.pos = w.pos
        self._bg_rect.size = w.size

    def set_frame_bytes(self, jpeg):
        """Any thread: stage the frame; one UI callback renders the
        newest staged frame (older pending frames coalesce away)."""
        self._pending = jpeg
        if self._scheduled:
            return
        self._scheduled = True
        try:
            from kivy.clock import Clock
            Clock.schedule_once(self._apply, 0)
        except Exception:
            self._scheduled = False

    def _apply(self, dt):
        self._scheduled = False
        jpeg = self._pending
        self._pending = None
        if not jpeg:
            return
        try:
            from kivy.core.image import Image as CoreImage
            ci = CoreImage(io.BytesIO(jpeg), ext="jpg", nocache=True)
            self.image.texture = ci.texture
            self._frames += 1
        except Exception as e:
            print("video tile decode failed: %r" % e)


class VideoPanelMixin:
    """Video strip, screen-share publisher, engine ownership."""

    def _video_state_init(self):
        self._video_engine = None
        self._video_tracks = None
        self._video_screen = None      # the scr source while sharing
        self._video_sharing = False    # (the M2 attrs; kept in sync)
        self._video_active = {}        # kind -> live capture source
        self._video_tiles = {}         # sender_track_dest -> VideoTile
        self._video_strip = None       # the overlay's tile row
        self._video_controls = None    # the overlay's control row
        self._video_strip_overlay = None
        self._video_lock = threading.RLock()

    def _video_sync_legacy(self):
        """The M2 scr attrs stay true while the generalized per-kind
        state changes (voice-leave and older call sites read them)."""
        self._video_screen = self._video_active.get(vw.KIND_SCR)
        self._video_sharing = vw.KIND_SCR in self._video_active

    # ---- engine + transport lifecycle -----------------------------------

    def _video_ensure_engine(self):
        """One engine + track transport per app session (created at
        voice join). Batteries pre-set _video_engine and skip this."""
        if self._video_engine is not None:
            return True
        user_hash = getattr(self, "my_user_hash", "") or ""
        if not user_hash:
            return False
        try:
            import RNS
            import client_video as cvt
            from app_video import MediaEngine

            engine = MediaEngine(viewer=user_hash,
                                 hub=VideoRelayFace(self))
            my_ident = RNS.Identity.from_file(self._identity_file())
            tracks = cvt.VideoTracks(
                my_ident, engine, verifier=self._video_verify)
            self._video_engine = engine
            self._video_tracks = tracks
            engine.attach_sink(self._video_on_frame)
            engine.start()
            return True
        except Exception as e:
            print("video engine setup failed: %r" % e)
            return False

    def _video_tracks_announce(self):
        """The voice HubGate reads this at join time: the video engine's
        live track announce, or None for a voice-only join."""
        engine = getattr(self, "_video_engine", None)
        try:
            return engine.track_announce() if engine is not None else None
        except Exception:
            return None

    def _video_verify(self, viewer_hex):
        """Roster gate for inbound track links: the viewer must be in
        the joined voice room (the roster the hub already pushed)."""
        room = getattr(self, "_voice_room_cid", None)
        rows = (getattr(self, "_voice_rooms", None) or {}).get(room) or []
        for m in rows:
            if isinstance(m, dict) and m.get("viewer") == viewer_hex:
                return True
        return False

    def _video_on_voice_joined(self, cid):
        """Voice join hook: point the engine at the room, open the track
        listeners, and re-announce any active share tracks. The strip
        (the video control surface) appears now: in-call is when its
        publish toggles are wanted, publish or not."""
        if not self._video_ensure_engine():
            return
        engine = self._video_engine
        engine.set_room(cid)
        try:
            self._video_tracks.open_listeners()
        except Exception as e:
            print("video listeners failed: %r" % e)
        self._video_update_roster_tracks()
        self._video_strip_ensure()
        self._video_controls_refresh()

    def _video_on_voice_left(self):
        engine = getattr(self, "_video_engine", None)
        for kind in list(getattr(self, "_video_active", {}) or {}):
            self._video_stop_kind(kind)     # leaving stops every track
        if engine is not None:              # and releases the devices
            engine.stop()
            engine.set_room(None)
        self._video_sharing = False
        self._video_screen = None
        try:
            Clock.schedule_once(
                lambda dt: self._video_strip_teardown(), 0)
        except Exception:
            pass

    def _video_update_roster_tracks(self):
        """Re-announce this session's tracks: a voice re-join carries
        the video announce (HubGate reads it at call time). Idempotent:
        the hub treats a re-join as a roster entry update."""
        engine = getattr(self, "_video_engine", None)
        voice = getattr(self, "_voice_engine", None)
        cid = getattr(self, "_voice_room_cid", None)
        if engine is None or voice is None or cid is None:
            return
        try:
            voice.join(cid, muted=getattr(self, "_voice_muted", False))
        except Exception as e:
            print("video track announce failed: %r" % e)

    # ---- roster feed (voice panel hook) ----------------------------------

    def _video_on_roster(self, cid, members):
        engine = getattr(self, "_video_engine", None)
        if engine is None or cid != getattr(self, "_voice_room_cid", None):
            return
        engine.on_roster(cid, members)
        try:
            Clock.schedule_once(
                lambda dt: self._video_strip_sync(), 0)
        except Exception:
            pass

    # ---- frames + tiles ---------------------------------------------------

    def _video_on_frame(self, kind, sender_dest, body, ts):
        """Engine thread: marshal the decoded-frame handoff to the UI."""
        try:
            Clock.schedule_once(
                lambda dt, d=sender_dest, b=body:
                self._video_tile_frame(d, b), 0)
        except Exception:
            pass

    def _video_tile_frame(self, sender_dest, jpeg):
        tile = self._video_tiles.get(sender_dest)
        if tile is not None:
            tile.set_frame_bytes(jpeg)

    def _video_strip_sync(self):
        """Reconcile the tile map with the roster's live tracks plus
        this session's own published ones (self-view, keyed by the
        session's track dests); widget attachment happens only when
        the strip container exists."""
        room = getattr(self, "_voice_room_cid", None)
        rows = (getattr(self, "_voice_rooms", None) or {}).get(room) or []
        me = getattr(self, "my_user_hash", "") or ""
        want = {}
        for m in rows:
            if not isinstance(m, dict) or m.get("viewer") == me:
                continue
            for name in ("cam", "scr"):
                t = (m.get("tracks") or {}).get(name)
                if isinstance(t, dict) and t.get("dest"):
                    want[t["dest"]] = m.get("username") or name
        engine = getattr(self, "_video_engine", None)
        if engine is not None:
            for kind in (vw.KIND_CAM, vw.KIND_SCR):
                dest = engine.track_dest(kind)
                if dest and engine.fps(kind):
                    p = VIDEO_PRESETS[kind]
                    state = (" (muted)"
                             if engine.track_paused(kind) else "")
                    want[dest] = "you - %s%s" % (p["short"], state)
        if want and self._video_strip is None:
            self._video_strip_ensure()   # a peer started publishing
        with self._video_lock:
            for dest in list(self._video_tiles):
                if dest not in want:
                    tile = self._video_tiles.pop(dest)
                    if self._video_strip is not None:
                        self._video_strip.remove_widget(tile.box)
            for dest, name in want.items():
                tile = self._video_tiles.get(dest)
                if tile is None:
                    tile = VideoTile(dest, label=name,
                                     on_stop=self._video_tap_stream_stop)
                    self._video_tiles[dest] = tile
                    if self._video_strip is not None:
                        self._video_strip.add_widget(tile.box)
                elif tile.label.text != name[:18]:
                    tile.label.text = name[:18]
                stopped = bool(engine is not None and engine.denied(dest))
                tile.stopped = stopped
                if tile.stop_tap is not None:
                    tile.stop_tap.text = "get" if stopped else "x"
                    tile.stop_tap.color = GREEN if stopped \
                        else (1, 1, 1, 0.55)

    def _video_strip_clear(self):
        with self._video_lock:
            for tile in self._video_tiles.values():
                if self._video_strip is not None:
                    self._video_strip.remove_widget(tile.box)
            self._video_tiles = {}

    def _video_strip_ensure(self):
        """The overlay container: a control row above a horizontal tile
        strip, docked to the top of the root window (PiP style; kv-free
        by design)."""
        if self._video_strip is not None:
            return self._video_strip
        try:
            from kivy.uix.floatlayout import FloatLayout
            from kivy.uix.boxlayout import BoxLayout
            from kivy.core.window import Window

            overlay = FloatLayout(size_hint=(1, 1))
            pane = BoxLayout(orientation="vertical",
                             size_hint=(None, None), spacing=4)
            pane.bind(minimum_width=lambda w, wdt:
                      setattr(w, "width", wdt))
            pane.bind(minimum_height=lambda w, hgt:
                      setattr(w, "height", hgt))
            controls = BoxLayout(orientation="horizontal",
                                 size_hint=(None, None), height=20,
                                 spacing=10, padding=[6, 0, 6, 0])
            strip = BoxLayout(orientation="horizontal",
                              size_hint=(None, None), height=132,
                              spacing=6, padding=[6, 6, 6, 6])
            strip.bind(minimum_width=lambda w, wdt:
                       setattr(w, "width", wdt))
            pane.add_widget(controls)
            pane.add_widget(strip)
            overlay.add_widget(pane)
            pane.pos_hint = {"x": 0, "top": 1}

            def reanchor(_w, _size):
                pane.y = Window.top - pane.height - 6
            Window.bind(size=reanchor)
            pane.bind(size=reanchor)
            reanchor(Window, Window.size)
            root = getattr(self, "root", None)
            if root is None:
                return None
            root.add_widget(overlay)
            self._video_strip = strip
            self._video_controls = controls
            self._video_strip_overlay = overlay
            self._video_controls_refresh()
            self._video_strip_sync()   # existing tiles attach now
            return strip
        except Exception as e:
            print("video strip unavailable: %r" % e)
            return None

    def _video_strip_teardown(self):
        """Remove the overlay (voice leave): tiles, controls, strip."""
        self._video_strip_clear()
        overlay = getattr(self, "_video_strip_overlay", None)
        if overlay is None:
            return      # not ours (a bench-injected strip): leave it
        try:
            root = getattr(self, "root", None)
            if root is not None:
                root.remove_widget(overlay)
        except Exception:
            pass
        self._video_strip_overlay = None
        self._video_controls = None
        self._video_strip = None

    def _video_controls_refresh(self):
        """Rebuild the control taps: one publish toggle per kind, plus
        a live/muted state tap per published track."""
        controls = getattr(self, "_video_controls", None)
        if controls is None:
            return
        try:
            from kivy.metrics import dp
            from client_widgets import _MiniTap
        except Exception as e:
            print("video controls unavailable: %r" % e)
            return
        engine = getattr(self, "_video_engine", None)
        for child in list(controls.children):
            controls.remove_widget(child)
        for kind in (vw.KIND_CAM, vw.KIND_SCR):
            p = VIDEO_PRESETS[kind]
            on = kind in self._video_active
            controls.add_widget(_MiniTap(
                text=p["label"], color=GREEN if on else DIM,
                size_hint_x=None, width=dp(64),
                cb=lambda _down, k=kind: self._video_toggle_track(k)))
            if on:
                paused = False
                if engine is not None:
                    paused = engine.track_paused(kind)
                controls.add_widget(_MiniTap(
                    text="%s: %s" % (p["short"],
                                     "muted" if paused else "live"),
                    color=DIM if paused else GREEN,
                    size_hint_x=None, width=dp(72),
                    cb=lambda _down, k=kind: self._video_toggle_mute(k)))

    # ---- publishing: camera + screen (M2/M3) -------------------------------

    def _video_toggle_track(self, kind):
        """Publish/stop one track; camera and screen are independent and
        both can run at once. Capture wheels are optional runtime
        imports: missing -> named refusal, never an import crash (the
        client import-cleanliness law)."""
        import video_source as vs
        if kind not in VIDEO_PRESETS:
            return
        if not self._video_ensure_engine():
            self._set_status("video: engine unavailable (try again)")
            return
        engine = self._video_engine
        p = VIDEO_PRESETS[kind]
        if kind in self._video_active:
            self._video_stop_kind(kind)
            self._set_status("%s stopped" % p["label"])
        else:
            if kind == vw.KIND_SCR and not vs.mss_available() \
                    and not vs.grim_available():
                self._set_status("screen share unavailable: mss missing "
                                 "(X11) and grim missing (Wayland)")
                return
            if kind == vw.KIND_CAM and not vs.cam_available():
                self._set_status("camera unavailable: opencv missing")
                return
            if kind == vw.KIND_SCR:
                # X11/Windows: mss. wlroots Wayland (river/sway/hyprland):
                # grim (~0.2 s/frame; the fps ladder trades to its floor)
                src = vs.ScreenSource(
                    grab=vs.mss_grab if vs.mss_available()
                    else vs.grim_grab)
            else:
                src = vs.CameraSource()
            engine.publish_track(kind, fps=p["fps"], w=p["w"], h=p["h"])
            engine.attach_source(kind, self._video_source_poll(kind))
            self._video_active[kind] = src
            self._set_status("%s on (%dx%d q%d, %d fps)"
                             % (p["label"], p["w"], p["h"], src.quality,
                                p["fps"]))
        self._video_sync_legacy()
        self._video_strip_ensure()
        self._video_update_roster_tracks()
        self._video_controls_refresh()
        try:
            Clock.schedule_once(
                lambda dt: self._video_strip_sync(), 0)
        except Exception:
            pass

    def _video_toggle_share(self):
        """Share-screen toggle (the M2 entry; the scr arm of the
        generalized per-kind toggle)."""
        self._video_toggle_track(vw.KIND_SCR)

    def _video_tap_stream_stop(self, dest):
        """A tile's stop/get tap: stop RECEIVING one peer's stream (the
        link tears down and roster syncs never re-dial) or resume it."""
        engine = getattr(self, "_video_engine", None)
        if engine is None:
            return
        if engine.denied(dest):
            engine.allow_dest(dest)
            self._set_status("video: receiving again (%s)" % dest[:8])
        else:
            engine.deny_dest(dest)
            self._set_status("video: stream stopped (%s)" % dest[:8])
        try:
            Clock.schedule_once(lambda dt: self._video_strip_sync(), 0)
        except Exception:
            pass

    def _video_toggle_mute(self, kind):
        """Mute/unmute one published track: frames stop, the roster
        announce keeps the track, peers' tiles hold the last frame."""
        engine = getattr(self, "_video_engine", None)
        if engine is None or kind not in self._video_active:
            return
        p = VIDEO_PRESETS[kind]
        paused = engine.set_track_paused(kind,
                                         not engine.track_paused(kind))
        self._set_status("%s %s" % (p["label"],
                                    "muted" if paused else "unmuted"))
        self._video_controls_refresh()
        try:
            Clock.schedule_once(
                lambda dt: self._video_strip_sync(), 0)
        except Exception:
            pass

    def _video_stop_kind(self, kind):
        """Tear one published track down: engine track, source, device."""
        src = self._video_active.pop(kind, None)
        engine = getattr(self, "_video_engine", None)
        if engine is not None:
            engine.stop_track(kind)
        if src is not None and hasattr(src, "close"):
            try:
                src.close()     # the camera's device handle
            except Exception:
                pass
        self._video_sync_legacy()

    def _video_source_poll(self, kind):
        """The engine's source callback for one published track: the
        live capture's poll, plus self-view staging (the encoded frame
        lands in this session's own tile)."""
        def poll():
            src = self._video_active.get(kind)
            if src is None:
                return None
            body = src.poll()
            if body:
                engine = getattr(self, "_video_engine", None)
                dest = (engine.track_dest(kind)
                        if engine is not None else None)
                if dest:
                    try:
                        Clock.schedule_once(
                            lambda dt, d=dest, b=body:
                            self._video_tile_frame(d, b), 0)
                    except Exception:
                        pass
            return body
        return poll

    def on_stop(self):
        """App teardown: the voice panel's on_stop runs first (its own
        mixin); leave the room, close the track listeners + devices."""
        for kind in list(getattr(self, "_video_active", {}) or {}):
            self._video_stop_kind(kind)
        engine = getattr(self, "_video_engine", None)
        tracks = getattr(self, "_video_tracks", None)
        try:
            if engine is not None:
                engine.leave()
        except Exception:
            pass
        try:
            if tracks is not None:
                tracks.close_listeners()
        except Exception:
            pass


try:
    from kivy.clock import Clock
except Exception:            # pragma: no cover - lint without kivy
    Clock = None
