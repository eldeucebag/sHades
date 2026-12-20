"""Desktop capture sources for the video tracks (plan_videochat.md):
the screen-share grabber (M2) and the camera grabber (M3). Kivy-free;
the Kivy mixin polls poll() on the engine's pacer thread and hands
frames to the MediaEngine's source contract.

mss and OpenCV are OPTIONAL runtime imports, resolved inside the method
that uses them -- the client CI lane installs only the listed
dependencies, and the import-cleanliness law says a missing wheel HIDES
its control instead of crashing the app import. The grabber is
injectable, so the battery drives the downscale/skip/encode logic with
synthetic PIL frames and no display at all (the camera grabber is
exercised through a fake cv2 module).

The plan's presets live here: screen capture downscales to <= 960x600
at q50; camera to <= 320x240 at q65 (the measured rows of section 3).
A frame identical to the previous one (hash) returns None so a static
screen costs nothing but the grab. A dead capture is a skipped tick,
never a crash: the stream degrades, the app does not.
"""

import hashlib
import io
import os
import shutil
import subprocess
import time

from PIL import Image

MAX_W = 960
MAX_H = 600
QUALITY = 50

CAM_MAX_W = 320
CAM_MAX_H = 240
CAM_QUALITY = 65
CAM_RETRY_S = 1.0     # reopen backoff after a dead capture (no hot loop)


class ScreenCaptureUnavailable(Exception):
    """No usable capture path (mss missing, no display). The client
    presents listen-only / hides the control instead of half-wiring."""


def mss_available():
    try:
        import mss  # noqa: F401
        return True
    except Exception:
        return False


def mss_grab(monitor_index=1):
    """One full-screen grab as a PIL Image (RGB), or raise
    ScreenCaptureUnavailable. monitor_index 1 = the primary monitor in
    mss's numbering."""
    try:
        import mss
        from PIL import Image
    except Exception as e:
        raise ScreenCaptureUnavailable("capture deps missing: %r" % e)
    try:
        with mss.mss() as sct:
            mon = sct.monitors[monitor_index]
            shot = sct.grab(mon)
            return Image.frombytes("RGB", shot.size, shot.rgb)
    except Exception as e:
        raise ScreenCaptureUnavailable("grab failed: %r" % e)


def grim_available():
    """wlroots-family Wayland screen capture via the grim tool (river,
    sway, hyprland...). Optional EXTERNAL tool, resolved at call time:
    no Wayland session or no grim binary -> False (the client hides the
    control with a named refusal; the import-cleanliness law)."""
    if os.environ.get("WAYLAND_DISPLAY") is None:
        return False
    return shutil.which("grim") is not None


def grim_grab(monitor_index=1):
    """One full-screen grab via grim (all outputs composited) as a PIL
    Image (RGB), or raise ScreenCaptureUnavailable. monitor_index is
    accepted for grab-signature compatibility and ignored: grim without
    -o composites every output. Measured ~0.2 s/frame on river — the
    engine's fps ladder trades to its floor, which is exactly the
    contract slow sources already satisfy."""
    try:
        raw = subprocess.run(["grim", "-"], capture_output=True,
                             timeout=5)
    except Exception as e:
        raise ScreenCaptureUnavailable("grim failed: %r" % e)
    if raw.returncode != 0 or not raw.stdout:
        raise ScreenCaptureUnavailable(
            "grim capture failed: %s"
            % raw.stderr.decode("utf-8", "replace")[:120])
    try:
        return Image.open(io.BytesIO(raw.stdout)).convert("RGB")
    except Exception as e:
        raise ScreenCaptureUnavailable("grim frame undecodable: %r" % e)


def downscale(img, max_w=MAX_W, max_h=MAX_H):
    """Fit within (max_w, max_h), preserving aspect; never upscale."""
    w, h = img.size
    if w <= max_w and h <= max_h:
        return img
    scale = min(max_w / w, max_h / h)
    return img.resize((max(1, int(w * scale)), max(1, int(h * scale))),
                      Image.BILINEAR)


def encode_jpeg(img, quality=QUALITY):
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=quality)
    return buf.getvalue()


LADDER_QUALITY_FLOOR = 30
LADDER_MIN_DIM = 120    # never encode below ~240p-class for a 320 source


class ScreenSource(object):
    """One screen-share track's capture loop body.

    grab     injected callable -> PIL Image (real lane: mss_grab)
    quality  JPEG quality preset (the ladder's quality knob)
    max_w/h  the downscale ceiling (CameraSource overrides both)

    The adaptive ladder (plan_videochat.md M4): when the engine's fps
    ladder reaches its floor and ticks stay late, adapt_down() trades
    resolution and quality instead of fps. Levels run from the
    constructor bounds down to roughly half size / the quality floor;
    idempotent at the bottom. `level` is the receipt.
    """

    def __init__(self, grab=None, quality=QUALITY, max_w=MAX_W,
                 max_h=MAX_H):
        self.grab = grab if grab is not None else mss_grab
        self.quality = quality
        self.max_w = max_w
        self.max_h = max_h
        self._base = (max_w, max_h, quality)
        self.level = 0
        self._last_hash = None
        self.skipped = 0       # identical-frame skips (the receipt)
        self.captured = 0

    def adapt_down(self):
        """One rung down the quality/resolution ladder. Called by the
        engine at its fps floor (late ticks continue); safe to call
        repeatedly (clamps at the floor). Never raises."""
        try:
            base_w, base_h, base_q = self._base
            level = min(self.level + 1, 2)
            frac = (1.0, 0.75, 0.55)[level]
            self.level = level
            self.max_w = max(LADDER_MIN_DIM, int(base_w * frac))
            self.max_h = max(LADDER_MIN_DIM, int(base_h * frac))
            self.quality = max(LADDER_QUALITY_FLOOR, base_q - 10 * level)
            self._last_hash = None  # a resize is a content change
        except Exception:
            pass
        return self.level

    def poll(self):
        """One tick -> encoded jpeg bytes, or None (nothing changed, or
        the capture failed -- a failed grab is a skipped tick, never a
        crash: the stream degrades, the app does not)."""
        try:
            img = self.grab()
        except Exception:
            return None
        if img is None:
            return None
        try:
            img = downscale(img, self.max_w, self.max_h)
            digest = hashlib.sha256(img.tobytes()).digest()
            if digest == self._last_hash:
                self.skipped += 1
                return None
            self._last_hash = digest
            body = encode_jpeg(img, self.quality)
            self.captured += 1
            return body
        except Exception:
            return None

    def reset(self):
        """Force the next poll to emit even if identical (start of a new
        share session)."""
        self._last_hash = None


def cam_available():
    """Whether the OpenCV wheel is importable (the camera control's
    gate; answers without importing it into the caller's namespace)."""
    try:
        import cv2  # noqa: F401
        return True
    except Exception:
        return False


class _Cv2Grabber(object):
    """The real camera grabber: one OpenCV capture, opened lazily on
    the engine's pacer thread, reused across polls, released with a
    reopen backoff when the device dies -- a dead camera retries at
    most once per CAM_RETRY_S, never a hot open loop."""

    def __init__(self, index=0, retry_s=CAM_RETRY_S):
        self.index = index
        self.retry_s = retry_s
        self.cap = None
        self._retry_at = 0.0
        self.opens = 0         # receipt: how many device opens happened

    def grab(self):
        """One frame as a PIL Image (RGB), or None (not open yet, the
        device failed, or the reopen backoff is holding)."""
        now = time.time()
        if self.cap is None:
            if now < self._retry_at:
                return None
            if not self._open():
                self._retry_at = now + self.retry_s
                return None
        img = self._read()
        if img is None:
            self.close()
            self._retry_at = now + self.retry_s
        return img

    def _open(self):
        try:
            import cv2
            self.cap = cv2.VideoCapture(self.index)
        except Exception:
            self.cap = None
            return False
        self.opens += 1
        try:
            ok = bool(self.cap.isOpened())
        except Exception:
            ok = False
        if not ok:
            self.close()
        return ok

    def _read(self):
        if self.cap is None:
            return None
        try:
            import cv2
            ok, frame = self.cap.read()
            if not ok or frame is None:
                return None
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            return Image.fromarray(rgb)
        except Exception:
            return None

    def close(self):
        cap, self.cap = self.cap, None
        if cap is not None:
            try:
                cap.release()
            except Exception:
                pass


def yuv420_to_rgb(width, height, y_plane, u_plane, v_plane,
                  y_stride=None, u_stride=None, v_stride=None,
                  u_pixstride=1, v_pixstride=1):
    """One CameraX YUV_420_888 frame -> RGB bytes (w*h*3, row-major).

    Pure Python: the p4a lane has no numpy. Handles the strides
    CameraX actually hands out (row strides >= width, pixel strides 1
    or 2 — semi-planar and planar both). 4:2:0: one U/V sample per 2x2
    block, BT.601 limited-range (the camera's default).

    Correctness lives in tests/test_video_android.py; the on-device
    COST is a plan_android_video.md open item.
    """
    w = int(width)
    h = int(height)
    if w <= 0 or h <= 0:
        return None
    ys = w if y_stride is None else int(y_stride)
    us = (w // 2) if u_stride is None else int(u_stride)
    vs = (w // 2) if v_stride is None else int(v_stride)
    out = bytearray(w * h * 3)
    for row in range(h):
        yrow = row * ys
        crow = (row // 2)  # the chroma row this luma row shares
        urow = crow * us
        vrow = crow * vs
        orow = row * w * 3
        for col in range(w):
            yv = y_plane[yrow + col] - 16
            cidx = urow + (col // 2) * u_pixstride
            cb = u_plane[cidx] - 128
            cidx2 = vrow + (col // 2) * v_pixstride
            cr = v_plane[cidx2] - 128
            # BT.601 limited range, the >>8 integer form (libyuv-style,
            # rounded): 298/256 = 1.164, 409/256 = 1.598, 516/256 =
            # 2.016. Pure red (81, 90, 240) -> (255, 0, 0) exactly.
            o = orow + col * 3
            out[o] = _clamp8((298 * yv + 409 * cr + 128) >> 8)
            out[o + 1] = _clamp8((298 * yv - 100 * cb - 208 * cr
                                  + 128) >> 8)
            out[o + 2] = _clamp8((298 * yv + 516 * cb + 128) >> 8)
    return bytes(out)


def _clamp8(v):
    return 0 if v < 0 else (255 if v > 255 else v)


class CameraSource(ScreenSource):
    """One camera track's capture loop body (plan_videochat.md M3).

    OpenCV is an OPTIONAL runtime import: cam_available() gates the
    control, a missing wheel is a named refusal in the panel, and a
    failing device is skipped ticks with a reopen backoff. Presets
    follow the plan's measured camera row: <= 320x240, q65.
    """

    def __init__(self, index=0, grab=None, quality=CAM_QUALITY,
                 max_w=CAM_MAX_W, max_h=CAM_MAX_H):
        self._grabber = None
        if grab is None:
            self._grabber = _Cv2Grabber(index)
            grab = self._grabber.grab
        ScreenSource.__init__(self, grab=grab, quality=quality,
                              max_w=max_w, max_h=max_h)

    def close(self):
        """Release the device (track stop, voice leave, app stop)."""
        if self._grabber is not None:
            self._grabber.close()
