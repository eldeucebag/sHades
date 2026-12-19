"""Video engine bench (plan_videochat.md M1): the media frame path with
a fake transport, mirroring the voice unit bench (test_voice_p2p_unit).

  1. two engines, both publishing a cam track, roster-driven dials:
     frames flow BOTH ways over direct links, byte-identical through
     chunking, and the hub face never carries a frame;
  2. loss: a link dropping half its packets loses frames, not the
     stream -- later complete frames still render (all-intra);
  3. relay fallback: dial failures at the cap switch the publishers to
     the hub face; receivers get the same frames via packet_relayed;
  4. the fps ladder downshifts when ticks run late;
  5. roster removal tears the per-kind link;
  6. track_announce() returns only live tracks (the voice-join payload).
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app_video  # noqa: E402
import video_wire as vw  # noqa: E402

PASS, FAIL = [], []

A, B = "A" * 64, "B" * 64
A_CAM, B_CAM = "a-cam-dest", "b-cam-dest"


def check(name, cond, extra=None):
    (PASS if cond else FAIL).append(name)
    tail = "" if extra is None or cond else "  | " + str(extra)
    print(("PASS  " if cond else "FAIL  ") + name + tail)


def body_of(n, seed=0):
    return bytes((i * 31 + seed) % 256 for i in range(n))


class BenchHub(object):
    """Shared relay counter for the bench's per-engine hub faces."""

    def __init__(self):
        self.pubs = 0


class RelayRoute(object):
    """One engine's hub face: video_publish receives one frame's CHUNK
    LIST, tags it with the sender's track dest (the roster lookup the
    real hub does) and fans each chunk to the peer engine."""

    def __init__(self, hub, peer_engine, sender_dest):
        self.hub = hub
        self.peer_engine = peer_engine
        self.sender_dest = sender_dest

    def video_publish(self, cid, kind, chunks):
        self.hub.pubs += len(chunks)
        for pkt in chunks:
            self.peer_engine.packet_relayed(self.sender_dest, pkt)


def bench_factory(watcher, publisher, pub_dest, watcher_in_key,
                  loss=0.0, fail=False, mdu=8111):
    """watcher dials the publisher's track dest. The returned link
    delivers the publisher's sends to the watcher keyed by pub_dest;
    the publisher's inbound side registers the same link under
    watcher_in_key (its derived view of the watcher's dest)."""

    def factory(dial_kind, dest):
        if fail:
            return None
        link = app_video.FakeLink(watcher, peer=pub_dest, loss=loss,
                                  mdu=mdu)
        publisher.accept_inbound(dial_kind, watcher_in_key, link)
        return link
    return factory


def roster_entry(viewer, cam_dest):
    return {"viewer": viewer, "dest": viewer[0] + "-voice",
            "tracks": {"cam": {"dest": cam_dest, "fps": 10,
                               "w": 320, "h": 240}}}


ROSTER = [roster_entry(A, A_CAM), roster_entry(B, B_CAM)]


def main():
    import random
    random.seed(11)

    # ---- 1: direct fan-out, both ways ----------------------------------
    hub = BenchHub()
    a = app_video.MediaEngine(viewer=A)
    b = app_video.MediaEngine(viewer=B)
    a.hub = RelayRoute(hub, b, A_CAM)      # the face reads lazily, at
    b.hub = RelayRoute(hub, a, B_CAM)      # relay time, so wiring order is free
    for eng, dest in ((a, A_CAM), (b, B_CAM)):
        eng.publish_track(vw.KIND_CAM, fps=10, w=320, h=240)
        eng.set_track_dest(vw.KIND_CAM, dest)
        eng.set_room("room-1")
    src_body = body_of(20000, seed=3)       # 3 chunks on the 8111 lane
    a.attach_source(vw.KIND_CAM, lambda: src_body)
    b.attach_source(vw.KIND_CAM, lambda: body_of(2000, seed=9))
    got_b, got_a = [], []
    b.attach_sink(lambda kind, dest, body, ts: got_b.append(body))
    a.attach_sink(lambda kind, dest, body, ts: got_a.append(body))
    a.set_link_factory(bench_factory(a, b, B_CAM, A_CAM))
    b.set_link_factory(bench_factory(b, a, A_CAM, B_CAM))
    a.start()
    b.start()
    a.on_roster("room-1", ROSTER)
    b.on_roster("room-1", ROSTER)

    deadline = time.time() + 3.0
    while (len(got_b) < 3 or len(got_a) < 3) and time.time() < deadline:
        time.sleep(0.05)
    check("b received complete frames over the direct link",
          len(got_b) >= 3, len(got_b))
    check("frames reassemble byte-identical",
          all(g == src_body for g in got_b), len(got_b))
    check("a received b's frames too (both publish)",
          len(got_a) >= 3, len(got_a))
    check("the hub face never carried a frame", hub.pubs == 0, hub.pubs)
    check("no relay pubs on the direct lane",
          a.relay_pubs == 0 and b.relay_pubs == 0)
    check("track_announce carries the live track",
          a.track_announce() == {"cam": {"dest": A_CAM, "fps": 10,
                                         "w": 320, "h": 240}},
          a.track_announce())

    # ---- 2: loss drops frames, not the stream ---------------------------
    a_in = a._in_links[vw.KIND_CAM][B_CAM]
    sent_before = a.frames_out
    got_before = len(got_b)
    a_in.loss = 0.5
    time.sleep(1.0)
    a_in.loss = 0.0
    check("loss lost frames, not the stream",
          len(got_b) > got_before + 1 and a.frames_out > sent_before,
          "b=%d a_out=%d" % (len(got_b) - got_before,
                             a.frames_out - sent_before))

    # ---- 3: relay fallback at the dial cap -------------------------------
    hub2 = BenchHub()
    c = app_video.MediaEngine(viewer="C" * 64)
    d = app_video.MediaEngine(viewer="D" * 64)
    c.hub = RelayRoute(hub2, d, "c-cam-dest")
    d.hub = RelayRoute(hub2, c, "d-cam-dest")
    for eng, dest in ((c, "c-cam-dest"), (d, "d-cam-dest")):
        eng.publish_track(vw.KIND_CAM, fps=10, w=320, h=240)
        eng.set_track_dest(vw.KIND_CAM, dest)
        eng.set_room("room-2")
        eng._dial_retry_s = 0.001
    relay_body = body_of(3000, seed=5)
    c.attach_source(vw.KIND_CAM, lambda: relay_body)
    d.attach_source(vw.KIND_CAM, lambda: body_of(3000, seed=6))
    got_d, got_c = [], []
    d.attach_sink(lambda kind, dest, body, ts: got_d.append(body))
    c.attach_sink(lambda kind, dest, body, ts: got_c.append(body))
    c.set_link_factory(bench_factory(c, d, "d-cam-dest", "c-cam-dest",
                                     fail=True))
    d.set_link_factory(bench_factory(d, c, "c-cam-dest", "d-cam-dest",
                                     fail=True))
    c.start()
    d.start()
    roster2 = [roster_entry("C" * 64, "c-cam-dest"),
               roster_entry("D" * 64, "d-cam-dest")]
    c.on_roster("room-2", roster2)
    d.on_roster("room-2", roster2)

    deadline = time.time() + 6.0
    while (len(got_d) < 2 or len(got_c) < 2) and time.time() < deadline:
        time.sleep(0.05)
    check("relay: d received c's frames via the hub face",
          len(got_d) >= 2, len(got_d))
    check("relay: c received d's frames via the hub face",
          len(got_c) >= 2, len(got_c))
    check("relay bodies reassemble byte-identical",
          all(g == relay_body for g in got_d), len(got_d))
    check("relay engaged after the dial cap",
          c.relay_pubs > 0 and d.relay_pubs > 0,
          (c.relay_pubs, d.relay_pubs))
    check("no direct links formed on the failed lane",
          not c._out_links and not d._out_links)
    check("every relay frame rode the hub face",
          hub2.pubs >= c.relay_pubs + d.relay_pubs,
          (hub2.pubs, c.relay_pubs, d.relay_pubs))
    c.leave()
    d.leave()

    # ---- 4: late ticks downshift the fps ladder ---------------------------
    e = app_video.MediaEngine(viewer="E" * 64)
    e.publish_track(vw.KIND_CAM, fps=10, w=320, h=240)
    e.set_track_dest(vw.KIND_CAM, "e-cam-dest")
    e.set_room("room-3")

    def slow_src():
        time.sleep(0.25)
        return body_of(500, seed=1)
    e.attach_source(vw.KIND_CAM, slow_src)
    e.start()
    time.sleep(2.0)
    check("late ticks downshifted the fps ladder",
          e.fps(vw.KIND_CAM) < 10 and e.late_ticks.get(vw.KIND_CAM, 0) >= 3,
          (e.fps(vw.KIND_CAM), e.late_ticks, e.ladder_drops))
    check("the ladder kept publishing", e.frames_out > 0, e.frames_out)
    e.leave()

    # ---- 5: roster removal tears the per-kind link ------------------------
    check("a holds one direct link before removal",
          list(a._out_links) == [(vw.KIND_CAM, B_CAM)], list(a._out_links))
    the_link = a._out_links[(vw.KIND_CAM, B_CAM)]
    a.on_roster("room-1", [roster_entry(A, A_CAM)])
    check("roster removal tore the link",
          a._out_links == {} and not the_link.alive)
    check("pinned peers cleared",
          a._pinned.get(vw.KIND_CAM, {}) == {}, a._pinned)

    a.leave()
    b.leave()
    check("leave stops the loops",
          a.room_cid is None and b.room_cid is None)

    # ---- 7 (M3): a muted track stops sending but stays announced ---------
    f = app_video.MediaEngine(viewer="F" * 64)
    g = app_video.MediaEngine(viewer="G" * 64)
    for eng, dest in ((f, "f-cam-dest"), (g, "g-cam-dest")):
        eng.publish_track(vw.KIND_CAM, fps=15, w=320, h=240)
        eng.set_track_dest(vw.KIND_CAM, dest)
        eng.set_room("room-4")
    f_calls = []
    f.attach_source(vw.KIND_CAM,
                    lambda: (f_calls.append(1), body_of(500, seed=8))[1])
    g.attach_source(vw.KIND_CAM, lambda: body_of(500, seed=9))
    got_f = []
    f.attach_sink(lambda kind, dest, body, ts: got_f.append(body))
    f.set_link_factory(bench_factory(f, g, "g-cam-dest", "f-cam-dest"))
    g.set_link_factory(bench_factory(g, f, "f-cam-dest", "g-cam-dest"))
    f.start()
    g.start()
    roster4 = [roster_entry("F" * 64, "f-cam-dest"),
               roster_entry("G" * 64, "g-cam-dest")]
    f.on_roster("room-4", roster4)
    g.on_roster("room-4", roster4)
    deadline = time.time() + 3.0
    while len(got_f) < 3 and time.time() < deadline:
        time.sleep(0.05)
    check("frames flowed before the mute", len(got_f) >= 3, len(got_f))
    check("set_track_paused refuses an unknown kind",
          f.set_track_paused(vw.KIND_SCR, True) is False
          and vw.KIND_SCR not in f._tracks)
    check("the mute engages",
          f.set_track_paused(vw.KIND_CAM, True) is True
          and f.track_paused(vw.KIND_CAM))
    time.sleep(0.2)     # let an in-flight tick land before measuring
    paused_at = (len(f_calls), f.frames_out)
    time.sleep(0.6)
    check("a muted track polls and sends nothing",
          (len(f_calls), f.frames_out) == paused_at,
          (len(f_calls) - paused_at[0], f.frames_out - paused_at[1]))
    check("the muted track stays announced",
          (f.track_announce() or {}).get("cam", {}).get("dest")
          == "f-cam-dest", f.track_announce())
    f.set_track_paused(vw.KIND_CAM, False)
    check("the unmute clears the flag", not f.track_paused(vw.KIND_CAM))
    deadline = time.time() + 2.0
    while f.frames_out <= paused_at[1] and time.time() < deadline:
        time.sleep(0.05)
    check("frames flowed again after the unmute",
          f.frames_out > paused_at[1],
          (f.frames_out, paused_at[1]))
    f.leave()
    g.leave()

    # ---- 8 (M3): stop then republish keeps the track destination ---------
    check("the stop kept the track destination",
          f.track_dest(vw.KIND_CAM) == "f-cam-dest",
          f.track_dest(vw.KIND_CAM))
    f.stop_track(vw.KIND_CAM)
    check("a stopped track keeps its dest, drops its announce",
          f.track_dest(vw.KIND_CAM) == "f-cam-dest"
          and f.track_announce() is None,
          (f.track_dest(vw.KIND_CAM), f.track_announce()))
    f.publish_track(vw.KIND_CAM, fps=10, w=320, h=240)
    check("the republished track is dialable again",
          (f.track_announce() or {}).get("cam", {}).get("dest")
          == "f-cam-dest", f.track_announce())

    # ---- 9 (M4): the fps floor trades to the quality/resolution ladder
    class LadderSource(object):
        def __init__(self):
            self.level = 0
            self.runs = 0

        def __call__(self):
            time.sleep(1.5)
            self.runs += 1
            return body_of(500, seed=1)

        def adapt_down(self):
            self.level += 1

    rung_src = LadderSource()
    h = app_video.MediaEngine(viewer="H" * 64)
    h.publish_track(vw.KIND_CAM, fps=app_video.MIN_FPS, w=320, h=240)
    h.set_track_dest(vw.KIND_CAM, "h-cam-dest")
    h.set_room("room-9")
    h.attach_source(vw.KIND_CAM, rung_src)
    h.start()
    time.sleep(6.0)
    check("a source with adapt_down hit the rung ladder",
          h.fps(vw.KIND_CAM) == app_video.MIN_FPS
          and rung_src.level >= 1
          and h.ladder_rungs.get(vw.KIND_CAM, 0) >= 1,
          (h.fps(vw.KIND_CAM), rung_src.level, h.ladder_rungs))
    check("the rung ladder kept publishing",
          h.frames_out > 0, h.frames_out)
    h.leave()

    # a source WITHOUT adapt_down degrades to the fps floor silently
    i = app_video.MediaEngine(viewer="I" * 64)
    i.publish_track(vw.KIND_CAM, fps=app_video.MIN_FPS, w=320, h=240)
    i.set_track_dest(vw.KIND_CAM, "i-cam-dest")
    i.set_room("room-9")

    def floor_src():
        time.sleep(1.5)
        return body_of(500, seed=1)
    i.attach_source(vw.KIND_CAM, floor_src)
    i.start()
    time.sleep(6.0)
    check("a plain source holds the fps floor without crashing",
          i.fps(vw.KIND_CAM) == app_video.MIN_FPS and i.frames_out > 0,
          (i.fps(vw.KIND_CAM), i.frames_out))
    i.leave()

    # ---- 10 (UI audit): the viewer stops/resumes one peer's stream ----
    j = app_video.MediaEngine(viewer="J" * 64)
    k_eng = app_video.MediaEngine(viewer="K" * 64)
    for eng, dest in ((j, "j-cam-dest"), (k_eng, "k-cam-dest")):
        eng.publish_track(vw.KIND_CAM, fps=10, w=320, h=240)
        eng.set_track_dest(vw.KIND_CAM, dest)
        eng.set_room("room-10")
    j.set_link_factory(bench_factory(j, k_eng, "k-cam-dest", "j-cam-dest"))
    j.start()
    k_eng.start()
    j.on_roster("room-10", [roster_entry("K" * 64, "k-cam-dest")])
    deadline = time.time() + 2.0
    while (vw.KIND_CAM, "k-cam-dest") not in j._out_links \
            and time.time() < deadline:
        time.sleep(0.05)
    live_link = j._out_links.get((vw.KIND_CAM, "k-cam-dest"))
    check("the dialer linked the peer before the stop",
          live_link is not None, list(j._out_links))

    check("deny tears the link and marks it denied",
          j.deny_dest("k-cam-dest") == vw.KIND_CAM
          and (vw.KIND_CAM, "k-cam-dest") not in j._out_links
          and not live_link.alive and j.denied("k-cam-dest"),
          (j.denied("k-cam-dest"), list(j._out_links)))
    j.on_roster("room-10", [roster_entry("K" * 64, "k-cam-dest")])
    time.sleep(0.3)
    check("roster syncs never re-dial a denied stream",
          (vw.KIND_CAM, "k-cam-dest") not in j._out_links
          and j.denied("k-cam-dest"), list(j._out_links))

    check("deny of an unknown dest refuses", j.deny_dest("nope") is None)
    check("allow of an un-denied dest refuses",
          j.allow_dest("nope") is False)

    check("allow clears the deny and queues the re-dial",
          j.allow_dest("k-cam-dest") is True
          and not j.denied("k-cam-dest")
          and (vw.KIND_CAM, "k-cam-dest") in j._dial_q,
          (j.denied("k-cam-dest"), list(j._dial_q)))
    deadline = time.time() + 2.0
    while (vw.KIND_CAM, "k-cam-dest") not in j._out_links \
            and time.time() < deadline:
        time.sleep(0.05)
    check("frames flow again after the resume",
          j._out_links[(vw.KIND_CAM, "k-cam-dest")].alive,
          list(j._out_links))

    j.leave()
    k_eng.leave()
    check("leave clears the deny set", j._deny == set(), j._deny)

    print("RESULT: %d pass, %d fail" % (len(PASS), len(FAIL)))
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
