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
            from kivy.uix.button import Button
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
            button = Button(text=label, size_hint_x=None, width=dp(90))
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
        try:
            from kivy.uix.button import Button
        except Exception:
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
            button = Button(text=label, size_hint_y=None, height=dp(28))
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


def dp(value):
    """Pixels for a dp value, without importing Kivy at module level."""
    try:
        from kivy.metrics import dp as _dp
        return _dp(value)
    except Exception:
        return float(value)
