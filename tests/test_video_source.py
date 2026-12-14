"""Video capture source bench (plan_videochat.md M2 part 1 + M3): the
ScreenSource and CameraSource poll loops with injected grabbers -- no
display, no mss, no OpenCV (a fake cv2 module exercises the camera
grabber's open/reuse/backoff/close path).

  - a change emits encoded jpeg; an identical frame is SKIPPED (None)
    and counted (the static-screen cost receipt);
  - downscale: a 1920x1080 grab fits the 960x600 preset, aspect kept;
    a small grab is never upscaled; custom bounds are honored;
  - a failed grab is a skipped tick, never a crash;
  - reset() forces the next emit;
  - availability helpers answer without importing the wheels into the
    battery (the client CI lane does not install mss or opencv);
  - M3 camera: the 320x240 q65 preset, the own-grabber lifecycle, and
    the reopen backoff (a dead device never hot-loops).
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

    # ---- M3: the camera source (injected grab, no cv2) --------------------
    cam_state = {"img": frame(640, 480, 5)}
    cam = vs.CameraSource(grab=lambda: cam_state["img"])
    first = cam.poll()
    check("the camera emits encoded jpeg", first is not None
          and first[:2] == b"\xff\xd8", first[:2] if first else None)
    import io as _io
    dec = Image.open(_io.BytesIO(first))
    check("the camera downscales to its preset",
          dec.size == (vs.CAM_MAX_W, vs.CAM_MAX_H), dec.size)
    check("an identical camera frame is skipped", cam.poll() is None)
    cam_state["img"] = frame(320, 240, 6)
    body = cam.poll()
    dec = Image.open(_io.BytesIO(body))
    check("a changed camera frame emits at its captured size",
          body is not None and dec.size == (320, 240), dec.size)
    check("a small camera frame is never upscaled",
          dec.size == (320, 240), dec.size)
    cam_state["img"] = None
    check("a None camera grab is a skipped tick", cam.poll() is None)
    check("the stream recovers after the failed grab",
          (cam_state.__setitem__("img", frame(320, 240, 7)),
           cam.poll() is not None)[1])

    # ---- M3: ScreenSource honors custom bounds ----------------------------
    bounded = vs.ScreenSource(grab=lambda: frame(1280, 720, 8),
                              max_w=320, max_h=240)
    bdec = Image.open(_io.BytesIO(bounded.poll()))
    check("ScreenSource honors custom max bounds", bdec.size == (320, 180),
          bdec.size)

    # ---- M3: the OpenCV grabber (fake cv2 module) --------------------------
    check("cam_available() answers a bool",
          isinstance(vs.cam_available(), bool))
    import sys
    import types

    import time as _time

    def fake_cv2_block(label, script, checks):
        calls = {"opened": 0, "released": 0, "reads": list(script)}

        class FakeCap(object):
            def isOpened(self):
                return True

            def read(self):
                outcome = (calls["reads"].pop(0) if calls["reads"]
                           else "ok")
                return (True, "bgr-frame") if outcome == "ok" \
                    else (False, None)

            def release(self):
                calls["released"] += 1

        fake = types.ModuleType("cv2")

        def fake_capture(index):
            calls["opened"] += 1
            return FakeCap()

        # a numpy-shaped stand-in WITHOUT numpy: bytes subclass carries
        # the buffer protocol (Pillow 12's fromarray hands the object to
        # the decoder directly) plus the array interface (shape/mode)
        class FakeArr(bytes):
            @property
            def __array_interface__(self):
                return {"version": 3, "shape": (4, 4, 3),
                        "typestr": "|u1", "data": bytes(self)}

        fake.VideoCapture = fake_capture
        fake.COLOR_BGR2RGB = 0
        fake.cvtColor = lambda fr, code: FakeArr(range(48))
        sys.modules["cv2"] = fake
        try:
            checks(calls)
        finally:
            sys.modules.pop("cv2", None)
        return calls

    def grab_checks(calls):
        check("cam_available() sees the injected cv2",
              vs.cam_available() is True)
        grabber = vs._Cv2Grabber(0, retry_s=0.05)
        img = grabber.grab()
        check("the grabber opens lazily and converts to PIL",
              img is not None and img.size == (4, 4),
              img.size if img is not None else None)
        check("one capture is reused across grabs",
              grabber.grab() is not None and calls["opened"] == 1,
              calls["opened"])
        calls["reads"].insert(0, "fail")
        check("a dead read releases the capture",
              grabber.grab() is None and calls["released"] == 1,
              calls["released"])
        check("the backoff blocks the immediate retry",
              grabber.grab() is None and calls["opened"] == 1,
              calls["opened"])
        _time.sleep(0.07)
        check("after the backoff the capture reopens",
              grabber.grab() is not None and calls["opened"] == 2,
              calls["opened"])
        grabber.close()
        check("close released the device", calls["released"] == 2,
              calls["released"])

    fake_cv2_block("grabber", ["ok", "ok"], grab_checks)

    def owned_checks(calls):
        owned = vs.CameraSource(0)
        body = owned.poll()
        check("CameraSource polls through its own grabber",
              body is not None and body[:2] == b"\xff\xd8",
              body[:2] if body else None)
        owned.close()
        check("CameraSource.close released the device",
              calls["released"] >= 1, calls["released"])

    fake_cv2_block("owned", ["ok"], owned_checks)

    print("RESULT: %d pass, %d fail" % (len(PASS), len(FAIL)))
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
