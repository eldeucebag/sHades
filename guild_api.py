#!/usr/bin/env python3
"""Guild API client — the RNS-link wrapper for the sHades guild node.

Carved out of kivy_client.py (client split, step 1). GuildAPI is a thin
wrapper around an RNS Link: it speaks the guild's /api/* endpoints
(msgpack) for messages, state, avatars and attachments. It takes only
what it needs — the reticulum instance, the link, and optional callbacks
(on_error, on_dead, log) — and never touches the UI, so it stays
import-safe for unit tests (only stdlib + RNS).

kivy_client.py keeps a thin re-export (`from guild_api import GuildAPI`)
so existing names keep working: kc.GuildAPI, and the two construction
sites in sHadesClientApp (which pass log=dlog).
"""

import base64
import json
import time
import threading

import RNS
from RNS.vendor import umsgpack as msgpack

# Client-side cap for assembling a chunked read into one blob; mirrors
# MAX_ATTACHMENT_SZ (the 10 MB payload law) on the server.
BLOB_ASSEMBLE_MAX = 10 * 1024 * 1024


class GuildAPI:
    """Thin wrapper around an RNS Link to the sHades guild node."""

    def __init__(self, reticulum, link, on_error=None, on_dead=None,
                 log=None):
        self.reticulum = reticulum
        self.link = link
        self.on_error = on_error or (lambda *a: None)
        # log is injected (kivy_client passes dlog): guild_api must
        # not import kivy_client for its DEBUG-gated logger.
        self._log = log or (lambda *a: None)
        # v0.31.2 link self-heal: called when a request lands on a link
        # that is no longer ACTIVE (or raises) -- the app re-establishes
        # and re-primes in one place instead of dying until restart.
        self.on_dead = on_dead or (lambda *a: None)

    def _check_dead(self):
        st = getattr(self.link, "status", None)
        if st is not None and st != RNS.Link.ACTIVE:
            try:
                self.on_dead(st)
            except Exception:
                pass
            return True
        return False

    # H6: idempotent reads retried on timeout (once or twice, short
    # backoff). A burst-timeout (~5-10% under load) must not surface
    # as a sticky "fetch failed" with no retry, and a POST must never
    # be re-issued -- it is not idempotent. The whitelist is the
    # complete set of retried paths; everything else (posts, edits,
    # deletes, register, avatar upload, ...) attempts exactly once.
    _READ_RETRY_PATHS = frozenset((
        "/api/messages",          # _fetch_messages
        "/api/v1/channels/list",  # _refresh_channels_from_guild
        "/api/v1/whoami",         # _fetch_whoami
    ))
    _READ_RETRIES = 2
    _READ_RETRY_BACKOFF = (0.3, 0.6)

    def _request(self, path, data, timeout=10):
        if path in self._READ_RETRY_PATHS:
            for attempt in range(self._READ_RETRIES + 1):
                res = self._request_once(path, data, timeout)
                if res.get("ok") or res.get("error") != "timeout":
                    return res
                if attempt < self._READ_RETRIES:
                    time.sleep(self._READ_RETRY_BACKOFF[attempt])
            return res
        return self._request_once(path, data, timeout)

    def _exchange(self, path, data, timeout):
        """Send once and wait for the Reticulum receipt on the calling worker."""
        if self._check_dead():
            return None, {"ok": 0, "error": "link dead"}
        finished = threading.Event()
        deadline = time.monotonic() + timeout

        def conclude(_receipt):
            finished.set()

        try:
            receipt = self.link.request(path, data=data, timeout=timeout,
                                        response_callback=conclude,
                                        failed_callback=conclude)
        except Exception as e:
            self._log("request on link failed: %r" % (e,))
            try:
                self.on_dead("raise")
            except Exception:
                pass
            return None, {"ok": 0, "error": "link dead"}
        if receipt is False:
            if self._check_dead():
                return None, {"ok": 0, "error": "link dead"}
            return None, {"ok": 0, "error": "request failed"}
        if receipt is True:
            return None, {"ok": 0, "error": "no response receipt",
                          "unconfirmed": True}
        if (hasattr(receipt, "response") and receipt.response is None
                and getattr(receipt, "status", None) != RNS.RequestReceipt.FAILED):
            finished.wait(max(0, deadline - time.monotonic()))
        response = getattr(receipt, "response", None)
        if response is not None:
            return response, None
        if self._check_dead():
            return None, {"ok": 0, "error": "link dead"}
        error = {"ok": 0, "error": "timeout"}
        status = getattr(receipt, "status", None)
        if status is not None:
            error["receipt_state"] = str(status)
        return None, error

    def _request_once(self, path, data, timeout=10):
        response, error = self._exchange(
            path, data if isinstance(data, dict) else {}, timeout)
        if error is not None:
            if error.get("unconfirmed"):
                return {"ok": 1, "unconfirmed": True}
            return error
        try:
            result = msgpack.unpackb(response, raw=False)
            if isinstance(result, dict):
                return result
        except Exception as e:
            return {"ok": 0, "error": "bad response: %s" % e}
        return {"ok": 0, "error": "bad response: expected an object"}

    def state(self, channel):
        return self._request("/api/state", {"channel": channel})

    def messages(self, channel, since_id=None, since_ts=None, before=None, limit=50):
        data = {"channel": channel, "limit": limit}
        if since_id is not None:
            data["since_id"] = since_id
        if since_ts is not None:
            data["since_ts"] = since_ts
        if before is not None:
            data["before"] = before
        return self._request("/api/messages", data)

    def post(self, channel, content, attachments=None):
        data = {"channel": channel, "content": content}
        if attachments:
            data["attachments"] = attachments
        return self._request("/api/post", data)

    def edit(self, msg_id, content):
        return self._request("/api/edit", {"msg": msg_id, "content": content})

    def delete(self, msg_id):
        return self._request("/api/delete", {"msg": msg_id})

    def register_node(self, node_hash):
        """Register this client's node destination hash with the guild index.

        v0.29: a ONE-SHOT directory write at connect (and on reconnect).
        Presence is not this call any more: the guild derives presence from
        link liveness (RNS keepalives and teardowns), so the client holds no
        heartbeat of its own. RNS is cryptographically addressed — members
        reach a node by its destination hash (Identity.recall + RNS.Link),
        never by ip:port, so address/port left the protocol. No identity is
        asserted in the payload — the guild derives the user hash from the
        identity this link was identified with, so it cannot be forged.
        """
        return self._request("/api/register_node", {"node_hash": node_hash})

    def lookup_node(self, node_hash):
        return self._request("/api/lookup_node", {"node_hash": node_hash})

    def register(self, username, profile_node=""):
        return self._request("/api/register",
                             {"username": username, "profile_node": profile_node})

    def avatar_upload(self, blob, timeout=30):
        # v0.26: timeout raised from 10s -- the avatar payload moves as
        # an RNS resource transfer and slower links need the headroom.
        return self._request("/api/avatar", {"avatar": blob}, timeout=timeout)

    def avatar_get(self, user_hash):
        return self._request("/api/avatar_get", {"user": user_hash})

    def nodes(self):
        """Fetch the current active node registry from the guild."""
        return self._request("/api/nodes", {})

    def presence(self):
        """Fetch the active user list — who is currently pinging the guild.

        Stale clients are absent from the response, not flagged, so a caller
        that mirrors this list is pruned automatically.
        """
        return self._request("/api/presence", {})

    # ---- JSON API v1 (json bytes over the same RNS link; no HTTP anywhere) ----

    def _request_json(self, path, data, timeout=10.0):
        if path in self._READ_RETRY_PATHS:
            for attempt in range(self._READ_RETRIES + 1):
                res = self._request_json_once(path, data, timeout)
                if res.get("ok") or res.get("error") != "timeout":
                    return res
                if attempt < self._READ_RETRIES:
                    time.sleep(self._READ_RETRY_BACKOFF[attempt])
            return res
        return self._request_json_once(path, data, timeout)

    def _request_json_once(self, path, data, timeout=10.0):
        payload = json.dumps(data if data is not None else {}).encode("utf-8")
        response, error = self._exchange(path, payload, timeout)
        if error is not None:
            return error
        try:
            result = json.loads(response.decode("utf-8"))
            if isinstance(result, dict):
                return result
        except Exception as e:
            return {"ok": 0, "error": "bad response: %s" % e}
        return {"ok": 0, "error": "bad response: expected an object"}

    def channels_list(self):
        return self._request_json("/api/v1/channels/list", {})

    def mentions(self, limit=50, unread_only=False, mark_read=None):
        """Server-side @mention inbox for the requesting user."""
        data = {"limit": limit, "unread_only": bool(unread_only)}
        if mark_read:
            data["mark_read"] = list(mark_read)
        return self._request_json("/api/v1/mentions", data)

    def channels_create(self, name, kind="chat", manifest=None):
        data = {"name": name, "kind": kind}
        if manifest is not None:
            data["manifest"] = manifest
        return self._request_json("/api/v1/channels/create", data)

    def channels_reorder(self, order):
        return self._request_json("/api/v1/channels/reorder",
                                  {"order": order})

    def channels_info(self, channel):
        return self._request_json("/api/v1/channels/info", {"channel": channel})

    def stream_subscribe(self, channel, cursor=None):
        data = {"channel": channel}
        if cursor is not None:
            data["cursor"] = cursor
        return self._request_json("/api/v1/stream/subscribe", data)

    def stream_poll(self, cursor=None, timeout_s=4.0):
        data = {"timeout_s": timeout_s}
        if cursor is not None:
            data["cursor"] = cursor
        # server may hold the poll for timeout_s; allow RTT on top
        return self._request_json("/api/v1/stream/poll", data, timeout=timeout_s + 8)

    def stream_unsubscribe(self):
        return self._request_json("/api/v1/stream/unsubscribe", {})

    # Voice rooms: the hub is the directory; the roster here, audio over
    # direct peer links below (tay, 2026-11-23).
    def voice_join(self, channel, dest, muted=False, tracks=None):
        """Join the room's voice roster; tracks (plan_videochat.md) is
        the optional video announce: {"cam": {...}, "scr": {...}}."""
        data = {"channel": channel, "dest": dest, "muted": bool(muted)}
        if tracks:
            data["tracks"] = tracks
        return self._request_json("/api/v1/voice/join", data)

    def voice_leave(self):
        return self._request_json("/api/v1/voice/leave", {})

    def voice_stop(self, channel, viewer):
        """Moderator stop-stream (plan_videochat.md M4): force a member
        out of one voice room. Moderator powers; the roster push drops
        the member and peers tear their links down."""
        return self._request_json("/api/v1/voice/stop",
                                  {"channel": channel, "viewer": viewer})

    # ---- review records (plan_governance.md M1-M2, M9) -------------------

    # ---- the governance console (plan_governance.md M3-M11) -------------
    # Every surface the hub exposes, so the UI can reach all of it.

    def charter_get(self):
        """The community's charter: the current version and its accepts."""
        return self._request_json("/api/v1/charter/get", {})

    def charter_list(self):
        return self._request_json("/api/v1/charter/list", {})

    def charter_publish(self, title, body):
        return self._request_json("/api/v1/charter/publish",
                                  {"title": title, "body": body})

    def charter_amend(self, body):
        return self._request_json("/api/v1/charter/amend", {"body": body})

    def charter_accept(self, version):
        return self._request_json("/api/v1/charter/accept",
                                  {"version": version})

    def delegation_list(self):
        return self._request_json("/api/v1/delegation/list", {})

    def delegation_issue(self, delegate, perms, scope="*", ttl_s=86400):
        """Delegate capabilities you hold. The delegate confers nothing
        beyond what you still hold."""
        return self._request_json("/api/v1/delegation/issue",
                                  {"delegate": delegate, "perms": perms,
                                   "scope": scope, "ttl_s": ttl_s})

    def delegation_revoke(self, delegation_id):
        return self._request_json("/api/v1/delegation/revoke",
                                  {"delegation_id": delegation_id})

    def stewardship_list(self):
        return self._request_json("/api/v1/stewardship/list", {})

    def key_status(self):
        """The community's cryptographic state."""
        return self._request_json("/api/v1/governance/key/status", {})

    def key_rotate(self):
        """Rotate the community key: the cryptographic alternative to
        excluding anyone."""
        return self._request_json("/api/v1/governance/key/rotate", {})

    def governance_budget(self):
        """This identity's resource budget."""
        return self._request_json("/api/v1/governance/budget", {})

    def trust_claims(self, subject):
        return self._request_json("/api/v1/trust/claims",
                                  {"subject": subject})

    def trust_policy(self):
        return self._request_json("/api/v1/trust/policy", {})

    def trust_claim(self, subject, kind, statement, source_community=""):
        """Record a trust claim about a participant."""
        return self._request_json("/api/v1/trust/claim",
                                  {"subject": subject, "kind": kind,
                                   "statement": statement,
                                   "source_community": source_community})

    def trust_withdraw(self, claim_id, reason=""):
        return self._request_json("/api/v1/trust/withdraw",
                                  {"claim_id": claim_id, "reason": reason})

    def exclusion_boundary(self):
        """The application/transport exclusion boundary."""
        return self._request_json("/api/v1/exclusion/boundary", {})

    def transport_exclusions(self):
        return self._request_json("/api/v1/exclusion/transport/list", {})

    def transport_exclusion_issue(self, peer, scope="transport", reason=""):
        """This OPERATOR's transport-level exclusion of a peer."""
        return self._request_json("/api/v1/exclusion/transport",
                                  {"peer": peer, "scope": scope,
                                   "reason": reason})

    def transport_exclusion_revoke(self, exclusion_id, reason=""):
        return self._request_json("/api/v1/exclusion/transport/revoke",
                                  {"exclusion_id": exclusion_id,
                                   "reason": reason})

    def review_suggestion_add(self, case_id, body, kind="observation",
                              grant="", page="review",
                              automation_name=""):
        """Contribute a SUGGESTION to a case under a grant -- an input to
        a human review, never a verdict."""
        return self._request_json("/api/v1/review/suggestion/add",
                                  {"case_id": case_id, "body": body,
                                   "kind": kind, "grant": grant, "page": page,
                                   "automation_name": automation_name})

    def governance_observatory(self):
        """The administrative observatory: a read-only view of the
        community's identity, network, stewardship, review records,
        trust, cryptographic state and resource economics."""
        return self._request_json("/api/v1/governance/observatory", {})

    def review_case_list(self):
        """The cases this viewer may read. The hub decides that set."""
        return self._request_json("/api/v1/review/case/list", {})

    def review_case_get(self, case_id):
        """One case: evidence, assessments, statements, the chain."""
        return self._request_json("/api/v1/review/case/get",
                                  {"case_id": case_id})

    def review_case_create(self, title, summary="", subject=""):
        """Open a review case."""
        return self._request_json("/api/v1/review/case/create",
                                  {"title": title, "summary": summary,
                                   "subject": subject})

    def review_evidence_add(self, case_id, body, kind="statement"):
        """Attach evidence to a case."""
        return self._request_json("/api/v1/review/evidence/add",
                                  {"case_id": case_id, "body": body,
                                   "kind": kind})

    def review_assessment_add(self, case_id, verdict, rationale=""):
        """Record this reviewer's assessment (moderators only)."""
        return self._request_json("/api/v1/review/assessment/add",
                                  {"case_id": case_id, "verdict": verdict,
                                   "rationale": rationale})

    def review_statement_add(self, case_id, body):
        """The participant's response."""
        return self._request_json("/api/v1/review/statement/add",
                                  {"case_id": case_id, "body": body})

    def review_case_close(self, case_id, outcome):
        """Close a case with its outcome (moderators only)."""
        return self._request_json("/api/v1/review/case/close",
                                  {"case_id": case_id, "outcome": outcome})

    def review_casebook_export(self, case_id):
        """Export a case as a portable casebook."""
        return self._request_json("/api/v1/review/casebook/export",
                                  {"case_id": case_id})

    def review_casebook_import(self, casebook):
        """Import a casebook from another community."""
        return self._request_json("/api/v1/review/casebook/import",
                                  {"casebook": casebook})

    def voice_rooms(self):
        """Roster counts per voice channel, for the rail."""
        return self._request_json("/api/v1/voice/rooms", {})

    def voice_publish(self, channel, body):
        """One speaker tick destined for the relay fallback. body is the
        engine's raw packet (seq + codec packet); it rides the request
        body b64 and the hub fans it to the room's other subscriber
        links as a k:"voice" raw push frame."""
        import base64
        raw = body if isinstance(body, (bytes, bytearray)) else bytes(body)
        return self._request_json(
            "/api/v1/voice/publish",
            {"channel": channel,
             "body": base64.b64encode(bytes(raw)).decode("ascii")})

    def video_publish(self, channel, track, chunks, frame_id="",
                      part=None, parts=None):
        """One publisher tick destined for the video relay fallback
        (plan_videochat.md): chunks is the frame's list of wire packets
        (bytes, <=400-byte-lane sized). They ride b64 msgpack; the hub
        fans each out as a k:"video" raw push frame tagged with the
        sender's track destination.

        A frame too big for one request rides SEVERAL requests (the
        parts): each request's body stays under the RNS request MDU,
        which is what keeps the publish round-trip flat (plan_videochat.md
        §7). The parts are optional -- a single-request publish is the
        same wire shape as before."""
        import base64
        from RNS.vendor import umsgpack as msgpack
        frame = msgpack.packb([bytes(c) for c in (chunks or [])])
        payload = {"channel": channel, "track": track,
                   "body": base64.b64encode(frame).decode("ascii")}
        if frame_id and part is not None and parts is not None:
            payload["frame_id"] = frame_id
            payload["part"] = part
            payload["parts"] = parts
        return self._request_json("/api/v1/video/publish", payload)

    def typing(self, channel, active=True):
        return self._request_json("/api/v1/typing",
                                  {"channel": channel, "active": bool(active)})

    def presence_v1(self):
        """Active users plus the channel each one is streaming."""
        return self._request_json("/api/v1/presence", {})

    def blobs_put(self, name, mime, data, on_progress=None):
        """Upload one content-addressed blob (v1). Returns
        {ok, blob_id, size, path} — reference blob_id from post_v1.

        Chunked automatically (v0.29-c, tay: "The payload should be maximum
        of 10mb & automatically chunked, not timer based"): init -> byte-
        offset slices -> finish, the loop driven by each ack's next_offset.
        Retries rewrite the same offset, so they cannot corrupt the stream.
        Payloads above the limit fail fast with a named error.

        v0.32 mobile receipts: uploads timed out on the phone while the
        identical code sat fine on desktop (receipt: tay, "Neither one
        works"). The chunk deadline now matches the download doctrine
        (15s), and a receipt timeout shrinks the chunk and resumes from
        the last acked offset -- the server stores offset-addressed bytes
        (seek+write), so resuming rewrites bytes it already has instead of
        corrupting anything. Bounded: six shrink steps, then up to three
        retries at the floor; an aged-out staged handle re-inits once."""
        size = len(data)
        if size > 10 * 1024 * 1024:
            return {"ok": 0, "error": "payload too large: limit is 10 MB",
                    "size": size}
        res = self._request_json("/api/v1/blobs/put/init",
                                 {"name": name, "mime": mime, "size": size},
                                 timeout=15)
        if not res.get("ok"):
            res.setdefault("phase", "init")
            return res
        upload_id = res["upload_id"]
        step = int(res.get("chunk_size") or (256 * 1024))
        offset = 0
        fails = 0
        restarted = False
        while offset < size:
            piece = data[offset:offset + step]
            body = {
                "upload_id": upload_id, "offset": offset,
                "data_b64": base64.b64encode(piece).decode("ascii"),
            }
            if on_progress:
                on_progress(offset, size)
            res = self._request_json("/api/v1/blobs/put/chunk", body,
                                     timeout=15)
            if not res.get("ok"):
                err = res.get("error", "chunk failed")
                # the staged handle aged out mid-upload (600s idle law):
                # one deterministic restart, offsets driven anew
                if err == "unknown upload_id" and not restarted:
                    restarted = True
                    res2 = self._request_json(
                        "/api/v1/blobs/put/init",
                        {"name": name, "mime": mime, "size": size},
                        timeout=15)
                    if res2.get("ok"):
                        upload_id = res2["upload_id"]
                        offset = 0
                        fails = 0
                        continue
                # receipt timeout on a slow/high-RTT pipe: shrink the chunk
                # and resume from the last acked offset (bounded)
                if err == "timeout" and fails < 6 and step > 32 * 1024:
                    fails += 1
                    step = max(32 * 1024, step // 2)
                    res["phase"] = "chunk@%d/%d" % (offset, step)
                    continue
                if err == "timeout" and fails < 3:
                    fails += 1
                    continue
                print("blobs_put FAIL off=%s step=%s err=%s state=%s"
                      % (offset, step, err, res.get("receipt_state")))
                res.setdefault("error", err or "chunk failed")
                res["phase"] = "chunk@%d" % offset
                return res
            fails = 0
            next_offset = offset + len(piece)
            if res.get("next_offset", next_offset) != next_offset:
                return {"ok": 0, "error": "invalid chunk acknowledgement",
                        "phase": "chunk@%d" % offset}
            offset = next_offset
        res = self._request_json("/api/v1/blobs/put/finish",
                                 {"upload_id": upload_id}, timeout=15)
        if not res.get("ok"):
            res.setdefault("error", "finish failed")
            res["phase"] = "finish"
        elif on_progress:
            on_progress(size, size)
        return res

    def post_v1(self, channel, content, attachments=None):
        """JSON chat post; attachments are [{blob_id, name?, mime?}] refs or
        inline {name, mime, data_b64} dicts."""
        data = {"channel": channel, "content": content}
        if attachments:
            data["attachments"] = attachments
        return self._request_json("/api/v1/post", data, timeout=30)

    def blobs_get(self, blob_id, offset=0, length=None):
        """Chunked blob read; returns {data_b64, total, offset, eof}."""
        data = {"blob_id": blob_id, "offset": offset}
        if length is not None:
            data["len"] = length
        return self._request_json("/api/v1/blobs/get", data)

    def blobs_get_all(self, blob_id):
        """Assemble one whole blob across the chunked transport.

        blobs_get returns a single <=1 MiB slice with total/eof markers;
        the ingest engines that treated the first slice as the whole file
        produced truncated assets (the 1 MiB banner-strip defect, seen on
        device as a strip that never renders). Reads every slice until
        eof and returns the assembly in the same shape as a single-shot
        reply ({ok, data_b64, total, eof}), capped at BLOB_ASSEMBLE_MAX.
        """
        parts = []
        got = 0
        offset = 0
        while True:
            res = self.blobs_get(blob_id, offset=offset)
            if not res.get("ok"):
                return res
            part = base64.b64decode(res.get("data_b64") or b"")
            if part:
                parts.append(part)
                got += len(part)
            elif not res.get("eof"):
                # empty slice and no eof marker: nothing more coming
                break
            if res.get("eof"):
                break
            offset += len(part)
            if got >= (res.get("total") or got):
                break
            if got > BLOB_ASSEMBLE_MAX:
                return {"ok": 0,
                        "error": "blob exceeds client assembly cap (%d bytes)"
                                 % BLOB_ASSEMBLE_MAX}
        return {"ok": 1,
                "data_b64": base64.b64encode(b"".join(parts)).decode("ascii"),
                "total": got, "eof": True}

    def att_get(self, path, offset=0, length=None):
        """Chunked attachment read (v0.31). Returns {data_b64, total,
        offset, eof} for a /file/attachments/... path — the same slice
        machinery as blobs_get, keyed by the path the server puts in
        message metadata."""
        data = {"path": path, "offset": offset}
        if length is not None:
            data["len"] = length
        return self._request_json("/api/v1/att/get", data, timeout=15)

    def site_get(self, channel, path, offset=0, length=None):
        """Chunked site resource read (micron pages, images, media)."""
        data = {"channel": channel, "path": path, "offset": offset}
        if length is not None:
            data["len"] = length
        return self._request_json("/api/v1/site/get", data)

    def applets_key(self):
        """The hub's applet-grant PUBLIC verify key (asymmetric v2
        signing). Client-side use only: the hub signs grants with a
        private key that never leaves it, the client verifies and
        executes applets."""
        return self._request_json("/api/v1/applets/key", {})

    def applet_manifest(self, channel, path):
        """The hub-signed applet manifest for a .wasm resource: the grant
        is scoped to (path, this viewer), so page bytes cannot widen
        their own permissions."""
        return self._request_json("/api/v1/site/applet_manifest",
                                  {"channel": channel, "path": path})

    def llm_sandbox_pull(self, req_id):
        """Pull a sandbox request that did not fit in the push frame."""
        return self._request_json("/api/v1/llm/sandbox_pull",
                                  {"req_id": req_id})

    def llm_sandbox_progress(self, req_id, text, phase="log"):
        """Stream one line of the sandbox's output to the hub, so it
        lands in the harness thread while the run is going."""
        return self._request_json("/api/v1/llm/sandbox_progress",
                                  {"req_id": req_id, "text": text,
                                   "phase": phase})

    def llm_sandbox_result(self, req_id, result):
        """Answer a sandbox_exec request: the harness's sandbox runs on
        THIS client, so the answer travels back to the hub."""
        return self._request_json("/api/v1/llm/sandbox_result",
                                  {"req_id": req_id, "result": result})

    def site_get_all(self, channel, path):
        """Assemble a complete site resource before decoding or rendering it."""
        content = bytearray()
        total = None
        for _ in range(64):
            offset = len(content)
            res = self.site_get(channel, path, offset=offset)
            if not res.get("ok"):
                return res
            if total is None:
                total = res.get("total")
            if (not isinstance(total, int) or not 0 <= total <= BLOB_ASSEMBLE_MAX
                    or res.get("offset") != offset or res.get("total") != total):
                break
            try:
                chunk = base64.b64decode(res["data_b64"], validate=True)
            except (KeyError, TypeError, ValueError):
                break
            end = offset + len(chunk)
            if end > total or bool(res.get("eof")) != (end == total):
                break
            if not chunk and end < total:
                break
            content.extend(chunk)
            if end == total:
                return {"ok": 1, "data": bytes(content),
                        "can_edit": bool(res.get("can_edit"))}
        return {"ok": 0, "error": "incomplete site resource"}

    def site_put(self, channel, path, data_b64, mime=None):
        """Store one site resource (P7b: moderator or channel SITE_EDIT)."""
        data = {"channel": channel, "path": path, "data_b64": data_b64}
        if mime:
            data["mime"] = mime
        return self._request_json("/api/v1/site/put", data, timeout=15)

    def site_manifest(self, channel):
        return self._request_json("/api/v1/site/manifest", {"channel": channel})

    def term_open(self, channel):
        """Open a guild console session on a term channel."""
        return self._request_json("/api/v1/term/open", {"channel": channel},
                                  timeout=15)

    def term_data(self, session, text):
        """Feed one line (or fragment) of console input."""
        return self._request_json("/api/v1/term/data", {
            "session": session,
            "data_b64": base64.b64encode(text.encode("utf-8")).decode("ascii"),
        })

    def term_close(self, session, timeout=10.0):
        return self._request_json("/api/v1/term/close",
                                  {"session": session}, timeout=timeout)

    def receipts(self, channel, msg_id=None):
        """Read watermark: mark up to msg_id, or report {last_read_id, unread}."""
        data = {"channel": channel}
        if msg_id:
            data["msg_id"] = msg_id
        return self._request_json("/api/v1/receipts", data)

    def react(self, msg_id, emoji):
        """Toggle a reaction (ASCII shortcode)."""
        return self._request_json("/api/v1/react",
                                  {"msg": msg_id, "emoji": emoji})

    def hermes_state(self, snapshot):
        """ADR 0002 executor lane: push the webapp state snapshot."""
        return self._request_json("/api/v1/hermes/state",
                                  {"snapshot": snapshot})

    def hermes_poll(self):
        """ADR 0002 executor lane: pop the hub's hermes command queue."""
        return self._request_json("/api/v1/hermes/poll", {})

    def hermes_reply(self, **kw):
        """ADR 0002 executor lane: report draft/turn/done (+heartbeat)."""
        return self._request_json("/api/v1/hermes/reply", kw)

    def search(self, q, channel=None, limit=None):
        data = {"q": q}
        if channel:
            data["channel"] = channel
        if limit:
            data["limit"] = limit
        return self._request_json("/api/v1/search", data)

    def whoami(self):
        return self._request_json("/api/v1/whoami", {})

    def mod_ban(self, user_hash, reason=""):
        return self._request_json("/api/v1/mod/ban",
                                  {"user": user_hash, "reason": reason})

    def mod_unban(self, user_hash):
        return self._request_json("/api/v1/mod/unban", {"user": user_hash})

    def mod_mute(self, user_hash, reason=""):
        return self._request_json("/api/v1/mod/mute",
                                  {"user": user_hash, "reason": reason})

    def mod_unmute(self, user_hash):
        return self._request_json("/api/v1/mod/unmute", {"user": user_hash})

    def channels_delete(self, channel):
        return self._request_json("/api/v1/channels/delete", {"channel": channel})

    def command(self, line):
        """Slash-command passthrough: runs the shared console dispatcher,
        returns the output ephemerally."""
        return self._request_json("/api/v1/command", {"input": line})

    # ---- roles (U5) ----
    def roles_list(self):
        return self._request_json("/api/v1/roles/list", {})

    def roles_create(self, name, perms=0, color=None, position=0):
        return self._request_json("/api/v1/roles/create",
                                  {"name": name, "perms": perms,
                                   "color": color, "position": position})

    def roles_delete(self, role_id):
        return self._request_json("/api/v1/roles/delete", {"role_id": role_id})

    def roles_assign(self, role_id, user):
        return self._request_json("/api/v1/roles/assign",
                                  {"role_id": role_id, "user": user})

    def roles_unassign(self, role_id, user):
        return self._request_json("/api/v1/roles/unassign",
                                  {"role_id": role_id, "user": user})

    # ---- admin panel (U8) ----
    def admin_config(self, key=None, value=None):
        data = {}
        if key is not None:
            data["key"] = key
        if value is not None:
            data["value"] = value
        return self._request_json("/api/v1/admin/config", data)

    def admin_audit(self, limit=100):
        return self._request_json("/api/v1/admin/audit", {"limit": limit})

    def update_status(self, timeout=10):
        """P11 chain 5 tail: the updater's verdict + channel + peer pin,
        admin-only read (the General tab's status line consumes this)."""
        return self._request_json("/api/v1/update_status", {},
                                  timeout=timeout)

    def member_moderation(self, limit=50):
        return self._request_json("/api/v1/moderation/public", {"limit": limit})

    def message_edits(self, msg_id):
        return self._request_json("/api/v1/messages/edits", {"msg": msg_id})

    def account_export(self, after=0, limit=100):
        return self._request_json("/api/v1/account/export",
                                  {"after": after, "limit": limit})

    def account_delete_posts(self):
        return self._request_json("/api/v1/account/delete-posts",
                                  {"confirm": "DELETE MY POSTS"})

    def account_leave(self):
        return self._request_json("/api/v1/account/leave",
                                  {"confirm": "LEAVE GUILD"})

    def catchup(self):
        return self._request_json("/api/v1/catchup", {})

    def admin_mods(self, op="list", user=None):
        data = {"op": op}
        if user:
            data["user"] = user
        return self._request_json("/api/v1/admin/mods", data)

    # ---- join gate (U6b) ----
    def join(self, code=None):
        """Join status (no code) or join with an invite code."""
        data = {}
        if code:
            data["code"] = code
        return self._request_json("/api/v1/join", data)

    def invites(self, op="list", code=None, label=None, max_uses=None,
                expires_in=None, channel=None):
        data = {"op": op}
        if code:
            data["code"] = code
        if label is not None:
            data["label"] = label
        if max_uses is not None:
            data["max_uses"] = max_uses
        if expires_in is not None:
            data["expires_in"] = expires_in
        if channel:
            data["channel"] = channel
        return self._request_json("/api/v1/invites", data)

    def fetch_file(self, path, data=None):
        """Fetch raw bytes from a guild request handler. `data` carries the
        page-form payload for /page/ form submission (var_<name> keys, the
        same shape the NomadNet Browser sends on field submission)."""
        response, error = self._exchange(path, data or {}, timeout=15)
        if error is not None:
            self._log("fetch_file %s: %s" % (path, error["error"]))
        return response
