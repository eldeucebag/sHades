"""Live stream/polling/term: streamer, keepalive, frames, presence, update cycle.

Moved verbatim out of kivy_client.py's sHadesClientApp during
the phase-2 client split (methods keep their bodies, decorators and
call order; they reach the rest of the app through ``self`` exactly
as before). The app class inherits this mixin, so every method stays
reachable as ``app.<name>`` and ``kc.sHadesClientApp.<name>``.
"""

from RNS.vendor import umsgpack as msgpack
import offline_store
import threading
from client_util import (dlog, md_to_kivy)

# Kivy (guarded so the module can be imported for linting without Kivy present)
try:
    from kivy.app import App
    from kivy.uix.boxlayout import BoxLayout
    from kivy.clock import Clock
    from kivy.uix.label import Label
    from kivy.metrics import dp
    from kivy.metrics import sp
    KIVY = True
except Exception as _e:  # pragma: no cover - Kivy missing at import time
    KIVY = False
    _KIVY_IMPORT_ERROR = _e


class StreamMixin:
    """Live stream/polling/term: streamer, keepalive, frames, presence, update cycle."""

    def on_voice_state(self, cid, members):
        """Overridden by the app class: direct-link wiring + UI land here."""
        return

    def _start_poll(self):
        # v0.28: no polling loops anywhere in the client. This one-shot
        # keeps what the first poll tick did (seed the UI once); every
        # later update arrives as a server push on the link.
        def bootstrap(dt):
            self._ensure_general_channel()
            if not getattr(self, "_ui_populated", False):
                self._ui_populated = True
                try:
                    main = self.root.get_screen("main")
                    name = getattr(main, "_current_channel", "general")
                    self._fetch_messages(name)
                    self._refresh_members_ui(self._channel_cid(name))
                except Exception:
                    pass
        Clock.schedule_once(bootstrap, 0)

    def _start_streamer(self):
        """Queue the latest channel selection on the Kivy thread."""
        self._stream_generation += 1
        self._sync_stream_subscription()

    def _sync_stream_subscription(self):
        api = self.guild_api
        if api is None or self._stream_subscribing:
            return
        generation = self._stream_generation
        cid, cursor = self._stream_cid, self._stream_cursor
        self._stream_subscribing = True

        def finish(result):
            self._stream_subscribing = False
            if generation != self._stream_generation or api is not self.guild_api:
                self._sync_stream_subscription()
            elif cid and result.get("ok"):
                if self._stream_cursor is None:
                    self._stream_cursor = result.get("seq", 0)
                if self._channel_kind(cid) == "term":
                    self._start_term_session(cid)

        def work():
            try:
                if cid is None:
                    result = api.stream_unsubscribe()
                else:
                    result = api.stream_subscribe(cid, cursor=cursor)
            except Exception as e:
                dlog("stream subscription failed: %r" % (e,))
                result = {}
            Clock.schedule_once(lambda dt: finish(result), 0)

        threading.Thread(target=work, daemon=True).start()

    def _start_stream_keepalive(self):
        """v0.31: keep the stream subscription alive through quiet minutes.

        Receipted mechanics: SUB_TTL_S = 120 (sHades.py) drops
        subscriptions the poll path has not touched; the push path only
        refreshes subscriptions it is actively pushing to (sHades.py
        _push_stream refreshes s["at"] on push), so a channel with no
        traffic for two minutes is purged and the app goes silent until
        restart. The poll is the designed refresh (the server's own
        SUB_TTL comment names it); delivery stays push-only -- the tick
        issues a zero-wait poll purely to touch the subscription and
        self-heals a 409 by resubscribing from the watermark. The old
        v0.28 "no polling loops" rule stands: nothing here polls for
        content; a silent channel costs one empty request per 45s.
        """
        if getattr(self, "_stream_tick_event", None) is not None:
            return
        self._stream_tick_event = Clock.schedule_interval(
            self._stream_tick, 45)

    def _stream_tick(self, dt):
        if getattr(self, "_stream_polling", False):
            self._stream_poll_again = True
            return
        self._stream_polling = True

        def done(dt):
            self._stream_polling = False
            if getattr(self, "_stream_poll_again", False):
                self._stream_poll_again = False
                self._stream_tick(dt)

        def work():
            try:
                self._stream_keepalive_once()
            finally:
                Clock.schedule_once(done, 0)
        threading.Thread(target=work, daemon=True).start()

    def _stream_keepalive_once(self):
        api = self.guild_api
        cid = self._stream_cid
        if api is None or cid is None or self._stream_subscribing:
            return
        generation = self._stream_generation
        cursor = self._stream_cursor
        try:
            res = api.stream_poll(cursor=cursor, timeout_s=0)
        except Exception:
            res = {}

        def finish(dt):
            if (api is not self.guild_api or cid != self._stream_cid
                    or generation != self._stream_generation
                    or res.get("channel", cid) != cid):
                return
            if res.get("ok"):
                self._ka_fail = 0
                seen = self._stream_cursor or 0
                next_cursor = res.get("cursor")
                if isinstance(next_cursor, int):
                    self._stream_cursor = max(seen, next_cursor)
                if res.get("reset"):
                    self._resync_stream_channel()
                elif res.get("events"):
                    events = [event for event in res["events"]
                              if event.get("seq", seen + 1) > seen]
                    self._apply_stream_events(events)
            elif res.get("code") == 409:
                self._start_streamer()
            elif res.get("code") != 403:
                self._ka_miss()

        Clock.schedule_once(finish, 0)

    def _resync_stream_channel(self):
        """Fetch the subscribed channel's history after a gap/reset."""
        try:
            main = self.root.get_screen("main")
            name = getattr(main, "_current_channel", "general")
            if self._channel_cid(name) == self._stream_cid:
                self._fetch_messages(name)
        except Exception:
            pass

    def _on_push_frame(self, plaintext, packet=None):
        """v0.28 push: the guild delivers stream frames down the link the
        moment events exist (RNS.Packet(link, bytes), context NONE, which
        is the only traffic this callback receives). Runs on an RNS
        thread: threadsafe updates + Clock marshalling only."""
        try:
            frame = msgpack.unpackb(plaintext, raw=False)
            if not isinstance(frame, dict):
                return
            if frame.get("k") == "voice":
                # relay fallback (item 4 lane): a speaker's raw packet,
                # hub-fanned to this room subscriber's link
                engine = getattr(self, "_voice_engine", None)
                if engine is not None:
                    eng = engine
                    d = frame.get("dest") or ""
                    b = frame.get("body") or b""

                    def _relay(dt, e=eng, dest=d, body=b):
                        e.packet_relayed(dest, body)
                    Clock.schedule_once(_relay, 0)
                return
            if frame.get("k") == "video":
                # video relay fallback (plan_videochat.md): a publisher's
                # wire chunk, hub-fanned with the sender's TRACK dest
                engine = getattr(self, "_video_engine", None)
                if engine is not None:
                    eng = engine
                    d = frame.get("dest") or ""
                    b = frame.get("body") or b""

                    def _vrelay(dt, e=eng, dest=d, body=b):
                        e.packet_relayed(dest, body)
                    Clock.schedule_once(_vrelay, 0)
                return
            if frame.get("k") != "stream":
                return
            api = self.guild_api

            def apply(dt):
                if api is self.guild_api:
                    try:
                        self._handle_stream_frame(frame)
                    except Exception as e:
                        dlog("push frame failed: %r" % (e,))
            Clock.schedule_once(apply, 0)
        except Exception as e:
            print("push frame failed:", repr(e))

    def _handle_stream_frame(self, frame):
        """v0.31: the push-receive path, split out of the raw callback so
        frame handling is directly testable."""
        channel = frame.get("channel")
        if channel is not None and channel != self._stream_cid:
            return
        # a sandbox request the push frame could not carry (the lane has
        # a 500-byte MTU): pull it over the request path and run it
        pending = frame.get("sandbox")
        if pending:
            carried = [str((ev.get("data") or {}).get("req_id") or "")
                       for ev in (frame.get("events") or [])]
            if str(pending) not in carried:
                self._pull_harness_sandbox(str(pending))
                return
        if frame.get("reset"):
            # replay window rotated past our cursor: resync
            self._stream_cursor = None
            Clock.schedule_once(
                lambda dt: self._resync_stream_channel(), 0)
            return
        if frame.get("ticket"):
            if channel and self._channel_kind(channel) == "term":
                if self._term_sessions.get(channel):
                    self._stream_tick(0)
                return
            # ticket push (v0.31): the frame carries seq + refs only, so
            # no MTU ceiling exists above it. Pull the delta now through
            # the resource path -- the same path poll and history use --
            # instead of receiving bodies that can overflow the packet.
            seq = frame.get("seq")
            if isinstance(seq, int):
                self._stream_cursor = max(self._stream_cursor or 0, seq)
            self._ticket_pull(channel)
            events = frame.get("events") or []
            if events:                     # legacy frame: still applies
                self._apply_stream_events(events)
            return
        events = frame.get("events") or []
        if events:
            self._stream_cursor = frame.get("seq", self._stream_cursor)
            self._apply_stream_events(events)

    def _ticket_pull(self, cid):
        """Delta-fetch the channel a ticket pointed at. Current channel
        refreshes in place; other subscribed channels update through the
        same render path (unread/older state), exactly like poll events
        did."""
        if not cid:
            return
        name = self._channel_name(cid)
        if name:
            self._fetch_messages(name)

    def _harness_sandbox(self):
        """This member's WASI sandbox (client-side): the model runs code
        here, never on the hub."""
        sb = getattr(self, "_client_sandbox_box", None)
        if sb is None:
            from client_sandbox import ClientSandbox, sandbox_root
            from client_widgets import _app_data_dir
            # the app's own data dir (Android scoped storage aware)
            sb = ClientSandbox(sandbox_root(_app_data_dir(),
                                            getattr(self, "my_hash", "") or ""))
            self._client_sandbox_box = sb
        return sb

    def _pull_harness_sandbox(self, req_id):
        """Fetch a sandbox request the push frame could not carry."""
        api = self.guild_api

        def work():
            try:
                res = api.llm_sandbox_pull(req_id) if api else {}
            except Exception as e:
                print("sandbox pull failed:", repr(e))
                return
            request = (res or {}).get("request")
            if isinstance(request, dict) and request.get("req_id"):
                self._run_harness_sandbox(request)

        threading.Thread(target=work, daemon=True).start()

    def _run_harness_sandbox(self, data):
        """Run one model-supplied program (or one toolbox command) in the
        client sandbox and answer the hub. The run happens on a worker
        (wasmtime stores are not thread-safe); the answer goes back over
        the guild API."""
        req_id = str(data.get("req_id") or "")
        code = data.get("code") or ""
        lang = data.get("lang") or "wat"
        cmd = (data.get("cmd") or "").strip()
        cmd_args = data.get("args") or []
        backend = (data.get("backend") or "").strip().lower()
        script = data.get("script") or ""
        if not req_id:
            return

        def work():
            api = self.guild_api

            def note(text, phase="log"):
                """Stream a line back to the hub: it lands in the
                harness thread, so a stuck run is visible instead of
                silent."""
                try:
                    if api is not None:
                        api.llm_sandbox_progress(req_id, text, phase)
                except Exception as e:
                    print("sandbox progress failed:", repr(e))

            what = cmd or ("%s program" % (lang or "wasm"))
            if cmd:
                what = " ".join([cmd] + [str(a) for a in (cmd_args or [])])
            elif script:
                first = script.strip().splitlines()
                what = "script: " + (first[0][:60] if first else "(empty)")
            # first: prove the request reached the client and the run
            # started -- otherwise "it hangs" and "it never arrived"
            # look the same from the chat
            note("running on the client: " + what, "start")
            try:
                box = self._harness_sandbox()
                if backend:
                    # the model asked for a specific backend
                    box.set_backend(backend)
                if cmd:
                    # a named command from the toolbox (ls, cat, grep, ...)
                    result = box.run_command(cmd, cmd_args)
                elif script:
                    # a whole script: run it in the toolbox's shell
                    result = box.run_script(script)
                else:
                    result = box.run(code, lang=lang)
            except Exception as e:
                result = {"ok": False, "stdout": "", "stderr": "",
                          "exit_code": -1, "trapped": False,
                          "error": str(e)[:400], "files": []}
                note("failed: " + str(e)[:300], "error")
            # then: the sandbox's own output, verbatim
            out = str(result.get("stdout") or "")
            err = str(result.get("stderr") or "")
            if out:
                note(out[:8000], "stdout")
            if err:
                note(err[:4000], "stderr")
            note("exit=%s trapped=%s%s" % (
                result.get("exit_code"), result.get("trapped"),
                (" error=" + str(result.get("error"))[:200])
                if result.get("error") else ""), "end")
            # say which build ran it: a member whose client is old sees
            # the version in the tool result and knows why a command is
            # missing
            try:
                from kivy_client import APP_VERSION
                result["client_version"] = APP_VERSION
            except Exception:
                pass
            try:
                if api is not None:
                    api.llm_sandbox_result(req_id, result)
            except Exception as e:
                print("sandbox answer failed:", repr(e))
        threading.Thread(target=work, daemon=True).start()

    def _apply_stream_events(self, events):
        """Dispatch stream events. Runs on the stream thread: UI changes go
        through _fetch_messages (which Clock-schedules) or Clock directly."""
        cid = self._stream_cid
        touched = False
        for ev in events:
            kind = ev.get("kind")
            data = ev.get("data") or {}
            if kind == "msg":
                message = data.get("msg") or {}
                if message.get("channel_id") == cid:
                    touched = True
                if isinstance(message, dict):
                    self._queue_cache(message)
                    self._notify_incoming_message(
                        message, message.get("channel_id") or cid)
            elif kind in ("edit", "del"):
                touched = True
            elif kind == "presence":
                users = {}
                for u in data.get("users") or []:
                    if not isinstance(u, dict):
                        continue
                    uh = (u.get("user_hash") or "").lower()
                    if uh:
                        username = u.get("username") or ""
                        self._record_member(uh, username)
                        users[uh] = {"username": u.get("username") or "",
                                     "node_hash": u.get("node_hash")}
                self._active_users = users
                self._presence_ok = True
                Clock.schedule_once(lambda dt: self._refresh_presence_ui(), 0)
            elif kind == "sandbox_exec":
                # the harness asked THIS client to run code in its
                # sandbox (the execution environment is client-side; the
                # hub only relays)
                self._run_harness_sandbox(data)
            elif kind == "site_patch":
                # a site resource or the manifest changed under us: re-theme
                # and re-render the page we are on
                if isinstance(data.get("manifest"), dict):
                    self._site_theme = data["manifest"].get("theme") or self._site_theme
                if self._site_current:
                    Clock.schedule_once(lambda dt: self._site_load_page(
                        self._site_current[0], self._site_current[1]), 0)
            elif kind == "reaction":
                # update the affected row's chips in place (react does not
                # bump the channel seq, so the reconciler will not refetch)
                def apply_rxn(dt, event=data, channel=cid):
                    msg_id = event.get("msg_id")
                    self._set_row_reactions(
                        msg_id, self._reactions_from_counts(msg_id, event))
                    row = self._msg_widgets.get(msg_id)
                    actor = (event.get("user_hash") or "").lower()
                    my_hash = (getattr(self, "my_hash", "") or "").lower()
                    if row and row.author_hash == my_hash and actor != my_hash:
                        channel_name = self._channel_name(channel) or "channel"
                        actor_name = event.get("username") or actor[:8]
                        self._record_notification(
                            "reaction",
                            "@%s reacted to your message in #%s"
                            % (actor_name, channel_name),
                            channel=channel, actor=actor_name)
                Clock.schedule_once(apply_rxn, 0)
            elif kind == "channel_deleted":
                # a channel (possibly the one we are watching) was deleted
                def apply_del(dt):
                    dead = data.get("channel")
                    self._channel_kinds.pop(dead, None)
                    self._channel_can_post.pop(dead, None)
                    self._channel_unread.pop(dead, None)
                    self._term_sessions.pop(dead, None)
                    name = data.get("name") or "channel"
                    self._refresh_channels_from_guild()
                    try:
                        main = self.root.get_screen("main")
                        cur = self._channel_cid(
                            getattr(main, "_current_channel", "general"))
                        if cur == dead:
                            self._set_status("#%s was deleted" % name)
                            self._switch_channel("general")
                    except Exception:
                        pass
                Clock.schedule_once(apply_del, 0)
            elif kind == "term_data":
                page = self._term_page
                if page and data.get("session") == self._term_sessions.get(cid):
                    if data.get("clear"):
                        page.clear()
                    if data.get("text"):
                        page.append(data["text"])
            elif kind == "channels_changed":
                # v0.28: channel create/rename/topic arrive as pushes; the
                # 3s state poller that used to notice them is deleted.
                Clock.schedule_once(
                    lambda dt: self._refresh_channels_from_guild(), 0)
            elif kind == "voice_state":
                # tay 2026-11-23: a voice roster (who is in, each member's
                # peer voice destination, mute flags). The room listens on
                # the channel stream, so members get the roster on push.
                room_cid = data.get("channel") or cid
                rooms = dict(getattr(self, "_voice_rooms", {}) or {})
                rooms[room_cid] = [
                    m for m in (data.get("members") or [])
                    if isinstance(m, dict)]
                self._voice_rooms = rooms
                members = list(rooms[room_cid])
                Clock.schedule_once(
                    lambda dt, c=room_cid, m=members:
                    self.on_voice_state(c, m), 0)
            # "typing" events are consumed by a later phase
        if touched:
            # full refresh of the visible channel; _render_message dedupes
            # by msg_id, so events already rendered are skipped
            self._resync_stream_channel()

    def _start_presence(self):
        """v0.28: the presence POLL was deleted. Presence now arrives as a
        guild-wide push event on the link (server \"presence\" kind);
        _apply_stream_events applies it. Nothing runs on an interval here."""
        self._active_users = {}

    def _refresh_presence_ui(self):
        """Rebuild the member sidebar from the presence list.

        The list is *rebuilt*, never just recoloured: members come straight from
        the guild's active-user list, so a client that stops pinging is dropped
        by the guild's reaper and then disappears from the sidebar on the next
        presence tick. Nothing accumulates.
        """
        try:
            main = self.root.get_screen("main")
        except Exception:
            return
        self._refresh_members_ui_main(getattr(main, "_current_channel", "general"))

    def _open_term_channel(self, name, cid):
        """Open (or reuse) a guild console session and show the terminal."""
        self._term_page = None
        try:
            main = self.root.get_screen("main")
            grid = main.ids.message_grid
            grid.clear_widgets()
            self._msg_widgets.clear()
            page = TermPage()
            self._term_page = page
            if self._term_sessions.get(cid):
                page.append("(guild console session resumed)\n")
            else:
                page.append("(connecting to the guild console…)\n")
            grid.add_widget(page)
        except Exception as e:
            print("term open error:", repr(e))

    def _start_term_session(self, cid):
        api = self.guild_api
        page = self._term_page
        if not api or not page or self._stream_cid != cid:
            return
        if self._term_sessions.get(cid):
            self._stream_tick(0)
            return
        if getattr(self, "_term_opening", None) == (api, cid):
            return
        self._term_opening = (api, cid)

        def finish(result):
            if self._term_opening == (api, cid):
                self._term_opening = None
            if api is not self.guild_api or self._stream_cid != cid:
                if result.get("ok"):
                    threading.Thread(target=api.term_close,
                                     args=(result["session"],), daemon=True).start()
                return
            if result.get("ok"):
                self._term_sessions[cid] = result["session"]
                self._term_page.clear()
                self._stream_tick(0)
            else:
                self._set_status("console: %s" % result.get("error", "unknown"))

        def work():
            try:
                result = api.term_open(cid)
            except Exception as exc:
                result = {"ok": 0, "error": str(exc)}
            Clock.schedule_once(lambda dt: finish(result), 0)

        threading.Thread(target=work, daemon=True).start()

    def _send_term_input(self, text):
        """Send a line once through the active Reticulum console session."""
        cid = self._stream_cid
        sid = self._term_sessions.get(cid)
        api = self.guild_api
        if not sid or not api:
            self._set_status("console not connected")
            return
        if self._term_page:
            self._term_page.append("> " + text + "\n")

        def finish(result):
            if api is not self.guild_api or self._stream_cid != cid:
                return
            if result.get("ok"):
                self._stream_tick(0)
                return
            error = result.get("error", "unknown")
            if error in ("unknown session", "session closed"):
                if self._term_sessions.get(cid) == sid:
                    self._term_sessions.pop(cid)
                self._start_term_session(cid)
            self._set_status("console: %s" % error)

        def work():
            try:
                result = api.term_data(sid, text + "\n")
            except Exception as exc:
                result = {"ok": 0, "error": str(exc)}
            Clock.schedule_once(lambda dt: finish(result), 0)

        threading.Thread(target=work, daemon=True).start()

    def _apply_update(self, u):
        # edit / delete delta
        msg_id = u.get("msg_id")
        content = u.get("content", "")
        deleted = bool(u.get("deleted_at"))
        # fork merge: mirror the delta into the offline cache
        try:
            c_cid = u.get("channel_id") or self._channel_cid(getattr(
                self.root.get_screen("main"), "_current_channel", "general"))
            guild = self._cache_guild()
            if guild and c_cid and msg_id:
                threading.Thread(target=offline_store.apply_update,
                                 args=(self._offline_path(), guild, c_cid,
                                       msg_id, content, deleted),
                                 daemon=True).start()
        except Exception:
            pass
        # find widget
        row = self._msg_widgets.get(msg_id)
        if not row:
            return
        Clock.schedule_once(lambda dt: self._do_update(row, content, deleted), 0)

    def _do_update(self, row, content, deleted):
        if deleted:
            try:
                grid = self.root.get_screen("main").ids.message_grid
                grid.remove_widget(row)
            except Exception:
                pass
            self._msg_widgets.pop(row.msg_id, None)
        else:
            row.content = content
            row.content_markup = md_to_kivy(content)


# Widget classes that moved with this feature: they were
# defined under `if KIVY:` in kivy_client.py and stay that
# way here, so they only exist when Kivy does.
if KIVY:
    class TermPage(BoxLayout):
        """Guild console view for term channels: one scrolling output label.
        Output arrives as term_data stream events (server-sanitised text);
        input goes through the main input bar -> /api/v1/term/data."""

        def __init__(self, **kw):
            super().__init__(**kw)
            self.orientation = "vertical"
            self.size_hint_y = None
            self.padding = [dp(8), dp(8), dp(8), dp(8)]
            self.bind(minimum_height=lambda w, h: setattr(w, "height", h))
            app = App.get_running_app()
            term_text_color = app.theme_colors.get(
                'text_muted', (0.85, 0.88, 0.9, 1)) if app else (0.85, 0.88, 0.9, 1)
            self.output = Label(markup=False, halign="left",
                                color=term_text_color,
                                font_size=sp(13))
            self.output.size_hint_y = None
            self.output.bind(width=lambda inst, w: setattr(
                inst, "text_size", (w, None)))
            self.output.bind(texture_size=lambda inst, ts: setattr(
                inst, "height", max(dp(20), ts[1] if ts else 0)))
            self.add_widget(self.output)

        def append(self, text):
            """Append output; keep the buffer bounded (last ~8000 chars)."""
            buf = (self.output.text or "") + text
            if len(buf) > 8000:
                buf = buf[-8000:]
            self.output.text = buf

        def clear(self):
            self.output.text = ""
