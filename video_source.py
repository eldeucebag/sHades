"""Desktop screen capture for the screen-share track (plan_videochat.md
M2). Kivy-free; the Kivy mixin (later M2) polls poll() on a worker and
hands frames to the MediaEngine's source contract.

mss is an OPTIONAL runtime import, resolved inside the method that uses
it -- the client CI lane installs only the listed dependencies, and the
import-cleanliness law says a missing wheel HIDES Share Screen instead
of crashing the app import. The grabber is injectable, so the battery
drives the downscale/skip/encode logic with synthetic PIL frames and no
display at all.

The plan's presets live here: capture is downscaled to <= 960x600 and
encoded at q50; a frame identical to the previous one (hash) returns
None so a static screen costs nothing but the grab.
"""

import hashlib
import io

from PIL import Image

MAX_W = 960
MAX_H = 600
QUALITY = 50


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


class ScreenSource(object):
    """One screen-share track's capture loop body.

    grab     injected callable -> PIL Image (real lane: mss_grab)
    quality  JPEG quality preset (the ladder's quality knob)
    """

    def __init__(self, grab=None, quality=QUALITY):
        self.grab = grab if grab is not None else mss_grab
        self.quality = quality
        self._last_hash = None
        self.skipped = 0       # identical-frame skips (the receipt)
        self.captured = 0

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
            img = downscale(img)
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
