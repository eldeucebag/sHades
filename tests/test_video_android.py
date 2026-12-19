#!/usr/bin/env python3
"""The Android video ground floor (plan_android_video.md).

Pins down:
  - yuv420_to_rgb: exact BT.601 limited-range conversions on known
    colors (pure red / neutral gray / black / white), the stride
    handling CameraX actually hands out (row stride > width, pixel
    stride 2), and the degenerate sizes.
  - the reference conversions were cross-checked by hand:
    pure red YUV (81, 90, 240) -> (255, 0, 0) exactly under the >>8
    libyuv-style form; neutral gray (Y=126..136 band) lands within
    +-2 of 128 after the limited-range squeeze.

No jnius is touched: this battery runs anywhere (the converter is the
part of M5 that is verifiable without a device; the CameraX and
MediaProjection choreography is device-only work, per the plan).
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


def flat_planes(w, h, y, u, v, y_stride=None, u_stride=None,
                v_stride=None, u_pixstride=1, v_pixstride=1):
    ys = y_stride or w
    us = (u_stride or (w // 2))
    yb = bytearray([y & 0xFF] * (ys * h))
    ub = bytearray([u & 0xFF] * (us * ((h + 1) // 2) * u_pixstride))
    vb = bytearray([v & 0xFF] * ((v_stride or (w // 2))
                                 * ((h + 1) // 2) * v_pixstride))
    return bytes(yb), bytes(ub), bytes(vb)


def px(rgb, x, y, w):
    o = (y * w + x) * 3
    return rgb[o], rgb[o + 1], rgb[o + 2]


def main():
    # ---- pure red: the exact-match reference ---------------------------
    y, u, v = flat_planes(4, 4, 81, 90, 240)
    rgb = vs.yuv420_to_rgb(4, 4, y, u, v)
    check("pure red converts exactly", rgb == bytes([255, 0, 0]) * 16,
          rgb[:6])

    # ---- neutral gray: limited-range squeeze, +-2 tolerance ------------
    y, u, v = flat_planes(4, 4, 126, 128, 128)
    rgb = vs.yuv420_to_rgb(4, 4, y, u, v)
    vals = [px(rgb, 0, 0, 4), px(rgb, 3, 3, 4)]
    check("neutral gray lands near 128 on every channel",
          all(abs(c - 128) <= 2 for pnt in vals for c in pnt), vals)

    # ---- black and white ----------------------------------------------
    y, u, v = flat_planes(4, 4, 16, 128, 128)
    rgb = vs.yuv420_to_rgb(4, 4, y, u, v)
    check("Y=16 is black", set(rgb) == {0}, set(rgb))
    y, u, v = flat_planes(4, 4, 235, 128, 128)
    rgb = vs.yuv420_to_rgb(4, 4, y, u, v)
    check("Y=235 is white", set(rgb) == {255}, set(rgb))

    # ---- CameraX strides: row stride > width, pixel stride 2 -----------
    # a 4x4 luma with a 8-byte row stride; chroma rows 4 bytes, every
    # sample 2 bytes apart (the NV12-under-CameraX shape)
    yb = bytearray(8 * 4)
    for row in range(4):
        for col in range(4):
            yb[row * 8 + col] = 81
    ub = bytearray(8)
    vb = bytearray(8)
    for i in range(4):          # 2 chroma rows x 2 samples, stride 2
        ub[i * 2] = 90
        vb[i * 2] = 240
    rgb = vs.yuv420_to_rgb(4, 4, bytes(yb), bytes(ub), bytes(vb),
                           y_stride=8, u_stride=4, v_stride=4,
                           u_pixstride=2, v_pixstride=2)
    check("row/pixel strides read the right samples",
          rgb == bytes([255, 0, 0]) * 16, rgb[:6])

    # ---- chroma row sharing: rows 0-1 share chroma row 0 ---------------
    # top rows pure red (81, 90, 240), bottom rows pure blue
    # (41, 240, 110): the chroma switch must land at the 2x2 block
    # boundary, not the luma row boundary
    w, h = 2, 4
    yb = bytes([81] * 4 + [41] * 4)
    ub = bytes([90, 90, 240, 240])
    vb = bytes([240, 240, 110, 110])
    rgb = vs.yuv420_to_rgb(w, h, yb, ub, vb, u_stride=2, v_stride=2)
    top = px(rgb, 0, 0, w)
    bottom = px(rgb, 0, 2, w)
    check("2x2 chroma blocks: top red", top[0] == 255 and top[1] == 0
          and top[2] == 0, top)
    check("2x2 chroma blocks: bottom blue",
          bottom[2] >= 254 and bottom[0] < 8 and bottom[1] < 8, bottom)

    # ---- degenerate sizes ----------------------------------------------
    check("zero size refused", vs.yuv420_to_rgb(0, 4,
                                                b"", b"", b"") is None)
    check("negative size refused", vs.yuv420_to_rgb(4, -1,
                                                    b"", b"", b"") is None)

    # ---- odd height: the last chroma row covers the final luma row -----
    y, u, v = flat_planes(2, 3, 81, 90, 240)
    rgb = vs.yuv420_to_rgb(2, 3, y, u, v)
    check("odd height keeps every luma row",
          len(rgb) == 2 * 3 * 3 and px(rgb, 0, 2, 2) == (255, 0, 0),
          (len(rgb), px(rgb, 0, 2, 2)))

    print("RESULT: %d pass, %d fail" % (len(PASS), len(FAIL)))
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
