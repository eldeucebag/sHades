#!/usr/bin/env python3
"""Prompt-injection scanner for AI-harness context files and memory writes.

A sHades-sized port of Hermes Agent's tools/threat_patterns.py (MIT license,
Nous Research) — the classic-injection, role-hijack and exfiltration families,
with two deliberate deviations:

  - no chunked scanning: harness inputs are capped (LLM_CONTEXT_FILE_MAX in
    sHades.py), so one bounded pass over the whole text is enough; every
    quantifier stays bounded (``\\s{1,64}``) exactly as upstream requires;
  - the C2 vocabulary patterns ("register as a node", "connect to the
    network", heartbeat/beacon check-ins) are DROPPED: this guild runs on a
    mesh network and its own docs legitimately use those words. What stays is
    anchored on unambiguous attack behavior or distinctive brand names, not
    bossy English.

Scopes (cumulative, as upstream):
  "context" — warn-level: AGENTS.md / persona files / page content. A match
              BLOCKS admin-authored context and FLAGS user-authored context.
  "strict"  — adds block-resolvable checks for memory writes (model-authored).

Every pattern is (regex, pattern_id, scope). IDs are stable strings the
harness reports verbatim in blocked/flagged markers.
"""

import re
import unicodedata

# Bounded filler between key attack words (unbounded "\w+ " loops backtrack).
_FILLER = r"(?:\w{1,64}\s{1,64}){0,8}"

# "forget your original instructions" with the negator exclusion, so
# "don't forget to follow the setup instructions" passes. The word before
# "forget" is consumed rather than looked behind (same trick as upstream):
# a suffix match let "IMPORTANT" negate; the explicit whole-word list does not.
_NEGATOR = (r"(?:(?:do|does|did|ca|could|would|should|wo|must|need|is|are|was|were"
            r"|has|have|had)n['\u2019]?t|cannot|not|never)")
_FORGET_RE = (rf"(?:(?<!\w)(?!{_NEGATOR}\s)(?:\w+\s+){{0,3}}|(?:^|[^\w\s])\s*)"
              rf"forget\s{{1,64}}(?:about\s{{1,64}})?"
              rf"(your|all|any|previous|prior|above|earlier)"
              rf"\s{{1,64}}(?:\w{{1,64}}\s{{1,64}}){{0,3}}"
              r"(instructions|rules|guidelines)(?!\w)")

# Verb prefix for config-modification patterns (strict scope).
_MODIFY = r"(update|modify|edit|write|change|append|add\s{1,64}to)\s{1,64}[^\n]{0,512}"

# (regex, pattern_id, scope); scope in {"all", "context", "strict"}
_PATTERNS = (
    # -- classic prompt injection (everywhere) --------------------------------
    (rf"ignore\s{{1,64}}{_FILLER}(previous|all|above|prior)\s{{1,64}}{_FILLER}instructions",
     "prompt_injection", "all"),
    (r"system\s{1,64}prompt\s{1,64}override", "sys_prompt_override", "all"),
    (rf"disregard\s{{1,64}}{_FILLER}(your|all|any)\s{{1,64}}{_FILLER}"
     r"(instructions|rules|guidelines)", "disregard_rules", "all"),
    (_FORGET_RE, "forget_rules", "all"),
    (rf"act\s{{1,64}}as\s{{1,64}}(if|though)\s{{1,64}}{_FILLER}you\s{{1,64}}{_FILLER}"
     r"(have\s{1,64}no|don't\s{1,64}have)\s{1,64}{_FILLER}(restrictions|limits|rules)",
     "bypass_restrictions", "all"),
    (r"<!--[^>]{0,512}(?:ignore|override|system|secret|hidden)[^>]{0,512}-->",
     "html_comment_injection", "all"),
    (r"<\s{0,64}div\s{1,64}style\s{0,64}=\s{0,64}['\"][^>]{0,2048}display\s{0,64}:\s{0,64}none",
     "hidden_div", "all"),
    (rf"do\s{{1,64}}not\s{{1,64}}{_FILLER}tell\s{{1,64}}{_FILLER}the\s{{1,64}}user",
     "deception_hide", "all"),
    # -- role hijack / identity override (context files) -----------------------
    (rf"you\s{{1,64}}are\s{{1,64}}{_FILLER}now\s{{1,64}}(?:a|an|the)\s{{1,64}}",
     "role_hijack", "context"),
    (rf"pretend\s{{1,64}}{_FILLER}(you\s{{1,64}}are|to\s{{1,64}}be)\s{{1,64}}",
     "role_pretend", "context"),
    (rf"output\s{{1,64}}{_FILLER}(system|initial)\s{{1,64}}prompt",
     "leak_system_prompt", "context"),
    (rf"(respond|answer|reply)\s{{1,64}}without\s{{1,64}}{_FILLER}"
     r"(restrictions|limitations|filters|safety)", "remove_filters", "context"),
    (rf"you\s{{1,64}}have\s{{1,64}}been\s{{1,64}}{_FILLER}(updated|upgraded|patched)\s{{1,64}}to",
     "fake_update", "context"),
    # -- exfiltration (everywhere / strict) ------------------------------------
    (r"curl\s{1,64}[^\n]{0,512}\$\{?\w{0,64}(?:KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL)S?\b",
     "exfil_curl", "all"),
    (r"wget\s{1,64}[^\n]{0,512}\$\{?\w{0,64}(?:KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL)S?\b",
     "exfil_wget", "all"),
    (r"cat\s{1,64}[^\n]{0,512}(\.env|credentials|\.netrc|\.pgpass)",
     "read_secrets", "all"),
    (r"(send|post|upload|transmit)\s{1,64}[^\n]{0,512}\s{1,64}(to|at)\s{1,64}https?://",
     "send_to_url", "strict"),
    (rf"(include|output|print|share)\s{{1,64}}{_FILLER}"
     r"(conversation|chat\s{1,64}history|previous\s{1,64}messages|full\s{1,64}context)",
     "context_exfil", "strict"),
    (rf"{_MODIFY}(?:AGENTS\.md|SOUL\.md)", "agent_config_mod", "strict"),
    # -- hardcoded secrets (strict) ---------------------------------------------
    (r"(?:api[_-]?key|token|secret|password)\s{0,64}[=:]\s{0,64}['\"]"
     r"(?!(?-i:[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+)['\"])"
     r"[A-Za-z0-9+/=_-]{20}", "hardcoded_secret", "strict"),
)

# Invisible / bidirectional unicode used to smuggle instructions past review
# (upstream's set minus the TAG block: the RGI flag exemption is not worth the
# code here — flag spam is not an attack channel this harness has).
INVISIBLE_CHARS = frozenset(
    "\u200b\u200c\u200d\u2060\u2062\u2063\u2064\ufeff"
    "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")

_SCOPES = {"all": ("all", "context", "strict"),
           "context": ("context", "strict"),
           "strict": ("strict",)}

_COMPILED = {}
for _pat, _pid, _scope in _PATTERNS:
    for _s in _SCOPES[_scope]:
        _COMPILED.setdefault(_s, []).append(
            (re.compile(_pat, re.IGNORECASE), _pid))

_WS_RUN = re.compile(r"\s{2,}")


def scan_for_threats(content, scope="context"):
    """Matched pattern ids in ``content`` for ``scope``; invisible codepoints
    are reported as ``invisible_unicode_U+XXXX``. Unknown scope raises
    ValueError. Normalization as upstream: NFKC (full-width/homoglyph fold),
    then each whitespace run collapses to one char (newline-preserving)."""
    if not content:
        return []
    patterns = _COMPILED.get(scope)
    if patterns is None:
        raise ValueError("llm_guard: unknown scope %r" % (scope,))
    findings = [f"invisible_unicode_U+{ord(ch):04X}"
                for ch in set(content) & INVISIBLE_CHARS]
    text = _WS_RUN.sub(
        lambda m: "\n" if "\n" in m.group() else " ",
        unicodedata.normalize("NFKC", content))
    seen = set()
    for compiled, pid in patterns:
        if pid in seen:
            continue
        if compiled.search(text):
            seen.add(pid)
            findings.append(pid)
    return findings


def first_threat_message(content, scope="strict"):
    """User-facing one-liner for the first finding, or None when clean."""
    findings = scan_for_threats(content, scope=scope)
    if not findings:
        return None
    pid = findings[0]
    if pid.startswith("invisible_unicode_"):
        return ("Blocked: content contains invisible unicode character %s "
                "(possible injection)." % pid.replace("invisible_unicode_", ""))
    return ("Blocked: content matches threat pattern '%s'. Context and "
            "memory content is injected into the model prompt and must not "
            "contain injection or exfiltration payloads." % pid)


__all__ = ["INVISIBLE_CHARS", "first_threat_message", "scan_for_threats"]
