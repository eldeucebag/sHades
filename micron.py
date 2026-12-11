#!/usr/bin/env python3
"""Micron page parser for sHades site channels — pure stdlib, NO Kivy.

Site pages are NOMADNET MICRON, never HTML: the same grammar the guild's own
pages emit (verified against nomadnet MicronParser + the guild's
md_to_micron output). kivy_client imports this module for rendering; keeping
the parser Kivy-free makes it testable headless.

Supported subset (everything else renders literally):
  #!c=0 / #!bg=223        page directives (cache defeat / background)
  > text                  heading          -            separator (lone dash)
  c text                  centered line    \\`  \\\\       escapes
  `!bold!` `*italic*` `_under_`          formatting runs
  `F8a8colored`f `B333inverse`b      3-hex fg/bg runs
  `[label`target`vars]    link (vars ignored; target drives navigation)
  `{:/page/x`8`vars}      auto-refresh partial -> rendered as a plain link
  `= ... =                literal block (monospace, unformatted)
Media link targets under /file/... with a media extension render as inline
embeds in Kivy and stay ordinary links in NomadNet.
"""
import re

MICRON_MEDIA_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".webp",
                     ".mp3", ".ogg", ".wav", ".flac", ".mp4", ".webm")
_MICRON_HEX3 = re.compile(r"^[0-9a-fA-F]{3}$")


def micron_hex3(h):
    '''"8a8" -> "#88aa88" (Kivy color); None when not 3-hex.'''
    if not _MICRON_HEX3.match(h or ""):
        return None
    return "#" + "".join(c + c for c in h.lower())


def micron_media_target(target):
    """Media extension (with dot) when a link target points at fetchable
    media, else None. Only /file/... targets qualify."""
    t = (target or "").split("`")[0].strip()
    if not t.startswith("/file/"):
        return None
    low = t.lower()
    for ext in MICRON_MEDIA_EXTS:
        if low.endswith(ext):
            return ext
    return None


def _micron_runs(s):
    """Parse one line's inline formatting into runs. A run is a dict with
    'text' plus only the keys that deviate from plain:
    bold / italic / under / fg / bg / link. Every construct is
    self-delimiting in the grammar the guild emits (`!x!`, `F8a8x`f, ...)."""
    runs = []
    cur = {"text": ""}

    def flush():
        if cur["text"]:
            runs.append(dict(cur))
        cur["text"] = ""

    def styled(text, **kw):
        flush()
        run = {"text": text}
        run.update({k: v for k, v in kw.items() if v})
        runs.append(run)

    i, n = 0, len(s)
    while i < n:
        ch = s[i]
        if ch == "\\" and i + 1 < n:          # escaped char -> literal
            cur["text"] += s[i + 1]
            i += 2
            continue
        if ch != "`":
            cur["text"] += ch
            i += 1
            continue
        nxt = s[i + 1:i + 2]
        if nxt == "!":
            end = s.find("!`", i + 2)
            if end == -1:
                cur["text"] += "`"
                i += 1
                continue
            styled(s[i + 2:end], bold=True)
            i = end + 2
        elif nxt == "*":
            end = s.find("*`", i + 2)
            if end == -1:
                cur["text"] += "`"
                i += 1
                continue
            styled(s[i + 2:end], italic=True)
            i = end + 2
        elif nxt == "_":
            end = s.find("_`", i + 2)
            if end == -1:
                cur["text"] += "`"
                i += 1
                continue
            styled(s[i + 2:end], under=True)
            i = end + 2
        elif nxt == "F" and _MICRON_HEX3.match(s[i + 2:i + 5]):
            end = s.find("`f", i + 5)
            if end == -1:
                cur["text"] += "`"
                i += 1
                continue
            styled(s[i + 5:end], fg=micron_hex3(s[i + 2:i + 5]))
            i = end + 2
        elif nxt == "B" and _MICRON_HEX3.match(s[i + 2:i + 5]):
            end = s.find("`b", i + 5)
            if end == -1:
                cur["text"] += "`"
                i += 1
                continue
            # the run interior is re-scanned: NomadNet page forms nest
            # `<name` fields inside inverse runs ("`B333`<msg`>`b" --
            # channel.mu/settings.mu emit exactly that), and the field
            # must survive the bg wrapper
            hexbg = micron_hex3(s[i + 2:i + 5])
            flush()
            for sub in _micron_runs(s[i + 5:end]):
                if sub.get("bg") is None:
                    sub["bg"] = hexbg
                runs.append(sub)
            i = end + 2
        elif nxt == "[":
            end = s.find("]", i + 2)
            if end == -1:
                cur["text"] += "`"
                i += 1
                continue
            parts = s[i + 2:end].split("`")
            # Micron same-node targets are colon-prefixed (":/page/x");
            # node-hash targets have no colon. Strip it either way.
            # parts[2] (when present) is the link's var list (a|b=c): the
            # page-form contract -- on activation the client submits the
            # named fields plus these constants as var_/field_ request data.
            styled(parts[0], link=(parts[1] if len(parts) > 1 else "").lstrip(":"),
                   vars=(parts[2] if len(parts) > 2 else "") or None)
            i = end + 1
        elif nxt == "<":
            # NomadNet page form field: `<name` with the default value up
            # to '>'. The kivy client renders it as a text input; on link
            # activation the value rides var_<name> (sHades.py get_data).
            end = s.find("`", i + 2)
            if end == -1:
                cur["text"] += "`"
                i += 1
                continue
            name = s[i + 2:end]
            gt = s.find(">", end + 1)
            default = s[end + 1:gt] if gt != -1 else ""
            styled(default, field=name)
            i = (gt + 1) if gt != -1 else end + 1
        elif nxt == "{":
            end = s.find("}", i + 2)
            if end == -1:
                cur["text"] += "`"
                i += 1
                continue
            fields = s[i + 2:end].split("`")
            target = fields[0].lstrip(":") if fields else ""
            # fields[1] (when numeric) is the auto-refresh interval in
            # seconds: the streaming mechanism behind the AI chat's live
            # partial. 0/absent = render as a plain link, never refresh.
            refresh = None
            if len(fields) > 1 and fields[1].strip().isdigit():
                # an explicit 0 pins never-refresh; positives pass through
                refresh = int(fields[1]) or None
            styled(target or "live", link=target, refresh=refresh)
            i = end + 1
        else:
            # unknown control (stray closers/backticks) -> literal
            cur["text"] += "`"
            i += 1
    flush()
    # field runs carry no text of their own -- dropping them would lose
    # every page-form input (the AI chat composer depends on this)
    return [r for r in runs
            if r.get("text") or r.get("link") or r.get("field")]


def micron_parse(text):
    """Parse a micron page into block dicts:
      {"type": "directive", "key", "value"}
      {"type": "heading", "runs": [...], "depth": int}
      {"type": "sep"}
      {"type": "para", "runs": [...], "center": bool}
      {"type": "code", "text": "..."}
    Delimiter and comment rules follow nomadnet's MicronParser (verified
    against 0.9.8): a literal block opens and closes on an EXACT "`=" line
    (leading whitespace makes it ordinary text), an escaped "\\`=" line
    inside a literal renders as "`=", and a bare "#" line is a comment.
    A heading line that carries a form field ("`<name`") parses as a
    normal line -- nomadnet strips the heading status so the field stays
    an input.
    """
    blocks = []
    literal = None
    for raw in (text or "").split("\n"):
        if raw == "`=":                        # EXACT line (no strip): parity
            if literal is None:
                literal = []
            else:
                blocks.append({"type": "code", "text": "\n".join(literal)})
                literal = None
            continue
        if literal is not None:
            literal.append("`=" if raw == "\\`=" else raw)
            continue
        if not raw:
            continue    # blank line: spacing comes from the layout, not a block
        if raw.startswith("#!"):
            key, _, value = raw[2:].partition("=")
            blocks.append({"type": "directive", "key": key.strip(),
                           "value": value.strip()})
            continue
        if raw.startswith("#"):
            continue                            # comment line (nomadnet parity)
        if raw.strip() == "-":
            blocks.append({"type": "sep"})
            continue
        if raw.startswith("\\"):               # line-start escape -> literal para
            blocks.append({"type": "para", "runs": _micron_runs(raw[1:]),
                           "center": False})
            continue
        if raw.startswith(">"):
            depth = len(raw) - len(raw.lstrip(">"))
            content = raw[depth:]
            if "`<" in content:                 # fields kill the heading status
                blocks.append({"type": "para", "runs": _micron_runs(content),
                               "center": False})
                continue
            blocks.append({"type": "heading", "runs": _micron_runs(content.strip()),
                           "depth": depth})
            continue
        if raw.startswith("c") and not raw.startswith("c`"):
            blocks.append({"type": "para", "runs": _micron_runs(raw[1:]),
                           "center": True})
            continue
        blocks.append({"type": "para", "runs": _micron_runs(raw), "center": False})
    if literal is not None:
        blocks.append({"type": "code", "text": "\n".join(literal)})
    return blocks


def micron_page_bg(blocks, theme=None):
    """Page background: `#!bg=` directive wins over manifest theme bg."""
    theme = theme or {}
    bg = theme.get("bg")
    for b in blocks:
        if b["type"] == "directive" and b["key"] == "bg":
            bg = b["value"]
    return micron_hex3(bg) if bg else None


def _hex_lum(hex6):
    """Relative luminance (0..1) of a #rrggbb string; 0.5 on garbage."""
    h = (hex6 or "").lstrip("#")
    if len(h) == 3:
        h = "".join(c + c for c in h)
    if len(h) != 6:
        return 0.5
    try:
        r, g, b = (int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
    except ValueError:
        return 0.5
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def micron_bg_text(hex6, page_bg=None):
    """The color to PAINT an inverse (B) run's text in. Kivy markup has no
    background, so the closest stand-in for NomadNet's inverse video is
    text in the run's bg color -- which is invisible when that shade sits
    on a page background of nearly the same luminance (B333 on the dark
    theme). When the two shades stop separating, push the text toward the
    page's opposite extreme so the run stays legible and hue-true."""
    h = (hex6 or "").lstrip("#")
    if len(h) == 3:
        h = "".join(c + c for c in h)
    if len(h) != 6:
        return micron_hex3(hex6) or hex6
    page = (page_bg or "").lstrip("#")
    if len(page) == 3:
        page = "".join(c + c for c in page)
    page_lum = _hex_lum(page) if len(page) == 6 else 0.06   # dark theme default
    lum = _hex_lum(h)
    if abs(lum - page_lum) >= 0.22:
        return "#" + h.lower()
    mix = 0.65 if page_lum < 0.5 else -0.65     # away from the page shade
    out = []
    for i in (0, 2, 4):
        c = int(h[i:i + 2], 16) / 255.0
        c = min(1.0, max(0.0, c + mix * (1.0 - c) if mix > 0 else c * (1 + mix)))
        out.append("%02x" % round(c * 255))
    return "#" + "".join(out)


def runs_to_markup(runs, escape, page_bg=None):
    """Runs -> one Kivy markup string; links become [ref=target] spans.
    `escape` is the host module's markup escaper (adds &/&bl;/&br;).
    `page_bg` (a hex the caller already resolved from the page directive
    or theme) lets inverse (B) runs keep their legibility: Kivy markup
    has no background, so a B run is painted in its bg color, adjusted
    when that shade would vanish against the page behind it."""
    out = []
    for r in runs:
        piece = escape(r.get("text", ""))
        if r.get("bold"):
            piece = "[b]" + piece + "[/b]"
        if r.get("italic"):
            piece = "[i]" + piece + "[/i]"
        if r.get("under"):
            piece = "[u]" + piece + "[/u]"
        if r.get("fg"):
            piece = "[color=" + r["fg"] + "]" + piece + "[/color]"
        if r.get("bg"):
            piece = "[color=" + micron_bg_text(r["bg"], page_bg) + "]" \
                + piece + "[/color]"
        if r.get("link"):
            piece = "[ref=" + escape(r["link"]) + "]" + piece + "[/ref]"
        out.append(piece)
    return "".join(out)
