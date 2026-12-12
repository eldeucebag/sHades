"""Video wire bench (plan_videochat.md M1): chunk/reassemble primitives.

  - roundtrip: 1-chunk and multi-chunk frames reassemble byte-identical;
  - chunk budgets: the 8111 negotiated-TCP lane, the 431 default lane,
    junk MDUs;
  - out-of-order chunks complete on the missing one's arrival;
  - a lost chunk loses only its own frame; later frames flow (all-intra,
    no reference chain);
  - a straggler chunk of an older frame never renders over a newer one;
  - duplicates do not double-emit;
  - malformed packets (bad magic, short, bad kind, bad idx/cnt) drop;
  - oversized frames and >255-chunk frames are refused at chunk time;
  - the pending backlog ceiling drops the oldest partial;
  - partials age out past stale_s;
  - four interleaved streams stay isolated (one reassembler per stream).
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import video_wire as vw  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("PASS  " if cond else "FAIL  ") + name +
          ("" if cond else "  | " + str(extra)))


def body_of(n, seed=0):
    return bytes((i * 31 + seed) % 256 for i in range(n))


def feed_all(rx, pkts, now=100.0):
    out = []
    for p in pkts:
        f = rx.feed(p, now=now)
        if f is not None:
            out.append(f)
    return out


def main():
    # ---- chunk budgets -------------------------------------------------
    check("8111 MDU lane budgets 8094", vw.chunk_size_for(8111) == 8094,
          vw.chunk_size_for(8111))
    check("431 default lane budgets 414", vw.chunk_size_for(431) == 414,
          vw.chunk_size_for(431))
    check("junk MDUs budget 0",
          vw.chunk_size_for(None) == 0 and vw.chunk_size_for(0) == 0
          and vw.chunk_size_for(10) == 0)
    check("header is 17 bytes", vw.HEADER_LEN == 17, vw.HEADER_LEN)

    # ---- roundtrip -----------------------------------------------------
    small = body_of(200)
    pkts = vw.chunk_frame(vw.KIND_CAM, 1, small, 400, ts=1000)
    check("small frame is one chunk", len(pkts) == 1, len(pkts))
    rx = vw.FrameReassembler()
    check("small frame roundtrips", feed_all(rx, pkts) == [small])

    big = body_of(20000, seed=3)
    pkts = vw.chunk_frame(vw.KIND_SCR, 7, big, 8094, ts=2000)
    check("20KB at 8094 is 3 chunks", len(pkts) == 3, len(pkts))
    check("every chunk sits under the budget",
          all(len(p) <= 8094 + vw.HEADER_LEN for p in pkts))
    rx = vw.FrameReassembler()
    check("multi-chunk frame roundtrips", feed_all(rx, pkts) == [big])

    # ---- reordering ----------------------------------------------------
    pkts = vw.chunk_frame(vw.KIND_CAM, 9, big, 8094, ts=3000)
    rx = vw.FrameReassembler()
    check("two leading chunks hold nothing back",
          rx.feed(pkts[2], now=1.0) is None and rx.pending() == 1)
    check("middle chunk holds nothing back",
          rx.feed(pkts[0], now=1.1) is None and rx.pending() == 1)
    check("the missing chunk completes the frame out of order",
          rx.feed(pkts[1], now=1.2) == big)

    # ---- loss: one frame dies, later frames flow ------------------------
    rx = vw.FrameReassembler()
    p1 = vw.chunk_frame(vw.KIND_CAM, 1, big, 8094, ts=10)
    p2 = vw.chunk_frame(vw.KIND_CAM, 2, big, 8094, ts=20)
    feed_all(rx, p1[:2], now=10.0)              # chunk 3 of frame 1 lost
    got = feed_all(rx, p2, now=11.0)
    check("frame 2 renders whole, the gapped frame never surfaces",
          got == [big], [len(g) for g in got])
    got = feed_all(rx, vw.chunk_frame(vw.KIND_CAM, 3, small, 8094, ts=30),
                   now=12.0)
    check("frame 3 survives the earlier gap", got == [small])
    check("the aged partial left the backlog", rx.pending() == 0,
          rx.pending())

    # ---- stragglers and duplicates --------------------------------------
    rx = vw.FrameReassembler()
    feed_all(rx, vw.chunk_frame(vw.KIND_CAM, 5, small, 8094, ts=50), now=2.0)
    straggler = vw.chunk_frame(vw.KIND_CAM, 4, body_of(4000), 8094, ts=40)
    check("a straggler chunk of an older frame drops",
          rx.feed(straggler[0], now=2.1) is None)
    check("a duplicate of a rendered frame drops",
          rx.feed(vw.chunk_frame(vw.KIND_CAM, 5, small, 8094, ts=50)[0],
                  now=2.2) is None)
    rx2 = vw.FrameReassembler()
    check("feed returns the frame body",
          rx2.feed(vw.chunk_frame(vw.KIND_CAM, 1, small, 400, ts=1)[0],
                   now=1.0) == small)

    # ---- malformed input -------------------------------------------------
    rx = vw.FrameReassembler()
    check("empty packet drops", rx.feed(b"", now=1.0) is None)
    check("short packet drops", rx.feed(b"Vx", now=1.0) is None)
    check("bad magic drops",
          rx.feed(b"X" + vw.chunk_frame(vw.KIND_CAM, 1, small, 400)[0][1:],
                  now=1.0) is None)
    bad_kind = bytearray(vw.chunk_frame(vw.KIND_CAM, 1, small, 400)[0])
    bad_kind[1] = 9
    check("bad kind drops", rx.feed(bytes(bad_kind), now=1.0) is None)
    bad_idx = bytearray(vw.chunk_frame(vw.KIND_CAM, 1, small, 400)[0])
    bad_idx[7] = 3          # byte 7 = chunk_idx; >= chunk_cnt(1) is bad
    check("bad chunk_idx drops", rx.feed(bytes(bad_idx), now=1.0) is None)
    check("malformed counter moved",
          rx.dropped_malformed == 5, rx.dropped_malformed)

    # ---- chunk-time refusals ---------------------------------------------
    for name, fn in [
        ("oversized frame refused",
         lambda: vw.chunk_frame(vw.KIND_CAM, 1, body_of(vw.MAX_FRAME_BYTES
                                                        + 1), 8094)),
        ("empty frame refused",
         lambda: vw.chunk_frame(vw.KIND_CAM, 1, b"", 400)),
        ("bad kind refused",
         lambda: vw.chunk_frame(7, 1, small, 400)),
        ("zero budget refused",
         lambda: vw.chunk_frame(vw.KIND_CAM, 1, small, 0)),
        (">255-chunk frame refused",
         lambda: vw.chunk_frame(vw.KIND_CAM, 1, body_of(300 * 400), 400)),
    ]:
        try:
            fn()
            check(name, False, "no ValueError")
        except ValueError:
            check(name, True)

    # ---- backlog ceiling and ageing ---------------------------------------
    rx = vw.FrameReassembler(stale_s=1.0)
    partials = [vw.chunk_frame(vw.KIND_CAM, s, body_of(20000, seed=s),
                               8094, ts=s)
                for s in range(1, vw.MAX_PENDING_FRAMES + 2)]
    for p in partials[:-1]:
        rx.feed(p[0], now=10.0)      # first chunk only: all partial
    check("backlog holds the ceiling", rx.pending() == vw.MAX_PENDING_FRAMES,
          rx.pending())
    rx.feed(partials[-1][0], now=10.1)
    check("the oldest partial made room",
          rx.pending() == vw.MAX_PENDING_FRAMES
          and rx.dropped_backlog == 1,
          (rx.pending(), rx.dropped_backlog))
    rx.feed(partials[-1][1], now=11.5)   # past stale_s: everything ages
    check("aged partials are gone", rx.pending() == 0, rx.pending())

    # ---- four interleaved streams -----------------------------------------
    streams = [(dest, vw.FrameReassembler())
               for dest in ("a-cam", "b-cam", "c-scr", "d-scr")]
    bodies = {dest: body_of(9000, seed=i) for i, (dest, _rx)
              in enumerate(streams)}
    kinds = {"a-cam": vw.KIND_CAM, "b-cam": vw.KIND_CAM,
             "c-scr": vw.KIND_SCR, "d-scr": vw.KIND_SCR}
    seqs = {dest: 1 for dest, _ in streams}
    pkts = {dest: vw.chunk_frame(kinds[dest], seqs[dest], bodies[dest],
                                 8094, ts=100)
            for dest, _ in streams}
    got = {dest: [] for dest, _ in streams}
    n_chunks = len(pkts[streams[0][0]])
    for i in range(n_chunks):    # interleave chunk-by-chunk across streams
        for dest, rx in streams:
            f = rx.feed(pkts[dest][i], now=1.0 + i)
            if f is not None:
                got[dest].append(f)
    check("four interleaved streams reassemble intact",
          all(got[d] == [bodies[d]] for d, _ in streams),
          {d: len(g) for d, g in got.items()})

    print("RESULT: %d pass, %d fail" % (len(PASS), len(FAIL)))
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
