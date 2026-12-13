"""Video transport bench (plan_videochat.md M2 part 2): the RNS track
destinations without a mesh — destination derivation, the factory
contract, and graceful undialable dials.

  - VideoTracks opens one IN destination per aspect (shades/vcam,
    shades/vscr) and hands their hashes to the engine as track dests;
  - track_hash_of_identity derives the SAME hash a remote peer's
    listener computes (the key inbound links are filed under);
  - the engine's link factory is the transport's dial (the (kind, dest)
    contract);
  - a dial to a never-announced destination returns None inside the
    wait budget (relay fallback territory, no crash, no hang).
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import RNS                    # noqa: E402
import app_video             # noqa: E402
import client_video as cvt   # noqa: E402
import video_wire as vw      # noqa: E402

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("PASS  " if cond else "FAIL  ") + name +
          ("" if cond else "  | " + str(extra)))


def main():
    # IN-destination registration needs a live Reticulum owner; a bare
    # headless instance (no interfaces) provides it, like the probe.
    import tempfile
    RNS.Reticulum(configdir=tempfile.mkdtemp(prefix="shades_vt_"),
                  loglevel=1)
    ident = RNS.Identity()
    engine = app_video.MediaEngine(viewer="A" * 64)
    tracks = cvt.VideoTracks(ident, engine, wait_secs=1.5)

    check("one IN destination per aspect",
          set(tracks.dests) == {vw.KIND_CAM, vw.KIND_SCR},
          set(tracks.dests))
    cam_hex = RNS.hexrep(tracks.dests[vw.KIND_CAM].hash, delimit=False)
    scr_hex = RNS.hexrep(tracks.dests[vw.KIND_SCR].hash, delimit=False)
    check("the engine holds the cam track dest",
          engine.track_dest(vw.KIND_CAM) == cam_hex,
          engine.track_dest(vw.KIND_CAM))
    check("the engine holds the scr track dest",
          engine.track_dest(vw.KIND_SCR) == scr_hex,
          engine.track_dest(vw.KIND_SCR))
    check("vcam and vscr hashes differ", cam_hex != scr_hex)

    # the derivation a remote listener uses must match
    other = RNS.Identity()
    derived = cvt.VideoTracks.track_hash_of_identity(other, vw.KIND_CAM)
    manual = RNS.hexrep(
        RNS.Destination(other, RNS.Destination.OUT,
                        RNS.Destination.SINGLE, "shades", "vcam").hash,
        delimit=False)
    check("remote cam-dest derivation matches the listener's",
          derived == manual, (derived[:12], manual[:12]))

    # the engine's factory IS the transport dial, (kind, dest) contract
    check("the engine's link factory is the transport dial",
          engine._link_factory == tracks.dial)

    # an undialable dial returns None inside the budget (relay territory)
    ghost = "e" * 64
    t0 = time.time()
    link = tracks.dial(vw.KIND_CAM, ghost)
    dt = time.time() - t0
    check("a dial to a never-announced dest returns None",
          link is None, link)
    check("the dial respected the wait budget",
          1.0 <= dt <= 6.0, round(dt, 2))
    check("a bad dest hex returns None immediately",
          tracks.dial(vw.KIND_CAM, "zzz") is None)

    tracks.close_listeners()
    check("close_listeners tears the destinations down",
          not tracks.dests)

    print("RESULT: %d pass, %d fail" % (len(PASS), len(FAIL)))
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
