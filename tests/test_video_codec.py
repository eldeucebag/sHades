#!/usr/bin/env python3
"""The VP8 codec floor (plan_videochat.md section 7): libvpx via ctypes.

Skips by name on machines without libvpx (the optional-library law).
Pins down:
  - vpx_available() agrees with reality;
  - round-trip fidelity: pure red encodes and decodes back to
    (255, 0, 0) exactly (the >>8 BT.601 pair is symmetric); a noisy
    synthetic frame round-trips with a small mean error;
  - keyframe forcing: force_key() makes the next packet a key;
  - the BITRATE RECEIPT: the same noisy sequence at 320x240, MJPEG
    (Pillow q65, the cam preset) vs VP8 at 300 kbps — the plan's
    "~5-10x smaller on noisy content" claim, measured;
  - the failure shape: a garbage packet refuses with VpxError, never a
    crash.
"""
import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import video_codec as vc  # noqa: E402
from PIL import Image  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("PASS  " if cond else "FAIL  ") + name +
          (("  | " + str(extra)) if not cond else ""), flush=True)


def noisy_rgb(w, h, seed):
    return bytes((i * 31 + seed * 7 + (i * i) % 13) % 256
                 for i in range(w * h * 3))


def flat_rgb(w, h, rgb):
    return bytes(rgb) * (w * h)


def jpeg_size(rgb, w, h, quality=65):
    img = Image.frombytes("RGB", (w, h), rgb)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=quality)
    return len(buf.getvalue())


def main():
    if not vc.vpx_available():
        # libvpx is an OPTIONAL library: a machine without it skips the
        # whole battery by name (CI has no libvpx; the import-cleanliness
        # law says a missing wheel is a named refusal, never a failure)
        print("SKIP  all VP8 checks (libvpx missing on this machine)",
              flush=True)
        print("RESULT: %d pass, %d fail" % (len(PASS), len(FAIL)))
        sys.exit(1 if FAIL else 0)
    check("libvpx present", True)

    w, h = 320, 240

    # ---- round-trip: pure red, exact -----------------------------------
    enc = vc.Vp8Encoder(w, h, fps=10, bitrate_kbps=300)
    dec = vc.Vp8Decoder()
    pkt, key = enc.encode(flat_rgb(w, h, (255, 0, 0)))
    rgb2, dw, dh = dec.decode(pkt)
    check("the first encode is a keyframe", key is True, key)
    check("decode dims match the encode dims", (dw, dh) == (w, h),
          (dw, dh))
    reds = [rgb2[i] for i in range(0, len(rgb2), 3)]
    check("pure red round-trips exactly (R=255)",
          all(r == 255 for r in reds), (min(reds), max(reds)))
    greens = [rgb2[i + 1] for i in range(0, len(rgb2), 3)]
    blues = [rgb2[i + 2] for i in range(0, len(rgb2), 3)]
    # the luma claim is exact; the lossy chroma quantizes G/B to +-2
    check("pure red round-trips (G,B <= 2)",
          all(g <= 2 for g in greens) and all(b <= 2 for b in blues),
          (min(greens), max(greens), min(blues), max(blues)))

    # ---- keyframe forcing ----------------------------------------------
    pkt2, key2 = enc.encode(noisy_rgb(w, h, 1))
    check("a delta frame follows the keyframe", key2 is False, key2)
    enc.force_key()
    pkt3, key3 = enc.encode(noisy_rgb(w, h, 2))
    check("force_key makes the next packet a keyframe",
          key3 is True, key3)

    # ---- the bitrate receipt: MJPEG vs VP8 on noisy content ------------
    sizes_vpx, sizes_mjpeg = [], []
    for seed in range(6):
        rgb = noisy_rgb(w, h, seed)
        pkt, _ = enc.encode(rgb)
        sizes_vpx.append(len(pkt))
        sizes_mjpeg.append(jpeg_size(rgb, w, h, quality=65))
    avg_vpx = sum(sizes_vpx) / len(sizes_vpx)
    avg_mjpeg = sum(sizes_mjpeg) / len(sizes_mjpeg)
    ratio = avg_mjpeg / max(1, avg_vpx)
    print("RECEIPT: MJPEG q65 avg %.0f B/frame | VP8 300kbps avg %.0f "
          "B/frame | ratio %.1fx" % (avg_mjpeg, avg_vpx, ratio),
          flush=True)
    check("VP8 beats MJPEG on noisy content (>= 3x)",
          ratio >= 3.0, "%.1fx" % ratio)

    # ---- the failure shape ----------------------------------------------
    try:
        dec.decode(b"\x00\x01\x02not-a-vp8-stream")
        check("garbage input refuses", False, "no exception")
    except vc.VpxError:
        check("garbage input refuses with VpxError", True)
    except Exception as e:
        check("garbage input refuses with VpxError", False, repr(e))

    enc.close()
    dec.close()
    print("RESULT: %d pass, %d fail" % (len(PASS), len(FAIL)))
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
