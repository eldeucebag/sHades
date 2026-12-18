"""Video integ worker: boots ONE RNS instance hosting a fixed set of
video participants (plan_videochat.md §5 acceptance). Run by
tests/test_video_integ.py; each mode is a separate process.

  publishers  ONE participant per process (selected by --pub-index):
              the four publisher processes mirror four real members —
              co-hosting them in one process starves them of each
              other's announces (the hub never rebroadcasts an announce
              back out the interface it arrived on), so the pub<->pub
              mesh only forms across real member processes.
  viewers     2 participants in one process (viewers publish nothing,
              so co-hosting costs nothing); each dials every rostered
              track dest (4 publisher tracks -> 4 links), records
              per-stream delivery.
  relay       2 participants (one publisher, one viewer) whose roster
              track dests are random hexes nobody can recall: both
              dialers spend to the cap, the publisher's chunks ride the
              hub relay lane (CHUNK_SAFE 400 B), the viewer feeds the
              k:"video" push frames into packet_relayed.

Frames are seq-tagged (u32 be + a position*7+seq filler) so the
receipts measure REAL frame delivery: distinct seqs over the
first..max window is skew-immune (a viewer whose link came up late is
not punished for frames sent before it existed) and the filler catches
reassembly corruption. Receipts print as PEER-RECEIPT lines.
"""
import base64
import json
import os
import struct
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import RNS  # noqa: E402
from RNS.vendor import umsgpack as msgpack  # noqa: E402
import client_video as cvt  # noqa: E402
from app_video import MediaEngine  # noqa: E402
import video_wire as vw  # noqa: E402

PUB_SPECS = [   # (name, roster kind, fps, frame bytes, w, h)
    ("pub1", "cam", 10, 7680, 320, 240),
    ("pub2", "cam", 10, 7680, 320, 240),
    ("pub3", "scr", 15, 16000, 960, 600),
    ("pub4", "scr", 15, 16000, 960, 600),
]
KIND_NAMES = {vw.KIND_CAM: "cam", vw.KIND_SCR: "scr"}
_T0 = time.time()          # one receipt timeline base per worker process


def _next_hop_is_direct(dest_hex):
    """True when the path's next hop is one of this process's direct
    P interfaces (never the hub link): the hub link is always the FIRST
    interface in the config, everything after it is a direct lane."""
    try:
        ih = RNS.Transport.next_hop_interface(bytes.fromhex(dest_hex))
    except Exception:
        return False
    if ih is None:
        return False
    ifaces = list(getattr(RNS.Transport, "interfaces", []) or [])
    if ifaces and ih is ifaces[0]:
        return False          # the hub link itself
    return " P" in str(getattr(ih, "name", "") or str(ih))


def parse_args(argv):
    args = {"store": None, "mode": "publishers", "room": None,
            "receipt": None, "hub_port": 42451, "stream_s": 60.0,
            "total": 6, "wait_secs": 15.0, "pub_index": 0,
            "link_mtu": 0}
    argv = list(argv)
    i = 0
    while i < len(argv):
        a = argv[i]
        if a.startswith("--"):
            key = a[2:].replace("-", "_")
            if key in ("store", "mode", "room", "receipt"):
                args[key] = argv[i + 1]
            elif key in ("hub_port", "total", "pub_index", "link_mtu"):
                args[key] = int(argv[i + 1])
            elif key in ("stream_s", "wait_secs"):
                args[key] = float(argv[i + 1])
            i += 2
        else:
            i += 1
    return args


class FrameSource(object):
    """Seq-tagged deterministic frame: u32 seq + filler where the byte
    at pos is (pos*7 + seq) % 256 — verifiable after reassembly. Gaps
    between successive calls > 0.5 s are recorded (pacer starvation).

    adapt_down() is the ladder rung: a smaller frame, so the relay
    publish's body fits the request MDU (plan_videochat.md §7)."""

    def __init__(self, size, stalls=None):
        self.size = int(size)
        self.stalls = stalls
        self.seq = 0
        self.last = time.time()

    def __call__(self):
        now = time.time()
        if self.stalls is not None and now - self.last > 0.5:
            self.stalls.append((round(now - _T0, 1),
                                round(now - self.last, 2)))
        self.last = now
        self.seq += 1
        seq = self.seq
        return struct.pack(">I", seq) + bytes(
            (pos * 7 + seq) % 256 for pos in range(self.size - 4))

    def adapt_down(self):
        self.size = max(512, int(self.size * 0.7))


def frame_source(size, stalls=None):
    return FrameSource(size, stalls=stalls)


class Recorder(object):
    """Per-sender delivery stats for one viewer's sink."""

    def __init__(self):
        self.lock = threading.Lock()
        self.streams = {}     # sender_dest -> stats dict

    def sink(self, sender_dest, body, ts):
        if not body or len(body) < 9:
            return
        seq = struct.unpack(">I", body[:4])[0]
        with self.lock:
            st = self.streams.setdefault(sender_dest, {
                "first": None, "max": 0, "distinct": set(), "bad": 0,
                "count": 0, "lat": [], "t_first": None, "t_last": None,
                "marks": []})
            st["count"] += 1
            now_rel = round(time.time() - _T0, 1)
            if st["t_first"] is None:
                st["t_first"] = now_rel
            st["t_last"] = now_rel
            if len(st["marks"]) < 4000:
                st["marks"].append([seq, now_rel])
            if st["first"] is None or seq < st["first"]:
                st["first"] = seq
            st["max"] = max(st["max"], seq)
            st["distinct"].add(seq)
            if ts:
                st["lat"].append(max(0.0, (time.time() * 1e6 - ts) / 1000.0))
            ok = all(body[4 + pos] == (pos * 7 + seq) % 256
                     for pos in (0, len(body) // 2 - 4, len(body) - 5))
            if not ok:
                st["bad"] += 1

    def receipt(self):
        out = {}
        with self.lock:
            for dest, st in self.streams.items():
                span = (st["max"] - st["first"] + 1) if st["first"] else 0
                lat = sorted(st["lat"])
                out[dest] = {
                    "count": st["count"],
                    "first": st["first"],
                    "max": st["max"],
                    "span": span,
                    "distinct": len(st["distinct"]),
                    "bad": st["bad"],
                    "t_first": st["t_first"],
                    "t_last": st["t_last"],
                    "ratio": round(len(st["distinct"]) / span, 4)
                    if span else 0.0,
                    "lat_avg_ms": round(sum(lat) / len(lat), 2)
                    if lat else None,
                    "lat_p95_ms": round(lat[int(len(lat) * 0.95)], 2)
                    if lat else None,
                }
                # gap map: where in the seq range the misses sit
                got = sorted(st["distinct"])
                gaps = [(a, b - a - 1) for a, b in zip(got, got[1:])
                        if b - a > 1]
                out[dest]["gaps"] = gaps[:24]
                out[dest]["marks"] = st["marks"]
        return out


class BenchEngine(MediaEngine):
    """Counts wire packets at the demux entry (the receipt splits
    transport loss from reassembly loss). Non-video bytes (the keepalive
    ticks) are demuxed by peek_kind and never reach here, so only video
    packets are counted. Send-side counts live on the engine itself
    (MediaEngine.pkt_out / pkt_errors)."""

    def __init__(self, **kw):
        MediaEngine.__init__(self, **kw)
        self.pkt_in = {}      # sender_track_dest -> video packets fed

    def packet_received(self, sender_track_dest, body):
        if vw.peek_kind(body) is not None:
            self.pkt_in[sender_track_dest] = \
                self.pkt_in.get(sender_track_dest, 0) + 1
        MediaEngine.packet_received(self, sender_track_dest, body)


class Participant(object):
    """One member: identity, node link, engine, track transport."""

    def _feed_roster(self, members):
        """One roster feed. A publisher's feed drops the other
        publishers' rows (their tracks): its dialer stays idle and its
        fan-out is deterministic — the engine's peer-dialing of other
        publishers is covered by the engine unit battery."""
        members = [dict(m, viewer=str(m["viewer"]).lower())
                   for m in members]
        if self.kind is not None and self.args["total"] > 2:
            # phase 1 only: a publisher's feed drops the other
            # publishers' rows (their tracks) so its dialer stays idle
            # and the fan-out is deterministic. The relay pair (total 2)
            # must keep the peer's forced track — it is the relay
            # trigger.
            members = [m for m in members
                       if not (m.get("tracks")
                               and m["viewer"] != self.viewer)]
        self.roster_size = len(members)
        self.engine.on_roster(self.args["room"], members)
        self.timeline.append((round(time.time() - self.t0, 1),
                              sum(len(v) for v in
                                  self.engine._in_links.values())))

    def _reannounce(self):
        """Re-announce this member's track dests every ~8s: the one-shot
        boot announce is routinely missed by peers whose interfaces
        connect later, and a path heard ONLY via the hub (1 hop) pins
        the media onto hub-forwarded links — RNS prefers the 0-hop
        direct path the moment it is heard."""
        now = time.time()
        if now - self._last_reannounce < 8.0:
            return
        self._last_reannounce = now
        try:
            self.tracks.open_listeners()
        except Exception:
            pass

    def __init__(self, args, name, kind=None, fps=0, size=0, w=320, h=240,
                 forced=None):
        self.args = args
        self.name = name
        self.kind = vw.KIND_NAMES.get(kind) if kind else None
        self.fps = fps
        self.relay_pubs = 0
        self.pub_lat_ms = []    # the PUBLISH request's own round-trip
        self.max_chunk = 0
        self.out_max = 0
        self.ready = False
        self.first_frame_at = None
        self.recorder = Recorder()
        self.t0 = time.time()
        self.timeline = []
        self._last_reannounce = 0.0
        self._alive_state = {}
        self.alive_log = []

        self.ident = RNS.Identity()
        self.viewer = cvt.VideoTracks.viewer_hash_of_identity(self.ident)
        self.link = self._hub_link()
        r = self.api("/api/register", {"username": name})
        assert r.get("ok"), r
        self.pkt_sent = {}    # remote_track_dest -> packets pushed
        self.pkt_errors = {}  # remote_track_dest -> failed pushes
        self.engine = BenchEngine(
            viewer=self.viewer, hub=self if self.kind is not None else None)
        # every participant carries a real track transport: without a
        # link factory on_roster manufactures FakeLinks, whose keys make
        # packet_relayed's direct-wins rule eat the relayed frames
        self.tracks = cvt.VideoTracks(
            self.ident, self.engine, verifier=lambda v: True,
            wait_secs=args["wait_secs"])
        self.pacer_stalls = []
        if self.kind is not None:
            self.engine.publish_track(self.kind, fps=fps, w=w, h=h)
            self.engine.attach_source(
                self.kind, frame_source(size, stalls=self.pacer_stalls))
        self.engine.attach_sink(self._on_frame)
        self.engine.set_room(args["room"])
        self.tracks.open_listeners()
        joined = self.api("/api/v1/voice/join", {
            "channel": args["room"],
            "dest": os.urandom(16).hex(),
            "muted": False,
            "tracks": forced if forced is not None
            else self.engine.track_announce()})
        assert joined.get("ok"), joined
        # live-stream semantics: events before the subscribe never
        # replay — the join response IS the roster seed (production
        # seeds the same way; without it a member that subscribes after
        # the join burst never sees a roster at all)
        if joined.get("members"):
            self._feed_roster(joined["members"])
        sub = self.api("/api/v1/stream/subscribe",
                       {"channel": args["room"]})
        assert sub.get("ok"), sub
        self.cursor = None
        self.roster_size = 0
        self.stop = threading.Event()
        self.poll_thread = threading.Thread(
            target=self._poll_loop, daemon=True, name="poll-" + name)
        self.poll_thread.start()

    # ---- hub link + api --------------------------------------------------

    def _hub_link(self):
        base = self.args["store"]
        hub_store = os.path.join(base, "guild") if os.path.isdir(
            os.path.join(base, "guild")) else base
        with open(os.path.join(hub_store, "guild_info.json")) as f:
            node_hash = bytes.fromhex(json.load(f)["node_hash"])
        # the hub's announce can take a while to land on a fresh
        # connection (observed ~70 s once on a 6-way boot storm), so the
        # whole establishment retries instead of asserting on one window
        last = None
        for attempt in range(3):
            for _ in range(240):
                if RNS.Transport.has_path(node_hash):
                    break
                RNS.Transport.request_path(node_hash)
                time.sleep(0.5)
            node_id = RNS.Identity.recall(node_hash)
            if node_id is None:
                last = "hub identity never recalled"
                continue
            node_out = RNS.Destination(node_id, RNS.Destination.OUT,
                                       RNS.Destination.SINGLE,
                                       "nomadnetwork", "node")
            link = RNS.Link(node_out)
            for _ in range(150):
                if link.status == RNS.Link.ACTIVE:
                    break
                time.sleep(0.1)
            if link.status == RNS.Link.ACTIVE:
                link.identify(self.ident)
                self._set_push_demux(link)
                return link
            last = "hub link inactive"
            try:
                link.teardown()
            except Exception:
                pass
            time.sleep(2)
        raise AssertionError(last or "hub link failed")

    def _set_push_demux(self, link):
        """Hub-relayed video rides the node link as raw k:"video" push
        frames (the app_stream demux, worker edition)."""
        def _on_push(plaintext, packet=None):
            try:
                frame = msgpack.unpackb(plaintext, raw=False)
            except Exception:
                return
            if isinstance(frame, dict) and frame.get("k") == "video":
                self.engine.packet_relayed(frame["dest"], frame["body"])
        link.set_packet_callback(_on_push)

    def api(self, path, data, timeout=30.0):
        # legacy /api/* lanes speak msgpack dicts — RNS serializes a
        # non-bytes payload itself, so the DICT rides raw; /api/v1/*
        # lanes speak JSON bytes (matching GuildAPI). NO lock: the poll
        # loop long-polls for 1.2s and a lock here would stall every
        # relay publish behind it (RNS matches requests by id; the
        # production GuildAPI runs concurrent requests on one link).
        if path.startswith("/api/v1/"):
            payload = json.dumps(data).encode("utf-8")
        else:
            payload = data
        r = self.link.request(path, data=payload)
        end = time.time() + timeout
        while r.response is None and time.time() < end:
            time.sleep(0.02)
        raw = r.response
        if not raw:
            return {"ok": 0, "error": "no response"}
        if path.startswith("/api/v1/"):
            return json.loads(raw.decode("utf-8"))
        return msgpack.unpackb(raw, raw=False)

    # ---- relay face (publisher side: MediaEngine.hub) ---------------------

    def video_publish(self, cid, kind, chunks, frame_id="", part=None,
                      parts=None):
        self.relay_pubs += 1
        if chunks:
            self.max_chunk = max(self.max_chunk,
                                 max(len(c) for c in chunks))
        # body-size knob (plan_videochat.md §7): the queued experiment
        # publishes N chunks per request to see whether the relay
        # latency scales with the request body
        limit = int(os.environ.get("SHADES_PUB_CHUNKS", "0") or 0)
        if limit > 0:
            chunks = list(chunks)[:limit]
        blob = msgpack.packb([bytes(c) for c in chunks])
        payload = {"channel": cid, "track": KIND_NAMES.get(kind, "cam"),
                   "body": base64.b64encode(blob).decode("ascii")}
        if frame_id and part is not None and parts is not None:
            payload["frame_id"] = frame_id
            payload["part"] = part
            payload["parts"] = parts
        started = time.time()
        out = self.api("/api/v1/video/publish", payload)
        self.pub_lat_ms.append(round((time.time() - started) * 1000.0, 2))
        return out

    # ---- frames + roster ---------------------------------------------------

    def _on_frame(self, kind, sender_dest, body, ts):
        if self.first_frame_at is None:
            self.first_frame_at = time.time()
        self.recorder.sink(sender_dest, body, ts)

    def _poll_loop(self):
        while not self.stop.is_set():
            ev = self.api("/api/v1/stream/poll",
                          {"timeout_s": 1.2,
                           **({"cursor": self.cursor}
                              if self.cursor else {})})
            if ev.get("seq"):
                self.cursor = ev["seq"]
            for e in ev.get("events") or []:
                if e.get("kind") == "voice_state":
                    self._feed_roster(e["data"]["members"])
            self.out_max = max(self.out_max, len(self.engine._out_links))
            if self.kind is not None:
                self._reannounce()
                self._sample_links()
            self._check_ready()

    def _sample_links(self):
        """Record every alive/status transition of an inbound link (the
        skip-window witness): (t, dest, alive, status, last_inbound age)."""
        for kind, links in self.engine._in_links.items():
            for dest, proxy in links.items():
                try:
                    alive = proxy.alive
                    status = getattr(proxy.link, "status", None)
                    age = round(time.time() -
                                getattr(proxy.link, "last_inbound",
                                        time.time()), 1)
                    key = dest
                    prev = self._alive_state.get(key)
                    if prev != (alive, status):
                        self._alive_state[key] = (alive, status)
                        self.alive_log.append(
                            [round(time.time() - _T0, 1), key[:8],
                             alive, str(status), age])
                except Exception:
                    pass

    def _check_ready(self):
        if self.ready:
            return
        if self.args["mode"] == "relay":
            # relay pair: the publisher is ready when the relay lane is
            # moving; the viewer when its dials all failed for good
            if self.kind is not None:
                if self.relay_pubs > 0:
                    self.ready = True
            elif not self.engine._out_links and not self.engine._dial_q:
                self.ready = True
        elif self.kind is not None:
            # publisher (filtered roster: only the viewers' rows): its
            # viewers' links are in, so the fan-out window is fair
            want = 2 if self.args["total"] > 2 else 1
            if self.roster_size >= 2 and sum(
                    len(v) for v in self.engine._in_links.values()) >= want:
                self.ready = True
        else:
            want = max(1, self.args["total"] - 2)
            if len(self.engine._out_links) >= want:
                self.ready = True
        if self.ready:
            print("PEER-READY %s" % self.name, flush=True)


def main():
    import faulthandler
    faulthandler.dump_traceback_later(240, repeat=True)
    args = parse_args(sys.argv[1:])
    cfg = os.path.join(args["store"], "rns-peer-" + args["mode"]
                       + str(args.get("pub_index", 0)))
    os.makedirs(cfg, exist_ok=True)
    with open(os.path.join(cfg, "config"), "w") as f:
        f.write("[reticulum]\n  enable_transport = no\n"
                "  share_instance = no\n\n[interfaces]\n"
                "  [[TCP Client Interface]]\n    type = TCPClientInterface\n"
                "    enabled = yes\n    target_host = 127.0.0.1\n"
                "    target_port = %d\n"
                % args["hub_port"])
        if args["mode"] == "publishers":
            # this publisher's direct server interface: the viewers dial
            # its track dests over it (hop-0 paths -> hub-free media)
            f.write("  [[TCP Server Interface]]\n"
                    "    type = TCPServerInterface\n    enabled = yes\n"
                    "    listen_ip = 127.0.0.1\n    listen_port = %d\n"
                    % (args["hub_port"] + 2 + args["pub_index"]))
        elif args["mode"] == "viewers":
            for i in range(len(PUB_SPECS)):
                f.write("  [[TCP Client Interface P%d]]\n"
                        "    type = TCPClientInterface\n    enabled = yes\n"
                        "    target_host = 127.0.0.1\n    target_port = %d\n"
                        % (i, args["hub_port"] + 2 + i))
                if args.get("link_mtu"):
                    # the narrow hop (plan_videochat.md M4): RNS signals
                    # the INITIATOR's next-hop HW_MTU in the link request
                    # and the terminator accepts it unclamped, so the
                    # dialing side's interface must carry fixed_mtu — the
                    # links it dials negotiate MDU 431 and the publisher's
                    # chunk budget must adapt per link
                    f.write("    fixed_mtu = %d\n" % args["link_mtu"])
    RNS.Reticulum(configdir=cfg, loglevel=int(
        os.environ.get("SHADES_PEER_RNS_LOGLEVEL", 2)))

    parts = []
    if args["mode"] == "publishers":
        # ONE publisher per process, like a real member: co-hosting
        # publishers in one process starves them of each other's
        # announces (the hub never rebroadcasts an announce back out the
        # interface it arrived on), so the pub<->pub mesh never forms
        name, kind, fps, size, w, h = PUB_SPECS[args["pub_index"]]
        parts.append(Participant(args, name, kind=kind, fps=fps,
                                 size=size, w=w, h=h))
    elif args["mode"] == "viewers":
        for i in (1, 2):
            parts.append(Participant(args, "view%d" % i))
    else:
        # relay pair: roster track dests nobody can recall; both dialers
        # spend to the cap and the publisher rides the hub relay lane
        parts.append(Participant(args, "rpub", kind="scr", fps=10,
                                 size=8000, w=320, h=240,
                                 forced={"scr": {
                                     "dest": os.urandom(16).hex(),
                                     "fps": 10, "w": 320, "h": 240}}))
        parts.append(Participant(args, "rview", forced={"scr": {
            "dest": os.urandom(16).hex(), "fps": 10, "w": 320, "h": 240}}))

    if args["mode"] == "viewers":
        # hold the dialers until every pinned track dest's NEXT HOP is a
        # direct P interface: a path heard only via the hub (1 hop — RNS
        # counts a direct neighbour as 1 too, so hops_to alone cannot
        # tell them apart) pins the media onto hub-forwarded links, and
        # the hub's announce cycle then taxes the stream every 10 s
        deadline = time.time() + 30
        while time.time() < deadline:
            dests = [d for p in parts
                     for ds in p.engine._pinned.values() for d in ds]
            try:
                if dests and all(
                        _next_hop_is_direct(d) for d in dests):
                    break
            except Exception:
                pass
            time.sleep(0.5)
    for p in parts:
        p.engine.start()

    # stream window: publishers start streaming as their links fill (the
    # pacer sends the moment dest+fps+source exist); viewer stats are
    # first..max-window based, so boundary skew costs nothing
    window_start = time.time()
    if args["mode"] != "relay":
        while time.time() - window_start < args["stream_s"] + 30:
            if all(p.ready for p in parts):
                break
            time.sleep(0.2)
        time.sleep(args["stream_s"])
    else:
        # the relay engages only after the dial cap: hold until chunks
        # are actually moving, then measure a fixed window
        pub = parts[0]
        moved = time.time() + 60
        while time.time() < moved and pub.relay_pubs < 5:
            time.sleep(0.2)
        time.sleep(12.0)

    receipt = {"ok": 1, "mode": args["mode"], "participants": []}
    for p in parts:
        rx_stats = {}
        for (dest, kind), rx in p.engine._rx.items():
            rx_stats["%s/%s" % (dest[:8], KIND_NAMES.get(kind))] = {
                "stale": rx.dropped_stale, "aged": rx.dropped_aged,
                "malformed": rx.dropped_malformed,
                "backlog": rx.dropped_backlog}
        receipt["participants"].append({
            "name": p.name, "viewer": p.viewer, "ready": p.ready,
            "track_dest": p.engine.track_dest(p.kind)
            if p.kind is not None else None,
            "out_links": len(p.engine._out_links),
            "out_links_max": p.out_max,
            "in_links": sum(len(v)
                            for v in p.engine._in_links.values()),
            "link_mdu": min([getattr(proxy, "mdu", 0)
                             for kind_links in p.engine._in_links.values()
                             for proxy in kind_links.values()] or [0]),
            "frames_out": p.engine.frames_out,
            "frames_in": p.engine.frames_in,
            "late_ticks": dict(p.engine.late_ticks),
            "ladder_drops": dict(p.engine.ladder_drops),
            "dial_q": ["%s/%s" % (KIND_NAMES.get(k), d[:8])
                       for k, d in p.engine._dial_q],
            "dial_failures": {d[:8]: n for d, n
                              in p.engine._dial_failures.items()},
            "pinned": {KIND_NAMES.get(k): [d[:8] for d in v]
                       for k, v in p.engine._pinned.items()},
            "relay_pubs": p.relay_pubs,
            "pub_lat_p50_ms": (sorted(p.pub_lat_ms)[len(p.pub_lat_ms) // 2]
                               if p.pub_lat_ms else None),
            "pub_lat_p95_ms": (sorted(p.pub_lat_ms)[
                int(len(p.pub_lat_ms) * 0.95)] if p.pub_lat_ms else None),
            "pub_lat_max_ms": (max(p.pub_lat_ms) if p.pub_lat_ms else None),
            "pub_chunks_limit": int(os.environ.get("SHADES_PUB_CHUNKS", "0")
                                    or 0),
            "max_chunk": p.max_chunk,
            "rx": rx_stats,
            "pkt_sent": {d[:8]: n for d, n in p.engine.pkt_out.items()},
            "pkt_errors": {d[:8]: n for d, n in p.engine.pkt_errors.items()},
            "pkt_skipped": {d[:8]: n
                            for d, n in p.engine.pkt_skipped.items()},
            "pkt_in": {d[:8]: n for d, n in p.engine.pkt_in.items()},
            "out_link_keys": ["%s/%s" % (KIND_NAMES.get(k), d[:8])
                              for k, d in p.engine._out_links],
            "pinned_final": {KIND_NAMES.get(k): [d[:8] for d in v]
                             for k, v in p.engine._pinned.items()},
            "pacer_stalls": p.pacer_stalls[:20],
            "alive_log": p.alive_log[:40],
            "link_ifaces": [str(getattr(proxy, "link", None) and
                                proxy.link.attached_interface or "?")
                            for proxy in p.engine._out_links.values()],
            "in_links_timeline": p.timeline,
            "streams": p.recorder.receipt()})
    for p in parts:
        p.stop.set()
    if args["receipt"]:
        with open(args["receipt"], "w") as f:
            json.dump(receipt, f)
    print("PEER-RECEIPT " + json.dumps(receipt), flush=True)
    print("WINDOW total=%.1fs" % (time.time() - window_start), flush=True)
    sys.exit(0)


if __name__ == "__main__":
    main()
