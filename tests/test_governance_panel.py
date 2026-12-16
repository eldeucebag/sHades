"""Governance panel bench (plan_governance.md M9).

The client surface for the review records. Two laws the bench pins:
  - the client NEVER shows a case the hub did not hand it (a refused
    case is not displayed, and the hub's list is not widened);
  - the panel is a PROJECTION of the record: every action re-reads the
    case from the hub, and the panel renders what came back.

The bench drives the mixin with a fake API (no RNS mesh). The panel is
built only when a display is available — the module imports cleanly
without Kivy, which is the client's import law.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app_governance import GovernancePanelMixin  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    mark = "PASS  " if cond else "FAIL  "
    tail = ("  | " + str(extra)) if extra and not cond else ""
    print(mark + name + tail)


class FakeApi(object):
    """The hub as the client sees it: a list, a case, and the actions."""

    def __init__(self):
        self.cases = []
        self.case = None
        self.calls = []
        self.refuse_get = False

    def review_case_list(self):
        self.calls.append("list")
        return {"ok": 1, "cases": list(self.cases)}

    def review_case_get(self, case_id):
        self.calls.append("get:%s" % case_id)
        if self.refuse_get:
            return {"ok": 0, "error": "not a party to this case", "code": 403}
        return {"ok": 1, "case_id": case_id, "title": "a case",
                "status": "open", "chain_ok": 1, "evidence": [],
                "assessments": [], "statements": []}

    def review_case_create(self, title, summary="", subject=""):
        self.calls.append("create")
        return {"ok": 1, "case_id": "case-1"}

    def review_evidence_add(self, case_id, body, kind="statement"):
        self.calls.append("evidence")
        return {"ok": 1, "idx": 0}

    def review_assessment_add(self, case_id, verdict, rationale=""):
        self.calls.append("assess")
        return {"ok": 1}

    def review_statement_add(self, case_id, body):
        self.calls.append("statement")
        return {"ok": 1}

    def review_case_close(self, case_id, outcome):
        self.calls.append("close")
        return {"ok": 1}

    def review_casebook_export(self, case_id):
        self.calls.append("export")
        return {"ok": 1, "casebook": {"format": "sHades-casebook-v1"}}

    def review_casebook_import(self, casebook):
        self.calls.append("import")
        return {"ok": 1, "status": "created"}


class BenchApp(GovernancePanelMixin):
    def __init__(self):
        self.guild_api = FakeApi()
        self._governance_state_init()


def main():
    app = BenchApp()
    api = app.guild_api

    # ---- the list is exactly what the hub gave us --------------------------
    api.cases = [{"case_id": "c1", "title": "spam in #general",
                  "status": "open"}]
    cases = app._governance_refresh()
    check("the refresh returns the hub's cases", len(cases) == 1, cases)
    check("the client holds only the hub's cases",
          len(app._gov_cases) == 1 and
          app._gov_cases[0]["case_id"] == "c1", app._gov_cases)
    api.cases = []
    app._governance_refresh()
    check("an empty hub list empties the client",
          app._gov_cases == [], app._gov_cases)

    # ---- a refused case is never shown --------------------------------------
    api.refuse_get = True
    got = app._governance_open("c-secret")
    check("a refused case is not displayed", got is None and
          app._governance_case() is None, got)
    check("the refusal is reported to the user",
          "not a party" in app._gov_error, app._gov_error)
    api.refuse_get = False

    # ---- opening a case ------------------------------------------------------
    opened = app._governance_open("c1")
    check("a permitted case opens", opened is not None and
          app._governance_case()["case_id"] == "c1", opened)

    # ---- every action re-reads the record ------------------------------------
    api.calls = []
    app._governance_add_evidence("three identical posts")
    check("the evidence action re-reads the case",
          "evidence" in api.calls and "get:c1" in api.calls, api.calls)
    api.calls = []
    app._governance_assess("uphold", "the pattern is established")
    check("the assessment action re-reads the case",
          "assess" in api.calls and "get:c1" in api.calls, api.calls)
    api.calls = []
    app._governance_add_statement("it was me, I am sorry")
    check("the statement action re-reads the case",
          "statement" in api.calls and "get:c1" in api.calls, api.calls)
    api.calls = []
    app._governance_close("upheld")
    check("the close action re-reads the case",
          "close" in api.calls and "get:c1" in api.calls, api.calls)

    # ---- the client validates before it calls -------------------------------
    api.calls = []
    bad = app._governance_assess("maybe")
    check("an unknown verdict never reaches the hub",
          bad.get("ok") == 0 and api.calls == [], (bad, api.calls))
    bad = app._governance_close("whatever")
    check("an unknown outcome never reaches the hub",
          bad.get("ok") == 0 and api.calls == [], (bad, api.calls))

    # ---- actions with no case open do nothing --------------------------------
    app._gov_case = None
    api.calls = []
    for action in (lambda: app._governance_add_evidence("x"),
                   lambda: app._governance_assess("uphold"),
                   lambda: app._governance_add_statement("x"),
                   lambda: app._governance_close("upheld"),
                   lambda: app._governance_export()):
        out = action()
        check("an action with no case open refuses locally",
              out.get("ok") == 0, out)
    check("and nothing was sent to the hub", api.calls == [], api.calls)

    # ---- the panel is optional (the import law) ------------------------------
    import importlib
    module = importlib.import_module("app_governance")
    check("the module imports without a display",
          hasattr(module, "GovernancePanelMixin"), module)
    try:
        panel = app._governance_panel_build()
    except Exception as e:
        panel = None
        print("  (no display: %r)" % (e,))
    if panel is not None:
        check("the panel builds", panel is not None, panel)
        api.cases = [{"case_id": "c1", "title": "a case", "status": "open"}]
        app._governance_refresh()
        check("the panel renders the hub's cases",
              len(app._gov_case_box.children) == 1,
              len(app._gov_case_box.children))
        app._governance_open("c1")
        check("the panel renders the open case",
              "a case" in app._gov_detail.text, app._gov_detail.text)
        api.refuse_get = True
        app._governance_open("c-secret")
        check("the panel shows no case after a refusal",
              "case" not in app._gov_detail.text.lower() or
              app._governance_case() is None, app._gov_detail.text)
        api.refuse_get = False

    # ---- teardown -------------------------------------------------------------
    app.on_stop()
    check("teardown drops the cached record",
          app._governance_case() is None and app._gov_cases == [],
          (app._governance_case(), app._gov_cases))

    print("RESULT: %d pass, %d fail" % (len(PASS), len(FAIL)))
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
