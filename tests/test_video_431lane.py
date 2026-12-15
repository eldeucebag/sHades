"""The 431-byte lane battery (plan_videochat.md M4, "multi-hop 431 lane
validated over a 2-hop RNS path").

The plan's envelope table says a link whose narrowest hop lacks bitrate
info (LoRa, serial) caps the RNS link MDU at 431 and the chunk budget
must adapt per link (chunk_size_for(431) == 414). This battery proves it
end-to-end over real RNS: the publisher's direct server interface is
configured with fixed_mtu = 500, so the viewer's link into it negotiates
MDU 431, and the 8 KB camera-rate frames flow as 19-chunk frames on the
narrow lane. The announce path to the viewer runs 2 hops via the hub, so
this is also the multi-hop topology's discovery shape.

Asserts:
  - wire math: chunk_size_for(431) == 414, packet <= MDU;
  - the negotiated link MDU is 431 (the receipt's link_mdu);
  - the viewer's packet intake matches 19-chunk framing (packet counts
    ~ frames x ceil(7680 / 414));
  - received ratio >= 0.99, integrity clean, e2e p95 < 100 ms;
  - no relay use (the narrow lane still rides direct peer links).

Run:  /usr/bin/python3 tests/test_video_431lane.py   (~1.5 min)
"""
import json
import os
import shutil
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import RNS  # noqa: E402
import video_wire as vw  # noqa: E402

import test_video_integ as base  # noqa: E402  (hub boot + worker helpers)

PASS, FAIL = [], []


def check(name, cond, extra=None):
    (PASS if cond else FAIL).append(name)
    print(("PASS  " if cond else "FAIL  ") + name +
          ("" if extra is None else "  | " + str(extra)), flush=True)


def wire_math():
    chunk = vw.chunk_size_for(431)
    check("chunk_size_for(431) == 414", chunk == 414, chunk)
    check("header + chunk fits the 431 MDU",
          vw.HEADER_LEN + chunk <= 431, vw.HEADER_LEN + chunk)
    check("chunk math for a 7680-B frame",
          -(-7680 // chunk) == 19, -(-7680 // chunk))


def main():
    wire_math()
    tmp = tempfile.mkdtemp(prefix="video_integ_431_")
    hub_proc, info = base.boot_hub(tmp)
    try:
        check("hub booted", info is not None)
        if not info:
            return
        node_hash = bytes.fromhex(info["node_hash"])

        # orchestrator: register (founder), create one voice room
        orch_cfg = os.path.join(tmp, "rns-orch")
        os.makedirs(orch_cfg, exist_ok=True)
        with open(os.path.join(orch_cfg, "config"), "w") as f:
            f.write("[reticulum]\n  enable_transport = no\n"
                    "  share_instance = no\n\n[interfaces]\n"
                    "  [[TCP Client Interface]]\n"
                    "    type = TCPClientInterface\n    enabled = yes\n"
                    "    target_host = 127.0.0.1\n"
                    "    target_port = %d\n" % base.HUB_PORT)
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
                 {"kind": "voice", "name": "Vid431-%d"
                  % int(time.time() % 1e5)})
        check("room created", r1.get("ok") == 1, r1)
        if not r1.get("ok"):
            return
        cid = r1["channel"]["id"]

        # the narrow-lane pair: the VIEWER dials with fixed_mtu 500 (the
        # initiator's next-hop HW_MTU is what RNS signals in the link
        # request) -> every link it dials negotiates MDU 431
        jobs = {"pub0": base._spawn_worker(tmp, "pub0", cid, 2, 25, 15.0)}
        time.sleep(4.0)
        jobs["viewers"] = base._spawn_worker(tmp, "viewers", cid, 2, 25,
                                             15.0, link_mtu=500)
        receipts = {}
        for key in list(jobs):
            receipts[key], _ = base._finish_worker(tmp, key, jobs, 240)
        pub = receipts["pub0"]["participants"][0]
        view = receipts["viewers"]["participants"][0]

        check("publisher negotiated MDU 431",
              pub["link_mdu"] == 431, pub["link_mdu"])
        check("publisher streamed on the narrow lane",
              pub["frames_out"] >= 150, pub["frames_out"])
        check("narrow lane never touched the hub relay",
              pub["relay_pubs"] == 0, pub["relay_pubs"])
        streams = view["streams"]
        check("viewer receives the narrow-lane stream",
              len(streams) == 1, sorted(streams))
        for k, st in sorted(streams.items()):
            check("narrow-lane ratio >= 0.99 (%s)" % k[:8],
                  st["ratio"] >= 0.99, st["ratio"])
            check("narrow-lane integrity clean (%s)" % k[:8],
                  st["bad"] == 0, st["bad"])
            check("narrow-lane e2e p95 < 100 ms (%s)" % k[:8],
                  st["lat_p95_ms"] < 100.0, st["lat_p95_ms"])
            # the receipt truncates pkt_in keys to 8 hex chars; the
            # pub's frames_out spans more wall-clock than the viewer's
            # window, so the per-frame multiplier anchors to the
            # viewer's own completed-frame count
            expect = st["count"] * 19
            got_pkts = sum(view["pkt_in"].values())
            check("packet intake matches 19-chunk framing (%s)" % k[:8],
                  abs(got_pkts - expect) / max(1, expect) < 0.15,
                  (got_pkts, expect))
        print("RESULT: %d pass, %d fail" % (len(PASS), len(FAIL)))
    finally:
        hub_proc.terminate()
        hub_proc.wait()
        shutil.rmtree(tmp, ignore_errors=True)
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
