"""JPEG size/encode bench for the video plan (plan_videochat.md M1).

Pins the §3 capacity table with measured numbers instead of estimates:
per preset, the average encoded frame SIZE (bytes) and the average
ENCODE cost per frame, for a synthetic "moving" frame (thousands of
random pixels = worst-case screen noise) and a "static" frame (flat
with one shape = the skip-identical case). Decode cost is measured too
-- the viewer's render loop does a decode per displayed frame.

Usage: /usr/bin/python tools/bench_video_jpeg.py [width height quality]
With no arguments it runs the plan's presets. Pure Pillow, no network.
"""
import io
import sys
import time

from PIL import Image, ImageDraw

N = 40


def make_frame(w, h, noise_pixels):
    img = Image.new("RGB", (w, h), (40, 90, 160))
    d = ImageDraw.Draw(img)
    d.ellipse((w // 3, h // 3, 2 * w // 3, 2 * h // 3), fill=(220, 60, 60))
    if noise_pixels:
        import random
        random.seed(1)
        px = img.load()
        for _ in range(noise_pixels):
            px[random.randrange(w), random.randrange(h)] = \
                (random.randrange(256),) * 3
    return img


def bench(w, h, q, noise_pixels):
    img = make_frame(w, h, noise_pixels)
    sizes = 0
    t0 = time.process_time()
    for _ in range(N):
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=q)
        sizes += buf.tell()
    enc_ms = (time.process_time() - t0) * 1000 / N
    blob = buf.getvalue()
    t0 = time.process_time()
    for _ in range(N):
        Image.open(io.BytesIO(blob)).load()
    dec_ms = (time.process_time() - t0) * 1000 / N
    label = "moving" if noise_pixels else "static"
    print("%dx%d q%-3d %s: %6d B/frame avg, encode %5.1f ms, "
          "decode %5.1f ms" % (w, h, q, label, sizes // N, enc_ms, dec_ms))
    return sizes // N


def main():
    print("Pillow %s, %d samples per row" % (
        getattr(Image, "__version__", "?"), N))
    presets = [(320, 240, 65), (960, 600, 50), (1280, 720, 50)]
    if len(sys.argv) == 4:
        presets = [(int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3]))]
    for w, h, q in presets:
        noise = (w * h) // 50          # ~2% noise: busy screen content
        bench(w, h, q, 0)
        bench(w, h, q, noise)


if __name__ == "__main__":
    main()
