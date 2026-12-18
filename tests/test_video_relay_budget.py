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

    def video_publish(self, cid, kind, chunks):
        self.published.append((cid, kind, list(chunks)))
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
    check("the source was not asked to adapt",
          src.rungs == 0, src.rungs)

    # ---- an oversized frame is NOT published, and the source adapts ---------
    engine, hub, src = build(20000)
    run(engine)
    check("an oversized frame is not published", len(hub.published) == 0,
          len(hub.published))
    check("the source was asked to adapt down", src.rungs >= 1, src.rungs)
    check("the ladder rung is counted",
          engine.ladder_rungs.get(0, 0) >= 1, engine.ladder_rungs)

    # ---- the direct lane is not affected -------------------------------------
    engine, hub, src = build(20000)
    link = FakeLink()
    engine.accept_inbound(0, "viewer" * 4, link)
    run(engine)
    check("the direct link still receives the oversized frame",
          len(link.sent) > 0, len(link.sent))
    check("but the relay publish was skipped", len(hub.published) == 0,
          hub.published)

    # ---- once the source has adapted, frames flow again ----------------------
    engine, hub, src = build(20000)
    run(engine, 2.0)
    check("the adapted source is smaller", src.size < 20000, src.size)
    check("the ladder converges under the budget",
          src.size <= av.RELAY_CHUNK_MAX * av.vw.CHUNK_SAFE, src.size)
    check("the relay publish resumes once the frame fits",
          len(hub.published) > 0, (len(hub.published), src.size))
    if hub.published:
        check("every published frame is within the budget",
              all(len(chunks) <= av.RELAY_CHUNK_MAX
                  for _cid, _kind, chunks in hub.published),
              [len(c) for _c, _k, c in hub.published])

    print("RESULT: %d pass, %d fail" % (len(PASS), len(FAIL)))
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
