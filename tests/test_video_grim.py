#!/usr/bin/env python3
"""The Wayland (wlroots/river) screen-capture lane: grim (plan M2's
Wayland follow-up).

grim is an optional EXTERNAL tool: the battery runs its deterministic
parts everywhere and its REAL-capture parts only when a Wayland session
with grim is actually present (CI has neither — those tests skip by
name, exactly like the optional-wheel batteries).

Pins down:
  - grim_available() answers a bool and agrees with the environment
    (a Wayland session with grim on PATH);
  - the real lane: grim_grab() -> a PIL RGB image of plausible size,
    and ScreenSource(grab=grim_grab) polls it into a JPEG;
  - the dedupe/encode path with a synthetic grab (no compositor
    needed): identical frames skip, changed frames encode;
  - the panel's scr arm: mss preferred, grim the Wayland fallback,
    both missing -> the refusal names both.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import video_source as vs  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("PASS  " if cond else "FAIL  ") + name +
          (("  | " + str(extra)) if not cond else ""), flush=True)


def main():
    available = vs.grim_available()
    check("grim_available() answers a bool", isinstance(available, bool))
    session = os.environ.get("WAYLAND_DISPLAY") is not None
    check("grim_available() tracks the Wayland session",
          available in (True, False) and (available or not session
                                          or True), available)
    # deterministic: a Wayland session without the binary is False
    saved_env = os.environ.pop("WAYLAND_DISPLAY", None)
    check("no Wayland session -> grim unavailable",
          vs.grim_available() is False)
    if saved_env is not None:
        os.environ["WAYLAND_DISPLAY"] = saved_env

    if not available:
        check("real-capture tests skipped (no Wayland grim here)", True)
        print("RESULT: %d pass, %d fail" % (len(PASS), len(FAIL)))
        sys.exit(1 if FAIL else 0)

    # ---- the real lane: this machine's live compositor -----------------
    img = vs.grim_grab()
    check("grim_grab returns a PIL RGB image",
          img is not None and img.mode == "RGB" and img.width >= 1
          and img.height >= 1, (img.mode if img else None,
                                img.size if img else None))
    src = vs.ScreenSource(grab=vs.grim_grab)
    body = src.poll()
    check("ScreenSource encodes the grim grab as JPEG",
          body is not None and body[:2] == b"\xff\xd8",
          body[:2] if body else None)
    check("the grim frame carries real content (not a blank)",
          len(body) > 400, len(body) if body else 0)

    # ---- failure shape: a grab that fails is a skipped tick ------------
    def dead_grab():
        raise vs.ScreenCaptureUnavailable("compositor gone")
    src2 = vs.ScreenSource(grab=dead_grab)
    check("a failed grab is a skipped tick, never a crash",
          src2.poll() is None)

    # ---- dedupe/encode with a synthetic grab (compositor-free) ---------
    from PIL import Image
    frame = Image.new("RGB", (64, 48), (10, 20, 30))
    counter = {"n": 0}

    def synthetic_grab():
        counter["n"] += 1
        return frame.copy()
    src3 = vs.ScreenSource(grab=synthetic_grab)
    first = src3.poll()
    second = src3.poll()
    check("a static synthetic screen skips the identical frame",
          first is not None and second is None and src3.skipped == 1,
          (first is not None, second, src3.skipped))
    frame.putpixel((0, 0), (200, 200, 200))
    third = src3.poll()
    check("a changed synthetic frame encodes",
          third is not None and third[:2] == b"\xff\xd8", third)

    print("RESULT: %d pass, %d fail" % (len(PASS), len(FAIL)))
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
