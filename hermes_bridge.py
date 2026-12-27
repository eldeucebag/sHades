#!/usr/bin/env python3
"""Hermes surface backend (ADR 0002): hub-served dynamic micron routes
for the local hermes agent, plus an agent-facing command queue.

The hub stays the renderer and the queue host; the agent on the agent
host polls for commands and posts turns back (agent-initiated only --
the hub never dials in). Routes mirror the ai-harness llm contract
(sHades.py llm.mu / llm_send.mu / llm_live.mu): one-time form tokens,
rate gate, busy gate, 2s live partial over hub-side thread storage.

Imported by sHades.py after the route machinery exists; every sHades
symbol is touched at call time except the decorators.
"""
import hashlib
import json
import os
import threading
import time
import uuid

import sys


def _host_module():
    """The live sHades module instance.

    sHades.py runs as __main__ when the service starts it, so a plain
    `import sHades` here would import a SECOND module instance and every
    route would register into its dicts while run() iterates __main__'s
    (the bridge's routes then never reach the node destination). Bind to
    whichever instance actually owns the route machinery.
    """
    mod = sys.modules.get("sHades")
    if mod is not None and hasattr(mod, "route"):
        return mod
    mod = sys.modules.get("__main__")
    if mod is not None and hasattr(mod, "route"):
        return mod
    raise RuntimeError("hermes_bridge: host sHades module not found")


sHades = _host_module()

route = sHades.route
api_route = sHades.api_route
wrap_json_api = sHades.wrap_json_api

# RLock, not Lock: several handlers call _state()/the queue helpers
# while already holding the lock, and a plain Lock would deadlock the
# serving thread (holding it forever for every later request).
LOCK = threading.RLock()
# agent-pushed state snapshot: sessions, providers, defaults (webapp
# browser data the hub cannot read for itself - the agent owns it)
SNAPSHOT = {"seen": 0.0, "webapp": False, "gateway": False,
            "default_provider": "", "default_model": "",
            "providers": [], "models": [], "sessions": []}
# viewer -> {"busy","draft","error","sid"}
STATE = {}
# global pending commands: [{"id","viewer","prompt","sid","ts"}]
QUEUE = []
# agent heartbeat, refreshed by /api/v1/hermes/reply|poll
HEARTBEAT = {"webapp": False, "gateway": False, "seen": 0.0}

MAX_TURNS = 40
DRAFT_CAP = 4000
TURN_CAP = 8000


def _state(viewer):
    with LOCK:
        st = STATE.get(viewer)
        if st is None:
            st = STATE[viewer] = {"busy": False, "draft": "",
                                  "error": "", "sid": ""}
        return st


def _hermes_dir():
    d = os.path.join(sHades.STORAGE, "hermes")
    os.makedirs(d, exist_ok=True)
    return d


def _digest(viewer):
    return hashlib.sha256((viewer or "").encode("utf-8")).hexdigest()[:32]


def _thread_path(viewer):
    return os.path.join(_hermes_dir(), _digest(viewer) + ".json")


def _thread_load(viewer):
    try:
        with open(_thread_path(viewer), encoding="utf-8") as f:
            t = json.load(f)
        if isinstance(t, dict) and isinstance(t.get("turns"), list):
            return t
    except Exception:
        pass
    return {"turns": [], "sid": ""}


def _thread_save(viewer, thread):
    path = _thread_path(viewer)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(thread, f)
    os.replace(tmp, path)


def _agent_allowed(viewer):
    raw = sHades._cfg_get("hermes_agent_hashes") or ""
    allowed = {h.strip().lower() for h in raw.split(",") if h.strip()}
    return (viewer or "").lower() in allowed


def _esc(text):
    return sHades.esc_micron_text(text or "")


def _expired():
    return (sHades.page_header() + "> Expired form\n"
            "cReload the chat and retry (one-time token).\n").encode("utf-8")


@route("/page/Hermes/chat.mu")
def page_hermes_chat(path, data, request_id, link_id, remote_identity,
                     requested_at):
    try:
        return _page_hermes_chat_inner(path, data, request_id, link_id,
                                       remote_identity, requested_at)
    except Exception as e:  # noqa: BLE001 - surface, never vanish
        sHades.RNS.log("hermes chat.mu failed: %r" % (e,),
                       sHades.RNS.LOG_ERROR)
        raise


def _page_hermes_chat_inner(path, data, request_id, link_id,
                            remote_identity, requested_at):
    sHades.RNS.log("hermes chat.mu ENTER path=%s" % (path,),
                   sHades.RNS.LOG_NOTICE)
    viewer = sHades.viewer_of(remote_identity)
    if viewer is None:
        return sHades.PAGE_IDENTITY_REQUIRED.encode("utf-8")
    st = _state(viewer)
    alive = HEARTBEAT["seen"] > time.time() - 60
    out = [sHades.page_header(), "> Hermes surface\n-\n"]
    out.append("`F8a8agent`f " + ("up" if alive else "`F555(silent)`f")
               + "  `F8a8webapp`f "
               + ("LISTENING" if HEARTBEAT["webapp"]
                  else "`F555(not running)`f") + "\n")
    # an opened session's transcript rides above the live partial: the
    # hub cannot read agent session stores, the snapshot carries them
    with LOCK:
        snap_sessions = list(SNAPSHOT.get("sessions") or [])
    sid = st.get("sid") or ""
    if sid:
        for s in snap_sessions:
            if s.get("sid") == sid:
                out.append("**%s**  `F555%s / %s`f\n"
                           % (_esc((s.get("title") or sid)[:60]),
                              _esc(s.get("provider") or "?"),
                              _esc(s.get("model") or "?")))
                for m in (s.get("msgs") or []):
                    who = "you" if m.get("role") == "user" else "hermes"
                    out.append("`F8a8%s`f %s\n"
                               % (who, _esc(m.get("content", ""))[:300]))
                break
        else:
            out.append("`F555(session %s not in the pushed snapshot)"
                       "`f\n" % _esc(sid[:16]))
    # the live subframe: thread + in-flight draft re-render every 2s,
    # which is what makes an executed turn appear without a navigation
    out.append("`{:/page/Hermes/live.mu`2}\n")
    out.append("-\n")
    token = sHades.issue_token(viewer, "hermes:" + viewer)
    out.append("`B333`<prompt`>`b  `[Send`:/page/Hermes/send.mu"
               "`prompt|token=" + token + "]\n")
    ntoken = sHades.issue_token(viewer, "hermesnew:" + viewer)
    out.append("[New chat`:/page/Hermes/new.mu`token=" + ntoken + "]")
    out.append("\n\n`[Channels`:/page/index.mu]\n")
    with LOCK:
        busy = st["busy"]
    if busy:
        stop = sHades.issue_token(viewer, "hermesstop:" + viewer)
        out.append("[Stop`:/page/Hermes/stop.mu`token=" + stop + "]")
    return "".join(out).encode("utf-8")


@route("/page/Hermes/send.mu")
def page_hermes_send(path, data, request_id, link_id, remote_identity,
                     requested_at):
    viewer = sHades.viewer_of(remote_identity)
    if viewer is None:
        return sHades.PAGE_IDENTITY_REQUIRED.encode("utf-8")
    prompt = (sHades.get_data(data, "prompt") or "").strip()
    token = sHades.get_data(data, "token") or ""
    if not sHades.check_token(viewer, "hermes:" + viewer, token):
        return _expired()
    if not prompt:
        return (sHades.page_header() + "> Nothing to send\n"
                "cType a prompt first.\n").encode("utf-8")
    if not sHades.rate_ok(viewer, "_hermes"):
        return (sHades.page_header() + "> Slow down\n"
                "cRate limit: too many prompts per minute.\n"
                ).encode("utf-8")
    with LOCK:
        st = _state(viewer)
        if st["busy"]:
            return (sHades.page_header() + "> Agent is busy\n"
                    "cWait for the current turn, or [Stop] it first.\n"
                    ).encode("utf-8")
        st["busy"] = True
        st["draft"] = ""
        st["error"] = ""
        thread = _thread_load(viewer)
        thread["turns"].append({"role": "user",
                                "content": prompt[:sHades.MAX_CONTENT_LEN],
                                "ts": sHades.now()})
        thread["turns"] = thread["turns"][-MAX_TURNS:]
        _thread_save(viewer, thread)
        QUEUE.append({"id": uuid.uuid4().hex[:12], "viewer": viewer,
                      "prompt": prompt, "sid": thread.get("sid", ""),
                      "ts": sHades.now()})
    # return the full shell, not the bare partial: the shell's 2s live
    # partial resolves the thinking state in place (llm_send receipt)
    return page_hermes_chat(path, data, request_id, link_id,
                            remote_identity, requested_at)


@route("/page/Hermes/live.mu")
def page_hermes_live(path, data, request_id, link_id, remote_identity,
                     requested_at):
    viewer = sHades.viewer_of(remote_identity)
    if viewer is None:
        return sHades.PAGE_IDENTITY_REQUIRED.encode("utf-8")
    with LOCK:
        thread = _thread_load(viewer)
        st = dict(_state(viewer))
    if not thread["turns"] and not st["draft"] and not st["busy"]:
        return b"(no turns yet -- type a prompt below the partial)\n"
    out = []
    for t in thread["turns"]:
        who = "you" if t.get("role") == "user" else "hermes"
        out.append("`F8a8%s`f %s\n" % (who, _esc(t.get("content"))))
    if st["draft"]:
        out.append("`F555draft`f " + _esc(st["draft"][:DRAFT_CAP]) + "\n")
    if st["busy"] and not st["draft"]:
        out.append("`F555(thinking...)\n")
    if st["error"]:
        out.append("`F555error: %s\n" % _esc(st["error"]))
    return "".join(out).encode("utf-8")


@route("/page/Hermes/new.mu")
def page_hermes_new(path, data, request_id, link_id, remote_identity,
                    requested_at):
    viewer = sHades.viewer_of(remote_identity)
    if viewer is None:
        return sHades.PAGE_IDENTITY_REQUIRED.encode("utf-8")
    token = sHades.get_data(data, "token") or ""
    if not sHades.check_token(viewer, "hermesnew:" + viewer, token):
        return _expired()
    with LOCK:
        st = _state(viewer)
        st["sid"] = ""
        st["busy"] = False
        st["draft"] = ""
        st["error"] = ""
        _thread_save(viewer, {"turns": [], "sid": ""})
    return page_hermes_chat(path, data, request_id, link_id,
                            remote_identity, requested_at)


@route("/page/Hermes/stop.mu")
def page_hermes_stop(path, data, request_id, link_id, remote_identity,
                     requested_at):
    viewer = sHades.viewer_of(remote_identity)
    if viewer is None:
        return sHades.PAGE_IDENTITY_REQUIRED.encode("utf-8")
    token = sHades.get_data(data, "token") or ""
    if not sHades.check_token(viewer, "hermesstop:" + viewer, token):
        return _expired()
    with LOCK:
        st = _state(viewer)
        st["busy"] = False
        st["error"] = "stopped by user"
    return page_hermes_chat(path, data, request_id, link_id,
                            remote_identity, requested_at)


@api_route("/api/v1/hermes/state")
@wrap_json_api
def api_hermes_state(viewer, data, link_id):
    """Agent-pushed webapp state: sessions, providers, defaults."""
    if not _agent_allowed(viewer):
        return {"ok": 0, "error": "agent not allowed", "code": 403}
    snap = data.get("snapshot")
    if not isinstance(snap, dict):
        return {"ok": 0, "error": "missing snapshot", "code": 400}
    with LOCK:
        SNAPSHOT.update(snap)
        SNAPSHOT["seen"] = time.time()
        _snapshot_save()
    return {"ok": 1}


@api_route("/api/v1/hermes/diag")
@wrap_json_api
def api_hermes_diag(viewer, data, link_id):
    """Runtime introspection: which request handlers does the LIVE
    server actually hold for the Hermes routes?"""
    if not _agent_allowed(viewer):
        return {"ok": 0, "error": "agent not allowed", "code": 403}
    nd = sHades.node_destination
    paths = sorted(v[0] for v in getattr(nd, "request_handlers", {})
                   .values()) if nd is not None else []
    return {"ok": 1,
            "total": len(paths),
            "hermes": [p for p in paths if "/Hermes/" in p],
            "page_routes": len(sHades.PAGE_ROUTES)}


@api_route("/api/v1/hermes/poll")
@wrap_json_api
def api_hermes_poll(viewer, data, link_id):
    """Agent-facing: pop every pending command (global queue). The agent
    executes them on its host and answers via /api/v1/hermes/reply."""
    if not _agent_allowed(viewer):
        return {"ok": 0, "error": "agent not allowed", "code": 403}
    with LOCK:
        cmds = list(QUEUE)
        QUEUE.clear()
        for st in STATE.values():
            st["agent_seen"] = time.time()
        HEARTBEAT["seen"] = time.time()
    return {"ok": 1, "commands": cmds}


@api_route("/api/v1/hermes/reply")
@wrap_json_api
def api_hermes_reply(viewer, data, link_id):
    """Agent-facing: report draft/turn/done for one command. `viewer`
    names the member whose thread to update (echoed from the command)."""
    if not _agent_allowed(viewer):
        return {"ok": 0, "error": "agent not allowed", "code": 403}
    with LOCK:
        # heartbeat first: liveness is reported even for malformed
        # command payloads
        HEARTBEAT["seen"] = time.time()
        if data.get("webapp") is not None:
            HEARTBEAT["webapp"] = bool(data.get("webapp"))
        if data.get("gateway") is not None:
            HEARTBEAT["gateway"] = bool(data.get("gateway"))
        target = data.get("viewer")
        if not target:
            return {"ok": 1, "heartbeat": True}
        st = _state(target)
        st["agent_seen"] = time.time()
        draft = data.get("draft")
        if draft is not None:
            st["draft"] = str(draft)[:DRAFT_CAP]
        if data.get("done"):
            thread = _thread_load(target)
            turn = data.get("turn")
            if turn:
                thread["turns"].append({"role": "assistant",
                                        "content": str(turn)[:TURN_CAP],
                                        "ts": sHades.now()})
            sid = data.get("sid")
            if sid:
                thread["sid"] = sid
                st["sid"] = sid
            thread["turns"] = thread["turns"][-MAX_TURNS:]
            _thread_save(target, thread)
            st["busy"] = False
            st["draft"] = ""
            st["error"] = str(data.get("error") or "")
    return {"ok": 1}


def _snapshot_path():
    return os.path.join(_hermes_dir(), "_state.json")


def _snapshot_load():
    try:
        with open(_snapshot_path(), encoding="utf-8") as f:
            snap = json.load(f)
        if isinstance(snap, dict):
            with LOCK:
                SNAPSHOT.update(snap)
    except Exception:
        pass


def _snapshot_save():
    tmp = _snapshot_path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(SNAPSHOT, f)
    os.replace(tmp, _snapshot_path())


def _session_block():
    """Render the agent-pushed session browser from the snapshot."""
    with LOCK:
        sessions = list(SNAPSHOT.get("sessions") or [])
    out = []
    if not sessions:
        out.append("`F555(no sessions pushed yet)`f\n")
        return "".join(out)
    for s in sessions[:8]:
        title = _esc((s.get("title") or s.get("sid") or "?")[:60])
        meta = _esc("%s / %s" % (s.get("provider") or "?",
                                 s.get("model") or "?"))
        out.append("- **%s**  `F555%s`f\n" % (title, meta))
        for m in (s.get("msgs") or [])[-3:]:
            who = "you" if m.get("role") == "user" else "hermes"
            out.append("  `F555%s`f %s\n"
                       % (who, _esc(m.get("content", ""))[:160]))
    return "".join(out)


@route("/page/Hermes/index.mu")
def page_hermes_index(path, data, request_id, link_id, remote_identity,
                      requested_at):
    viewer = sHades.viewer_of(remote_identity)
    if viewer is None:
        return sHades.PAGE_IDENTITY_REQUIRED.encode("utf-8")
    with LOCK:
        snap = dict(SNAPSHOT)
    alive = snap.get("seen", 0) > time.time() - 60
    out = [sHades.page_header(), "> Hermes surface\n-\n"]
    out.append("`F8a8agent`f %s  `F8a8webapp`f %s\n"
               % ("up" if alive else "`F555(silent)`f",
                  "LISTENING" if snap.get("webapp")
                  else "`F555(not running)`f"))
    out.append("`F8a8default`f %s / %s\n-\n"
               % (_esc(snap.get("default_provider") or "?"),
                  _esc(snap.get("default_model") or "?")))
    out.append("`{:/page/Hermes/live.mu`4}\n-\n")
    out.append("**Chats**\n")
    out.append(_session_block())
    out.append("-\n")
    ntoken = sHades.issue_token(viewer, "hermesnew:" + viewer)
    ptk = sHades.issue_token(viewer, "hermesprov:" + viewer)
    out.append("[New chat`:/page/Hermes/new.mu`token=" + ntoken + "]  ")
    out.append("[Open chat`:/page/Hermes/chat.mu]  ")
    out.append("[Providers & models`:/page/Hermes/providers.mu`token="
               + ptk + "]")
    out.append("\n\n`[Channels`:/page/index.mu]\n")
    return "".join(out).encode("utf-8")


@route("/page/Hermes/providers.mu")
def page_hermes_providers(path, data, request_id, link_id,
                          remote_identity, requested_at):
    viewer = sHades.viewer_of(remote_identity)
    if viewer is None:
        return sHades.PAGE_IDENTITY_REQUIRED.encode("utf-8")
    token = sHades.get_data(data, "token") or ""
    if token and not sHades.check_token(viewer, "hermesprov:" + viewer,
                                        token):
        return _expired()
    with LOCK:
        snap = dict(SNAPSHOT)
    out = [sHades.page_header(), "> Providers & models\n-\n"]
    cur_p = snap.get("default_provider") or "?"
    cur_m = snap.get("default_model") or "?"
    out.append("default: `F8a8%s`f / `F8a8%s`f\n-\n"
               % (_esc(cur_p), _esc(cur_m)))
    stok = sHades.issue_token(viewer, "hermesprov:" + viewer)
    for p in snap.get("providers") or []:
        slug = p.get("slug") or "?"
        creds = p.get("creds")
        mark = " (current)" if slug == cur_p else ""
        out.append("- `F8a8%s`f%s %s\n"
                   % (_esc(slug), mark,
                      "" if creds else "`F555(no credentials)`f"))
        if creds and slug != cur_p:
            # static var: there is no form field named 'provider' here
            out.append("  [Use`:/page/Hermes/set.mu`provider=" + slug
                       + "|token=" + stok + "]\n")
    out.append("-\n**Model** (new sessions; resumed sessions keep\n"
               "the provider they were created under)\n")
    out.append("`<model`>`b  `[Set model`:/page/Hermes/set.mu"
               "`model|token=" + stok + "]\n")
    for m in (snap.get("models") or [])[:10]:
        out.append("- %s\n" % _esc(m))
    out.append("-\n[Index`:/page/Hermes/index.mu]")
    return "".join(out).encode("utf-8")


@route("/page/Hermes/set.mu")
def page_hermes_set(path, data, request_id, link_id, remote_identity,
                    requested_at):
    viewer = sHades.viewer_of(remote_identity)
    if viewer is None:
        return sHades.PAGE_IDENTITY_REQUIRED.encode("utf-8")
    token = sHades.get_data(data, "token") or ""
    if not sHades.check_token(viewer, "hermesprov:" + viewer, token):
        return _expired()
    provider = (sHades.get_data(data, "provider") or "").strip()
    model = (sHades.get_data(data, "model") or "").strip()
    if not provider and not model:
        return (sHades.page_header() + "> Nothing to set\n"
                "cPick a provider or type a model first.\n").encode("utf-8")
    if not sHades.rate_ok(viewer, "_hermes"):
        return (sHades.page_header() + "> Slow down\n"
                "cRate limit.\n").encode("utf-8")
    with LOCK:
        QUEUE.append({"id": uuid.uuid4().hex[:12], "viewer": viewer,
                      "kind": "config", "provider": provider,
                      "model": model, "sid": "", "ts": sHades.now()})
    # render the follow-up page WITHOUT the consumed data: providers.mu
    # would otherwise re-check the one-time token set.mu just burned
    return page_hermes_providers(path, {}, request_id, link_id,
                                 remote_identity, requested_at)


@route("/page/Hermes/open.mu")
def page_hermes_open(path, data, request_id, link_id, remote_identity,
                     requested_at):
    """Switch the viewer's active session to a browsed one."""
    viewer = sHades.viewer_of(remote_identity)
    if viewer is None:
        return sHades.PAGE_IDENTITY_REQUIRED.encode("utf-8")
    sid = (sHades.get_data(data, "sid") or "").strip()
    if not sid:
        return (sHades.page_header() + "> No session named\n"
                "cOpen one from the chat browser.\n").encode("utf-8")
    with LOCK:
        st = _state(viewer)
        st["sid"] = sid
    return page_hermes_chat(path, data, request_id, link_id,
                            remote_identity, requested_at)


_snapshot_load()  # survive hub restarts with the last pushed snapshot

sHades.RNS.log(
    "hermes_bridge: %d page routes, %d api routes registered"
    % (sum(1 for k in sHades.PAGE_ROUTES if "/Hermes/" in k),
       sum(1 for k in getattr(sHades, "API_ROUTES", {})
           if "hermes" in k)), sHades.RNS.LOG_NOTICE)
