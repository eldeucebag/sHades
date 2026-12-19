"""Voice rows on the rail + the join panel (build-order item 6).

Mixin for the client app. Overrides StreamMixin's on_voice_state stub.
The room roster arrives as a voice_state push on the room channel's
stream (app_stream already routes it); this mixin:

- keeps the rail's voice rows current (count + names under each
  voice-kind channel button),
- feeds the joined room's roster to the VoiceEngine (its dialer picks
  up peer voice destinations off it),
- joins: opens this session's RNS voice listener, registers with the
  hub (the join response seeds the roster), binds mic/sink, wires the
  lane; leaves: tears the lot down in reverse.

The engine and lane are one per app, so a channel change never
re-opens the audio devices.
"""
import threading

from client_util import dlog

VOICE_APP_NAME = "shades"
VOICE_ASPECT = "voice"


class VoicePanelMixin:
    """Voice rows, join panel, engine/lane ownership."""

    # ---- engine + lane state -------------------------------------------

    def _voice_state_init(self):
        self._voice_rooms = {}          # cid -> [member dicts]
        self._voice_engine = None
        self._voice_lane = None
        self._voice_room_cid = None
        self._voice_muted = False
        self._voice_rows = {}           # cid -> VoiceRow
        self._last_voice_result = None  # one-shot worker result handoff
        self._voice_lock = threading.RLock()
        # tay 2026-11-25 (user settings): persisted tx prefs + the ptt
        # key dispatch; the settings screen writes through the same
        # client_voice_prefs store (voice.json beside the other prefs)
        self._voice_prefs = {}
        try:
            import client_voice_prefs as vpref
            self._voice_prefs = vpref.load_voice_prefs(app=self)
        except Exception:
            pass
        try:
            from kivy.clock import Clock
            Clock.schedule_interval(self._voice_speak_tick, 0.25)
        except Exception:
            pass
        try:
            from kivy.core.window import Window
            Window.bind(on_key_down=self._voice_key_down,
                        on_key_up=self._voice_key_up)
        except Exception:
            pass

    def _voice_key_down(self, window, key, scancode, codepoint, modifier):
        # bound ptt key: down edge raises the hold (no consume; other
        # listeners may share the event)
        try:
            import client_voice_prefs as vpref
            prefs = getattr(self, "_voice_prefs", None) or {}
            if not vpref.ptt_key_matches(prefs, key, scancode):
                return
            engine = getattr(self, "_voice_engine", None)
            fn = getattr(engine, "set_ptt", None) if engine else None
            if fn is not None:
                fn(True)
        except Exception:
            pass

    def _voice_key_up(self, window, key, scancode):
        try:
            import client_voice_prefs as vpref
            prefs = getattr(self, "_voice_prefs", None) or {}
            if not vpref.ptt_key_matches(prefs, key, scancode):
                return
            engine = getattr(self, "_voice_engine", None)
            fn = getattr(engine, "set_ptt", None) if engine else None
            if fn is not None:
                fn(False)
        except Exception:
            pass

    # ---- push path ------------------------------------------------------

    def on_voice_state(self, cid, members):
        """StreamMixin stub override. Rostered members for one room."""
        members = [m for m in (members or []) if isinstance(m, dict)]
        with self._voice_lock:
            if members:
                self._voice_rooms[cid] = members
            else:
                self._voice_rooms.pop(cid, None)
        engine = getattr(self, "_voice_engine", None)
        if engine is not None and cid == getattr(self, "_voice_room_cid",
                                                 None):
            # the engine's dialer consumes roster rows post-join; the
            # push lands on an RNS thread, engine calls are threadsafe
            engine.on_roster(cid, members)
        vfn = getattr(self, "_video_on_roster", None)
        if vfn is not None:
            vfn(cid, members)      # the video engine's dialer too
        try:
            Clock.schedule_once(
                lambda dt: self._voice_rail_refresh(cid), 0)
        except Exception:
            pass

    # ---- rail (voice rows) ---------------------------------------------

    def _voice_rail_refresh(self, cid=None):
        """Update every voice row present in the sidebar."""
        rows = getattr(self, "_voice_rows", None)
        if rows is None:
            return
        try:
            self.root.get_screen("main")
        except Exception:
            return
        engine = getattr(self, "_voice_engine", None)
        room_cid = getattr(self, "_voice_room_cid", None)
        speaking = []
        mine = False
        mode = None
        if engine is not None and room_cid is not None:
            # bench fakes may predate the tx-shaping getters
            fn_speak = getattr(engine, "speaking_peers", None)
            speaking = fn_speak() if fn_speak else []
            fn_self = getattr(engine, "self_speaking", None)
            mine = fn_self() if fn_self else False
            mode = getattr(engine, "voice_mode", None)
        my_viewer = getattr(self, "my_user_hash", "") or ""
        for cid_, w in list(rows.items()):
            w.render(self._voice_rooms.get(cid_),
                     joined=cid_ == self._voice_room_cid,
                     muted=self._voice_muted,
                     speaking=speaking if cid_ == room_cid else None,
                     tx_mode=mode if cid_ == room_cid else None,
                     self_speaking=mine,
                     my_viewer=my_viewer,
                     is_mod=bool(getattr(self, "i_am_moderator", False)),
                     deafened=bool(getattr(engine, "deafened", False)))

    def _voice_speak_tick(self, dt):
        """Live speaking refresh while joined (greens move at 4 Hz)."""
        if getattr(self, "_voice_room_cid", None) is None:
            return
        try:
            self._voice_rail_refresh()
        except Exception:
            pass

    def _voice_row_for(self, name, cid):
        """The sidebar's voice row widget for a channel; built lazily."""
        if cid in self._voice_rows:
            return self._voice_rows[cid]
        from client_widgets import VoiceRow
        row = VoiceRow(channel_name=name)
        row.bind_action(self._voice_tap_join, self._voice_tap_leave,
                        self._voice_tap_toggle_mute,
                        on_mode=self._voice_tap_mode,
                        on_ptt=self._voice_tap_ptt,
                        on_stop=self._voice_tap_stop_stream,
                        on_deaf=self._voice_tap_toggle_deaf)
        self._voice_rows[cid] = row
        self._voice_rail_refresh(cid)
        return row

    def _voice_tap_mode(self, name, mode):
        engine = getattr(self, "_voice_engine", None)
        fn = getattr(engine, "set_voice_mode", None) if engine else None
        if fn is None:
            return
        got = fn(mode)
        self._set_status("voice tx: %s" %
                         ("push-to-talk" if got == "ptt" else
                          "voice-activated" if got == "vad" else "open mic"))
        self._voice_rail_refresh()

    def _voice_tap_ptt(self, name, down):
        engine = getattr(self, "_voice_engine", None)
        fn = getattr(engine, "set_ptt", None) if engine else None
        if fn is None:
            return
        fn(down)

    # ---- actions --------------------------------------------------------

    def _voice_tap_join(self, name):
        cid = self._channels.get(name)
        if not cid:
            self._set_status("cannot resolve #%s on the guild" % name)
            return
        self._voice_join(cid)

    def _voice_tap_leave(self, name=None):
        threading.Thread(target=self._voice_leave_work, daemon=True).start()

        def ui(dt):
            self._voice_rail_refresh()
        Clock.schedule_once(ui, 0)

    def _voice_tap_stop_stream(self, name, viewer):
        """The moderator's stop-stream affordance (plan_videochat.md
        M4): a press on another member's rail line force-leaves them
        from the room. The roster push drops them and peers tear their
        links down (existing engine behavior)."""
        if not getattr(self, "i_am_moderator", False):
            return
        cid = self._channels.get(name)
        if not cid:
            self._set_status("cannot resolve #%s on the guild" % name)
            return

        def work():
            try:
                res = self.guild_api.voice_stop(cid, viewer)
            except Exception as e:
                res = {"ok": 0, "error": str(e)}
            self._last_voice_result = res

        def ui(dt):
            res = getattr(self, "_last_voice_result", None)
            if res is not None:
                self._last_voice_result = None
                if res.get("ok"):
                    self._set_status("stream stopped (%s)"
                                     % str(viewer)[:8])
                else:
                    self._set_status("stop refused: %s"
                                     % res.get("error", "?"))
            self._voice_rail_refresh()
        threading.Thread(target=work, daemon=True).start()
        Clock.schedule_once(ui, 1.2)

    def _voice_tap_toggle_mute(self, name=None):
        engine = getattr(self, "_voice_engine", None)
        if engine is None:
            return
        self._voice_muted = not self._voice_muted
        engine.set_muted(self._voice_muted)
        self._set_status("microphone %s" %
                         ("muted" if self._voice_muted else "open"))
        Clock.schedule_once(lambda dt: self._voice_rail_refresh(), 0)

    def _voice_tap_toggle_deaf(self, name=None):
        """Deafen: mute INCOMING audio only (the tx mute is separate).
        Speaking indicators stay live — deafened is not disconnected."""
        engine = getattr(self, "_voice_engine", None)
        if engine is None:
            return
        fn = getattr(engine, "set_deafened", None)
        if fn is None:
            return
        deaf = fn(not getattr(engine, "deafened", False))
        self._set_status("audio %s" %
                         ("deafened" if deaf else "hearing"))
        Clock.schedule_once(lambda dt: self._voice_rail_refresh(), 0)

    # ---- engine + lane lifecycle ---------------------------------------

    def _voice_ensure_engine(self):
        """One engine + lane per app session; created on first join."""
        if self._voice_engine is not None:
            return True
        user_hash = getattr(self, "my_user_hash", "") or ""
        if not user_hash:
            print("voice join: whoami has not answered yet; retry later")
            return False
        try:
            import client_voice_core as core
            from app_voice import VoiceEngine

            class HubGate:
                """api metadata + relay publish over the guild link."""

                def __init__(self, api):
                    self.api = api

                def join(self, cid, dest, muted):
                    # the video mixin's track announce rides THIS join
                    # (one request; the video engine reads back its own
                    # announce at call time — plan_videochat.md)
                    tracks = None
                    vfn = getattr(self, "_video_tracks_fn", None)
                    if vfn is not None:
                        try:
                            tracks = vfn() or None
                        except Exception:
                            tracks = None
                    return self.api.voice_join(cid, dest, muted,
                                               tracks=tracks)

                def leave(self):
                    return self.api.voice_leave()

                def voice_publish(self, cid, body):
                    return self.api.voice_publish(cid, body)

            gate = HubGate(self.guild_api)
            # the video mixin supplies its track announce lazily (set
            # after the video engine exists; absent = voice-only join)
            gate._video_tracks_fn = getattr(
                self, "_video_tracks_announce", None)
            engine = VoiceEngine(viewer=user_hash, hub=gate)
            # persisted tx prefs (user settings page) apply to the fresh
            # engine so a saved mode/threshold survives restarts
            prefs = getattr(self, "_voice_prefs", None) or {}
            mode_fn = getattr(engine, "set_voice_mode", None)
            if mode_fn is not None and prefs.get("mode") in (
                    "always", "ptt", "vad"):
                mode_fn(prefs["mode"])
            if prefs.get("vad_rms"):
                try:
                    engine.vad_rms = int(prefs["vad_rms"])
                except (TypeError, ValueError):
                    pass
            my_ident = RNS.Identity.from_file(self._identity_file())
            lane = core.VoiceLane(my_ident)
            my_dest = lane.open_listener(engine)
            engine.set_dest(my_dest)
            engine.set_link_factory(lane.dial_factory(engine))
            mic = speaker = None
            # item 7: AudioRecord/AudioTrack on the platform; the
            # contracts are identical, so the engine never changes
            try:
                if is_android():
                    import client_voice_android as dev
                    mic = dev.AndroidMic()
                    speaker = dev.AndroidSpeaker()
                else:
                    import client_voice as desk
                    mic = desk.MicSource()
                    speaker = desk.SpeakerSink()
            except core.VoiceDeviceError as e:
                print("voice devices unavailable (listen-only): %r" % e)
            core.bind(engine, mic=mic, speaker=speaker)
            self._voice_engine = engine
            self._voice_lane = lane
            self._voice_mic = mic
            self._voice_speaker = speaker
            return True
        except Exception as e:
            print("voice engine setup failed: %r" % e)
            return False

    def _voice_join(self, cid):
        if not self._voice_ensure_engine():
            self._set_status("voice: engine unavailable (try again)")
            return
        res = self._voice_engine.join(cid, muted=self._voice_muted)
        if not res or not res.get("ok"):
            self._set_status("voice join refused: %s" %
                             (res or {}).get("error", "?"))
            return
        self._voice_room_cid = cid
        members = res.get("members") or []
        # the join response is the room's live roster; push covers later
        self._voice_rooms[cid] = members
        self._voice_engine.on_roster(cid, members)
        vfn = getattr(self, "_video_on_voice_joined", None)
        if vfn is not None:
            vfn(cid)
        self._set_status("voice: joined")
        Clock.schedule_once(lambda dt: self._voice_rail_refresh(cid), 0)

    def _voice_leave_work(self):
        engine = getattr(self, "_voice_engine", None)
        if engine is None:
            return
        try:
            r = engine.leave()
            dlog("voice leave: %r" % r)
        except Exception as e:
            print("voice leave failed: %r" % e)
        vfn = getattr(self, "_video_on_voice_left", None)
        if vfn is not None:
            vfn()
        self._voice_room_cid = None

    def on_stop(self):
        """App teardown: close the lane + devices."""
        engine = getattr(self, "_voice_engine", None)
        lane = getattr(self, "_voice_lane", None)
        try:
            if engine is not None:
                engine.leave()
        except Exception:
            pass
        try:
            if lane is not None:
                lane.close_listener()
        except Exception:
            pass
        for dev in ("_voice_mic", "_voice_speaker"):
            d = getattr(self, dev, None)
            if d is not None:
                try:
                    d.close()
                except Exception:
                    pass


try:
    from kivy.clock import Clock
except Exception:            # pragma: no cover - lint without kivy
    Clock = None
try:
    import RNS
    from RNS.vendor.platformutils import is_android
except Exception:            # pragma: no cover
    RNS = None

    def is_android():            # no RNS here: assume not Android
        return False
