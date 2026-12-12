"""Video wire: frame chunking + reassembly over RNS link packets (M1).

plan_videochat.md: MJPEG frames ride raw link packets, chunked to the
target link's MDU at send time (8094-byte payloads on the negotiated
TCP lane, probe receipt; <= 400 on the hub relay lane or any
default-MTU hop). Every MJPEG frame is all-intra, so a dropped or
stale chunk costs only its own frame: the receiver renders the LATEST
COMPLETE frame and ages everything else out. No retransmit, no
reference chain, no keyframe machinery (the flags byte is reserved for
a future inter-frame codec).

Packet layout (one RNS link packet body):
    magic b"V" | kind u8 | flags u8 | frame_seq u32be |
    chunk_idx u8 | chunk_cnt u8 | ts u64be (sender epoch microseconds)
    | payload
= HEADER_LEN bytes of header + payload.

Bounds (no unbounded buffers on a network path, AGENTS.md #4): a frame
above MAX_FRAME_BYTES is refused at chunk time; a stream holds at most
MAX_PENDING_FRAMES partial frames (oldest dropped); partial frames
older than the stream's stale_s age out; a chunk count above 255 is
refused (a 255-chunk frame on the 400-byte lane is ~102 KB, the
publisher's ladder must stay under it or the chunker refuses).
"""

import struct
import time

MAGIC = 0x56                     # b"V"
KIND_CAM = 0
KIND_SCR = 1
KINDS = (KIND_CAM, KIND_SCR)
KIND_NAMES = {"cam": KIND_CAM, "scr": KIND_SCR}

FLAG_NONE = 0

# magic, kind, flags, frame_seq, chunk_idx, chunk_cnt, ts
HEADER = struct.Struct(">BBBIBBQ")
HEADER_LEN = HEADER.size

MAX_FRAME_BYTES = 256 * 1024     # hard frame cap: above this, refuse
CHUNK_TCP = 8100                 # probe-measured MDU 8111, minus margin
CHUNK_SAFE = 400                 # relay lane / default-MTU-safe budget
MAX_PENDING_FRAMES = 32          # reassembly backlog ceiling per stream
MAX_CHUNKS = 255                 # chunk_cnt is one byte

HALF_SEQ = 0x80000000            # u32 sequence "older than" window


def kind_of(name):
    """"cam"/"scr" -> wire kind byte, or None."""
    return KIND_NAMES.get(name)


def chunk_size_for(link_mdu):
    """Payload budget per chunk on a link whose MDU is link_mdu."""
    if not link_mdu or link_mdu <= HEADER_LEN:
        return 0
    return min(CHUNK_TCP, link_mdu - HEADER_LEN)


def peek_kind(pkt):
    """The kind byte of a wire packet, or None if malformed."""
    if not pkt or len(pkt) <= HEADER_LEN:
        return None
    try:
        magic, kind, _f, _s, _i, _c, _t = HEADER.unpack_from(pkt, 0)
    except struct.error:
        return None
    return kind if magic == MAGIC and kind in KINDS else None


def peek_ts(pkt):
    """The sender timestamp (epoch microseconds) of a wire packet, or 0."""
    try:
        return HEADER.unpack_from(pkt, 0)[6]
    except Exception:
        return 0


def chunk_frame(kind, frame_seq, body, chunk_bytes, ts=None,
                flags=FLAG_NONE):
    """One encoded frame -> a list of wire packets.

    chunk_bytes is the PER-LINK payload budget (chunk_size_for of that
    link's MDU, or CHUNK_SAFE on the relay lane). Raises ValueError on
    a bad kind, an oversized frame, or a chunk budget too small for the
    255-chunk ceiling -- the publisher counts the refusal as ladder
    pressure instead of sending an undeliverable frame.
    """
    if kind not in KINDS:
        raise ValueError("bad kind %r" % (kind,))
    body = bytes(body)
    if not body:
        raise ValueError("empty frame")
    if len(body) > MAX_FRAME_BYTES:
        raise ValueError("frame too large: %d" % len(body))
    if chunk_bytes <= 0:
        raise ValueError("chunk budget %r too small" % (chunk_bytes,))
    if ts is None:
        ts = int(time.time() * 1e6)
    cnt = -(-len(body) // chunk_bytes)          # ceil div
    if cnt > MAX_CHUNKS:
        raise ValueError("frame needs %d chunks (cap %d at %d B)"
                         % (cnt, MAX_CHUNKS, chunk_bytes))
    pkts = []
    for idx in range(cnt):
        part = body[idx * chunk_bytes:(idx + 1) * chunk_bytes]
        pkts.append(HEADER.pack(MAGIC, kind, flags, frame_seq & 0xFFFFFFFF,
                                idx, cnt, ts) + part)
    return pkts


class FrameReassembler(object):
    """One (sender track dest, kind) stream: feed wire packets, get the
    newest complete frame.

    feed() returns the frame body the moment it completes, and drops:
      - malformed packets (bad magic, short, bad kind/idx/cnt);
      - frames older than the last rendered one (a straggler never
        overwrites a newer frame -- latest-complete wins);
      - duplicates of an already-rendered frame;
      - partial frames past stale_s (aged out);
      - the oldest partial when the backlog ceiling is hit.
    """

    def __init__(self, stale_s=1.0):
        self.stale_s = stale_s
        self._pending = {}      # seq -> {"cnt", "parts", "at", "ts"}
        self._last_seq = None
        self.dropped_malformed = 0
        self.dropped_stale = 0
        self.dropped_aged = 0
        self.dropped_backlog = 0

    def pending(self):
        return len(self._pending)

    def feed(self, pkt, now=None):
        if not pkt or len(pkt) <= HEADER_LEN:
            self.dropped_malformed += 1
            return None
        try:
            magic, kind, _flags, seq, idx, cnt, ts = \
                HEADER.unpack_from(pkt, 0)
        except struct.error:
            self.dropped_malformed += 1
            return None
        if magic != MAGIC or kind not in KINDS:
            self.dropped_malformed += 1
            return None
        if cnt < 1 or cnt > MAX_CHUNKS or idx >= cnt:
            self.dropped_malformed += 1
            return None
        now = time.time() if now is None else now
        if self._last_seq is not None and \
                ((self._last_seq - seq) & 0xFFFFFFFF) < HALF_SEQ:
            # behind (or equal to) the newest rendered frame: a
            # straggler or duplicate, never worth rendering
            self.dropped_stale += 1
            return None
        entry = self._pending.get(seq)
        if entry is None:
            if len(self._pending) >= MAX_PENDING_FRAMES:
                oldest = min(self._pending,
                             key=lambda s: self._pending[s]["at"])
                del self._pending[oldest]
                self.dropped_backlog += 1
            entry = self._pending[seq] = {"cnt": cnt, "parts": {},
                                          "at": now, "ts": ts}
        if entry["cnt"] != cnt:
            # contradictory retransmit of the same seq: drop the frame
            self._pending.pop(seq, None)
            self.dropped_malformed += 1
            return None
        entry["parts"][idx] = pkt[HEADER_LEN:]
        for s in [s for s, e in self._pending.items()
                  if now - e["at"] > self.stale_s]:
            del self._pending[s]
            self.dropped_aged += 1
        if len(entry["parts"]) < cnt:
            return None
        body = b"".join(entry["parts"][i] for i in range(cnt))
        self._pending.pop(seq, None)
        self._last_seq = seq
        return body
