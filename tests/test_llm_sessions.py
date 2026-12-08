#!/usr/bin/env python3
"""Per-user harness sessions, host side, tied into the micron pages.

A member may have several sessions: each is its own conversation with its
own thread file and its own transcript slice, and the chat page talks to
whichever one is active. This battery pins:

  1. a member gets a default session, and it is theirs alone;
  2. two members never see each other's sessions;
  3. a session's thread is separate: switching shows that session's
     conversation and nothing else;
  4. the durable transcript carries the session id, and search_history
     stays per member;
  5. the sessions page lists THIS member's sessions (and only theirs),
     with the active one marked;
  6. new / open / delete work, and a foreign session id is refused;
  7. the pre-session thread file is adopted by the default session, so an
     existing conversation survives the upgrade;
  8. the chat page and the status page show the session.
"""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.chdir(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import sHades  # noqa: E402

PASS, FAIL = [], []

VIEWER = "a" * 32
OTHER = "c" * 32


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("PASS  " if cond else "FAIL  ") + name
          + (("  | " + str(extra)) if extra and not cond else ""))


def main():
    sHades.STORAGE = tempfile.mkdtemp(prefix="shades_sessions_")
    sHades.db = sHades.store.open_db(os.path.join(sHades.STORAGE, "g.db"))
    sHades.db_lock = __import__("threading").Lock()
    sHades.viewer_of = lambda ri: ri if isinstance(ri, str) else VIEWER

    # ---- 1. a member gets a default session ------------------------------
    sid = sHades._llm_session_active(VIEWER)
    check("1 a member gets a default session", sid == "main", sid)
    rows = sHades._llm_session_list(VIEWER)
    check("1b the default session is listed for its owner",
          any(r["sid"] == "main" for r in rows), rows)

    # ---- 2. members are isolated -----------------------------------------
    other_sid = sHades._llm_session_active(OTHER)
    check("2 another member gets their own session",
          other_sid == "main" and other_sid != "nonsense", other_sid)
    sHades.store.llm_session_create(sHades.db, sHades.db_lock, OTHER, "theirs")
    mine = [r["sid"] for r in sHades._llm_session_list(VIEWER)]
    theirs = [r["sid"] for r in sHades._llm_session_list(OTHER)]
    check("2b one member's sessions never appear in another's",
          len(theirs) > len(mine) and
          set(theirs).isdisjoint(set(mine) - {sid}), (mine, theirs))

    # ---- 3. a session's thread is its own -------------------------------
    s1 = sHades.store.llm_session_create(sHades.db, sHades.db_lock, VIEWER,
                                         "first")
    thread = sHades._llm_thread_load(VIEWER, s1)
    thread["turns"].append({"role": "user", "content": "in session one",
                            "ts": 1})
    sHades._llm_thread_save(VIEWER, thread, s1)
    main_thread = sHades._llm_thread_load(VIEWER, "main")
    check("3 a session's thread is separate from the default one",
          not any(t.get("content") == "in session one"
                  for t in main_thread["turns"]), main_thread)
    s2 = sHades.store.llm_session_create(sHades.db, sHades.db_lock, VIEWER,
                                         "second")
    t2 = sHades._llm_thread_load(VIEWER, s2)
    check("3b a second session starts empty", t2["turns"] == [], t2)
    t1 = sHades._llm_thread_load(VIEWER, s1)
    check("3c the first session still has its own turns",
          len(t1["turns"]) == 1, t1)
    check("3d the active session is the one just created",
          sHades._llm_session_active(VIEWER) == s2,
          sHades._llm_session_active(VIEWER))

    # ---- 4. the transcript carries the session id ----------------------
    sHades._llm_turn_persist(VIEWER, "user", "transcript for s2", 2.0, s2)
    sHades._llm_turn_persist(VIEWER, "user", "transcript for s1", 3.0, s1)
    counts = sHades.store.llm_session_turn_counts(sHades.db, sHades.db_lock,
                                                  VIEWER)
    check("4 the transcript is counted per session",
          counts.get(s2) == 1 and counts.get(s1) == 1, counts)
    hits = sHades.store.llm_turn_search(sHades.db, sHades.db_lock, VIEWER,
                                        "transcript")
    check("4b search_history still finds the member's own turns",
          len(hits) >= 2, hits)
    other_hits = sHades.store.llm_turn_search(sHades.db, sHades.db_lock,
                                              OTHER, "transcript")
    check("4c another member cannot search these turns",
          not other_hits, other_hits)

    # ---- 5. the sessions page -------------------------------------------
    page = sHades.page_llm_sessions("/page/SHades/llm_sessions.mu", {},
                                    "req", "L1", VIEWER, None)
    text = page.decode("utf-8", "replace")
    check("5 the sessions page renders", "AI sessions" in text, text[:200])
    check("5b it lists this member's sessions",
          "first" in text and "second" in text, text[:400])
    check("5c it does not list another member's session",
          "theirs" not in text, text[:400])
    other_page = sHades.page_llm_sessions("/page/SHades/llm_sessions.mu", {},
                                          "req", "L1", OTHER, None)
    otext = other_page.decode("utf-8", "replace")
    check("5d another member's page shows only their sessions",
          "theirs" in otext and "first" not in otext, otext[:400])

    # ---- 6. the actions --------------------------------------------------
    sHades.store.llm_session_create(sHades.db, sHades.db_lock, VIEWER, "third")
    tok = sHades.issue_token(VIEWER, "llmsess:" + VIEWER)
    out = sHades.page_llm_session_open("/page/SHades/llm_session_open.mu",
                                       {"var_sid": s1, "var_token": tok},
                                       "req", "L1", VIEWER, None)
    check("6 opening a session switches to it",
          sHades._llm_session_active(VIEWER) == s1,
          sHades._llm_session_active(VIEWER))
    tok = sHades.issue_token(VIEWER, "llmsess:" + VIEWER)
    out = sHades.page_llm_session_delete("/page/SHades/llm_session_delete.mu",
                                         {"var_sid": s2, "var_token": tok},
                                         "req", "L1", VIEWER, None)
    check("6b deleting a session removes it",
          not any(r["sid"] == s2
                  for r in sHades._llm_session_list(VIEWER)),
          sHades._llm_session_list(VIEWER))
    # a session that belongs to somebody else
    foreign = [r["sid"] for r in sHades._llm_session_list(OTHER)][0]
    tok = sHades.issue_token(VIEWER, "llmsess:" + VIEWER)
    out = sHades.page_llm_session_open("/page/SHades/llm_session_open.mu",
                                       {"var_sid": foreign, "var_token": tok},
                                       "req", "L1", VIEWER, None)
    check("6c a foreign session cannot be opened",
          sHades._llm_session_active(VIEWER) == s1,
          sHades._llm_session_active(VIEWER))
    tok = sHades.issue_token(VIEWER, "llmsess:" + VIEWER)
    out = sHades.page_llm_session_delete("/page/SHades/llm_session_delete.mu",
                                         {"var_sid": foreign, "var_token": tok},
                                         "req", "L1", VIEWER, None)
    check("6d a foreign session cannot be deleted",
          any(r["sid"] == foreign
              for r in sHades._llm_session_list(OTHER)),
          sHades._llm_session_list(OTHER))
    out = sHades.page_llm_session_new("/page/SHades/llm_session_new.mu",
                                      {"var_token": "bogus"},
                                      "req", "L1", VIEWER, None)
    check("6e an expired token is refused", b"Expired form" in out, out[:120])

    # ---- 7. the pre-session thread file is adopted ----------------------
    legacy = os.path.join(sHades._llm_dir(),
                          sHades._llm_viewer_digest(VIEWER) + ".json")
    with open(legacy, "w", encoding="utf-8") as f:
        json.dump({"turns": [{"role": "user", "content": "old chat",
                              "ts": 1}]}, f)
    adopted = sHades._llm_thread_load(VIEWER, "main")
    check("7 the old thread file is adopted by the default session",
          any(t.get("content") == "old chat" for t in adopted["turns"]),
          adopted)
    check("7b and the old file is gone", not os.path.exists(legacy), legacy)

    # ---- 8. the chat and status pages show the session ------------------
    sHades.store.llm_session_activate(sHades.db, sHades.db_lock, VIEWER, s1)
    chat = sHades.page_llm("/page/SHades/llm.mu", {}, "req", "L1", VIEWER, None)
    ctext = chat.decode("utf-8", "replace")
    check("8 the chat page names the session", "first" in ctext, ctext[:400])
    check("8b the chat page links the sessions page",
          "llm_sessions.mu" in ctext, ctext[:400])
    status = sHades.page_llm_status("/page/SHades/llm_status.mu", {}, "req",
                                    "L1", VIEWER, None)
    stext = status.decode("utf-8", "replace")
    check("8c the status page shows the sessions",
          "sessions:" in stext and "llm_sessions.mu" in stext, stext[-400:])

    # ---- 9. the tool schemas stay conventional --------------------------
    schemas = sHades._llm_tool_schemas()
    bad = [t["function"]["name"] for t in schemas
           if t["function"].get("required") == []]
    check("9g no tool has an empty function-level required",
          not bad, bad)
    check("9h every tool declares a name and parameters",
          all(t["function"].get("name") and
              t["function"].get("parameters", {}).get("properties")
              for t in schemas), schemas)
    names = [t["function"]["name"] for t in schemas]
    check("9i the sandbox has a command tool and a program tool",
          "sandbox_exec" in names and "sandbox_program" in names, names)

    # ---- 9. why the model cannot run code is visible --------------------
    status = sHades.page_llm_status("/page/SHades/llm_status.mu", {}, "req",
                                    "L1", VIEWER, None)
    stext = status.decode("utf-8", "replace")
    check("9 the status page names the hub's version",
          sHades.SERVER_VERSION in stext, stext[-500:])
    check("9b it says whether the endpoint accepts tool calls",
          "tools:" in stext, stext[-500:])
    check("9c it says whether a client is attached",
          "sandbox client:" in stext, stext[-500:])
    check("9d it shows the client build that last ran code",
          "client build" in stext, stext[-500:])
    # the prompt must forbid the 'I cannot run scripts' answer
    prompt = getattr(sHades, "LLM_SANDBOX_PROMPT", "")
    check("9e the prompt says the model CAN run code",
          "You CAN run code here" in prompt, prompt[-400:])
    check("9f the prompt tells it to quote a tool's error",
          "quote the" in prompt and "error text" in prompt, prompt[-400:])

    print("llm sessions: %d checks, %d failed" % (len(PASS) + len(FAIL),
                                                  len(FAIL)))
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
