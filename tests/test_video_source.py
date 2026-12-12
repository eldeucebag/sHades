"""Video capture source bench (plan_videochat.md M2 part 1): the
ScreenSource poll loop with injected grabbers -- no display, no mss.

  - a change emits encoded jpeg; an identical frame is SKIPPED (None)
    and counted (the static-screen cost receipt);
  - downscale: a 1920x1080 grab fits the 960x600 preset, aspect kept;
    a small grab is never upscaled;
  - a failed grab is a skipped tick, never a crash;
  - reset() forces the next emit;
  - mss's availability helper answers without importing the wheel into
    the battery (the client CI lane does not install mss).
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from PIL import Image          # noqa: E402
import video_source as vs     # noqa: E402

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("PASS  " if cond else "FAIL  ") + name +
          ("" if cond else "  | " + str(extra)))


def frame(w, h, seed=0):
    img = Image.new("RGB", (w, h), (seed % 256, 90, 160))
    return img


def main():
    # ---- emit / skip ----------------------------------------------------
    state = {"img": frame(320, 240, 1), "fail": False}
    src = vs.ScreenSource(grab=lambda: None if state["fail"]
                          else state["img"])
    first = src.poll()
    check("the first poll emits encoded jpeg", first is not None
          and first[:2] == b"\xff\xd8", first[:2] if first else None)
    check("an identical frame is skipped", src.poll() is None)
    check("the skip counter moved", src.skipped == 1 and src.captured == 1,
          (src.skipped, src.captured))
    state["img"] = frame(320, 240, 2)
    body = src.poll()
    check("a changed frame emits again", body is not None)
    check("captured counts two", src.captured == 2, src.captured)

    # ---- a failed grab is a skipped tick ---------------------------------
    state["fail"] = True
    check("a failed grab returns None, no crash", src.poll() is None)
    state["fail"] = False
    state["img"] = frame(320, 240, 3)   # content changed while "offline"
    check("the stream recovers after the failure", src.poll() is not None)

    # ---- downscale -------------------------------------------------------
    big = vs.downscale(frame(1920, 1080))
    check("1080p fits the 960x600 preset", big.size == (960, 540), big.size)
    wide = vs.downscale(frame(2000, 500))
    check("aspect preserved (wide)", wide.size == (960, 240), wide.size)
    small = vs.downscale(frame(320, 240))
    check("small frames are never upscaled", small.size == (320, 240),
          small.size)

    # ---- reset forces an emit --------------------------------------------
    src.reset()
    check("reset forces the next emit even if identical",
          src.poll() is not None)

    # ---- availability helper (no wheel import here) -----------------------
    check("mss_available() answers a bool",
          isinstance(vs.mss_available(), bool))

    print("RESULT: %d pass, %d fail" % (len(PASS), len(FAIL)))
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
