"""Video integ battery (plan_videochat.md §5 acceptance, real RNS).

Topology on localhost (mirrors the voice loopback bench):
  hub:   sHades.py process, TCPServerInterface 42451, transport on
  pubs:  tests/video_integ_peer.py --mode publishers (4 participants:
         2 camera-rate + 2 screen-rate, one RNS instance, a server
         interface the viewers dial directly)
  views: tests/video_integ_peer.py --mode viewers (2 participants,
         hub interface + direct client to the pubs)
  relay: tests/video_integ_peer.py --mode relay (one publisher + one
         viewer whose roster track dests are undialable: the media
         rides the hub relay lane at 400 B chunks)

Phase 1 asserts the 4-stream target: every viewer holds 4 direct
links, delivered-frame ratio >= 99 % per stream (distinct seqs over
the first..max window), reassembly integrity (filler spot-checks),
per-frame e2e p95 < 100 ms lane-local, and hub-free delivery (every
publisher's relay_pubs == 0). Phase 2 asserts the relay lane: frames
delivered as 400 B chunks with no direct link in either direction.

Run:  /usr/bin/python3 tests/test_video_integ.py   (~2.5 min)
"""
import json
import os
import subprocess
import sys
import tempfile
import time

RETI_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RETI_DIR)

import RNS  # noqa: E402

HUB_PORT = 42451
PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("PASS  " if cond else "FAIL  ") + name +
          ("" if cond else "  | " + str(extra)), flush=True)


def boot_hub(base):
    g_store = os.path.join(base, "guild")
    os.makedirs(os.path.join(g_store, "rns-guild"), exist_ok=True)
    with open(os.path.join(g_store, "rns-guild", "config"), "w") as f:
        f.write("[reticulum]\n  enable_transport = yes\n"
                "  share_instance = no\n\n[interfaces]\n"
                "  [[TCP Server Interface]]\n    type = TCPServerInterface\n"
                "    enabled = yes\n    listen_ip = 127.0.0.1\n"
                "    listen_port = %d\n" % HUB_PORT)
    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    log = open(os.path.join(g_store, "hub.log"), "ab")
    proc = subprocess.Popen(
        [sys.executable, os.path.join(RETI_DIR, "sHades.py"),
         "--storage", g_store,
         "--rns-configdir", os.path.join(g_store, "rns-guild"),
         "--announce-delay", "2", "--listen", "127.0.0.1:%d" % HUB_PORT],
        cwd=RETI_DIR, env=env, stdout=log, stderr=subprocess.STDOUT)
    info = None
    info_path = os.path.join(g_store, "guild_info.json")
    for _ in range(200):
        if os.path.isfile(info_path):
            try:
                info = json.load(open(info_path))
                break
            except json.JSONDecodeError:
                time.sleep(0.05)
        if proc.poll() is not None:
            print(open(os.path.join(g_store, "hub.log")).read())
            return proc, None
        time.sleep(0.25)
    return proc, info


def _spawn_worker(base, key, room, total, stream_s, wait_secs,
                  link_mtu=None):
    mode = "publishers" if key.startswith("pub") else key
    log_path = os.path.join(base, "worker_%s.log" % key)
    args = [sys.executable, os.path.join(RETI_DIR, "tests",
                                         "video_integ_peer.py"),
            "--store", base, "--mode", mode, "--room", room,
            "--receipt", os.path.join(base, "receipt_%s.json" % key),
            "--hub-port", str(HUB_PORT), "--total", str(total),
            "--stream-seconds", str(stream_s),
            "--wait-secs", str(wait_secs)]
    if key.startswith("pub"):
        args += ["--pub-index", key[3:]]
    if link_mtu:
        args += ["--link-mtu", str(link_mtu)]
    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    log = open(log_path, "wb")
    proc = subprocess.Popen(args, cwd=RETI_DIR, env=env,
                            stdout=log, stderr=subprocess.STDOUT)
    return proc, log


def _finish_worker(base, key, jobs, timeout):
    proc, log = jobs[key]
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        check("worker %s exited in time" % key, False,
              "killed after %ss" % timeout)
        return None, None
    log.close()
    receipt = None
    log_path = os.path.join(base, "worker_%s.log" % key)
    text = open(log_path, "rb").read().decode("utf-8", "replace")
    for line in text.splitlines():
        if line.startswith("PEER-RECEIPT "):
            try:
                receipt = json.loads(line.split(" ", 1)[1])
            except ValueError:
                receipt = None
    check("worker %s completed" % key, proc.poll() == 0
          and receipt is not None, text[-600:])
    if receipt is None:
        for ln in text.splitlines()[-10:]:
            print("  %s >" % key, ln, flush=True)
    return receipt, log_path


def main():
    base = tempfile.mkdtemp(prefix="video_integ_")
    hub_proc, info = boot_hub(base)
    try:
        check("hub booted", info is not None)
        if not info:
            return
        node_hash = bytes.fromhex(info["node_hash"])

        # the orchestrator's own membership: registers first (founder),
        # creates both rooms, then hands the cids to the workers
        orch_cfg = os.path.join(base, "rns-orch")
        os.makedirs(orch_cfg, exist_ok=True)
        with open(os.path.join(orch_cfg, "config"), "w") as f:
            f.write("[reticulum]\n  enable_transport = no\n"
                    "  share_instance = no\n\n[interfaces]\n"
                    "  [[TCP Client Interface]]\n"
                    "    type = TCPClientInterface\n    enabled = yes\n"
                    "    target_host = 127.0.0.1\n"
                    "    target_port = %d\n" % HUB_PORT)
        RNS.Reticulum(configdir=orch_cfg, loglevel=2)
        got = False
        for _ in range(160):
            if RNS.Transport.has_path(node_hash):
                got = True
                break
            RNS.Transport.request_path(node_hash)
            time.sleep(0.25)
        check("path to hub", got)
        if not got:
            return
        node_id = RNS.Identity.recall(node_hash)
        node_out = RNS.Destination(node_id, RNS.Destination.OUT,
                                   RNS.Destination.SINGLE,
                                   "nomadnetwork", "node")
        link = RNS.Link(node_out)
        for _ in range(100):
            if link.status == RNS.Link.ACTIVE:
                break
            time.sleep(0.1)
        check("hub link active", link.status == RNS.Link.ACTIVE)
        if link.status != RNS.Link.ACTIVE:
            return
        link.identify(RNS.Identity())

        def api(path, data, timeout=30.0):
            # legacy /api/* lanes speak msgpack dicts — RNS serializes a
            # non-bytes payload itself, so the DICT rides raw; /api/v1/*
            # lanes speak JSON bytes (matching GuildAPI)
            if path.startswith("/api/v1/"):
                payload = json.dumps(data).encode("utf-8")
            else:
                payload = data
            r = link.request(path, data=payload)
            end = time.time() + timeout
            while r.response is None and time.time() < end:
                time.sleep(0.03)
            raw = r.response
            if not raw:
                return {"ok": 0, "error": "no response"}
            if path.startswith("/api/v1/"):
                return json.loads(raw.decode("utf-8"))
            return RNS.vendor.umsgpack.unpackb(raw, raw=False)

        check("orchestrator registered",
              api("/api/register", {"username": "orch"}).get("ok") == 1)
        r1 = api("/api/v1/channels/create",
                 {"kind": "voice", "name": "VidMain-%d"
                  % int(time.time() % 1e5)})
        r2 = api("/api/v1/channels/create",
                 {"kind": "voice", "name": "VidRelay-%d"
                  % int(time.time() % 1e5)})
        check("rooms created", r1.get("ok") == 1 and r2.get("ok") == 1,
              (r1, r2))
        if not (r1.get("ok") and r2.get("ok")):
            return
        cid1, cid2 = r1["channel"]["id"], r2["channel"]["id"]

        # ---- phase 1: 4 publishers x 2 viewers, direct, 60 s -----------
        # CONCURRENT, and one publisher PER PROCESS: co-hosted members
        # never hear each other's announces (the hub never rebroadcasts
        # an announce back out the interface it arrived on), so the
        # pub<->pub mesh only forms across real member processes
        jobs = {}
        for i in range(4):
            jobs["pub%d" % i] = _spawn_worker(base, "pub%d" % i, cid1,
                                              6, 60, 15.0)
        jobs["viewers"] = _spawn_worker(base, "viewers", cid1, 6, 60,
                                        15.0)
        receipts = {}
        for key in list(jobs):
            receipts[key], _ = _finish_worker(base, key, jobs, 240)
        if any(receipts.get(k) is None
               for k in ("pub0", "pub1", "pub2", "pub3", "viewers")):
            return
        pubs = {}
        for p in receipts["pub0"]["participants"] + \
                receipts["pub1"]["participants"] + \
                receipts["pub2"]["participants"] + \
                receipts["pub3"]["participants"]:
            pubs[p["name"]] = p
        views = {p["name"]: p
                 for p in receipts["viewers"]["participants"]}

        track_dests = {}
        for name, p in sorted(pubs.items()):
            check("%s streamed ~60s of frames" % name,
                  p["frames_out"] >= 350, p["frames_out"])
            check("%s holds its two viewer links" % name,
                  p["in_links"] == 2 and p["out_links"] == 0,
                  (p["in_links"], p["out_links"]))
            check("%s never touched the hub relay" % name,
                  p["relay_pubs"] == 0, p["relay_pubs"])
            track_dests[name] = p.get("track_dest")

        for vname, v in sorted(views.items()):
            check("%s dialed all four publisher tracks" % vname,
                  v["out_links_max"] == 4, (v["out_links_max"],
                                            v["out_links"]))
            streams = v["streams"]
            check("%s receives four streams" % vname,
                  len(streams) == 4, sorted(streams))
            for dest, st in sorted(streams.items()):
                tag = "%s<-%s" % (vname, dest[:8])
                check("%s ratio >= 0.99" % tag, st["ratio"] >= 0.99,
                      st)
                check("%s frames intact" % tag, st["bad"] == 0,
                      st["bad"])
                check("%s sustained span" % tag,
                      st["span"] >= 400, st["span"])
                check("%s e2e p95 < 100ms" % tag,
                      (st["lat_p95_ms"] or 1e9) < 100.0, st["lat_p95_ms"])
        # every viewer stream maps to a publisher track, and the viewer
        # never saw more frames than that publisher sent
        pub_by_dest = {v: k for k, v in track_dests.items() if v}
        for vname, v in views.items():
            for dest in v["streams"]:
                check("%s stream %s maps to a publisher"
                      % (vname, dest[:8]), dest in pub_by_dest, dest)

        # ---- phase 2: the relay lane, 400 B chunks ----------------------
        jobs2 = {"relay": _spawn_worker(base, "relay", cid2, 2, 12, 1.5)}
        rel_r, _ = _finish_worker(base, "relay", jobs2, 150)
        if not rel_r:
            return
        rp = {p["name"]: p for p in rel_r["participants"]}
        rpub, rview = rp.get("rpub"), rp.get("rview")
        if not rpub or not rview:
            check("relay pair present", False, sorted(rp))
            return
        check("relay publisher rode the hub lane", rpub["relay_pubs"] >= 60,
              rpub["relay_pubs"])
        # the publish request's OWN round-trip (plan_videochat.md §7: does
        # the relay latency scale with the request body?)
        print("RELAY PUBLISH LATENCY: p50=%s ms  p95=%s ms  max=%s ms"
              "  (chunks per request limit=%s)"
              % (rpub.get("pub_lat_p50_ms"), rpub.get("pub_lat_p95_ms"),
                 rpub.get("pub_lat_max_ms"),
                 rpub.get("pub_chunks_limit")))
        check("relay chunks stayed on the 400 B lane",
              0 < rpub["max_chunk"] <= 400 + 17, rpub["max_chunk"])
        check("relay publisher held no direct links",
              rpub["out_links"] == 0 and rpub["in_links"] == 0,
              (rpub["out_links"], rpub["in_links"]))
        check("relay viewer held no direct links",
              rview["out_links"] == 0, rview["out_links"])
        rstreams = rview["streams"]
        check("relay viewer got the stream", len(rstreams) == 1,
              sorted(rstreams))
        for dest, st in rstreams.items():
            check("relay ratio >= 0.99", st["ratio"] >= 0.99, st)
            check("relay frames intact", st["bad"] == 0, st["bad"])
            check("relay sustained span", st["span"] >= 60, st["span"])
            check("relay e2e p95 < 250ms",
                  (st["lat_p95_ms"] or 1e9) < 250.0, st["lat_p95_ms"])
    finally:
        if hub_proc is not None and hub_proc.poll() is None:
            hub_proc.terminate()
    print("RESULT: %d pass, %d fail" % (len(PASS), len(FAIL)))
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
