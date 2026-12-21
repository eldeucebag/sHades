# plan_videochat.md — videochat & screen share over Reticulum

Status: plan (2026-12-11). Grounded in the voice train (VOICE_VERDICT.md),
the JSON API v1 stream/blob rules, and a measured RNS 1.1.3 transport
probe (§2). Target: **at least 4 concurrent sustained streams** — read as
"4 members publishing (any mix of camera/screen) at the same time, on one
voice channel, without the hub or the clients falling over". A stream
that runs for an hour is the acceptance case, not a burst.

## 1. What exists today (receipts, not intent)

- Voice rooms are roster-only on the hub: `VOICE_ROOMS`
  (sHades.py:3924), join/leave/rooms endpoints (`/api/v1/voice/*`,
  sHades.py:3974-4109), roster rides the event ring as `voice_state`.
  The hub "is the directory, never the relay" — audio is peer-to-peer.
- A voice channel kind exists: `CHANNEL_KINDS = ("chat", "site", "term",
  "announce", "voice")` (store.py:24). Video needs NO new channel kind:
  a videochat room is a voice channel whose members carry video tracks.
- The engine is Kivy-free and transport-injected (app_voice.py
  `VoiceEngine`): roster-driven dials (`DIAL_MAX_TRIES = 8`), 10 Hz
  pacer, per-speaker jitter + opus PLC, tx shaping (always/ptt/vad).
- Relay fallback for undialable pairs: raw `k:"voice-pub"` link packets
  demuxed on the node link (`_on_link_voice_pub`, sHades.py) or a b64
  `/api/v1/voice/publish` request; both end in `_push_voice`, which
  fans the frame to room subscribers' links directly
  (`RNS.Packet` + `Transport.transmit`), rate-limited
  `rate_ok(viewer, "_voice_pub", 900, 60)`. Voice bodies NEVER enter
  the event ring (push frames are tickets; 500-byte MTU law).
- Production client wiring is `VoiceLane` (client_voice_core.py), a
  `shades`/`voice` IN destination on the member identity +
  `dial_factory` (app_voice_panel.py:253-256). `RNSVoiceTransport`
  (`hades`/`voice`) is the bench transport.
- Presence feeds off raw voice traffic: every inbound voice-pub packet
  refreshes `ONLINE_LINK_SPOT` (12 s traffic grace,
  `VOICE_RNS_STALE_GRACE_S`), so a 10 Hz speaker never reaps.
- The client already renders images from fetched bytes via
  `MessageEmbed(AsyncImage)` (app_site.py:1073, `_add_site_media`) —
  a video tile is a texture-swap on the same idea, not new plumbing.
- Pillow is already a client dependency (requirements.txt;
  kivy_client.py imports PIL at module load). mss / OpenCV are NOT
  dependencies — they must be optional runtime imports.

## 2. Measured transport envelope (RNS 1.1.3, loopback TCP)

Probe: two processes, listener (TCPServerInterface) + driver
(TCPClientInterface), real links, raw `RNS.Packet(link, body)` bursts
and 4-thread paced streams, one i5-class desktop core per end.

| metric | measured |
| --- | --- |
| Negotiated link MTU / MDU, direct TCP | **8192 / 8111 B** — both with and without client `fixed_mtu` |
| Burst receive, 400 B packets | 2081 pkt/s ≈ 6.6 Mbps |
| Burst receive, 4000 B | 1542 pkt/s ≈ 49.3 Mbps |
| Burst receive, 8111 B | 1149 pkt/s ≈ 74.5 Mbps |
| Listener CPU per received packet | 0.50 ms @400 B · 0.67 @4 KB · 0.88 @8 KB |
| Send-side CPU per packet (8 KB) | 0.54 ms (ceiling ≈ 1224 pkt/s) |
| Paced 4 streams × 10 pkt/s × 8.1 KB | 2.57 Mbps agg, 0 % loss, p95 3.8–4.5 ms |
| Paced 4 streams × 30 pkt/s × 8.1 KB | 7.44 Mbps agg, 0 % loss, p95 ≈ 4.3 ms |
| Paced 4 streams × 60 pkt/s × 8.1 KB | 14.6 Mbps agg, 0 % loss, p95 ≈ 3.0 ms |
| Sequential request/response, 1.1 KB | 48 req/s, RTT p50 20.7 ms (loopback) |

Why links are 8192/8111 with no config: `TCPInterface.AUTOCONFIGURE_MTU
= True` (RNS/Interfaces/TCPInterface.py:78, inherited by both client and
server TCP interfaces) sizes `HW_MTU` from the 10 Mbps bitrate guess →
8192, and `RNS.Reticulum.LINK_MTU_DISCOVERY = True` negotiates each link
up to it. No config change is required for the guild topology.

Caveats stated plainly:
- Loopback only, one desktop core per end. The hub VPS (199.231.189.136)
  must re-run the probe before M2 lands (M1 acceptance item); nothing
  here assumes the hub numbers yet.
- Multi-hop mesh paths (a member behind shared nodes, or any non-TCP
  hop without a known bitrate) signal default MTU per hop and cap links
  back at 500/431. Video therefore NEVER assumes 8111: chunk size is
  `min(link.get_mdu(), …)` per target link at send time.
- Raw link packets are unacked (only requests/resources retry). Loss on
  loopback was 0; loss handling is drop-on-gap by design (§4).

## 3. Capacity model for 4 concurrent streams

Per-stream budgets (MJPEG, all-intra — every frame decodes standalone,
so there is no reference chain and dropped frames cost nothing later).
Sizes and costs are MEASURED (receipt: `tools/bench_video_jpeg.py`,
Pillow 12.1.1; static = flat frame + one shape, moving = ~2 % noise):

| track | measured size | fps | packets/s @8094 B chunks | bitrate |
| --- | --- | --- | --- | --- |
| camera 320×240 q65 | 2.4 KB static · 10.5 KB moving | 10 | ~3–20 | 0.2–0.85 Mbps |
| screen 960×600 q50 | 11 KB static · 53 KB moving | 8 | ~11–56 | 0.7–3.4 Mbps |

Encode cost is not the bottleneck (1.0–2.5 ms/frame camera,
5.8–10.3 ms/screen worst measured) — pacing and per-packet hub cost
are. On the relay lane (400 B chunks → 383 B payload) a moving 960×600
frame is ~139 chunks and a moving 1280×720 frame (84 KB measured) is
~221 — under the 255-chunk ceiling but close enough that the ladder
downshifts before the chunker refuses.

Hub load, worst case — all 4 streams relayed (every pair undialable),
6 other viewers, default-MTU-safe 400 B relay chunks at the measured
moving-screen peak (~56 pkt/s per stream): inbound 224 pkt/s × 0.9 ms
≈ 0.2 core; fan-out 224 × 6 = 1344 pkt/s × 0.54 ms ≈ 0.73 core.
**≈ 0.9 core worst-worst and transient (motion bursts, then
skip-identical) — feasible but the binding constraint.** Direct P2P (the normal path) removes the hub
from the media plane entirely: hub carries zero media packets for 4
streams; the load moves to each publisher's uplink and each viewer's
downlink (~4–8 Mbps for 4 streams — fine on broadband, impossible on
LoRa-class links, which is what the adaptive ladder (§5) is for).

Conclusion: the 4-stream target is met by the voice architecture
extended with per-track destinations, with P2P as the rule and relay as
a bounded fallback. No new transport is built.

## 4. Design

### Scope

- Voice channels only (kind "voice"), matching Discord's mental model:
  join the room (voice) → optionally publish camera / screen tracks.
- Desktop first (Linux X11 + Windows). Android keeps voice; Android
  video is a later build-order item (§7 M5).

### Roster: tracks ride the voice room

`VOICE_ROOMS[cid][viewer]` gains an optional `tracks` dict alongside
`dest`/`muted`/`at`:

```python
{"dest": <voice dest>, "muted": False, "at": ts,
 "tracks": {"cam": {"dest": hex, "fps": 10, "w": 320, "h": 240},
            "scr": {"dest": hex, "fps": 8, "w": 960, "h": 600}}}
```

- `api_v1_voice_join` accepts optional `tracks` (validated: dest hex,
  fps ≤ 15, w/h ≤ 1280×720; unknown keys rejected). Absent = unchanged
  behaviour, so voice-only clients are untouched.
- Roster events (`voice_state`) already carry the member dicts; the
  extra keys flow for free. Sweep/reaper/pruning are unchanged — a
  member without a live link loses voice AND video, one mechanism.
- Track destinations are per-track aspects on the member identity:
  `shades`/`vcam` and `shades`/`vscr` (matching VoiceLane's
  `shades`/`voice` naming). One destination per track lets a member
  publish camera + screen simultaneously on independent links.

### Wire: `video_wire.py` (Kivy-free, pure stdlib)

Packet = one RNS link packet body:

```
b"V" | kind(1: 0=cam, 1=scr) | flags(1) | frame_seq u32 |
chunk_idx u8 | chunk_cnt u8 | ts u64 (sender µs) | payload
```

- Sender chunks each encoded frame to `min(CHUNK_MAX, link.get_mdu() - 24)`
  per target link. CHUNK_MAX = 8100 (probe-measured safe on TCP links);
  the relay lane and any non-TCP link fall back to ≤ 400 B chunks.
- Receiver reassembles keyed on (sender viewer hash, kind, frame_seq);
  **renders the LATEST complete frame** and drops older ones — video
  wants freshness, not completeness. Incomplete frames age out
  (≥ 1.5 × frame interval) and are dropped; no retransmit ever.
- MJPEG is all-intra: gaps lose frames, nothing else. No keyframe
  machinery in v1 (the `flags` byte is reserved for a future inter-frame
  codec, VP8/12 via a ctypes libvpx binding — the voice_codec.py
  ctypes precedent).

### Engine: `app_video.py` (Kivy-free, transport-injected — mirrors VoiceEngine)

- `MediaPublisher`: capture → encode → pace → fan-out. Per viewer link:
  chunk, send, and a drop rule — if the encode loop is late, downshift
  the ladder (fps → quality → resolution, bounded floor 2 fps / q30 /
  240p). Fan-out to `_in_links` (viewers who dialed the track dest).
- `MediaViewer`: dials each roster peer's track dests (same dialer +
  `DIAL_MAX_TRIES` backoff shape as VoiceEngine), reassembles, renders
  latest-complete at ≤ 8 fps UI updates (extra frames dropped at
  render, never queued).
- Relay fallback, identical trigger to voice (`_relay_peers`):
  undialable peers → publish chunks as raw `k:"video-pub"` link packets
  on the guild link (resolved from the viewer's room, no channel field,
  under the link MTU), or b64 `/api/v1/video/publish` as the
  request-shaped fallback. Both end in `_push_video`, the
  `_push_voice` twin: fan to room subscribers' links re-chunked per
  link MDU, `rate_ok(viewer, "_video_pub", 3600, 60)` (60 pkt/s per
  publisher sustained), never the event ring.
- Raw video traffic refreshes `ONLINE_LINK_SPOT` like voice-pub does —
  a publisher must not reap mid-stream.

### Hub: endpoints + verification

- `api_v1_voice_join` extension (tracks) — the only roster change.
- `/api/v1/video/publish` (b64 chunk, request-shaped fallback) and the
  raw `video-pub` demux lane. Both: membership in the room (from the
  link's viewer, never the payload), `rate_ok`, VIEW perm on the
  channel at fan-out time (same gate as `_push_voice`).
- No DB tables, no migrations, no new channel kind, no schema change.

### Client UI (kv_md.kv + kivy_client mixin)

- A video strip above the composer on voice channels: one `VideoTile`
  per publishing peer + self-view. Tile = AsyncImage-style widget;
  decoded JPEG bytes become a texture on the UI thread
  (`Clock.mainthread` — worker threads never touch widgets), ≤ 8 fps.
- "Share screen" (desktop): `mss` behind an optional runtime import —
  absent wheel = button hidden, not an import crash (the client-CI
  import-cleanliness law). Capture downscaled to ≤ 960×600, q50,
  skip-identical frames (hash), keyframe (any frame) at ≤ 2 s cadence
  when nothing changes.
- "Camera" (desktop): optional OpenCV import; unavailable = disabled
  with a reason in the tooltip, mirroring `VoiceCodecUnavailable`'s
  degrade-don't-die contract.
- Audio stays exactly the existing voice engine. Video adds tracks; it
  does not fork the audio path.

## 5. Acceptance for the 4-stream target

A battery (real RNS, two-process lanes like the voice integ) runs **4
fake publishers × 2 viewers for ≥ 60 s**: 2 camera-rate streams (10
pkt/s × 8 KB) + 2 screen-rate streams (30 pkt/s × 8 KB) — 80 pkt/s
aggregate ≈ 5.2 Mbps, well inside the measured envelope. Assert:
received ratio ≥ 99 % on loopback, per-frame end-to-end p95 < 100 ms
(lane-local), hub-free P2P delivery (hub sees zero media packets), and
— on the relay lane — delivery with the 400 B chunk path. The probe
that produced §2 graduates into this battery's fixtures.

**Met (v0.36.63, `tests/test_video_integ.py` + `video_integ_peer.py`):**
76/0 — 4 publisher processes + 2 co-hosted viewers, both viewers at 4
direct links, all eight streams at ratio 1.0, integrity clean, e2e p95
3-7 ms, zero relay use on the direct phase; the relay pair delivers at
1.0 on the 400 B lane (417 B max chunk). The acceptance surfaced a real
engine bug first: one-directional media starves the SENDER's side of
each link (the receiver never transmits), RNS's link watchdog marks it
STALE at ~10 s of inbound silence and tears it down ~5 s later, and
`RNSLinkVideoProxy.alive` treated STALE as dead — the engine silently
skipped ~8 % of frames in periodic ~1 s windows. Fixed: `alive` accepts
STALE (RNS revives it on the next packet), and the engine keepalives its
out links every 4 s with a benign byte (the hub's own keepalive-loop
law, applied to peer lanes).

## 6. Phases

- **M1 — wire + engine + bench.** `video_wire.py`, `app_video.py`
  (engine, fake transport), roster `tracks` (server + api + batteries),
  JPEG size/encode bench pinning the §3 table. Batteries:
  test_video_wire.py (chunk boundaries 431/8111, 4-stream interleave,
  loss/reorder drop rules, stale drop), test_video_engine.py
  (roster dials, relay trigger, ladder downshift), test_voice_rooms.py
  extensions (tracks validation, leave cleanup, reaper).
- **M2 — screen share, desktop.** mss capture (optional import), the
  publisher/viewer UI, guild_api methods, `_push_video` + raw lane +
  rate gates, hub probe re-run on the VPS. Integ battery per §5.
- **M3 — camera, desktop.** Optional OpenCV capture, self-view,
  per-track mute/unmute, simultaneous cam+scr.
- **M4 — hardening.** Adaptive ladder receipts, multi-hop 431 lane
  validated over a 2-hop RNS path, moderator "stop stream" (leave-room
  force via existing mod powers), docs.
  Landed (v0.36.64):
  - *Ladder rungs*: at the fps floor the engine calls the source's
    `adapt_down()` — the source trades resolution and quality (rungs
    from its preset down to ~half size / q30 floor); `ladder_rungs` is
    the receipt. Bench/lambda sources without `adapt_down` degrade
    silently to the fps floor.
  - *431 lane*: `tests/test_video_431lane.py` — the dialing side's
    interface carries `fixed_mtu = 500`, the link negotiates MDU 431,
    8 KB frames flow as 19-chunk packets (ratio 1.0, e2e p95 19 ms).
    Finding: RNS 1.1.3 signals the INITIATOR's next-hop HW_MTU in the
    link request and the terminator accepts it unclamped — a
    server-side `fixed_mtu` does NOT cap the link; the dialing side's
    interface must carry it.
  - *Moderator stop-stream*: `/api/v1/voice/stop` (mod-only leave-room
    force; roster push drops the member and peers tear their links
    down), `GuildAPI.voice_stop`, audited (`mod.stop_stream`) and in
    the public moderation log.
  - *Stop-stream affordance (v0.36.79)*: a moderator pressing another
    member's rail line stops their stream — `VoiceRow` member lines
    are tappable (`bind_action(..., on_stop=...)`, `render(...,
    is_mod=...)`); the row's own join/leave/mute dispatch yields on an
    actionable member line; non-mods' lines are inert. The panel calls
    `voice_stop` off the UI thread and reports the result.
    - *Control-surface audit (v0.36.81)*: two gaps found and filled.
      *Deafen*: `VoiceEngine.set_deafened` mutes INCOMING audio only
      (the player loop keeps draining the jitter buffers so nothing
      backs up; speaking indicators stay live); the in-call mini row
      gains a hear/deaf tap. *Per-stream stop*: `MediaEngine.deny_dest /
      allow_dest / denied` — a viewer stops receiving one peer's video
      track (the link tears down and roster syncs never re-dial) and
      resumes it; every peer tile carries an x/get tap.
- **M5 — Android.** CLAIMED — build order in `plan_android_video.md`.
  Ground floor landed (v0.36.80): `video_source.yuv420_to_rgb` (the
  CameraX YUV_420_888 -> RGB converter, pure Python, exact >>8 BT.601
  limited-range form, stride-aware) with `tests/test_video_android.py`
  10/0. The CameraX/MediaProjection choreography needs an on-device
  receipt before anything is claimed working on a phone.

## 7. Risks / open questions

- **Hub VPS CPU — MEASURED (2026-12-15), the fan-out cap does NOT
  trigger.** The §5 battery was run ON the hub VPS (199.231.189.136,
  1 vCPU) with the hub and all six peers on that box: **75 pass, 1
  fail** — all eight direct streams at ratio 1.0, integrity clean,
  e2e p95 < 100 ms, zero relay use on the direct phase, and the relay
  pair delivering at ratio 1.0 on the 400 B lane. The hub process used
  **0.19–0.30 s of CPU for the whole ~2.5 min battery** while the box
  itself was only **19.7 % busy** — the hub is not the bottleneck, so
  the relay lane's max-concurrent-streams cap stays out of
  server_config. Production hub deployed to v0.36.64 (service
  `sHades-guild.service`, health verified).
- **Open: the relay lane's publish-request latency on VPS hardware.**
  The one failing assertion is the relay lane's e2e p95 (798 ms vs
  the 250 ms threshold; avg 77 ms). Localized by measurement, not
  inference:
  - the publisher's pacer stalled **6 × 0.83 s** while its
    `/api/v1/video/publish` requests were outstanding (80 publishes,
    20 chunks per frame, viewer `pkt_in` 1580 packets, ratio 1.0, zero
    loss);
  - the **hub is exonerated**: instrumenting the hub's fan-out on the
    VPS (a scratch copy of the repo, never production) shows
    **7–16 ms per 20-chunk frame** for the whole `_push_video` loop,
    and the request handler does no DB/audit write;
  - **not CPU**: the VPS box was 4–25 % busy during the relay phase
    (max 70.6 % over the whole run) — a 1-vCPU box that was idle;
  - **not contention with the dialer**: the dialer runs on its own
    thread, and the publisher's 9 dial failures are recorded
    separately from the stalls;
  - so the stall is in the **RNS request round-trip itself**
    (11 KB request body: base64 of the frame's msgpack'd chunk list),
    intermittently, on VPS hardware — while the same battery on the
    desktop passes the 250 ms threshold.
  **MEASURED (2026-12-18): the stall is the request BODY crossing the
  single-packet limit.** The queued experiment was run on the VPS
  (scratch copy of the repo at /root/tmp/bench-repo, the battery's own
  hub on port 42451 — the live hub was never involved). The bench now
  measures the publish request's OWN round-trip and can cap the chunks
  per request (`SHADES_PUB_CHUNKS`):

  | chunks/request | body | publish p50 | publish p95 | publish max |
  |---|---|---|---|---|
  | 1 | ~0.5 KB | 21.44 ms | **22.01 ms** | 22.79 ms |
  | 8 | ~4.4 KB | 21.47 ms | **22.36 ms** | 25.36 ms |
  | 12 | ~6.6 KB | 21.48 ms | **22.39 ms** | 29.85 ms |
  | 20 | ~11 KB | 23.04 ms | **386.32 ms** | 389.39 ms |

  The MEDIAN is flat (21.4-23.0 ms) across every body size; only the
  TAIL explodes, and it does so between 12 and 20 chunks — i.e. exactly
  where the base64 body crosses the RNS request's single-packet
  capacity (~8 KB). A body that fits is a flat ~22 ms; an 11 KB body
  intermittently costs ~380 ms. That is RNS request fragmentation on
  the link, not the hub: the hub's fan-out was measured at 7-16 ms per
  20-chunk frame, and the truncated-body runs relay strictly fewer
  bytes, so the fan-out cannot account for a 17x tail.

  Caveat, stated plainly: the 1/8/12-chunk runs publish INCOMPLETE
  frames (the cap truncates the frame), so their end-to-end checks
  fail by construction — they are valid measurements of the publish
  request's round-trip, which is the quantity under test, and nothing
  more.

  **The fix, now concrete:** keep the published body under the request
  MDU — cap a relay-published frame at ~12 chunks of 400 B (~6.6 KB
  body), which means the publisher must choose a frame that fits
  (a tighter JPEG budget on the relay path, or splitting the publish
  across requests with a batch semantic on the wire). The direct lane
  is unaffected — it is one 8 KB packet per frame.

- **IMPLEMENTED (v0.36.77): the relay publish has a body budget.**
  `app_video.py`: `RELAY_CHUNK_MAX = 12`. When the relay is engaged
  and the frame would need more chunks than the budget, the engine
  asks the SOURCE for a smaller frame (the existing quality ladder's
  `adapt_down()`) and skips THIS frame's relay publish — a dropped
  frame costs one tick, an oversized body costs a ~380 ms request.
  The DIRECT lane is untouched: the frame still goes to its direct
  links at full size. Receipt: `tests/test_video_relay_budget.py`,
  12/0 — a frame within the budget is published whole; an oversized
  frame is not published and the source is asked to adapt; the ladder
  rung is counted; the direct link still receives the oversized frame
  while the relay publish is skipped; the ladder converges under the
  budget and the relay publish resumes.

  **Still open:** a frame that cannot be made small enough (a 4K screen
  share) needs the other fix — splitting the publish across requests
  with a batch semantic on the wire (the hub's `_push_video` and the
  client's demux would both change). The budget is the cheap half and
  the one the measured stall needs.

- **IMPLEMENTED (v0.36.78): the frame rides SEVERAL requests (the
  parts), so no frame is lost and no ladder is needed.** The hub
  already fans each CHUNK out on its own and every chunk is
  self-describing (the frame's seq and the chunk's index ride in the
  chunk header), so the split needed **no wire change and no client
  demux change**: the publisher sends a frame's chunks as N requests,
  each within the request MDU, and the receiver's reassembler puts them
  back together as before.
  - `app_video.py`: the relay publish splits the chunk list into parts
    of `RELAY_CHUNK_MAX` (12) chunks and publishes them in order,
    carrying the frame's id, the part index and the part count. A frame
    that fits still rides a single part — the same wire shape as
    before.
  - `guild_api.py`: `video_publish(..., frame_id, part, parts)` — the
    part fields are optional, so an older hub face still works.
  - `sHades.py`: the publish endpoint validates the part fields
    (`VIDEO_FRAME_PARTS_MAX = 32`, the index within range) and forwards
    the chunks exactly as before.
  - Receipt: `tests/test_video_relay_budget.py`, 16/0 — a frame within
    the budget rides one part; an oversized frame is published IN
    PARTS, every part within the budget, every frame's parts
    contiguous and complete, no chunk lost (the parts cover the whole
    frame), the source is never asked to adapt, and the direct lane is
    untouched.

- **VERIFIED (2026-12-18, v0.36.78): the split holds on the VPS — 76
  pass, 0 fail.** The same battery, the same box, the deployed hub
  (v0.36.78) serving the part validation, the bench's 20-chunk frames
  riding TWO requests each, no truncation (the chunk-limit knob reads
  0):

      RELAY PUBLISH LATENCY: p50=21.33 ms  p95=22.01 ms  max=23.87 ms
      PASS  relay ratio >= 0.99
      PASS  relay frames intact
      PASS  relay sustained span
      PASS  relay e2e p95 < 250ms
      RESULT: 76 pass, 0 fail

  "relay frames intact" is the load-bearing assertion here: the
  receiver reassembled the parts back into whole frames with no change
  to its demux, which is what the split promised. A frame that cannot
  be made small enough now costs several requests instead of a ~380 ms
  one — and no frame is dropped.

- **VERIFIED (2026-12-18, v0.36.77): the §5 battery is FULLY GREEN on
  the VPS — 76 pass, 0 fail.** The same battery, the same box, the fix
  in place and NO truncation (the chunk-limit knob reads 0, so every
  frame is whole):

      RELAY PUBLISH LATENCY: p50=21.67 ms  p95=22.31 ms  max=23.24 ms
      PASS  relay ratio >= 0.99
      PASS  relay frames intact
      PASS  relay sustained span
      PASS  relay e2e p95 < 250ms
      RESULT: 76 pass, 0 fail

  The publish round-trip's p95 went from **386 ms to 22.31 ms** (the
  same measurement that was 22 ms for a small body) and the e2e p95
  now clears the 250 ms threshold. This is the first fully passing §5
  battery on the VPS: every earlier run failed exactly one assertion,
  the relay lane's e2e p95.
- MJPEG bitrate on noisy screen content: the ladder trades to 240p/q30
  before dropping below 2 fps. **VP8 ground floor LANDED (v0.36.84):**
  `video_codec.py` — libvpx via ctypes (encoder/decoder, RGB↔I420 in
  the exact >>8 BT.601 pair, keyframe forcing), `tests/test_video_
  codec.py` 9/0 with the measured receipt: the same noisy 320×240
  sequence costs **26× less in VP8 at 300 kbps than MJPEG q65** (1274
  vs 33548 B/frame). The ctypes structs are transcribed from the
  installed 1.16 headers (the _ver ABI constants: encoder 39, decoder
  12) and every step fail-fasts on the library's own error codes.
  NOT integrated yet — the next stage changes semantics: the wire
  flags byte, and the reassembler must become keyframe-aware (a
  complete non-key frame after a gap is undecodable; render-only-
  keyframes-after-gap), plus the tile's non-JPEG decode path.
- Wayland screen capture: LANDED for the wlroots family (v0.36.83) —
  the scr arm falls back to `grim` when mss is absent (river/sway/
  hyprland; measured ~0.2 s/frame on river, which the fps ladder
  trades to its floor; `tests/test_video_grim.py` runs REAL captures
  when a Wayland session with grim exists and skips by name on CI).
  The portal/PipeWire path (GNOME/KDE, per-output capture, window-only
  capture) is still future work; v1 is X11 + Windows + wlroots-Wayland,
  and everyone else gets "share unavailable" (named reason).
- Two destination aspects (`vcam`/`vscr`) per publishing member double
  the dial count per viewer (≤ 8 links for 4 peers) — RNS handles
  concurrent links per identity, and the dialer paces them; if link
  storms show up, collapse to one `vmedia` destination with a track
  byte in the wire header (the header already carries `kind`).

## 8. Non-goals (v1)

- No recording, no VOD, no retransmission/FEC.
- No video in chat/site channels (voice kind only).
- No inter-frame codecs (VP8/H.264) — MJPEG only; `flags` reserves it.
- No Android capture; no Wayland/portal capture.
- No WebRTC/SDP/ICE — Reticulum links ARE the session layer.
