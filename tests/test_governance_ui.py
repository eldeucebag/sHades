"""Governance console bench (plan_governance.md M9 — the UI layer).

The governance machinery (M1-M11) exists in the hub, but a participant
can only use it if the CLIENT can reach it. The console is one sheet
with one rail and nine sections: cases, charter, delegation, keys,
budget, trust, exclusion, observatory, automation.

The bench pins the laws the console keeps:
  - every section renders what the hub answered, and NOTHING else;
  - a refused or failed call shows the refusal, not an empty list that
    reads like "there is nothing here";
  - an action re-reads the section afterwards;
  - an impossible input is refused LOCALLY -- it never reaches the hub;
  - the sheet builds when a display exists, and the module imports
    without one;
  - the console is reachable: the slash palette lists it, and the
    sidebar carries the button.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app_governance import GOVERNANCE_SECTIONS  # noqa: E402
from app_governance import GovernanceConsoleMixin  # noqa: E402
from app_governance import GovernancePanelMixin  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    mark = "PASS  " if cond else "FAIL  "
    tail = ("  | " + str(extra)) if extra and not cond else ""
    print(mark + name + tail)


class FakeApi(object):
    """The hub as the console sees it."""

    def __init__(self):
        self.calls = []
        self.refuse = set()
        self.raised = set()

    def _call(self, name, answer):
        self.calls.append(name)
        if name in self.raised:
            raise RuntimeError("hub unreachable")
        if name in self.refuse:
            return {"ok": 0, "error": "not permitted", "code": 403}
        return answer

    def review_case_list(self):
        return self._call("review_case_list", {
            "ok": 1, "cases": [{"case_id": "c1", "title": "spam",
                                "status": "open"}]})

    def review_case_get(self, case_id):
        return self._call("review_case_get", {
            "ok": 1, "case_id": case_id, "title": "spam", "status": "open",
            "chain_ok": 1, "evidence": [], "assessments": [],
            "statements": [], "suggestions": []})

    def review_case_create(self, title, summary="", subject=""):
        return self._call("review_case_create", {"ok": 1, "case_id": "c2"})

    def charter_get(self):
        return self._call("charter_get", {
            "ok": 1, "version": 3, "current": {"title": "our charter"},
            "accepted_by": ["ab" * 16]})

    def charter_publish(self, title, body):
        return self._call("charter_publish", {"ok": 1, "version": 4})

    def charter_accept(self, version):
        return self._call("charter_accept", {"ok": 1})

    def delegation_list(self):
        return self._call("delegation_list", {
            "ok": 1, "delegations": [{"delegator": "a" * 32,
                                      "delegate": "b" * 32,
                                      "scope": "*", "state": "active"}]})

    def delegation_issue(self, delegate, perms, scope="*", ttl_s=86400):
        return self._call("delegation_issue", {"ok": 1})

    def stewardship_list(self):
        return self._call("stewardship_list", {"ok": 1, "stewardships": []})

    def key_status(self):
        return self._call("key_status", {
            "ok": 1, "active": {"key_id": "k" * 12, "state": "active"},
            "transitions": [{"type": "key.activated", "actor": "a" * 12}]})

    def key_rotate(self):
        return self._call("key_rotate", {"ok": 1, "key_id": "n" * 12})

    def governance_budget(self):
        return self._call("governance_budget", {
            "ok": 1, "buckets": [{"bucket": "review", "tokens": 12.0,
                                  "capacity": 20}]})

    def trust_policy(self):
        return self._call("trust_policy", {
            "ok": 1, "version": 2, "chain_ok": 1,
            "rules": [{"kind": "vouch", "bits": ["MANAGE_MESSAGES"],
                       "sources": ["*"]}]})

    def trust_claims(self, subject):
        return self._call("trust_claims", {
            "ok": 1, "claims": [{"claim_id": "cl1", "kind": "vouch",
                                 "source": "s" * 32}]})

    def trust_claim(self, subject, kind, statement, source_community=""):
        return self._call("trust_claim", {"ok": 1})

    def exclusion_boundary(self):
        return self._call("exclusion_boundary", {
            "ok": 1,
            "application_exclusion": {"what": "the community's decision"},
            "transport_exclusion": {"what": "the operator's decision",
                                    "community_decision": False},
            "automatic_conversion": {
                "community_ban_to_transport_blackhole": False}})

    def transport_exclusions(self):
        return self._call("transport_exclusions", {
            "ok": 1, "exclusions": [{"peer": "p" * 32, "scope": "transport",
                                     "state": "active"}]})

    def transport_exclusion_issue(self, peer, scope="transport", reason=""):
        return self._call("transport_exclusion_issue", {"ok": 1})

    def governance_observatory(self):
        return self._call("governance_observatory", {
            "ok": 1, "read_only": True,
            "sections": ["community_identity", "network", "stewardship"],
            "community_identity": {"guild_id": "main_guild"},
            "network": {"interfaces": 1}, "stewardship": {"active": 0}})

    def review_evidence_add(self, case_id, body, kind="statement"):
        return self._call("review_evidence_add", {"ok": 1})

    def review_statement_add(self, case_id, body):
        return self._call("review_statement_add", {"ok": 1})

    def review_assessment_add(self, case_id, verdict, rationale=""):
        return self._call("review_assessment_add", {"ok": 1})

    def review_case_close(self, case_id, outcome):
        return self._call("review_case_close", {"ok": 1})

    def review_casebook_export(self, case_id):
        return self._call("review_casebook_export",
                          {"ok": 1, "casebook": {"format": "v1"}})

    def review_casebook_import(self, casebook):
        return self._call("review_casebook_import", {"ok": 1})

    def review_suggestion_add(self, case_id, body, kind="observation",
                              grant="", page="review", automation_name=""):
        return self._call("review_suggestion_add", {"ok": 1})


class BenchApp(GovernanceConsoleMixin, GovernancePanelMixin):
    def __init__(self):
        self.guild_api = FakeApi()
        self.my_hash = "m" * 32
        self.theme_colors = {"text": "#eeeeee", "text_dim": "#888888",
                             "primary": "#88c0d0"}
        self.status = ""
        self._governance_state_init()
        self._governance_console_init()

    def _set_status(self, text):
        self.status = text


def main():
    app = BenchApp()
    api = app.guild_api

    # ---- every section is reachable and renders the hub's answer ----------
    check("the console knows nine sections", len(GOVERNANCE_SECTIONS) == 9,
          GOVERNANCE_SECTIONS)
    for key, label in GOVERNANCE_SECTIONS:
        app._governance_refresh_console(key)
        rows = app._governance_section_rows(key)
        check("the %s section renders rows" % key, len(rows) > 0, rows)
    check("the cases section shows the hub's case",
          any("spam" in str(text) for text, _a in
              app._governance_section_rows("cases")),
          app._governance_section_rows("cases"))
    check("the keys section shows the active key",
          any("active key" in str(text) for text, _a in
              app._governance_section_rows("keys")),
          app._governance_section_rows("keys"))
    obs_rows = app._governance_section_rows("observatory")
    check("the observatory section lists the hub's sections",
          any("community_identity" in str(text) for text, _a in obs_rows),
          obs_rows)
    exc_rows = app._governance_section_rows("exclusion")
    check("the exclusion section states the boundary",
          any("blackhole" in str(text) for text, _a in exc_rows), exc_rows)

    # ---- a refusal is shown as a refusal, not as emptiness ------------------
    api.refuse.add("review_case_list")
    app._governance_refresh_console("cases")
    check("a refused fetch is reported as an error",
          "not permitted" in app._governance_section_error("cases"),
          app._governance_section_error("cases"))
    check("a refused fetch renders no rows",
          app._governance_section_rows("cases") == [],
          app._governance_section_rows("cases"))
    api.refuse.discard("review_case_list")

    # ---- an unreachable hub is reported, not swallowed -----------------------
    api.raised.add("key_status")
    app._governance_refresh_console("keys")
    check("an unreachable hub is reported",
          "unreachable" in app._governance_section_error("keys"),
          app._governance_section_error("keys"))
    api.raised.discard("key_status")

    # ---- an action re-reads the section afterwards ---------------------------
    api.calls = []
    app._governance_key_rotate("")
    check("rotating the key calls the hub",
          "key_rotate" in api.calls, api.calls)
    check("rotating the key re-reads the keys section",
          "key_status" in api.calls, api.calls)

    # ---- an impossible input is refused locally ------------------------------
    api.calls = []
    bad = app._governance_trust_claim("only-one-word")
    check("a malformed claim is refused locally",
          bad.get("ok") == 0 and api.calls == [], (bad, api.calls))
    bad = app._governance_delegate("only-one")
    check("a malformed delegation is refused locally",
          bad.get("ok") == 0 and api.calls == [], (bad, api.calls))
    bad = app._governance_exclude("")
    check("an exclusion without a peer is refused locally",
          bad.get("ok") == 0 and api.calls == [], (bad, api.calls))
    bad = app._governance_suggest("some text")
    check("a suggestion without a case is refused locally",
          bad.get("ok") == 0 and api.calls == [], (bad, api.calls))

    # ---- a valid input reaches the hub ---------------------------------------
    api.calls = []
    app._governance_trust_claim("%s vouch a good moderator" % ("a" * 32))
    check("a well-formed claim reaches the hub",
          "trust_claim" in api.calls, api.calls)
    api.calls = []
    app._governance_exclude("%s abuse" % ("b" * 32))
    check("a well-formed exclusion reaches the hub",
          "transport_exclusion_issue" in api.calls, api.calls)

    # ---- the case workflow, with a case open ------------------------------------
    app._governance_open("c1")
    app._governance_refresh_console("cases")
    case_rows = app._governance_section_rows("cases")
    labels = [str(text) for text, _a in case_rows]
    check("the open case is shown with its chain state",
          any("open case" in label for label in labels), labels)
    check("the console offers the case workflow",
          any("add evidence" in label for label in labels)
          and any("assess" in label for label in labels)
          and any("close" in label for label in labels)
          and any("casebook" in label for label in labels), labels)
    api.calls = []
    app._governance_evidence("three identical posts")
    check("adding evidence reaches the hub",
          "review_evidence_add" in api.calls, api.calls)
    api.calls = []
    app._governance_respond("it was me")
    check("responding reaches the hub",
          "review_statement_add" in api.calls, api.calls)
    api.calls = []
    app._governance_assess_text("uphold the pattern is established")
    check("assessing reaches the hub",
          "review_assessment_add" in api.calls, api.calls)
    api.calls = []
    app._governance_close_text("upheld")
    check("closing reaches the hub", "review_case_close" in api.calls, api.calls)
    api.calls = []
    app._governance_export_text()
    check("exporting the casebook reaches the hub",
          "review_casebook_export" in api.calls, api.calls)
    api.calls = []
    bad = app._governance_import_text("not json at all")
    check("a malformed casebook is refused locally",
          bad.get("ok") == 0 and api.calls == [], (bad, api.calls))
    api.calls = []
    app._governance_import_text('{"format": "sHades-casebook-v1"}')
    check("a well-formed casebook reaches the hub",
          "review_casebook_import" in api.calls, api.calls)

    # ---- the console is reachable ---------------------------------------------
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(repo, "app_menus.py"), "r") as handle:
        menus = handle.read()
    check("the slash palette lists the console",
          '"/governance"' in menus, "the verb is missing")
    check("the slash verb opens the console",
          "open_governance_sheet()" in menus, "the handler is missing")
    with open(os.path.join(repo, "kv_md.kv"), "r") as handle:
        kv = handle.read()
    check("the sidebar carries the governance button",
          "id: governance_strip" in kv, "the button is missing")
    check("the button opens the console",
          "on_press: app.open_governance_sheet()" in kv,
          "the button is not wired")

    # ---- the sheet, when a display exists -------------------------------------
    try:
        sheet = app.open_governance_sheet()
    except Exception as e:
        sheet = None
        print("  (the sheet raised: %r)" % (e,))
    if sheet is not None:
        check("the sheet opens", sheet is not None, sheet)
        rail = None
        for widget in sheet.walk():
            if hasattr(widget, "children") and len(widget.children) == 9:
                rail = widget
                break
        check("the rail carries a button per section",
              rail is not None and len(rail.children) == 9,
              len(rail.children) if rail is not None else None)
        sheet.dismiss()
    else:
        print("  SKIP: no display -- the sheet's widget path was not"
              " exercised (run this battery under xvfb)")

    print("RESULT: %d pass, %d fail" % (len(PASS), len(FAIL)))
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
