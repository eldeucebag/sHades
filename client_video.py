"""RNS transport for the video tracks (plan_videochat.md M2 part 2).

Mirrors app_voice.RNSVoiceTransport / client_voice_core.VoiceLane, with
one IN destination per published aspect: shades/vcam and shades/vscr.
The engine owns the roster and dialer; this class provides:

- open_listeners(): one IN destination per track kind on the session
  identity, announced for mesh-wide discovery; inbound links are
  roster-verified and handed to engine.accept_inbound(kind, remote
  track dest, proxy);
- dial_factory(): the engine's set_link_factory callback — a blocking
  dial to one peer track destination (recall + path wait + link),
  returning a proxy shaped like the engine's FakeLink with .mdu so the
  engine chunks to the negotiated link MDU (8094 on the TCP lane).

kivy-free; the Kivy mixin (app_video_panel) owns lifecycle.
"""
import time

import RNS

import video_wire as vw

VIDEO_APP_NAME = "shades"
TRACK_ASPECTS = {vw.KIND_CAM: "vcam", vw.KIND_SCR: "vscr"}


class RNSLinkVideoProxy(object):
    """One established RNS.Link, shaped like the engine's FakeLink and
    carrying the negotiated MDU for per-link chunk budgets."""

    __slots__ = ("link", "peer", "engine", "mdu")

    def __init__(self, engine, peer_hex, link):
        self.engine = engine
        self.peer = peer_hex
        self.link = link
        try:
            self.mdu = link.get_mdu()
        except Exception:
            self.mdu = None

    @property
    def alive(self):
        # STALE counts as alive: it is RNS's "no inbound lately" mark and
        # the link revives on the next packet (Link.receive). One-
        # directional media starves the sender's side by design; treating
        # STALE as dead made the engine silently drop frames every
        # stale window instead of feeding the peer.
        return self.link.status in (RNS.Link.ACTIVE, RNS.Link.STALE)

    def send(self, body):
        return RNS.Packet(self.link, body).send()

    def teardown(self):
        try:
            self.link.teardown()
        except Exception:
            pass


class VideoTracks(object):
    """Per-session track destinations + the dial factory."""

    def __init__(self, identity, engine, verifier=None, wait_secs=20.0):
        self.identity = identity
        self.engine = engine
        self.verifier = verifier          # cb(viewer_hex) -> bool
        self.wait_secs = wait_secs
        self.dests = {}                   # kind -> RNS Destination
        for kind, aspect in TRACK_ASPECTS.items():
            dest = RNS.Destination(
                identity, RNS.Destination.IN, RNS.Destination.SINGLE,
                VIDEO_APP_NAME, aspect)
            self.dests[kind] = dest
            # the engine must KNOW its own track destinations: they are
            # what track_announce() puts in the voice-join roster entry
            engine.set_track_dest(
                kind, RNS.hexrep(dest.hash, delimit=False))
            dest.set_link_established_callback(
                lambda link, k=kind: self._on_in_link(k, link))
        engine.set_link_factory(self.dial)

    def open_listeners(self):
        """Announce + register the established callbacks (idempotent per
        kind; RNS rejects a second registration of one hash)."""
        opened = {}
        for kind, dest in self.dests.items():
            try:
                dest.announce()
            except Exception as e:
                print("video announce %s failed: %r"
                      % (TRACK_ASPECTS[kind], e))
            opened[kind] = RNS.hexrep(dest.hash, delimit=False)
        return opened

    def close_listeners(self):
        for kind, dest in list(self.dests.items()):
            try:
                dest.teardown()
            except Exception:
                pass
        self.dests = {}

    @staticmethod
    def viewer_hash_of_identity(nid):
        """Roster viewer hashes are lxmf delivery hashes."""
        return RNS.hexrep(
            RNS.Destination(nid, RNS.Destination.OUT,
                            RNS.Destination.SINGLE,
                            "lxmf", "delivery").hash, delimit=False)

    @classmethod
    def track_hash_of_identity(cls, nid, kind):
        """The remote's derived track-destination hash for one aspect
        (the key the engine files an inbound link under)."""
        return RNS.hexrep(
            RNS.Destination(nid, RNS.Destination.OUT,
                            RNS.Destination.SINGLE, VIDEO_APP_NAME,
                            TRACK_ASPECTS.get(kind, "vcam")).hash,
            delimit=False)

    def _on_in_link(self, kind, link):
        """Inbound viewer link on one of this session's track dests.
        The caller's identity is only known after it identifies."""
        nid = link.get_remote_identity()
        if nid is None and not link.initiator:
            link.set_remote_identified_callback(
                lambda ln, n: self._accept(kind, ln, n))
            return
        self._accept(kind, link, nid)

    def _accept(self, kind, link, nid):
        accepted = None
        if nid is not None:
            vhash = self.viewer_hash_of_identity(nid)
            if self.verifier is None or self.verifier(vhash):
                remote_dest = self.track_hash_of_identity(nid, kind)
                accepted = remote_dest
                link.set_packet_callback(
                    lambda plaintext, packet=None, v=remote_dest:
                    self.engine.packet_received(v, plaintext))
                self.engine.accept_inbound(
                    kind, remote_dest, RNSLinkVideoProxy(
                        self.engine, remote_dest, link))
        if accepted is None:
            try:
                link.teardown()
            except Exception:
                pass

    def dial(self, kind, peer_hex):
        """Blocking dial to one roster peer's track destination (the
        engine's dialer thread). None = undialable; the engine's relay
        fallback takes over at the cap."""
        aspect = TRACK_ASPECTS.get(kind)
        if aspect is None:
            return None
        try:
            h = bytes.fromhex(peer_hex)
        except ValueError:
            return None
        deadline = time.time() + self.wait_secs
        nid = RNS.Identity.recall(h)
        while nid is None and time.time() < deadline:
            RNS.Transport.request_path(h)
            time.sleep(0.4)
            nid = RNS.Identity.recall(h)
        if nid is None:
            print("video dial %s: identity never announced in time"
                  % peer_hex[:12])
            return None
        peer_dest = RNS.Destination(
            nid, RNS.Destination.OUT, RNS.Destination.SINGLE,
            VIDEO_APP_NAME, aspect)
        if not RNS.Transport.has_path(peer_dest.hash):
            RNS.Transport.request_path(peer_dest.hash)
            while not RNS.Transport.has_path(peer_dest.hash):
                if time.time() > deadline:
                    print("video dial %s: no transport path in time"
                          % peer_hex[:12])
                    return None
                time.sleep(0.4)
        link = RNS.Link(peer_dest)
        dead = {s for s in (getattr(RNS.Link, "CLOSED", None),
                            getattr(RNS.Link, "FAILED", None))
                if s is not None}
        while link.status != RNS.Link.ACTIVE:
            if time.time() > deadline or link.status in dead:
                try:
                    link.teardown()
                except Exception:
                    pass
                return None
            time.sleep(0.1)
        link.identify(self.identity)
        link.set_packet_callback(
            lambda plaintext, packet=None, v=peer_hex:
            self.engine.packet_received(v, plaintext))
        return RNSLinkVideoProxy(self.engine, peer_hex, link)
