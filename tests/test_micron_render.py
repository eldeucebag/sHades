#!/usr/bin/env python3
"""Micron parser unit tests (site channels) — imports micron only, no Kivy.

The parser turns NomadNet Micron pages into structured blocks. These tests pin
the grammar the guild emits (md_to_micron output + page renderers) and the
tolerance rules for malformed input.
"""
import os, sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import micron  # noqa: E402

PASS, FAIL = [], []

def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("PASS  " if cond else "FAIL  ") + name + (("  | " + str(extra)) if extra and not cond else ""))

def blocks(text):
    return micron.micron_parse(text)

def main():
    # ---- directives + blocks ----
    b = blocks("#!c=0\n#!bg=13a\n> Title\n-\ntext line")
    check("directive parsed", b[0] == {"type": "directive", "key": "c", "value": "0"}
          and b[1]["key"] == "bg" and b[1]["value"] == "13a", b[:2])
    check("heading block", b[2]["type"] == "heading"
          and b[2]["runs"] == [{"text": "Title"}], b[2])
    check("separator block", b[3] == {"type": "sep"})
    check("plain para", b[4]["type"] == "para" and b[4]["center"] is False
          and b[4]["runs"] == [{"text": "text line"}], b[4])

    # ---- background resolution: page directive beats manifest theme ----
    check("page bg wins over theme",
          micron.micron_page_bg(blocks("#!bg=13a\nx"), {"bg": "223"}) == "#1133aa",
          micron.micron_page_bg(blocks("#!bg=13a\nx"), {"bg": "223"}))
    check("theme bg used when the page has none",
          micron.micron_page_bg(blocks("x"), {"bg": "223"}) == "#222233")
    check("no bg anywhere -> None", micron.micron_page_bg(blocks("x")) is None)
    check("invalid bg -> None", micron.micron_page_bg(blocks("#!bg=zz\nx")) is None)

    # ---- formatting runs ----
    r = blocks("a `!bold!` b")[0]["runs"]
    check("bold run", r == [{"text": "a "}, {"text": "bold", "bold": True},
                            {"text": " b"}], r)
    r = blocks("`*it*`")[0]["runs"]
    check("italic run", r == [{"text": "it", "italic": True}], r)
    r = blocks("`_under_`")[0]["runs"]
    check("underline run", r == [{"text": "under", "under": True}], r)
    r = blocks("`F8a8cyan`f tail")[0]["runs"]
    check("fg color run carries its text", r == [{"text": "cyan", "fg": "#88aa88"},
                                                 {"text": " tail"}], r)
    r = blocks("`B333inverse`b")[0]["runs"]
    check("bg color run", r == [{"text": "inverse", "bg": "#333333"}], r)
    r = blocks("x`F8a8no-close")[0]["runs"]
    check("unclosed color run degrades to literal",
          r == [{"text": "x`F8a8no-close"}], r)

    # ---- links ----
    r = blocks("`[label`:/page/index.mu]")[0]["runs"]
    check("colon-prefixed target stripped", r == [{"text": "label",
                                                   "link": "/page/index.mu"}], r)
    r = blocks("`[Send`:/page/sHades/update.mu`msg|channel=abc]")[0]["runs"]
    check("link vars ignored", r[0]["link"] == "/page/sHades/update.mu", r)
    r = blocks("`[profile`1a2b3c4d]")[0]["runs"]
    check("bare node-hash target kept", r[0]["link"] == "1a2b3c4d", r)
    r = blocks("`[pics`:/file/sites/%s/img/pic.png]" % ("a" * 64))[0]["runs"]
    check("site media link target", r[0]["link"] == "/file/sites/" + "a" * 64 + "/img/pic.png", r)

    # ---- media detection ----
    check("image ext detected",
          micron.micron_media_target("/file/sites/x/img/pic.png") == ".png")
    check("video ext detected", micron.micron_media_target("/file/a/b.webm") == ".webm")
    check("non-media ext rejected", micron.micron_media_target("/file/a/page.mu") is None)
    check("non-file target rejected", micron.micron_media_target("/page/index.mu") is None)
    check("empty target rejected", micron.micron_media_target("") is None)

    # ---- centered lines + escaping ----
    b = blocks("cNo channels yet.")
    check("centered line", b[0]["center"] is True and b[0]["runs"] == [{"text": "No channels yet."}], b)
    b = blocks("\\> not a heading")
    check("line-start escape -> literal para", b[0]["type"] == "para"
          and b[0]["runs"] == [{"text": "> not a heading"}], b)
    r = blocks("pay \\$5 and a\\`b")[0]["runs"]
    check("inline escapes", r == [{"text": "pay $5 and a`b"}], r)

    # ---- literal blocks ----
    b = blocks("before\n`=\nraw `!x!` text\nline2\n`=\nafter")
    check("literal block keeps backticks inert",
          b[1] == {"type": "code", "text": "raw `!x!` text\nline2"}, b[1])
    check("text after literal block resumes parsing", b[2]["runs"] == [{"text": "after"}], b[2])
    b = blocks("`=\nunterminated")
    check("unterminated literal block still emitted", b[0]["type"] == "code"
          and b[0]["text"] == "unterminated", b)
    # nomadnet parity (0.9.8 MicronParser.parse_line): the delimiter is an
    # EXACT "`=" line -- leading whitespace makes it ordinary text; and an
    # escaped "\`=" INSIDE a literal renders as "`="
    b = blocks("`=\ncode\n  `=\nafter")
    check("indented delimiter is literal text (exact-line rule)",
          b[0] == {"type": "code", "text": "code\n  `=\nafter"}, b)
    b = blocks("`=\nx\n\\`=\ny\n`=\nz")
    check("escaped delimiter inside a literal renders as a backtick-equals",
          b[0] == {"type": "code", "text": "x\n`=\ny"}, b)
    b = blocks("`=\n    indent kept\n\ttab kept\n`=")
    check("code block preserves indentation verbatim",
          b[0]["text"] == "    indent kept\n\ttab kept", b[0])

    # ---- comments (nomadnet parity): a bare '#' line is a comment ----
    b = blocks("visible\n# a comment\n#!bg=13a\nmore")
    check("bare '#' line is a comment, directives still parse",
          [x["type"] for x in b] == ["para", "directive", "para"]
          and b[1]["key"] == "bg", b)
    b = blocks("\\# not a comment")
    check("escaped '#' renders", b[0]["runs"] == [{"text": "# not a comment"}], b[0])

    # ---- headings: depth + fields kill the heading status (nomadnet) ----
    b = blocks(">> Deep\n> Top")
    check("heading depth parsed", b[0] == {"type": "heading",
          "runs": [{"text": "Deep"}], "depth": 2}
          and b[1]["depth"] == 1, b)
    b = blocks("> `B333`<msg`>`b")
    frun = next((r for r in b[0]["runs"] if r.get("field")), None)
    check("a heading carrying a field parses as a normal line",
          b[0]["type"] == "para" and frun is not None
          and frun.get("field") == "msg" and frun.get("bg") == "#333333", b[0])

    # ---- inverse (B) runs: text color stays legible against the page ----
    check("dark bg run lightens on a dark page",
          micron.micron_bg_text("#333333", "#0e0f12") != "#333333"
          and micron._hex_lum(micron.micron_bg_text("#333333", "#0e0f12")) > 0.4,
          micron.micron_bg_text("#333333", "#0e0f12"))
    check("light bg run is untouched on a dark page",
          micron.micron_bg_text("#88ee88", "#0e0f12") == "#88ee88")
    check("bg run adjusts against a light page too",
          micron.micron_bg_text("#eeeeee", "#f5f5f0") != "#eeeeee")
    m = micron.runs_to_markup([{"text": "inv", "bg": "#333333"}],
                              lambda s: s, page_bg="#0e0f12")
    check("markup uses the adjusted bg color",
          "[color=" + micron.micron_bg_text("#333333", "#0e0f12") + "]" in m, m)

    # ---- partials ----
    r = blocks("`{:/page/sHades/messages.mu`8`channel=abc}")[0]["runs"]
    check("partial becomes a link (with its refresh interval)",
          r == [{"text": "/page/sHades/messages.mu",
                 "link": "/page/sHades/messages.mu", "refresh": 8}], r)

    # ---- tolerance ----
    b = blocks("")
    check("empty page -> no blocks", b == [])
    r = blocks("stray ` backtick")[0]["runs"]
    check("stray backtick literal", r == [{"text": "stray ` backtick"}], r)
    b = blocks("-\n-\n-")
    check("separator lines", b == [{"type": "sep"}] * 3, b)
    r = blocks("`F8a8red`f`B333blue`b`!b!`")[0]["runs"]
    check("adjacent runs sequence correctly",
          r == [{"text": "red", "fg": "#88aa88"}, {"text": "blue", "bg": "#333333"},
                {"text": "b", "bold": True}], r)

    # ---- markup assembly (uses the kivy_client escaper shape) ----
    def esc(s):
        s = s.replace("&", "&" + "amp;")
        return s.replace("[", "&bl;").replace("]", "&br;")
    m = micron.runs_to_markup([{"text": "a[b"}, {"text": "go", "bold": True},
                               {"text": "x", "link": "/p/1"}], esc)
    check("markup escapes brackets", "&bl;b" in m
          and m.count("[") == 4, m)   # 2 bold tags + 2 ref tags only
    check("markup wraps bold + ref",
          "[b]go[/b]" in m and "[ref=/p/1]x[/ref]" in m, m)

    # ---- page forms + live partials (the AI chat page grammar) ----
    r = blocks("`B333`<prompt`>`b  `[Send`:/page/sHades/llm_send.mu`prompt|token=abc]")[0]["runs"]
    check("field nested in a bg run survives",
          r[0].get("field") == "prompt" and r[0].get("bg") == "#333333", r)
    link_run = next((x for x in r if x.get("vars")), None)
    check("link run keeps its var list",
          link_run is not None
          and link_run.get("link") == "/page/sHades/llm_send.mu"
          and link_run.get("vars") == "prompt|token=abc", r)
    b = blocks("`{:/page/sHades/llm_live.mu`2}")[0]["runs"]
    check("partial keeps its refresh interval",
          b[0].get("link") == "/page/sHades/llm_live.mu"
          and b[0].get("refresh") == 2, b)
    b = blocks("`{:/page/x`0}")[0]["runs"]
    check("partial refresh 0 = plain link", "refresh" not in b[0], b)
    b = blocks("`<model`llama-3>")[0]["runs"]
    check("field with default", b[0].get("field") == "model"
          and b[0]["text"] == "llama-3", b)
    r = blocks("`B333plain`b")[0]["runs"]
    check("bg-only run unchanged by the interior re-scan",
          r == [{"text": "plain", "bg": "#333333"}], r)
    b = blocks("5 < 6 and 7 > 3")
    check("bare < in text mode stays literal",
          b[0]["runs"] == [{"text": "5 < 6 and 7 > 3"}], b)

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    if FAIL:
        print("FAILED:", FAIL)
        sys.exit(1)

if __name__ == "__main__":
    main()
