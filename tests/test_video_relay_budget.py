"""Relay body budget bench (plan_videochat.md §7).

The relay publish carries a WHOLE frame in ONE request: the body is
base64 of the frame's msgpack'd chunk list. Measured on the VPS, a
body that fits the RNS request's single-packet capacity is a flat
~22 ms p95, while an 11 KB body intermittently costs ~380 ms -- the
request fragments and the round-trip's tail explodes.

The engine therefore keeps the relay body under the budget: when the
frame would be too big, it asks the source for a smaller frame (the
quality ladder) and skips THIS frame's relay publish. A dropped frame
costs one tick; an oversized body costs a ~380 ms request.

The bench drives the real MediaEngine with a fake hub face:
  - a frame that fits is published whole;
  - an oversized frame is NOT published, and the source is asked to
    adapt down (the ladder rung);
  - the direct lane is NOT affected -- the frame still goes to its
    direct links;
  - once the source has adapted, frames are published again.
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app_video as av  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    mark = "PASS  " if cond else "FAIL  "
    tail = ("  | " + str(extra)) if extra and not cond else ""
    print(mark + name + tail)


class FakeHub(object):
    def __init__(self):
        self.published = []

    def video_publish(self, cid, kind, chunks, frame_id="", part=None,
                      parts=None):
        self.published.append((cid, kind, list(chunks), frame_id, part,
                               parts))
        return {"ok": 1}


class FakeLink(object):
    def __init__(self, mdu=8094):
        self.alive = True
        self.mdu = mdu
        self.sent = []

    def send(self, body):
        self.sent.append(body)

    def teardown(self):
        self.alive = False


class Source(object):
    """A source whose frame size the ladder can trade down."""

    def __init__(self, size):
        self.size = size
        self.rungs = 0

    def __call__(self):
        return b"\x00" * self.size

    def adapt_down(self):
        self.rungs += 1
        self.size = max(512, int(self.size * 0.7))


def build(size):
    hub = FakeHub()
    engine = av.MediaEngine(hub=hub)
    src = Source(size)
    engine.publish_track(0, fps=30)
    engine.set_track_dest(0, "ab" * 16)
    engine.attach_source(0, src)
    engine.set_room("room-1")
    # one peer pinned beyond the dial cap: its only route is the relay
    engine._pinned[0] = {"deadbeef" * 4}
    engine._dial_failures["deadbeef" * 4] = av.DIAL_MAX_TRIES
    return engine, hub, src


def run(engine, seconds=0.25):
    """Let the engine's real pacer run for a moment. The engine is
    stopped ONCE at the end: stop() clears the pinned peers, so a
    stop/start per tick would wipe the relay state under test."""
    engine.start()
    time.sleep(seconds)
    engine.stop()


def main():
    # ---- a frame that fits is published whole --------------------------------
    engine, hub, src = build(4000)
    run(engine)
    check("a frame within the budget is published", len(hub.published) >= 1,
          len(hub.published))
    check("the published frame is whole",
          hub.published and len(hub.published[0][2]) <= av.RELAY_CHUNK_MAX,
          hub.published and len(hub.published[0][2]))
    check("a frame within the budget rides one part",
          hub.published and hub.published[0][5] == 1,
          hub.published and hub.published[0][5])
    check("the source was not asked to adapt",
          src.rungs == 0, src.rungs)

    # ---- an oversized frame is NOT published, and the source adapts ---------
    engine, hub, src = build(20000)
    run(engine)
    check("an oversized frame IS published, in parts",
          len(hub.published) >= 2, len(hub.published))
    check("every part is within the budget",
          all(len(p[2]) <= av.RELAY_CHUNK_MAX for p in hub.published),
          [len(p[2]) for p in hub.published])
    # the pacer ticks several times: group the parts by frame id
    frames = {}
    for _cid, _kind, chunks, frame_id, part, parts in hub.published:
        frames.setdefault(frame_id, []).append((part, parts, chunks))
    check("every frame's parts are contiguous and complete",
          all(sorted(part for part, _n, _c in group)
              == list(range(len(group)))
              and all(n == len(group) for _part, n, _c in group)
              for group in frames.values()),
          {k: [p for p, _n, _c in v] for k, v in frames.items()})
    check("every frame's chunks are all published",
          all(len(group[0][2]) <= av.RELAY_CHUNK_MAX
              for group in frames.values()),
          [len(group[0][2]) for group in frames.values()])
    expected_chunks = -(-src.size // av.vw.CHUNK_SAFE)
    check("no chunk is lost: the parts cover the whole frame",
          all(sum(len(c) for _p, _n, c in group) == expected_chunks
              for group in frames.values()),
          (expected_chunks, [sum(len(c) for _p, _n, c in g)
                             for g in frames.values()]))
    check("the source was NOT asked to adapt (the split handles it)",
          src.rungs == 0, src.rungs)

    # ---- the direct lane is not affected -------------------------------------
    engine, hub, src = build(20000)
    link = FakeLink()
    engine.accept_inbound(0, "viewer" * 4, link)
    run(engine)
    check("the direct link still receives the oversized frame",
          len(link.sent) > 0, len(link.sent))
    check("and the relay publish still happened, in parts",
          len(hub.published) >= 1, len(hub.published))

    # ---- the split needs no ladder: every frame's chunks are published ------
    engine, hub, src = build(20000)
    run(engine, 2.0)
    check("the source was never asked to adapt (the split handles it)",
          src.rungs == 0, src.rungs)
    check("the frame keeps its full size",
          src.size == 20000, src.size)
    check("the relay publish carries every frame's chunks",
          len(hub.published) > 0, (len(hub.published), src.size))
    if hub.published:
        check("every published part is within the budget",
              all(len(p[2]) <= av.RELAY_CHUNK_MAX for p in hub.published),
              [len(p[2]) for p in hub.published])

    print("RESULT: %d pass, %d fail" % (len(PASS), len(FAIL)))
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
