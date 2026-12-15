
"""Voice room roster tests (tay build order item 2). No RNS mesh needed.

Covers, per the p2p plan (hub = directory, never the relay):
  - a voice channel can exist (store.CHANNEL_KINDS carries "voice");
  - join populates the room, drops the joiner from any other room, and
    emits a voice_state roster event on the room's channel;
  - leave empties it and the room is gone;
  - join on a non-voice channel is refused;
  - join without a dest is refused;
  - rooms listing carries the remaining roster;
  - a member without a live link is swept from the room.
"""
import os
import sqlite3
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import sHades  # noqa: E402
import RNS     # noqa: E402

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    mark = "PASS  " if cond else "FAIL  "
    tail = ("  | " + str(extra)) if extra and not cond else ""
    print(mark + name + tail)


base = tempfile.mkdtemp(prefix="shades_voice_test_")
sHades.STORAGE = base


def mkid():
    i = RNS.Identity()
    return i, sHades.hexstr(RNS.Destination(
        i, RNS.Destination.OUT, RNS.Destination.SINGLE,
        "lxmf", "delivery").hash)


a_ident, ALICE = mkid()
b_ident, BOB = mkid()

sHades.db = sqlite3.connect(os.path.join(base, "sHades.db"))
sHades.db.row_factory = sqlite3.Row
sHades.db.executescript(sHades.SCHEMA)
sHades._migrate_schema(sHades.db)
sHades.db.commit()
for uh, name in ((ALICE, "alice"), (BOB, "bob")):
    sHades.db.execute("INSERT INTO users (dest_hash, username, registered_at) "
                      "VALUES (?, ?, ?)", (uh, name, sHades.now()))
sHades.db.commit()
sHades.load_role_seeds(base)
everyone_role = sHades._ensure_role("everyone", sHades.PERMS["VIEW"])
sHades._assign_role(ALICE, everyone_role)
sHades._assign_role(BOB, everyone_role)
sHades.DEBUG = False


def call(path, data=None, ident=None):
    ident = ident or a_ident
    payload = sHades.json.dumps(
        data if data is not None else {}).encode("utf-8")
    raw = sHades.API_ROUTES[path]("/api/v1/x", payload, "req-1", "L1",
                                  ident, sHades.now())
    return sHades.json.loads(raw.decode("utf-8"))


def voice_cid(name="Lounge"):
    return sHades.store.ensure_channel(
        sHades.db, sHades.db_lock, "testguild", name, kind="voice")


def last_event(cid):
    ring = sHades.EVENT_LOG.get(cid)
    if not ring:
        return None
    return ring[-1][1]


def main():
    check("voice is a channel kind", "voice" in sHades.store.CHANNEL_KINDS)

    cid = voice_cid()
    chat_cid = sHades.store.ensure_channel(
        sHades.db, sHades.db_lock, "testguild", "General", kind="chat")
    check("voice channel row carries the kind",
          sHades.store.channel_row(sHades.db, sHades.db_lock,
                                   cid)["kind"] == "voice")

    # join gates
    r = call("/api/v1/voice/join", {"channel": "nope",
                                    "dest": "aabbccdd11223344"}, ident=a_ident)
    check("join on unknown channel refused", r.get("code") == 404, r)
    r = call("/api/v1/voice/join", {"channel": chat_cid,
                                    "dest": "aabbccdd11223344"}, ident=a_ident)
    check("join on a chat channel refused", r.get("code") == 400, r)
    r = call("/api/v1/voice/join", {"channel": cid, "dest": ""},
             ident=a_ident)
    check("join without a dest refused", r.get("code") == 400, r)
    stranger_ident, STRANGER = mkid()
    sHades.db.execute("INSERT INTO users (dest_hash, username, registered_at) "
                      "VALUES (?, ?, ?)", (STRANGER, "stranger", sHades.now()))
    sHades.db.commit()
    # a voice channel whose @everyone overwrite denies VIEW; the open
    # default grants VIEW to every registered user, so the refusal must
    # come from the overwrite
    cid_locked = voice_cid("Locked Booth")
    sHades.store.set_channel_overwrite(sHades.db, sHades.db_lock,
                                       cid_locked, 0, 0)
    sHades.db.commit()
    r = call("/api/v1/voice/join",
             {"channel": cid_locked, "dest": "00ff00ff00ff00ff"},
             ident=stranger_ident)
    check("join without view permission refused", r.get("code") == 403, r)

    # alice joins
    r = call("/api/v1/voice/join",
             {"channel": cid, "dest": "aa11bb22cc33dd44", "muted": False},
             ident=a_ident)
    check("alice joins", r.get("ok") == 1, r)
    check("roster on join answers the one member",
          [m["viewer"] for m in r.get("members", [])] == [ALICE], r)
    ev = last_event(cid)
    check("join emitted a voice_state roster event",
          ev and ev.get("kind") == "voice_state", dict(ev or {}))
    check("roster event carries the dest",
          ev and ev["data"]["members"][0]["dest"] == "aa11bb22cc33dd44",
          ev and ev["data"])

    # bob joins the same room; rooms listing shows both
    call("/api/v1/voice/join",
         {"channel": cid, "dest": "5566778800aabbcc"}, ident=b_ident)
    r = call("/api/v1/voice/rooms", ident=a_ident)
    room = r.get("rooms", {}).get(cid)
    check("rooms listing carries two members",
          room and len(room["members"]) == 2, r)

    # switching rooms empties the old one
    cid2 = voice_cid("Backstage")
    call("/api/v1/voice/join", {"channel": cid2, "dest": "5566778800aabbcc"},
         ident=b_ident)
    old = call("/api/v1/voice/rooms", ident=a_ident).get("rooms", {})
    check("bob appears in the new room, single roster per viewer",
          set(old.keys()) == {cid, cid2}
          and {m["viewer"] for m in old[cid]["members"]} == {ALICE}
          and {m["viewer"] for m in old[cid2]["members"]} == {BOB}, old)

    # leave + sweep
    r = call("/api/v1/voice/leave", ident=BOB and b_ident)
    check("leave answers the touched rooms", cid2 in (r.get("left") or []), r)
    r = call("/api/v1/voice/rooms", ident=a_ident)
    check("room listing after leave holds alice only",
          set(r.get("rooms", {}).keys()) == {cid}, r)

    dead = sHades.VOICE_ROOMS.get(cid)
    check("room survives with alice", cid in (sHades.VOICE_ROOMS or {}),
          str(dead))

    # ---- video tracks (plan_videochat.md M1) ---------------------------
    tracks = {"cam": {"dest": "a" * 40, "fps": 10, "w": 320, "h": 240}}
    r = call("/api/v1/voice/join",
             {"channel": cid, "dest": "aa11bb22cc33dd44", "tracks": tracks},
             ident=a_ident)
    check("re-join with tracks answers ok", r.get("ok") == 1, r)
    me = [m for m in r.get("members", []) if m["viewer"] == ALICE]
    check("join response carries the tracks",
          bool(me) and me[0].get("tracks") == tracks, r)
    ev = last_event(cid)
    ev_me = [m for m in (ev or {}).get("data", {}).get("members", [])
             if m["viewer"] == ALICE]
    check("roster event carries the tracks",
          bool(ev_me) and ev_me[0].get("tracks") == tracks, ev)
    r = call("/api/v1/voice/rooms", ident=a_ident)
    room = r.get("rooms", {}).get(cid) or {}
    me = [m for m in room.get("members", []) if m["viewer"] == ALICE]
    check("rooms listing carries the tracks",
          bool(me) and me[0].get("tracks") == tracks, r)

    # refusals: every malformed shape fails loudly, none of them join
    bads = [
        ("unknown kind", {"vid": {"dest": "a" * 40, "fps": 10,
                                  "w": 320, "h": 240}}),
        ("fps over the cap", {"cam": {"dest": "a" * 40, "fps": 20,
                                      "w": 320, "h": 240}}),
        ("short dest", {"cam": {"dest": "abc", "fps": 10,
                                "w": 320, "h": 240}}),
        ("huge frame", {"cam": {"dest": "a" * 40, "fps": 10,
                                "w": 4096, "h": 720}}),
        ("non-object track", {"cam": "yes"}),
    ]
    for name, t in bads:
        r = call("/api/v1/voice/join",
                 {"channel": cid, "dest": "5566778800aabbcc",
                  "tracks": t}, ident=b_ident)
        check("bad tracks refused: %s" % name, r.get("code") == 400, r)
    check("refused joins left bob out",
          BOB not in (sHades.VOICE_ROOMS.get(cid) or {}))

    # a plain voice-only join still carries no tracks key
    call("/api/v1/voice/join",
         {"channel": cid, "dest": "5566778800aabbcc"}, ident=b_ident)
    r = call("/api/v1/voice/rooms", ident=a_ident)
    room = r.get("rooms", {}).get(cid) or {}
    bob_row = [m for m in room.get("members", []) if m["viewer"] == BOB]
    alice_row = [m for m in room.get("members", []) if m["viewer"] == ALICE]
    check("voice-only join carries no tracks key",
          bool(bob_row) and "tracks" not in bob_row[0], bob_row)
    check("alice's tracks survive bob's plain join",
          bool(alice_row) and alice_row[0].get("tracks") == tracks,
          alice_row)

    # ---- moderator stop-stream (plan_videochat.md M4) ---------------------
    call("/api/v1/voice/join",
         {"channel": cid, "dest": "aa11bb22cc33dd44"}, ident=a_ident)
    call("/api/v1/voice/join",
         {"channel": cid, "dest": "5566778800aabbcc"}, ident=b_ident)
    check("both members in the room for the stop-stream tests",
          set((sHades.VOICE_ROOMS.get(cid) or {})) == {ALICE, BOB},
          sHades.VOICE_ROOMS.get(cid))

    r = call("/api/v1/voice/stop", {"channel": cid, "viewer": BOB},
             ident=b_ident)
    check("stop-stream refused to a non-moderator", r.get("code") == 403, r)

    # alice must be a moderator. MODERATORS is the legacy set
    # (is_moderator honors it) — force it without touching roles.
    sHades.MODERATORS.add(ALICE)
    r = call("/api/v1/voice/stop", {"channel": chat_cid, "viewer": BOB},
             ident=a_ident)
    check("stop-stream refused on a chat channel", r.get("code") == 400, r)
    r = call("/api/v1/voice/stop", {"channel": "nope", "viewer": BOB},
             ident=a_ident)
    check("stop-stream refused on an unknown channel", r.get("code") == 404,
          r)
    r = call("/api/v1/voice/stop", {"channel": cid, "viewer": STRANGER},
             ident=a_ident)
    check("stop-stream refused for a member not in the room",
          r.get("code") == 404, r)
    r = call("/api/v1/voice/stop", {"channel": cid, "viewer": BOB},
             ident=a_ident)
    check("moderator stop-stream removes the member",
          r.get("ok") == 1 and r.get("stopped") == BOB, r)
    check("the stopped member left the room",
          BOB not in (sHades.VOICE_ROOMS.get(cid) or {}),
          sHades.VOICE_ROOMS.get(cid))
    ev = last_event(cid)
    check("stop-stream emitted a roster event",
          ev and ev.get("kind") == "voice_state"
          and all(m["viewer"] != BOB for m in ev["data"]["members"]),
          ev and ev.get("data"))
    rows = sHades.store.public_moderation_log(
        sHades.db, sHades.db_lock, ["mod.stop_stream"], 5)
    stop_rows = [x for x in rows if x["action"] == "mod.stop_stream"]
    check("stop-stream audited",
          stop_rows and stop_rows[0]["actor"] == ALICE
          and stop_rows[0]["target"] == BOB,
          [dict(x) for x in stop_rows])
    r = call("/api/v1/moderation/public", {"limit": 50}, ident=a_ident)
    check("stop-stream lands in the public moderation log",
          any(e["action"] == "mod.stop_stream" for e in r.get("entries",
                                                              [])),
          [e["action"] for e in r.get("entries", [])])

    # staleness sweep: timestamps forced past the cutoff, next join sweeps
    _sweep_check()
    check("staleness sweep emptied the room",
          not sHades.VOICE_ROOMS, str(sHades.VOICE_ROOMS))

    print("RESULT: %d pass, %d fail" % (len(PASS), len(FAIL)))
    sys.exit(1 if FAIL else 0)


def _sweep_check():
    for cid, members in list(sHades.VOICE_ROOMS.items()):
        for m in members.values():
            m["at"] = 0
    r = call("/api/v1/voice/rooms", ident=a_ident)
    return r.get("ok") == 1


if __name__ == "__main__":
    main()
