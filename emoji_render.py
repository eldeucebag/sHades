#!/usr/bin/env python3
"""Color emoji glyph rendering for reaction chips and the emoji picker.

Kivy's label font carries no emoji glyphs, so every emoji rendered as
label text shows up as a box on every platform (the reaction picker
reported this). The fix renders each glyph once with Pillow into a
Kivy texture and shows that via an Image widget:

  * Noto Color Emoji is a CBDT bitmap font -- Pillow only accepts its
    exact strike size (109px) and needs ``embedded_color=True`` for
    color. Other sizes raise "invalid pixel size"; we render at 109
    and downscale to the requested pixel size.
  * Font discovery is conservative: env override, the Android system
    font, common Linux paths, then fc-match. When no font is found the
    callers keep the old text rendering (boxes) instead of failing --
    a missing font must never take the client down.

Textures are cached per (glyph, size); emoji change rarely and the
cache is bounded by the preset set plus whatever chips get rendered.
"""
import os
import subprocess

try:
    from kivy.graphics.texture import Texture
except Exception:  # pragma: no cover - lint envs without Kivy
    Texture = None

# Noto Color Emoji's single CBDT strike size. Pillow rejects any other.
_STRIKE_PX = 109

_font_cache = None
_texture_cache = {}

_FONT_PATHS = (
    "/system/fonts/NotoColorEmoji.ttf",
    "/usr/share/fonts/noto/NotoColorEmoji.ttf",
    "/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf",
    "/usr/share/fonts/truetype/noto/NotoColorEmoji-Regular.ttf",
)


def find_emoji_font():
    """Path to a color-capable emoji font, or "" when none is present."""
    global _font_cache
    if _font_cache is not None:
        return _font_cache
    path = os.environ.get("SHADES_EMOJI_FONT", "")
    if path and os.path.exists(path):
        _font_cache = path
        return path
    for candidate in _FONT_PATHS:
        if os.path.exists(candidate):
            _font_cache = candidate
            return candidate
    try:
        out = subprocess.run(
            ["fc-match", "-f", "%{file}", "Noto Color Emoji"],
            capture_output=True, text=True, timeout=5).stdout.strip()
        if out and os.path.exists(out):
            _font_cache = out
            return out
    except Exception:
        pass
    _font_cache = ""
    return ""


def emoji_texture(emoji, px):
    """RGBA Kivy texture for one emoji glyph at px pixels, or None."""
    key = (emoji, px)
    if key in _texture_cache:
        return _texture_cache[key]
    font_path = find_emoji_font()
    if Texture is None or not font_path or px <= 0:
        _texture_cache[key] = None
        return None
    try:
        from PIL import Image, ImageDraw, ImageFont
        font = ImageFont.truetype(font_path, _STRIKE_PX)
        img = Image.new("RGBA", (_STRIKE_PX * 2, _STRIKE_PX * 2),
                        (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        draw.text((0, 0), emoji, font=font, embedded_color=True)
        bbox = img.getbbox()
        if not bbox:
            _texture_cache[key] = None
            return None
        img = img.crop(bbox)
        scale = px / float(max(img.size))
        img = img.resize((max(1, int(round(img.width * scale))),
                          max(1, int(round(img.height * scale)))),
                         Image.LANCZOS)
        tex = Texture.create(size=img.size, colorfmt="rgba")
        tex.blit_buffer(img.tobytes(), colorfmt="rgba", bufferfmt="ubyte")
        _texture_cache[key] = tex
        return tex
    except Exception:
        _texture_cache[key] = None
        return None


def center_child(child, parent):
    """Pin ``child`` centered inside ``parent``.

    Kivy Buttons are not layouts: size/pos hints on their children are
    ignored, so geometry has to follow the parent explicitly (the same
    idiom the composer avatar image uses).
    """
    def sync(*a):
        child.size = (child.size[0], child.size[1])
        child.pos = (parent.x + (parent.width - child.width) / 2.0,
                     parent.y + (parent.height - child.height) / 2.0)
    parent.bind(pos=lambda *a: sync(), size=lambda *a: sync())
    sync()
    return child
