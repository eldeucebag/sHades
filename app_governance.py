"""Governance panel — the review interface (plan_governance.md M9).

The client surface for the review records: the cases this viewer may
read, the case itself (evidence, assessments, statements, the chain's
verdict), and the actions they may take.

Two laws this module keeps:
  - the client NEVER shows a case the hub did not hand it — the hub
    decides who may read what, and a refused case is not displayed;
  - the panel is a PROJECTION of the record, not a second copy of the
    truth: every action re-reads the case from the hub, and the panel
    renders what came back.

Kivy is optional here: the module imports cleanly without it (the
client's import law), and the panel is built only when a display is
available.
"""
import threading

from client_util import dlog
from client_widgets import _fancy_button

GOVERNANCE_VERDICTS = ("uphold", "reject", "escalate", "abstain")
GOVERNANCE_OUTCOMES = ("upheld", "rejected", "escalated", "withdrawn")


class GovernancePanelMixin(object):
    """The review interface: state, actions, and the panel."""

    # ---- state ------------------------------------------------------------

    def _governance_state_init(self):
        self._gov_cases = []            # the list the hub handed us
        self._gov_case = None           # the open case (the hub's record)
        self._gov_error = ""
        self._gov_lock = threading.RLock()
        self._gov_panel = None
        self._gov_case_box = None
        self._gov_detail = None

    # ---- reading ----------------------------------------------------------

    def _governance_refresh(self):
        """Re-read the case list. The hub returns only the cases the
        viewer may read — the client never widens that set."""
        try:
            out = self.guild_api.review_case_list()
        except Exception as e:
            dlog("governance: case list failed: %r" % (e,))
            with self._gov_lock:
                self._gov_cases = []
            self._governance_panel_refresh()
            return []
        cases = (out or {}).get("cases") or []
        with self._gov_lock:
            self._gov_cases = list(cases)
        self._governance_panel_refresh()
        return self._gov_cases

    def _governance_open(self, case_id):
        """Open a case. If the hub refuses it, NOTHING is shown — the
        panel clears instead of rendering a record it was not given."""
        try:
            out = self.guild_api.review_case_get(case_id)
        except Exception as e:
            dlog("governance: case get failed: %r" % (e,))
            out = None
        if not out or not out.get("ok"):
            with self._gov_lock:
                self._gov_case = None
                self._gov_error = (out or {}).get("error") or "not permitted"
            self._governance_panel_refresh()
            return None
        with self._gov_lock:
            self._gov_case = out
            self._gov_error = ""
        self._governance_panel_refresh()
        return out

    def _governance_case(self):
        with self._gov_lock:
            return self._gov_case

    # ---- the actions ------------------------------------------------------

    def _governance_create(self, title, summary="", subject=""):
        """Open a case, then show it."""
        out = self.guild_api.review_case_create(title, summary, subject)
        if out and out.get("ok"):
            self._governance_refresh()
            self._governance_open(out.get("case_id"))
        return out

    def _governance_add_evidence(self, body, kind="statement"):
        """Attach evidence, then re-read the case."""
        case = self._governance_case()
        if not case:
            return {"ok": 0, "error": "no case is open"}
        out = self.guild_api.review_evidence_add(
            case.get("case_id"), body, kind)
        self._governance_open(case.get("case_id"))
        return out

    def _governance_assess(self, verdict, rationale=""):
        """Record an assessment, then re-read the case."""
        case = self._governance_case()
        if not case:
            return {"ok": 0, "error": "no case is open"}
        if verdict not in GOVERNANCE_VERDICTS:
            return {"ok": 0, "error": "unknown verdict"}
        out = self.guild_api.review_assessment_add(
            case.get("case_id"), verdict, rationale)
        self._governance_open(case.get("case_id"))
        return out

    def _governance_add_statement(self, body):
        """The participant's response, then re-read the case."""
        case = self._governance_case()
        if not case:
            return {"ok": 0, "error": "no case is open"}
        out = self.guild_api.review_statement_add(case.get("case_id"), body)
        self._governance_open(case.get("case_id"))
        return out

    def _governance_close(self, outcome):
        """Close the open case, then re-read it (the closed record stays
        readable to its parties)."""
        case = self._governance_case()
        if not case:
            return {"ok": 0, "error": "no case is open"}
        if outcome not in GOVERNANCE_OUTCOMES:
            return {"ok": 0, "error": "unknown outcome"}
        out = self.guild_api.review_case_close(case.get("case_id"), outcome)
        self._governance_open(case.get("case_id"))
        return out

    def _governance_export(self):
        """Export the open case as a portable casebook."""
        case = self._governance_case()
        if not case:
            return {"ok": 0, "error": "no case is open"}
        return self.guild_api.review_casebook_export(case.get("case_id"))

    def _governance_import(self, casebook):
        """Import a casebook, then refresh the list."""
        out = self.guild_api.review_casebook_import(casebook)
        if out and out.get("ok"):
            self._governance_refresh()
        return out

    # ---- the panel ---------------------------------------------------------

    def _governance_panel_build(self):
        """Build the panel. Kivy is optional: without it the mixin still
        works (the actions and the state), and the app's own UI can
        drive it."""
        if self._gov_panel is not None:
            return self._gov_panel
        try:
            from kivy.uix.boxlayout import BoxLayout
            from kivy.uix.label import Label
            from kivy.uix.scrollview import ScrollView
        except Exception as e:
            dlog("governance: no display available: %r" % (e,))
            return None
        panel = BoxLayout(orientation="vertical", size_hint_y=None, height=dp(320))
        head = Label(text="Review", size_hint_y=None, height=dp(24))
        scroll = ScrollView()
        cases_box = BoxLayout(orientation="vertical", size_hint_y=None)
        # the box grows with its buttons (the standard Kivy idiom)
        cases_box.bind(
            minimum_height=lambda _widget, value: setattr(cases_box, "height",
                                                          value))
        scroll.add_widget(cases_box)
        detail = Label(text="", size_hint_y=None, height=dp(120))
        actions = BoxLayout(orientation="horizontal", size_hint_y=None,
                            height=dp(32))
        for label, handler in (("Refresh", self._governance_panel_refresh),
                               ("Export", self._governance_export)):
            button = _fancy_button("secondary", label, size_hint_x=None,
                                   width=dp(90))
            button.bind(on_release=lambda *_a, h=handler: h())
            actions.add_widget(button)
        panel.add_widget(head)
        panel.add_widget(scroll)
        panel.add_widget(detail)
        panel.add_widget(actions)
        self._gov_panel = panel
        self._gov_case_box = cases_box
        self._gov_detail = detail
        self._governance_panel_refresh()
        return panel

    def _governance_panel_refresh(self):
        """Render what the hub gave us — and nothing else."""
        if self._gov_case_box is None or self._gov_detail is None:
            return
        box, detail = self._gov_case_box, self._gov_detail
        with self._gov_lock:
            cases = list(self._gov_cases)
            case = self._gov_case
            error = self._gov_error
        box.clear_widgets()
        for row in cases:
            label = "%s  [%s]" % (row.get("title") or "(untitled)",
                                  row.get("status") or "?")
            button = _fancy_button("secondary", label, size_hint_y=None,
                                   height=dp(28))
            cid = row.get("case_id")
            button.bind(on_release=lambda *_a, c=cid: self._governance_open(c))
            box.add_widget(button)
        if case:
            detail.text = ("%s\nstatus: %s   chain: %s\n"
                           "evidence: %d   assessments: %d   statements: %d"
                           % (case.get("title") or "",
                              case.get("status") or "?",
                              "ok" if case.get("chain_ok") else "BROKEN",
                              len(case.get("evidence") or []),
                              len(case.get("assessments") or []),
                              len(case.get("statements") or [])))
        elif error:
            detail.text = error
        else:
            detail.text = ""

    # ---- teardown -----------------------------------------------------------

    def on_stop(self):
        """The client's teardown: drop the panel and the cached record."""
        with self._gov_lock:
            self._gov_case = None
            self._gov_cases = []
            self._gov_panel = None
            self._gov_case_box = None
            self._gov_detail = None


# ---- the governance console (plan_governance.md M3-M11) --------------------
# One sheet, one rail, every governance surface: cases, charter,
# delegation, keys, budget, trust, exclusion, observatory, automation.
# The console renders what the hub answered and nothing else -- a refused
# call shows the refusal, not a blank that looks like empty data.

GOVERNANCE_SECTIONS = (
    ("cases", "Cases"),
    ("charter", "Charter"),
    ("delegation", "Delegation"),
    ("keys", "Keys"),
    ("budget", "Budget"),
    ("trust", "Trust"),
    ("exclusion", "Exclusion"),
    ("observatory", "Observatory"),
    ("automation", "Automation"),
)


class GovernanceConsoleMixin(object):
    """The governance console: sections, rows and actions."""

    def _governance_console_init(self):
        self._gov_sections = {}
        for key, label in GOVERNANCE_SECTIONS:
            self._gov_sections[key] = {"label": label, "rows": [],
                                       "error": "", "answer": None}
        self._gov_section = "cases"
        self._gov_sheet = None
        self._gov_content = None
        self._gov_input = None

    # ---- the section specs -------------------------------------------------

    def _gov_specs(self):
        """Each section: how to fetch it, what to do with the input line."""
        api = self.guild_api
        me = getattr(self, "my_hash", "") or ""

        def cases():
            answer = api.review_case_list() or {}
            rows = []
            for case in answer.get("cases") or []:
                cid = case.get("case_id") or ""
                rows.append(("[%s] %s" % (case.get("status") or "?",
                                          case.get("title") or "(untitled)"),
                             (lambda c=cid: self._governance_open(c))))
            if not rows:
                rows.append(("no cases you may read", None))
            # the open case: its parts, and what can be done to it
            case = self._governance_case()
            if case:
                rows.append(("-- open case: %s [%s] chain: %s" % (
                    case.get("title") or "", case.get("status") or "?",
                    "ok" if case.get("chain_ok") else "BROKEN"), None))
                for ev in case.get("evidence") or []:
                    rows.append(("evidence: %s" % str(ev.get("body")
                                                      or "")[:70], None))
                for a in case.get("assessments") or []:
                    rows.append(("assessment by %s: %s" % (
                        str(a.get("reviewer") or "")[:12],
                        a.get("verdict") or "?"), None))
                for s in case.get("statements") or []:
                    rows.append(("response: %s" % str(s.get("body")
                                                      or "")[:70], None))
                for s in case.get("suggestions") or []:
                    rows.append(("suggestion (automation, not a verdict): %s"
                                 % str(s.get("body") or "")[:60], None))
                rows.append(("add evidence (input)", self._governance_evidence))
                rows.append(("respond to the case (input)",
                             self._governance_respond))
                rows.append(("assess: <verdict> [rationale]",
                             self._governance_assess_text))
                rows.append(("close: <outcome>",
                             self._governance_close_text))
                rows.append(("export the casebook",
                             self._governance_export_text))
            rows.append(("import a casebook (paste the JSON in the input)",
                         self._governance_import_text))
            return rows, answer

        def charter():
            answer = api.charter_get() or {}
            rows = []
            cur = answer.get("current") or answer.get("charter") or {}
            version = answer.get("version") or cur.get("version")
            if version:
                rows.append(("current version: %s" % version, None))
                rows.append((str(cur.get("title") or "")[:80], None))
                accepted = answer.get("accepted_by") or []
                rows.append(("accepted by: %s" % (", ".join(
                    str(a)[:12] for a in accepted) or "nobody yet"), None))
                rows.append(("accept this version",
                             (lambda v=version: self._governance_charter_accept(v))))
            else:
                rows.append(("no charter published yet", None))
            return rows, answer

        def delegation():
            answer = api.delegation_list() or {}
            rows = []
            for item in answer.get("delegations") or []:
                rows.append(("%s -> %s  %s  [%s]" % (
                    str(item.get("delegator") or "")[:12],
                    str(item.get("delegate") or "")[:12],
                    item.get("scope") or "*",
                    item.get("state") or "?"), None))
            stew = api.stewardship_list() or {}
            for item in stew.get("stewardships") or []:
                rows.append(("stewardship: %s -> %s [%s]" % (
                    str(item.get("steward") or item.get("from") or "")[:12],
                    str(item.get("to") or item.get("subject") or "")[:12],
                    item.get("state") or "?"), None))
            if not rows:
                rows.append(("no delegations or stewardships", None))
            return rows, answer

        def keys():
            answer = api.key_status() or {}
            rows = []
            key = answer.get("active") or answer.get("key") or {}
            if key:
                rows.append(("active key: %s (%s)" % (
                    str(key.get("key_id") or "")[:16],
                    key.get("state") or "?"), None))
            for t in answer.get("transitions") or []:
                rows.append(("%s by %s" % (t.get("type") or "?",
                                           str(t.get("actor") or "")[:12]),
                             None))
            rows.append(("rotate the community key (excludes nobody)",
                         self._governance_key_rotate))
            return rows, answer

        def budget():
            answer = api.governance_budget() or {}
            rows = []
            for bucket in answer.get("buckets") or []:
                rows.append(("%-12s %s/%s tokens" % (
                    bucket.get("bucket") or "?",
                    bucket.get("tokens"), bucket.get("capacity")), None))
            if not rows:
                rows.append(("no budget buckets yet", None))
            return rows, answer

        def trust():
            answer = api.trust_policy() or {}
            rows = []
            rows.append(("policy version: %s  chain: %s" % (
                answer.get("version") or 0,
                "ok" if answer.get("chain_ok") else "BROKEN"), None))
            for rule in answer.get("rules") or []:
                rows.append(("recognises %r from %s -> %s" % (
                    rule.get("kind") or "?",
                    ", ".join(str(s)[:12] for s in (rule.get("sources") or [])),
                    ", ".join(rule.get("bits") or [])), None))
            if me:
                claims = api.trust_claims(me) or {}
                for claim in claims.get("claims") or []:
                    rows.append(("claim %s: %s by %s" % (
                        str(claim.get("kind") or "?"),
                        str(claim.get("claim_id") or "")[:12],
                        str(claim.get("source") or "")[:12]), None))
            return rows, answer

        def exclusion():
            answer = api.exclusion_boundary() or {}
            rows = []
            app_x = answer.get("application_exclusion") or {}
            tr_x = answer.get("transport_exclusion") or {}
            rows.append(("application: %s" % (
                app_x.get("what") or "community decision"), None))
            rows.append(("transport: %s (community decision: %s)" % (
                tr_x.get("what") or "operator decision",
                tr_x.get("community_decision")), None))
            conv = answer.get("automatic_conversion") or {}
            rows.append(("a ban becomes a blackhole: %s" % (
                conv.get("community_ban_to_transport_blackhole")), None))
            listing = api.transport_exclusions() or {}
            for item in listing.get("exclusions") or []:
                rows.append(("%s peer %s [%s]" % (
                    item.get("state") or "?",
                    str(item.get("peer") or "")[:12],
                    item.get("scope") or "transport"), None))
            return rows, answer

        def observatory():
            answer = api.governance_observatory() or {}
            rows = []
            for name in answer.get("sections") or []:
                section = answer.get(name)
                if isinstance(section, dict):
                    rows.append(("%-22s %s" % (name, ", ".join(
                        "%s=%s" % (k, v) for k, v in list(section.items())[:3])),
                        None))
                else:
                    rows.append(("%-22s %s" % (name, section), None))
            if not rows:
                rows.append(("the observatory returned nothing", None))
            return rows, answer

        def automation():
            case = self._governance_case()
            rows = []
            if not case:
                rows.append(("open a case to see its suggestions", None))
                return rows, {}
            for sug in case.get("suggestions") or []:
                rows.append(("%s by %s (grant %s): %s" % (
                    sug.get("kind") or "?",
                    str(sug.get("automation_name") or "")[:16],
                    str(sug.get("grant") or "")[:8],
                    str(sug.get("body") or "")[:60]), None))
            if not rows:
                rows.append(("no automation has contributed yet", None))
            rows.append(("automation contributes a suggestion, never a verdict",
                         None))
            return rows, case

        return {
            "cases": (cases, "open a case by id, or create one by title",
                      self._governance_create),
            "charter": (charter, "publish or amend the charter",
                        self._governance_charter_write),
            "delegation": (delegation, "delegate to a 32-hex hash",
                           self._governance_delegate),
            "keys": (keys, "rotate the key (no text needed)",
                     self._governance_key_rotate),
            "budget": (budget, "no action needs text",
                       lambda _text: {"ok": 0, "error": "nothing to do"}),
            "trust": (trust, "record a claim: <subject> <kind> <statement>",
                      self._governance_trust_claim),
            "exclusion": (exclusion,
                          "operator exclusion: <peer-hash> [reason]",
                          self._governance_exclude),
            "observatory": (observatory, "no action needs text",
                            lambda _text: {"ok": 0, "error": "nothing to do"}),
            "automation": (automation,
                           "suggestion (needs a grant): <body>",
                           self._governance_suggest),
        }

    # ---- the actions -------------------------------------------------------

    def _governance_evidence(self, text):
        body = (text or "").strip()
        if not body:
            return {"ok": 0, "error": "nothing to add"}
        out = self._governance_add_evidence(body)
        self._governance_refresh_console("cases")
        return out

    def _governance_respond(self, text):
        body = (text or "").strip()
        if not body:
            return {"ok": 0, "error": "nothing to say"}
        out = self._governance_add_statement(body)
        self._governance_refresh_console("cases")
        return out

    def _governance_assess_text(self, text):
        parts = (text or "").split(None, 1)
        if not parts:
            return {"ok": 0, "error": "a verdict is needed"}
        rationale = parts[1] if len(parts) > 1 else ""
        out = self._governance_assess(parts[0], rationale)
        self._governance_refresh_console("cases")
        return out

    def _governance_close_text(self, text):
        outcome = (text or "").strip()
        if not outcome:
            return {"ok": 0, "error": "an outcome is needed"}
        out = self._governance_close(outcome)
        self._governance_refresh_console("cases")
        return out

    def _governance_export_text(self, _text=""):
        out = self._governance_export()
        self._governance_refresh_console("cases")
        return out

    def _governance_import_text(self, text):
        body = (text or "").strip()
        if not body:
            return {"ok": 0, "error": "paste the casebook JSON"}
        try:
            import json as _json
            casebook = _json.loads(body)
        except Exception as e:
            return {"ok": 0, "error": "not JSON: %s" % (e,)}
        out = self._governance_import(casebook)
        self._governance_refresh_console("cases")
        return out

    def _governance_charter_accept(self, version):
        out = self.guild_api.charter_accept(version)
        self._governance_refresh_console("charter")
        return out

    def _governance_charter_write(self, text):
        body = (text or "").strip()
        if not body:
            return {"ok": 0, "error": "nothing to write"}
        out = self.guild_api.charter_publish("charter", body)
        self._governance_refresh_console("charter")
        return out

    def _governance_delegate(self, text):
        parts = (text or "").split()
        if len(parts) < 2:
            return {"ok": 0, "error": "delegate and permission are needed"}
        out = self.guild_api.delegation_issue(parts[0], [parts[1]])
        self._governance_refresh_console("delegation")
        return out

    def _governance_key_rotate(self, _text=""):
        out = self.guild_api.key_rotate()
        self._governance_refresh_console("keys")
        return out

    def _governance_trust_claim(self, text):
        parts = (text or "").split(None, 2)
        if len(parts) < 3:
            return {"ok": 0, "error": "subject, kind and statement are needed"}
        out = self.guild_api.trust_claim(parts[0], parts[1], parts[2])
        self._governance_refresh_console("trust")
        return out

    def _governance_exclude(self, text):
        parts = (text or "").split(None, 1)
        if not parts:
            return {"ok": 0, "error": "a peer hash is needed"}
        reason = parts[1] if len(parts) > 1 else ""
        out = self.guild_api.transport_exclusion_issue(parts[0],
                                                       reason=reason)
        self._governance_refresh_console("exclusion")
        return out

    def _governance_suggest(self, text):
        body = (text or "").strip()
        case = self._governance_case()
        if not body:
            return {"ok": 0, "error": "nothing to suggest"}
        if not case:
            return {"ok": 0, "error": "open a case first"}
        out = self.guild_api.review_suggestion_add(case.get("case_id"), body)
        self._governance_open(case.get("case_id"))
        self._governance_refresh_console("automation")
        return out

    # ---- the fetching and rendering -----------------------------------------

    def _governance_refresh_console(self, section=None):
        """Re-read a section from the hub and re-render it."""
        section = section or self._gov_section
        spec = self._gov_specs().get(section)
        if spec is None:
            return
        fetch = spec[0]
        try:
            rows, answer = fetch()
            error = ""
            if isinstance(answer, dict) and answer.get("ok") == 0:
                # the hub REFUSED: show the refusal, never an empty list
                # that reads like "there is nothing here"
                error = answer.get("error") or "refused"
                rows = []
        except Exception as e:
            rows, answer, error = [], None, repr(e)
        state = self._gov_sections.setdefault(
            section, {"label": section, "rows": [], "error": "", "answer": None})
        state["rows"] = rows
        state["answer"] = answer
        state["error"] = error
        self._governance_render_section(section)

    def _governance_section_rows(self, section):
        state = self._gov_sections.get(section) or {}
        return state.get("rows") or []

    def _governance_section_error(self, section):
        state = self._gov_sections.get(section) or {}
        return state.get("error") or ""

    def _governance_render_section(self, section):
        """Render the section's rows -- and nothing the hub did not say."""
        if self._gov_content is None:
            return
        try:
            from kivy.uix.label import Label
        except Exception:
            return
        box = self._gov_content
        box.clear_widgets()
        title = Label(text=(self._gov_sections.get(section) or {}).get(
            "label", section), size_hint_y=None, height=dp(28),
            bold=True, color=self.theme_colors.get("primary", "#88c0d0"))
        box.add_widget(title)
        error = self._governance_section_error(section)
        muted = self.theme_colors.get("text_dim", "#888888")
        bright = self.theme_colors.get("text", "#eeeeee")
        if error:
            box.add_widget(Label(text="error: %s" % error[:120],
                                 size_hint_y=None, height=dp(24),
                                 color=muted))
        for text, action in self._governance_section_rows(section):
            if action is None:
                box.add_widget(Label(text=str(text)[:120], size_hint_y=None,
                                     height=dp(24), color=bright))
                continue
            button = _fancy_button("secondary", str(text)[:120],
                                   size_hint_y=None, height=dp(30))
            button.bind(on_release=lambda *_a, h=action: self._governance_run(
                h))
            box.add_widget(button)

    def _governance_run(self, action):
        """Run an action off the UI thread and show what came back."""
        text = ""
        try:
            if self._gov_input is not None:
                text = self._gov_input.text or ""
        except Exception:
            text = ""

        def work():
            try:
                out = action(text)
            except Exception as e:
                out = {"ok": 0, "error": repr(e)}
            try:
                from kivy.clock import Clock
                Clock.schedule_once(
                    lambda _dt: self._governance_report(out), 0)
            except Exception:
                pass
        import threading
        threading.Thread(target=work, daemon=True).start()

    def _governance_report(self, out):
        note = ""
        if out is None:
            note = "no answer"
        elif not out.get("ok"):
            note = "refused: %s" % (out.get("error") or "unknown")
        else:
            note = "done"
        try:
            self._set_status("governance: %s" % note)
        except Exception:
            pass
        self._governance_render_section(self._gov_section)

    # ---- the sheet -----------------------------------------------------------

    def open_governance_sheet(self, section="cases"):
        """Open the governance console: every governance surface in one
        place. Kivy is optional -- without a display the mixin still
        works and the app's own UI can drive it."""
        try:
            from kivy.clock import Clock
            from kivy.uix.boxlayout import BoxLayout
            from kivy.uix.label import Label
            from kivy.uix.modalview import ModalView
            from kivy.uix.scrollview import ScrollView
            from kivy.uix.textinput import TextInput
        except Exception as e:
            dlog("governance: no display available: %r" % (e,))
            return None
        self._governance_console_init()
        self._gov_section = section if section in self._gov_sections else "cases"

        root = BoxLayout(orientation="vertical", spacing=dp(6),
                         padding=dp(10))
        head = BoxLayout(orientation="horizontal", size_hint_y=None,
                         height=dp(36), spacing=dp(6))
        head.add_widget(Label(text="Governance", bold=True,
                              color=self.theme_colors.get("primary", "#88c0d0")))
        close = _fancy_button("secondary", "Close", size_hint_x=None,
                              width=dp(80))
        head.add_widget(close)
        root.add_widget(head)

        # the rail: a horizontal scroller, so nine sections fit a phone
        rail = ScrollView(do_scroll_x=True, do_scroll_y=False,
                          size_hint_y=None, height=dp(38))
        rail_box = BoxLayout(orientation="horizontal", size_hint_y=None,
                             height=dp(38), spacing=dp(4))
        rail_box.bind(width=lambda _w, _v: setattr(
            rail_box, "size_hint_x", None))
        for key, label in GOVERNANCE_SECTIONS:
            button = _fancy_button("secondary", label,
                                   size_hint=(None, None),
                                   size=(dp(96), dp(34)))
            button.bind(on_release=lambda *_a, k=key:
                        self._governance_select(k))
            rail_box.add_widget(button)
        rail.add_widget(rail_box)
        root.add_widget(rail)

        content_scroll = ScrollView(do_scroll_x=False)
        content = BoxLayout(orientation="vertical", size_hint_y=None,
                            spacing=dp(2))
        content.bind(minimum_height=content.setter("height"))
        content_scroll.add_widget(content)
        root.add_widget(content_scroll)
        self._gov_content = content

        # the input line and the section's action
        foot = BoxLayout(orientation="horizontal", size_hint_y=None,
                         height=dp(38), spacing=dp(4))
        entry = TextInput(multiline=False, hint_text="input for this section")
        foot.add_widget(entry)
        act = _fancy_button("primary", "Apply", size_hint_x=None,
                            width=dp(80))
        foot.add_widget(act)
        root.add_widget(foot)
        self._gov_input = entry

        # ModalView has NO content property -- the box is ADDED as a child
        sheet = ModalView(size_hint=(0.95, 0.92), auto_dismiss=False)
        sheet.add_widget(root)
        self._gov_sheet = sheet

        def do_action(*_a):
            text = entry.text or ""
            spec = self._gov_specs().get(self._gov_section)
            if spec is None:
                return
            action = spec[2]
            try:
                out = action(text)
            except Exception as e:
                out = {"ok": 0, "error": repr(e)}
            self._governance_report(out)

        def do_refresh(*_a):
            def work():
                try:
                    self._governance_refresh_console(self._gov_section)
                except Exception:
                    pass
            import threading
            threading.Thread(target=work, daemon=True).start()

        act.bind(on_release=do_action)
        close.bind(on_release=lambda *_a: sheet.dismiss())
        sheet.bind(on_dismiss=lambda *_a: setattr(self, "_gov_sheet", None))
        sheet.open()
        Clock.schedule_once(lambda _dt: self._governance_console_refresh(), 0)
        return sheet

    def _governance_console_refresh(self):
        """Fetch the current section (off the UI thread) and render it."""
        def work():
            try:
                self._governance_refresh_console(self._gov_section)
            except Exception:
                pass
        import threading
        threading.Thread(target=work, daemon=True).start()

    def _governance_select(self, section):
        """Switch sections and re-read the new one."""
        if section not in self._gov_sections:
            return
        self._gov_section = section
        self._governance_render_section(section)
        self._governance_console_refresh()


def dp(value):
    """Pixels for a dp value, without importing Kivy at module level."""
    try:
        from kivy.metrics import dp as _dp
        return _dp(value)
    except Exception:
        return float(value)
