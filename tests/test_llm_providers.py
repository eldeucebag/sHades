#!/usr/bin/env python3
"""LLM provider profiles (plan_ai.md §4): the declarative endpoint layer.

No mesh and no real model: the store rides a temp guild DB, the probe and
the generate path point at local fake servers, and the admin pages are
driven directly with fabricated var_/field_ payloads. What is proven:
  1. store CRUD: add/get/list (token length, never the token), activate
     switches exactly one profile, delete demotes;
  2. _llm_cfg(): no profile -> legacy llm_* keys; an active profile wins
     over them; models_url defaults to {base_url}/models; auth_type rides;
  3. the probe: parses the OpenAI /models shape, sends the bearer header
     only for auth_type api_key, reports transport errors;
  4. the admin pages: non-admins refused, stale tokens refused, save
     validates the name, a blank token keeps the stored one, activate/
     test/delete round-trip, and the audit trail records the actions;
  5. generation uses the ACTIVE profile's endpoint end to end.
"""
import json
import os
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
os.chdir(REPO)

import sHades  # noqa: E402
import store  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("PASS  " if cond else "FAIL  ") + name
          + (("  | " + str(extra)) if extra and not cond else ""))


VIEWER = "a" * 32
ADMIN = "c" * 32


def wait_idle(viewer, cap=10.0):
    deadline = time.time() + cap
    while time.time() < deadline:
        with sHades.LLM_STATE_LOCK:
            if not (sHades.LLM_STATE.get(viewer)
                    or sHades._llm_state_default())["busy"]:
                return True
        time.sleep(0.05)
    return False


class _FakeEndpoint(BaseHTTPRequestHandler):
    """GET /v1/models -> OpenAI model list; POST /v1/chat/completions ->
    plain streaming answer. Captures requests for assertions."""

    seen = []   # {"method", "path", "auth"}

    def do_GET(self):
        n = int(self.headers.get("Content-Length", 0))
        if n:
            self.rfile.read(n)
        _FakeEndpoint.seen.append({"method": "GET", "path": self.path,
                                   "auth": self.headers.get("Authorization")})
        if not self.path.endswith("/models"):
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps({"data": [
            {"id": "test-model"}, {"id": "other-model"}]}).encode("utf-8"))

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n))
        _FakeEndpoint.seen.append({"method": "POST", "path": self.path,
                                   "auth": self.headers.get("Authorization"),
                                   "body": body})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        frame = {"choices": [{"delta": {"content": "profiled reply"}}]}
        self.wfile.write(("data: %s\n\n" % json.dumps(frame)).encode())
        self.wfile.write(b"data: [DONE]\n\n")

    def log_message(self, *a):
        pass


def main():
    sHades.STORAGE = tempfile.mkdtemp(prefix="shades_prov_test_")
    sHades.db = store.open_db(os.path.join(sHades.STORAGE, "guild.db"))
    sHades.viewer_of = lambda ri: ri if isinstance(ri, str) else VIEWER
    sHades.has_role_perm = lambda u, bits: u == ADMIN
    sHades.LLM_STATE.clear()
    audits = []
    sHades._audit = lambda actor, action, target, detail: audits.append(
        (actor, action, target))
    cfg_keys = {}
    sHades._cfg_get = lambda k, d=None: cfg_keys.get(k, d)
    sHades._cfg_set = lambda k, v: cfg_keys.update({k: v})
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _FakeEndpoint)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base_url = "http://127.0.0.1:%d/v1" % srv.server_address[1]
    _FakeEndpoint.seen = []

    def page(route_fn, data, viewer, token_scope="llmprov:"):
        if token_scope is not None:
            data = dict(data)
            data.setdefault("var_token",
                            sHades.issue_token(viewer, token_scope + viewer))
        return route_fn("/page/x", data, None, None, viewer, None)

    try:
        # ---- 1. store CRUD -------------------------------------------------
        store.llm_provider_add(sHades.db, sHades.db_lock, "local", base_url,
                               "", "api_key", "sekrit", "test-model")
        row = store.llm_provider_get(sHades.db, sHades.db_lock, "local")
        check("profile stored with its fields",
              row and row["base_url"] == base_url
              and row["auth_type"] == "api_key"
              and row["api_key"] == "sekrit", row)
        listing = store.llm_provider_list(sHades.db, sHades.db_lock)
        check("list exposes key length, never the key",
              listing and listing[0]["key_len"] == 6
              and "api_key" not in listing[0], listing)
        store.llm_provider_add(sHades.db, sHades.db_lock, "remote", base_url,
                               "", "none", "", "other-model")
        check("no active profile until one is set",
              store.llm_provider_active(sHades.db, sHades.db_lock) is None)
        store.llm_provider_set_active(sHades.db, sHades.db_lock, "remote")
        act = store.llm_provider_active(sHades.db, sHades.db_lock)
        check("activate switches the active profile", act
              and act["name"] == "remote", act)
        store.llm_provider_set_active(sHades.db, sHades.db_lock, "local")
        act = store.llm_provider_active(sHades.db, sHades.db_lock)
        check("activating the second demotes the first",
              act and act["name"] == "local", act)
        store.llm_provider_delete(sHades.db, sHades.db_lock, "local")
        check("deleting the active profile demotes it",
              store.llm_provider_active(sHades.db, sHades.db_lock) is None)

        # ---- 2. _llm_cfg: legacy fallback, then profile wins ---------------
        cfg_keys.update({"llm_base_url": "http://legacy:9/v1",
                         "llm_model": "legacy-model"})
        cfg = sHades._llm_cfg()
        check("no profile -> legacy keys drive the endpoint",
              cfg["base_url"] == "http://legacy:9/v1"
              and cfg["model"] == "legacy-model"
              and cfg["models_url"] == "http://legacy:9/v1/models"
              and cfg["profile"] == "", cfg)
        store.llm_provider_add(sHades.db, sHades.db_lock, "remote", base_url,
                               "", "none", "", "other-model")
        store.llm_provider_set_active(sHades.db, sHades.db_lock, "remote")
        cfg = sHades._llm_cfg()
        check("active profile shadows the legacy keys",
              cfg["base_url"] == base_url and cfg["model"] == "other-model"
              and cfg["auth_type"] == "none"
              and cfg["models_url"] == base_url + "/models"
              and cfg["profile"] == "remote", cfg)

        # ---- 3. the probe ---------------------------------------------------
        ok, ids = sHades._llm_provider_probe(
            {"models_url": base_url + "/models", "api_key": "tok",
             "auth_type": "api_key"})
        check("probe lists models from the OpenAI shape",
              ok and ids == ["test-model", "other-model"], (ok, ids))
        gets = [s for s in _FakeEndpoint.seen if s["method"] == "GET"]
        check("probe sends the bearer header for auth_type api_key",
              gets and gets[-1]["auth"] == "Bearer tok", gets[-1:])
        ok, ids = sHades._llm_provider_probe(
            {"models_url": base_url + "/models", "api_key": "tok",
             "auth_type": "none"})
        gets = [s for s in _FakeEndpoint.seen if s["method"] == "GET"]
        check("auth_type none sends no Authorization header",
              ok and gets[-1]["auth"] is None, gets[-1:])
        ok, err = sHades._llm_provider_probe(
            {"models_url": base_url + "/nope", "api_key": "",
             "auth_type": "none"})
        check("probe reports transport errors",
              not ok and "probe failed" in err, (ok, err))

        # ---- 4. the admin pages ---------------------------------------------
        resp = sHades.page_llm_providers("/p", {}, None, None, VIEWER, None)
        check("non-admin is refused the providers page",
              b"Not allowed" in resp, resp[:120])
        resp = page(sHades.page_llm_providers, {}, ADMIN)
        check("admin providers page lists profiles + the form",
              b"> AI model providers" in resp and b"remote" in resp
              and b"<prov_name`>" in resp, resp[:200])
        resp = page(sHades.page_llm_providers_save, {
            "var_prov_name": "bad name!", "var_prov_base_url": base_url},
            ADMIN)
        check("invalid profile name is refused",
              b"Invalid profile name" in resp, resp[:120])
        stale = {"var_prov_name": "x", "var_token": "stale"}
        resp = sHades.page_llm_providers_save(
            "/p", stale, None, None, ADMIN, None)
        check("stale token is refused before anything mutates",
              b"Expired form" in resp
              and store.llm_provider_get(sHades.db, sHades.db_lock,
                                         "x") is None, resp[:120])
        resp = page(sHades.page_llm_providers_save, {
            "var_prov_name": "local", "var_prov_base_url": base_url,
            "var_prov_model": "test-model", "var_prov_auth_type": "api_key",
            "var_prov_api_key": "sekrit"}, ADMIN)
        row = store.llm_provider_get(sHades.db, sHades.db_lock, "local")
        check("save creates the profile (token rides the form)",
              row and row["api_key"] == "sekrit", row)
        resp = page(sHades.page_llm_providers_save, {
            "var_prov_name": "local", "var_prov_base_url": base_url,
            "var_prov_model": "test-model", "var_prov_auth_type": "api_key",
            "var_prov_api_key": ""}, ADMIN)
        row = store.llm_provider_get(sHades.db, sHades.db_lock, "local")
        check("blank token on save keeps the stored one",
              row and row["api_key"] == "sekrit", row)
        resp = page(sHades.page_llm_providers_test,
                    {"var_name": "local"}, ADMIN)
        check("test page renders the model listing",
              b"reachable" in resp and b"test-model" in resp
              and b"other-model" in resp, resp[:300])
        resp = page(sHades.page_llm_providers_activate,
                    {"var_name": "local"}, ADMIN)
        act = store.llm_provider_active(sHades.db, sHades.db_lock)
        check("activate action flips the profile",
              act and act["name"] == "local", act)
        resp = page(sHades.page_llm_providers_delete,
                    {"var_name": "remote"}, ADMIN)
        check("delete action removes the profile",
              store.llm_provider_get(sHades.db, sHades.db_lock,
                                     "remote") is None)
        acts = [a[1] for a in audits if a[1].startswith("llm.provider")]
        check("audit trail records provider actions",
              set(acts) >= {"llm.provider.save", "llm.provider.activate",
                            "llm.provider.delete"}, acts)

        # ---- 5. generation rides the active profile -------------------------
        _FakeEndpoint.seen = []
        data = {"var_prompt": "hello",
                "var_token": sHades.issue_token(ADMIN, "llm:" + ADMIN)}
        sHades.page_llm_send("/p", data, None, None, ADMIN, None)
        check("generate unblocks on the profiled endpoint",
              wait_idle(ADMIN))
        posts = [s for s in _FakeEndpoint.seen
                 if s["method"] == "POST" and "chat" in s["path"]]
        check("chat request hit the profile's base_url",
              posts and posts[0]["path"] == "/v1/chat/completions"
              and posts[0]["auth"] == "Bearer sekrit", posts[:1])
        thread = sHades._llm_thread_load(ADMIN)
        check("the profiled reply is recorded",
              thread["turns"][-1]["content"] == "profiled reply",
              thread["turns"][-1:])
    finally:
        with sHades.LLM_STATE_LOCK:
            sHades.LLM_STATE.clear()
        srv.shutdown()

    print("providers: %d checks, %d failed" % (len(PASS) + len(FAIL),
                                               len(FAIL)))
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
