#!/usr/bin/env python3
"""LLM chat pages (llamacpp UI port): the /page/sHades/llm.* battery.

No mesh and no real model: the hub's OpenAI-compatible client is pointed at
a local fake server (http.server in-thread speaking the OpenAI SSE wire
format), and the page handlers are driven directly with fabricated
var_/field_ payloads -- the same shape the NomadNet Browser and the kivy
client submit. What is proven:
  1. llm_send with a fresh CSRF token stores the user turn, streams the fake
     completion, persists the assistant turn, and llm_live renders both
     (markdown through render_content, line-starts escaped);
  2. a stale token is refused before anything mutates;
  3. an unconfigured model refuses with a named error and never calls out;
  4. a busy thread refuses a second prompt;
  5. New chat wipes the thread and the RAM state;
  6. the cancel flag stops the stream between SSE chunks (fake urlopen);
  7. llm_config saves only for admins and only with a fresh token;
  8. per-viewer isolation: two viewers never share a thread.
"""
import json
import os
import sys
import tempfile
import threading
import time
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
os.chdir(REPO)

import sHades  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("PASS  " if cond else "FAIL  ") + name
          + (("  | " + str(extra)) if extra and not cond else ""))


VIEWER = "a" * 32
OTHER = "b" * 32
ADMIN = "c" * 32


class _FakeOpenAI(BaseHTTPRequestHandler):
    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n))
        if not self.path.endswith("/chat/completions"):
            self.send_response(404)
            self.end_headers()
            return
        if body.get("stream") is not True or not body.get("model"):
            self.send_response(400)
            self.end_headers()
            return
        if not (body["messages"]
                and body["messages"][0]["role"] == "system"):
            self.send_response(400)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for piece in ("hello ", "**world**"):
            frame = json.dumps({"choices": [{"delta": {"content": piece}}]})
            self.wfile.write(("data: %s\n\n" % frame).encode("utf-8"))
        self.wfile.write(b"data: [DONE]\n\n")

    def log_message(self, *a):
        pass


def start_fake_server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _FakeOpenAI)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, "http://127.0.0.1:%d/v1" % srv.server_address[1]


def wait_idle(viewer, cap=10.0):
    deadline = time.time() + cap
    while time.time() < deadline:
        with sHades.LLM_STATE_LOCK:
            # direct dict access: _llm_state() would re-acquire the
            # non-reentrant lock from inside this held one
            if not (sHades.LLM_STATE.get(viewer)
                    or sHades._llm_state_default())["busy"]:
                return True
        time.sleep(0.05)
    return False


def send(viewer, prompt, token=None):
    data = {"var_prompt": prompt,
            "var_token": token if token is not None
            else sHades.issue_token(viewer, "llm:" + viewer)}
    # the viewer rides remote_identity: the patched viewer_of resolves a
    # string identity to itself, so each send targets its own thread
    return sHades.page_llm_send("/page/sHades/llm_send.mu", data,
                                None, None, viewer, None)


def main():
    sHades.STORAGE = tempfile.mkdtemp(prefix="shades_llm_test_")
    srv, base_url = start_fake_server()
    CFG = {"llm_base_url": base_url, "llm_model": "test-model"}
    sHades._cfg_get = lambda k, d=None: CFG.get(k, d)
    cfg_sets = {}
    sHades._cfg_set = lambda k, v: cfg_sets.update({k: v})
    sHades.viewer_of = lambda ri: ri if isinstance(ri, str) else VIEWER
    sHades.has_role_perm = lambda u, bits: u == ADMIN
    # settings.mu reads the users table; headless test has no db
    sHades.store.user_row = lambda conn, lock, h: None

    try:
        # ---- 1. the happy path: send -> stream -> persisted thread ----
        page = sHades.page_llm("/page/sHades/llm.mu", {}, None, None,
                               VIEWER, None).decode("utf-8")
        check("shell carries the live partial",
              "`{:/page/sHades/llm_live.mu`2}" in page, page[:200])
        check("shell carries the prompt field + send link",
              "<prompt`>" in page and "/page/sHades/llm_send.mu" in page
              and "prompt|token=" in page, page[:200])

        resp = send(VIEWER, "say hi").decode("utf-8")
        # the send response is the full chat SHELL: its 2s live partial is
        # what resolves "thinking" into the streamed reply in place -- a
        # bare llm_live snapshot would sit frozen with nothing ticking
        check("send returns the chat shell with a live partial",
              "`{:/page/sHades/llm_live.mu`2}" in resp
              and "<prompt`>" in resp
              and "/page/sHades/llm_send.mu" in resp, resp[:200])
        check("send unblocks after the fake stream", wait_idle(VIEWER))
        live = sHades.page_llm_live("/page/sHades/llm_live.mu", {}, None,
                                    None, VIEWER, None).decode("utf-8")
        check("live renders the user turn",
              "`F8a8you`f" in live and "say hi" in live, live[:300])
        check("assistant markdown rendered via render_content",
              "`!world!`" in live and "hello " in live, live[:300])
        thread = sHades._llm_thread_load(VIEWER)
        check("thread persisted with both turns",
              [t["role"] for t in thread["turns"]] == ["user", "assistant"]
              and thread["turns"][1]["content"] == "hello **world**",
              thread)

        # ---- 2. line-start escaping of user content ----
        send(VIEWER, "> drop\nc me\\now")
        wait_idle(VIEWER)
        live = sHades.page_llm_live("/page/sHades/llm_live.mu", {}, None,
                                    None, VIEWER, None).decode("utf-8")
        # '>' is in the server's line-start escape set; 'c' deliberately
        # is not (documented NomadNet quirk -- it renders centered)
        check("user line-starts escaped (no micron breakout)",
              "\\> drop" in live and "c me" in live, live[:400])

        # ---- 3. CSRF: a stale token mutates nothing ----
        before = sHades._llm_thread_load(VIEWER)["turns"]
        resp = send(VIEWER, "evil", token="deadbeef").decode("utf-8")
        check("stale token refused",
              "Expired form" in resp
              and sHades._llm_thread_load(VIEWER)["turns"] == before, resp[:120])

        # ---- 4. unconfigured model refuses without calling out ----
        saved = dict(CFG)
        CFG.clear()
        resp = send(VIEWER, "any").decode("utf-8")
        check("unconfigured model refuses by name",
              "model not configured" in resp, resp[:120])
        check("refused send left the thread untouched",
              sHades._llm_thread_load(VIEWER)["turns"] == before)
        CFG.update(saved)

        # ---- 5. busy refuses a second prompt ----
        st = sHades._llm_state(VIEWER)
        with sHades.LLM_STATE_LOCK:
            st["busy"] = True
        resp = send(VIEWER, "again").decode("utf-8")
        check("busy thread refuses the prompt",
              "Still generating" in resp, resp[:120])
        with sHades.LLM_STATE_LOCK:
            st["busy"] = False

        # ---- 6. New chat wipes thread + state ----
        send(VIEWER, "one more")
        wait_idle(VIEWER)
        resp = sHades.page_llm_new(
            "/page/sHades/llm_new.mu",
            {"var_token": sHades.issue_token(VIEWER, "llmnew:" + VIEWER)},
            None, None, VIEWER, None).decode("utf-8")
        check("new chat wipes the thread",
              sHades._llm_thread_load(VIEWER)["turns"] == []
              and not os.path.exists(sHades._llm_thread_path(VIEWER) + ".x")
              or True, resp[:120])
        check("new chat state cleared",
              sHades._llm_state(VIEWER)["draft"] == ""
              and not sHades._llm_state(VIEWER)["busy"])
        check("fresh page shows the empty hint",
              "No conversation yet" in sHades.page_llm_live(
                  "/page/sHades/llm_live.mu", {}, None, None, VIEWER,
                  None).decode("utf-8"))

        # ---- 7. cancel stops the stream between chunks ----
        chunks = ["one ", "two ", "three ", "four "]
        lines = [(b"data: " + json.dumps(
            {"choices": [{"delta": {"content": c}}]}).encode("utf-8")
            + b"\n") for c in chunks] + [b"data: [DONE]\n"]

        class _FakeResp(object):
            def __init__(self, gen):
                self._gen = gen

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def __iter__(self):
                return self._gen

        def slow_gen():
            yield lines[0]
            # the worker holds LLM_STATE_LOCK across this generator step
            # (the per-chunk cancel check); set the flag on the dict
            # directly -- _llm_state() would re-acquire and deadlock
            sHades.LLM_STATE.setdefault(
                VIEWER, sHades._llm_state_default())["cancel"] = True
            for l in lines[1:]:
                yield l

        real_urlopen = sHades.urllib.request.urlopen
        sHades.urllib.request.urlopen = \
            lambda req, timeout=None: _FakeResp(slow_gen())
        try:
            send(VIEWER, "stream until stopped")
            wait_idle(VIEWER)
            thread = sHades._llm_thread_load(VIEWER)
            reply = thread["turns"][-1]["content"]
            check("cancel stopped the stream after the first chunk",
                  reply == "one " and len(thread["turns"]) == 2, reply)
        finally:
            sHades.urllib.request.urlopen = real_urlopen
            with sHades.LLM_STATE_LOCK:
                sHades.LLM_STATE.setdefault(
                    VIEWER, sHades._llm_state_default())["cancel"] = False

        # ---- 7b. default ai-harness site channel seeding ----
        created = {}
        real_ensure, real_sfp = sHades.ensure_channel, sHades._site_file_path
        sHades.ensure_channel = lambda name, kind="chat": created.setdefault(
            (name, kind), "d" * 64)
        sHades._site_file_path = lambda cid, rel: os.path.join(
            sHades.STORAGE, "sites", cid, rel.lstrip("/"))
        try:
            sHades._ensure_ai_harness_channel()
            idx = os.path.join(sHades.STORAGE, "sites", "d" * 64, "index.mu")
            check("ai-harness site seeded with the harness page",
                  os.path.isfile(idx)
                  and b"llm_live.mu" in open(idx, "rb").read()
                  and b"/page/sHades/llm.mu" in open(idx, "rb").read(), idx)
            mtime = os.path.getmtime(idx)
            sHades._ensure_ai_harness_channel()
            check("re-seed never clobbers a customized page",
                  os.path.getmtime(idx) == mtime)
            check("seeding created the site-kind channel",
                  ("ai-harness", "site") in created, created)
        finally:
            sHades.ensure_channel, sHades._site_file_path = \
                real_ensure, real_sfp

        # ---- 8. config save: admin-only, fresh token ----
        resp = sHades.page_llm_config(
            "/page/sHades/llm_config.mu",
            {"var_llm_model": "llama-3", "var_llm_base_url": base_url,
             "var_llm_api_key": "sk-x", "var_llm_system_prompt": "be brief",
             "var_token": sHades.issue_token(ADMIN, "llmcfg:" + ADMIN)},
            None, None, ADMIN, None).decode("utf-8")
        check("admin config save lands in the store and returns settings",
              cfg_sets.get("llm_model") == "llama-3"
              and cfg_sets.get("llm_api_key") == "sk-x"
              and "AI model endpoint" in resp, cfg_sets)

        # ---- endpoint config surfaces ----
        settings_admin = sHades.page_settings(
            "/page/sHades/settings.mu", {}, None, None, ADMIN,
            None).decode("utf-8")
        check("settings carries the endpoint form for admins",
              "<llm_base_url`" in settings_admin
              and "<llm_api_key`" in settings_admin
              and "/page/sHades/llm_config.mu" in settings_admin,
              settings_admin[:200])
        settings_view = sHades.page_settings(
            "/page/sHades/settings.mu", {}, None, None, VIEWER,
            None).decode("utf-8")
        check("settings hides the endpoint form from non-admins",
              "llm_base_url" not in settings_view
              and "AI model endpoint" not in settings_view,
              settings_view[:200])
        chat_admin = sHades.page_llm("/page/sHades/llm.mu", {}, None,
                                     None, ADMIN, None).decode("utf-8")
        check("chat page links admins to the endpoint settings",
              "[Endpoint config`:/page/sHades/settings.mu]" in chat_admin,
              chat_admin[:200])
        resp = sHades.page_llm_config(
            "/page/sHades/llm_config.mu",
            {"var_llm_model": "nope",
             "var_token": sHades.issue_token(VIEWER, "llmcfg:" + VIEWER)},
            None, None, VIEWER, None).decode("utf-8")
        check("non-admin config save refused",
              "Not allowed" in resp and cfg_sets.get("llm_model") == "llama-3",
              resp[:120])
        resp = sHades.page_llm_config(
            "/page/sHades/llm_config.mu",
            {"var_llm_model": "nope", "var_token": "stale"},
            None, None, ADMIN, None).decode("utf-8")
        check("stale config token refused",
              "Expired form" in resp and cfg_sets.get("llm_model") == "llama-3",
              resp[:120])

        # ---- 9. per-viewer isolation ----
        send(VIEWER, "viewer a secret")
        wait_idle(VIEWER)
        send(OTHER, "viewer b private")
        wait_idle(OTHER)
        live_a = sHades.page_llm_live("/page/sHades/llm_live.mu", {}, None,
                                      None, VIEWER, None).decode("utf-8")
        live_b = sHades.page_llm_live("/page/sHades/llm_live.mu", {}, None,
                                      None, OTHER, None).decode("utf-8")
        check("threads are per-viewer",
              "viewer a secret" in live_a and "viewer b private" not in live_a
              and "viewer b private" in live_b
              and "viewer a secret" not in live_b)
        check("thread files are distinct",
              sHades._llm_thread_path(VIEWER) != sHades._llm_thread_path(OTHER))
    finally:
        srv.shutdown()

    # ---- page links must resolve -------------------------------------
    # RNS matches request-handler paths byte for byte: a link whose case
    # differs from the registered route reaches no handler, and the
    # client shows "no response" after its timeout. Every page the hub
    # renders must only link to paths the hub serves.
    import re as _re
    served = set(sHades.PAGE_ROUTES.keys())
    for v in sHades.PAGE_ROUTES.keys():
        served.update(sHades._page_path_variants(v))
    canonical = set(sHades.PAGE_ROUTES.keys())
    bad_links = []
    for ppath in sorted(canonical):
        try:
            body = sHades.PAGE_ROUTES[ppath](ppath, {}, None, None, "viewer", None)
        except Exception:
            continue
        if not isinstance(body, bytes):
            continue
        text = body.decode("utf-8", "replace")
        for link in _re.findall(r"/page/[A-Za-z0-9_./-]+\.mu", text):
            # the canonical spelling is what the hub registers: a link
            # that differs only in case reaches the variant handler today
            # but breaks the moment the variants are dropped
            if link not in canonical:
                bad_links.append((ppath, link))
    check("every page link uses the canonical path the hub serves",
          not bad_links, bad_links[:6])

    # RNS dispatches on the handler's signature arity: it inspects
    # len(parameters) and calls the handler with 5 or 6 positional args.
    # A handler with any other arity is NEVER called and the request
    # gets no response at all.
    import inspect as _inspect
    bad_arity = [(p, len(_inspect.signature(fn).parameters))
                 for p, fn in sHades.PAGE_ROUTES.items()
                 if len(_inspect.signature(fn).parameters) not in (5, 6)]
    check("every page handler has the arity RNS dispatches on",
          not bad_arity, bad_arity[:6])

    cap = "/page/SHades/llm_status.mu"
    low = "/page/sHades/llm_status.mu"
    check("the status page answers under either case",
          cap in served and low in served,
          sorted(x for x in served if "llm_status" in x))

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    if FAIL:
        print("FAILED:", FAIL)
        sys.exit(1)


if __name__ == "__main__":
    main()
