"""Video engine (plan_videochat.md M1): camera/screen tracks in voice
rooms. kivy-free, transport-injected -- the bench drives it without RNS;
the client mixin + real RNS transport arrive with the screen-share work.

Shape mirrors app_voice.VoiceEngine on purpose:
  - the roster (voice_state push, now with per-member "tracks") is the
    only directory; media rides DIRECT peer links;
  - one link per (kind, peer track dest): a viewer dials the publisher's
    track destination, the publisher fans its chunks down the inbound
    links that dial created (RNS links are bidirectional; each side
    sends only on its own inbound links, so a pair that both publish a
    kind uses two links, one per direction -- no dedupe needed);
  - peers whose track destination is pinned in the roster but never
    linked after DIAL_MAX_TRIES dial attempts ride the hub relay: the
    publisher posts its chunks through the hub face (video_publish)
    exactly like voice's relay fallback, and receivers feed them in
    through packet_relayed (direct link wins when one exists).

M1 scope notes, stated plainly:
  - the relay fallback here covers peers that PUBLISH the same kind
    (they have a rostered track destination to fail dialing). A
    viewer-only member whose dial to the publisher fails has no rostered
    destination for the publisher to detect -- that direction needs the
    M2 server work (a subscribe round-trip or a watch control) and is
    deliberately not faked here;
  - the chunk budget is per link: chunk_size_for(link.mdu) on direct
    links, CHUNK_SAFE on the relay lane. A frame too big for a link's
    255-chunk ceiling is skipped for that link and counted as ladder
    pressure;
  - the fps ladder here only downshifts PACE (fps, floor MIN_FPS) when
    ticks run late. Resolution/quality ladders belong to the capture
    adapter (M2), which reads late_ticks/ladder_drops.
"""

import threading
import time

import video_wire as vw

DIAL_MAX_TRIES = 8          # same cap as the voice lane
MIN_FPS = 2
MAX_FPS = 15
LATE_TICKS_DOWN = 3         # consecutive late ticks -> one fps notch down
LATE_RATIO = 1.5            # a tick over 1.5x its interval is late
LINK_KEEPALIVE_S = 4.0      # under RNS's link-stale window (~10s idle)


class FakeLink(object):
    """Unit-test stand-in for an RNS link (one direction). Records
    sends, optionally drops whole packets, feeds receive through the
    engine's demux exactly like the real packet callback would."""

    def __init__(self, engine, peer, loss=0.0, mdu=None):
        self.engine = engine
        self.peer = peer
        self.loss = loss
        self.mdu = mdu
        self.sends = 0
        self.dropped = 0
        self.alive = True

    def send(self, body):
        import random
        if not self.alive or random.random() < self.loss:
            self.dropped += 1
            return
        self.sends += 1
        self.engine.packet_received(self.peer, body)

    def teardown(self):
        self.alive = False


# The relay publish's body is base64 of a frame's chunk list, so it must
# stay under the RNS request's single-packet capacity. Measured on the
# VPS (plan_videochat.md §7): a body that fits is a flat ~22 ms p95,
# while an 11 KB body intermittently costs ~380 ms -- the request
# fragments and the round-trip's tail explodes. 12 chunks of CHUNK_SAFE
# (400 B) is ~4.8 KB raw, ~6.6 KB as a body: measured flat.
#
# A frame bigger than that rides SEVERAL requests (the parts). Every
# chunk is self-describing (the frame's seq and the chunk's index ride
# in the chunk header), so the receiver's reassembler needs no change
# and no frame is lost.
RELAY_CHUNK_MAX = 12


def seq_of(engine, kind):
    """The engine's current frame sequence for a kind (the frame id)."""
    return engine._seq.get(kind, 0)


class MediaEngine(object):
    """One client's video stack in one voice room.

    viewer   this client's roster hash (lxmf delivery hash)
    hub      optional relay face: video_publish(cid, kind, body); no
             frame goes to the hub unless a relay lane is engaged
    """

    def __init__(self, viewer=None, hub=None):
        self.viewer = viewer
        self.hub = hub
        self.room_cid = None
        self._tracks = {}        # kind -> {"dest", "fps", "w", "h"}
        self._source = {}        # kind -> cb() -> jpeg bytes | None
        self._sink = None        # cb(kind, sender_track_dest, body, ts)
        self._send = None        # cb(peer_track_dest_hex, body)
        self._link_factory = None  # cb(track_dest_hex) -> link-like | None
        self._out_links = {}     # (kind, peer_track_dest) -> link-like
        self._in_links = {}      # kind -> {remote_track_dest: link-like}
        self._rx = {}            # (sender_track_dest, kind) -> Reassembler
        self._pinned = {}        # kind -> {peer_track_dest: peer_viewer}
        self._dial_q = []        # (kind, track_dest) entries
        self._dial_failures = {}  # track_dest -> failed dial count
        self._dialer = None
        self._dialing = threading.Event()
        self._dial_retry_s = 1.0   # bench shrinks this
        self._pacer = None
        self._pacing = threading.Event()
        self._next_due = {}      # kind -> next tick wall time
        self._seq = {}           # kind -> last frame_seq
        self._late = {}          # kind -> consecutive late ticks
        self.frames_out = 0
        self.frames_in = 0
        self.relay_pubs = 0
        self.pkt_out = {}        # remote dest -> wire packets pushed
        self.pkt_errors = {}     # remote dest -> failed pushes
        self.pkt_skipped = {}    # remote dest -> frames skipped (dead link)
        self.late_ticks = {}     # kind -> lifetime late tick count
        self.ladder_drops = {}   # kind -> ticks skipped for lateness
        self.ladder_rungs = {}   # kind -> adapt_down() calls (the receipt)
        self._deny = set()       # (kind, dest) the viewer stopped
        self._last_link_ka = 0.0

    # ---- wiring -------------------------------------------------------

    def publish_track(self, kind, fps=None, w=0, h=0):
        """Announce one published track (kind: vw.KIND_*). The dest comes
        from set_track_dest; fps clamps to MAX_FPS."""
        if kind not in vw.KINDS:
            raise ValueError("bad kind %r" % (kind,))
        try:
            fps = int(fps or 0)
        except (TypeError, ValueError):
            fps = 0
        t = self._tracks.setdefault(kind, {"dest": None, "fps": 0,
                                           "w": 0, "h": 0})
        t["fps"] = max(0, min(MAX_FPS, fps))
        t["w"] = int(w or 0)
        t["h"] = int(h or 0)
        return dict(t)

    def stop_track(self, kind):
        t = self._tracks.pop(kind, None)
        self._next_due.pop(kind, None)
        self._late.pop(kind, None)
        if t is not None and t.get("dest"):
            # the destination aspect belongs to the session identity,
            # not to one publishing stint: keep it so a republish is
            # dialable again (track_announce needs it)
            self.set_track_dest(kind, t["dest"])

    def set_track_dest(self, kind, dest_hex):
        t = self._tracks.setdefault(kind, {"dest": None, "fps": 0,
                                           "w": 0, "h": 0})
        t["dest"] = dest_hex

    def track_dest(self, kind):
        return (self._tracks.get(kind) or {}).get("dest")

    def fps(self, kind):
        return (self._tracks.get(kind) or {}).get("fps", 0)

    def set_track_paused(self, kind, paused):
        """Mute one published track (M3): the pacer stops calling the
        source, so frames stop flowing, but the roster announce keeps
        the track -- peers keep their tile and a resume is immediate.
        Unknown kinds refuse (no phantom track appears)."""
        t = self._tracks.get(kind)
        if t is None:
            return False
        paused = bool(paused)
        t["paused"] = paused
        if not paused:
            self._next_due.pop(kind, None)
        return paused

    def track_paused(self, kind):
        return bool((self._tracks.get(kind) or {}).get("paused"))

    def track_announce(self):
        """The tracks dict a voice join carries (live tracks only)."""
        out = {}
        names = {vw.KIND_CAM: "cam", vw.KIND_SCR: "scr"}
        for kind, t in self._tracks.items():
            if t.get("dest") and t.get("fps"):
                out[names[kind]] = {"dest": t["dest"], "fps": t["fps"],
                                    "w": t["w"], "h": t["h"]}
        return out or None

    def attach_source(self, kind, cb):
        """cb() -> encoded jpeg bytes for that track, or None (no
        change / nothing captured this tick)."""
        self._source[kind] = cb

    def attach_sink(self, cb):
        """cb(kind, sender_track_dest, jpeg_bytes, sender_ts_us)."""
        self._sink = cb

    def attach_transport(self, send_cb):
        """send_cb(peer_track_dest_hex, body): the real layer pushes one
        wire packet down the open link to that peer's track dest."""
        self._send = send_cb

    def set_link_factory(self, cb):
        """cb(kind, track_dest_hex) -> link-like (alive/send/teardown/
        mdu) or None. Blocking calls live on the dialer thread; the kind
        tells the transport which aspect to build the OUT destination
        for (vcam vs vscr share one dial queue)."""
        if cb is not None:
            self._link_factory = cb

    def accept_inbound(self, kind, remote_track_dest, link):
        """A viewer dialed this engine's track destination. The
        transport verifies roster membership BEFORE calling."""
        if kind in vw.KINDS and remote_track_dest and link is not None:
            self._in_links.setdefault(kind, {})[remote_track_dest] = link
            return True
        return False

    # ---- room lifecycle ------------------------------------------------

    def set_room(self, cid):
        self.room_cid = cid

    def start(self):
        if self._pacer is None:
            self._pacing = threading.Event()
            self._pacer = threading.Thread(
                target=self._pacer_loop, daemon=True, name="video-pacer")
            self._pacer.start()
        if self._link_factory is not None and self._dialer is None:
            self._dialing = threading.Event()
            self._dialer = threading.Thread(
                target=self._dialer_loop, daemon=True, name="video-dialer")
            self._dialer.start()

    def leave(self):
        self.stop()
        cid = self.room_cid
        self.room_cid = None
        return {"ok": 1, "left": cid}

    def stop(self):
        self._in_links.clear()
        self._rx.clear()
        self._pinned.clear()
        self._deny.clear()      # a fresh room starts with a fresh set
        if self._pacer is not None:
            self._pacing.set()
            self._pacer = None
        if self._dialer is not None:
            self._dialing.set()
            self._dialer = None
            self._dial_q = []

    # ---- roster (push path) ---------------------------------------------

    def on_roster(self, cid, members):
        """From the room's voice_state push. Live track destinations are
        pinned per kind and queued for the dialer; departed entries tear
        their links and reassemblers. O(1) on the roster thread."""
        if cid != self.room_cid:
            return
        alive = set()
        for m in members:
            if m.get("viewer") == self.viewer:
                continue
            for name, t in (m.get("tracks") or {}).items():
                kind = vw.kind_of(name)
                dest = t.get("dest") if isinstance(t, dict) else None
                if kind is None or not dest:
                    continue
                alive.add((kind, dest))
                self._pinned.setdefault(kind, {})[dest] = m["viewer"]
                key = (kind, dest)
                if key in self._deny:
                    continue     # the viewer stopped this stream
                if key not in self._out_links and key not in self._dial_q:
                    if self._link_factory is not None:
                        self._dial_q.append(key)
                    else:
                        # bench lane: a fake link stands in for the dialer
                        self._out_links[key] = FakeLink(self, dest)
                        self._rx.setdefault((dest, kind),
                                            vw.FrameReassembler())
        for key in list(self._out_links):
            if key not in alive:
                link = self._out_links.pop(key)
                self._rx.pop((key[1], key[0]), None)
                try:
                    link.teardown()
                except Exception:
                    pass
        for dest in list(self._dial_failures):
            if not any(k2 == dest for _k, k2 in alive):
                self._dial_failures.pop(dest, None)
        for kind in list(self._pinned):
            for dest in list(self._pinned[kind]):
                if (kind, dest) not in alive:
                    self._pinned[kind].pop(dest, None)

    # ---- publisher side --------------------------------------------------

    def _budget_for(self, link):
        mdu = getattr(link, "mdu", None)
        budget = vw.chunk_size_for(mdu) if mdu else 0
        return budget or vw.CHUNK_SAFE

    # ---- per-stream stop/resume (the viewer's sovereignty) ---------------

    def denied(self, dest):
        """Whether the viewer stopped receiving this track dest."""
        return any(k2 == dest for _k, k2 in self._deny)

    def deny_dest(self, dest):
        """Stop receiving one peer's video track (plan M4 sovereignty):
        tear its link and mark it denied so roster syncs never re-dial.
        A pending dial is dropped on its turn. Returns the kind."""
        for kind in list(self._pinned):
            if dest in self._pinned[kind]:
                self._deny.add((kind, dest))
                link = self._out_links.pop((kind, dest), None)
                self._rx.pop((dest, kind), None)
                if link is not None:
                    try:
                        link.teardown()
                    except Exception:
                        pass
                return kind
        return None

    def allow_dest(self, dest):
        """Resume a stopped stream: clear the deny and dial again
        immediately (the bench lane re-seats its FakeLink directly, the
        same way on_roster does)."""
        for key in list(self._deny):
            if key[1] == dest:
                self._deny.discard(key)
                if self.room_cid is None or key in self._out_links \
                        or key in self._dial_q:
                    return True
                if self._link_factory is not None:
                    self._dial_q.append(key)
                else:
                    self._out_links[key] = FakeLink(self, key[1])
                    self._rx.setdefault((key[1], key[0]),
                                        vw.FrameReassembler())
                return True
        return False

    def _send_chunks(self, kind, chunks_by_link, relay_needed):
        """Push one frame's packets to every linked viewer of the track,
        and once through the relay face when pinned peers are beyond
        the dial cap."""
        targets = self._in_links.get(kind) or {}
        for remote_dest, link in list(targets.items()):
            try:
                if not link.alive:
                    self.pkt_skipped[remote_dest] = \
                        self.pkt_skipped.get(remote_dest, 0) + 1
                    continue
                for pkt in chunks_by_link(self._budget_for(link)):
                    if self._send is not None:
                        self._send(remote_dest, pkt)
                    else:
                        link.send(pkt)
                    self.pkt_out[remote_dest] = \
                        self.pkt_out.get(remote_dest, 0) + 1
            except Exception:
                self.pkt_errors[remote_dest] = \
                    self.pkt_errors.get(remote_dest, 0) + 1
        if relay_needed and self.hub is not None:
            pub = getattr(self.hub, "video_publish", None)
            if pub is not None:
                try:
                    # the frame's CHUNK_SAFE chunk list rides ONE
                    # request per part: every part's body stays under
                    # the request MDU, which is what keeps the publish
                    # round-trip flat (plan_videochat.md §7). A frame
                    # that fits rides a single part, exactly as before.
                    chunks = chunks_by_link(vw.CHUNK_SAFE)
                    if chunks:
                        parts = [chunks[i:i + RELAY_CHUNK_MAX]
                                 for i in range(0, len(chunks),
                                                RELAY_CHUNK_MAX)]
                        frame_id = "%d-%d" % (kind, seq_of(self, kind))
                        for index, part in enumerate(parts):
                            try:
                                pub(self.room_cid, kind, part,
                                    frame_id=frame_id, part=index,
                                    parts=len(parts))
                            except TypeError:
                                # a hub face without the part fields:
                                # fall back to the single-request shape
                                pub(self.room_cid, kind, part)
                        self.relay_pubs += len(chunks)
                except Exception:
                    pass

    def _relay_peers(self, kind):
        """Pinned live peers of this kind with no link, no pending dial,
        and dial failures at the cap: their only route is the relay."""
        queued = {dest for _k, dest in self._dial_q}
        linked = {dest for k, dest in self._out_links if k == kind}
        return [dest for dest in self._pinned.get(kind) or {}
                if dest not in linked and dest not in queued
                and self._dial_failures.get(dest, 0) >= DIAL_MAX_TRIES]

    def _pacer_loop(self):
        while not self._pacing.wait(0.02):
            if self.room_cid is None:
                continue
            now = time.time()
            if now - self._last_link_ka > LINK_KEEPALIVE_S:
                # one-directional media starves the SENDER's side of each
                # out link: the peer receives our frames but we transmit
                # nothing back, so RNS's link watchdog marks it STALE and
                # tears it down. A benign 1-byte packet (demuxed to None
                # by peek_kind) keeps both directions fed, exactly like
                # the hub's keepalive loop does for its lanes.
                self._last_link_ka = now
                for proxy in list(self._out_links.values()):
                    try:
                        if proxy.alive:
                            proxy.send(b"\x00")
                    except Exception:
                        pass
            for kind, t in list(self._tracks.items()):
                fps = t.get("fps") or 0
                src = self._source.get(kind)
                if not fps or src is None or not t.get("dest"):
                    continue
                if t.get("paused"):
                    continue    # muted: frames stop, announce stays
                due = self._next_due.get(kind, 0)
                if now < due:
                    continue
                interval = 1.0 / fps
                self._next_due[kind] = now + interval
                if now - due > interval * LATE_RATIO and due:
                    self._late[kind] = self._late.get(kind, 0) + 1
                    self.late_ticks[kind] = self.late_ticks.get(kind, 0) + 1
                else:
                    self._late[kind] = 0
                if self._late.get(kind, 0) >= LATE_TICKS_DOWN and \
                        fps > MIN_FPS:
                    t["fps"] = fps - 1
                    self._late[kind] = 0
                    self.ladder_drops[kind] = \
                        self.ladder_drops.get(kind, 0) + 1
                elif self._late.get(kind, 0) >= LATE_TICKS_DOWN:
                    # fps floor reached and ticks stay late: trade
                    # resolution/quality instead (plan_videochat.md M4).
                    # Sources without adapt_down (bench lambdas) just
                    # keep the fps floor.
                    adapt = getattr(src, "adapt_down", None)
                    if adapt is not None:
                        adapt()
                        self.ladder_rungs[kind] = \
                            self.ladder_rungs.get(kind, 0) + 1
                    self._late[kind] = 0
                body = src()
                if not body:
                    continue    # nothing captured / no change this tick
                seq = (self._seq.get(kind, 0) + 1) & 0xFFFFFFFF
                self._seq[kind] = seq
                relay_needed = bool(self._relay_peers(kind))
                oversized = [False]

                def chunks_for(budget, kind=kind, seq=seq, body=body,
                               oversized=oversized):
                    try:
                        pkts = vw.chunk_frame(kind, seq, body, budget)
                    except ValueError:
                        oversized[0] = True
                        self.ladder_drops[kind] = \
                            self.ladder_drops.get(kind, 0) + 1
                        return []
                    return pkts

                self._send_chunks(kind, chunks_for, relay_needed)
                if not oversized[0]:
                    self.frames_out += 1

    # ---- dialer (viewer connects to each roster peer's track dest) ------

    def _dialer_loop(self):
        while not self._dialing.wait(0.05):
            if not self._dial_q:
                continue
            kind, dest = self._dial_q.pop(0)
            if self.room_cid is None or self._link_factory is None:
                continue
            if (kind, dest) in self._deny:
                continue     # the viewer stopped this stream
            try:
                link = self._link_factory(kind, dest)
            except Exception as e:
                link = None
                print("video dial %s failed: %r" % (dest[:8], e))
            if link is None:
                self._dial_failures[dest] = \
                    self._dial_failures.get(dest, 0) + 1
                if self._dial_failures[dest] <= DIAL_MAX_TRIES:
                    self._dialing.wait(self._dial_retry_s)
                    self._dial_q.append((kind, dest))
                continue
            self._dial_failures.pop(dest, None)
            if dest not in (self._pinned.get(kind) or {}):
                try:
                    link.teardown()
                except Exception:
                    pass
                continue    # the roster moved on while we dialed
            self._out_links[(kind, dest)] = link
            self._rx.setdefault((dest, kind), vw.FrameReassembler())

    # ---- viewer side -----------------------------------------------------

    def packet_received(self, sender_track_dest, body):
        """One wire packet off a direct link (or the bench's fake)."""
        kind = vw.peek_kind(body)
        if kind is None:
            return
        rx = self._rx.get((sender_track_dest, kind))
        if rx is None:
            rx = self._rx[(sender_track_dest, kind)] = vw.FrameReassembler()
        frame = rx.feed(body)
        if frame is None:
            return
        self.frames_in += 1
        if self._sink is not None:
            try:
                ts = vw.peek_ts(body)
                self._sink(kind, sender_track_dest, frame, ts)
            except Exception:
                pass

    def packet_relayed(self, sender_track_dest, body):
        """Hub-relayed video entry point. A sender whose stream arrives
        directly is not fed twice: direct wins."""
        kind = vw.peek_kind(body)
        if kind is not None and (kind, sender_track_dest) in self._out_links:
            return
        self.packet_received(sender_track_dest, body)
