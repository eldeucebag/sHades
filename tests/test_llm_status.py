#!/usr/bin/env python3
"""The harness status page: what the AI harness actually knows.

The owner could not SEE the harness features (skills, memory, transcript,
profiles) from the channel -- they are hub-side state. This page makes
them visible. What is proven:
  1. it renders the active profile, model, endpoint and auth mode;
  2. it NEVER renders the API token (only "token set");
  3. it lists the skills the model can fetch, and says so plainly when
     there are none;
  4. it reports the viewer's own memory + the guild notes and the size of
     their searchable transcript;
  5. admins get the providers link, plain members do not;
  6. the chat page links to it.
"""
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.chdir(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import sHades  # noqa: E402
import store  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("PASS  " if cond else "FAIL  ") + name
          + (("  | " + str(extra)) if extra and not cond else ""))


VIEWER = "a" * 32
ADMIN = "c" * 32
SECRET_KEY = "super-secret-token-value"


STATUS_PATH = "/page/SHades/llm_status.mu"


def status(viewer):
    page = sHades.page_llm_status(STATUS_PATH, {}, None, None, viewer, None)
    return page.decode("utf-8")


def main():
    sHades.STORAGE = tempfile.mkdtemp(prefix="shades_status_test_")
    sHades.db = store.open_db(os.path.join(sHades.STORAGE, "guild.db"))
    sHades.viewer_of = lambda ri: ri if isinstance(ri, str) else VIEWER
    sHades.has_role_perm = lambda u, bits: u == ADMIN
    sHades._cfg_get = lambda k, d=None: {
        "llm_base_url": "http://127.0.0.1:8080/v1",
        "llm_model": "test-model",
        "llm_api_key": SECRET_KEY,
    }.get(k, d)
    sHades._cfg_set = lambda k, v: None

    # a skill and some memory for the viewer
    os.makedirs(os.path.dirname(sHades._llm_skill_path("notes")), exist_ok=True)
    with open(sHades._llm_skill_path("notes"), "w", encoding="utf-8") as f:
        f.write("---\nname: notes\ndescription: how to take meeting notes\n---\n"
                "Body: bullet points only.")
    with open(sHades._llm_memory_path(VIEWER), "w", encoding="utf-8") as f:
        f.write("likes short answers\n")
    store.llm_turn_add(sHades.db, sHades.db_lock, VIEWER, "user",
                       "remember the launch code", time.time())
    store.llm_turn_add(sHades.db, sHades.db_lock, VIEWER, "assistant",
                       "noted", time.time())

    page = status(VIEWER)
    check("1 the page names the profile, model and endpoint",
          "provider profile" in page and "test-model" in page
          and "127.0.0.1:8080" in page, page[:300])
    check("2 the API token never renders",
          SECRET_KEY not in page and "token set" in page, page[:300])
    check("3 the skills index is listed",
          "notes" in page and "meeting notes" in page, page[:400])
    check("4 memory + transcript are reported",
          "your notes: present" in page and "guild notes" in page
          and "2 turn(s) searchable" in page, page[:500])
    check("5a a plain member does not get the providers link",
          "llm_providers.mu" not in page, page[-300:])
    admin_page = status(ADMIN)
    check("5b an admin gets the providers link",
          "llm_providers.mu" in admin_page, admin_page[-300:])

    chat = sHades.page_llm("/page/SHades/llm.mu", {}, None, None, VIEWER, None)
    check("6 the chat page links to the status page",
          "llm_status.mu" in chat.decode("utf-8"), chat[-300:])

    # with no skills the page says so plainly
    os.remove(sHades._llm_skill_path("notes"))
    os.rmdir(os.path.dirname(sHades._llm_skill_path("notes")))
    page = status(VIEWER)
    check("3b with no skills the page says so",
          "none yet" in page, page[:400])

    # the page must say WHICH client build can run code, otherwise
    # "NOT attached" is a dead end the member cannot act on
    check("the page names the client build that can run code",
          sHades.SANDBOX_MIN_CLIENT_VERSION in page,
          sHades.SANDBOX_MIN_CLIENT_VERSION)

    # a client that is connected but not watching a channel is a
    # different fault from an absent one, and the member must be told
    # which: the sandbox relay reaches the client through the guild
    # stream, so an unsubscribed client cannot run anything
    sHades.SUBSCRIPTIONS.clear()
    sHades.ONLINE_LINKS.clear()
    sHades.ONLINE_LINKS["link-" + "0" * 8] = VIEWER
    try:
        connected = status(VIEWER)
    finally:
        sHades.ONLINE_LINKS.clear()
    check("a connected but unsubscribed client is reported as such",
          "connected but NOT subscribed" in connected, connected[-300:])
    check("the report names the client build that stays subscribed",
          sHades.SANDBOX_MIN_CLIENT_VERSION in connected,
          sHades.SANDBOX_MIN_CLIENT_VERSION)

    print("harness status: %d checks, %d failed" % (len(PASS) + len(FAIL),
                                                    len(FAIL)))
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
