# Deferred fixes

Tracked from the 2026-11 attachment/push review. Fixed in v0.30: channel
switches now re-subscribe the push (`_start_streamer` from
`_switch_channel`), a serialized subscription loop re-subscribes every
60s so the server's `SUB_TTL_S` (120s) purge can never reap a quiet
channel, and the client's attachment caps were lowered 32 MB -> 10 MB to
match `MAX_ATTACHMENT_SZ`/`MAX_BLOB_SZ` before any copy or upload runs.

## 4. Attachment downloads are not chunked (MED)

Uploads were chunked in v0.29-c (`blobs/put/init` -> `chunk` ->
`finish`, ack-driven), but the RECEIVE path still fetches server-stored
attachments with a single `fetch_file` request and a hard 15s deadline
(`kivy_client.py` `ImageCache.fetch_and_cache` -> `GuildAPI.fetch_file`).
A 5-10 MB attachment fetched from a remote hub will regularly exceed
15s: the loading placeholder spins forever and nothing names the
failure. `blobs_get` (offset/len chunked reads) already exists
server-side; wire the embed re-fetch through a chunked loop (same
shape as the upload: slice by `len`/`offset`, reassemble, verify) and
surface a named error when a chunk times out.

## 5. `upload_avatar` is dead code (LOW)

`kivy_client.py upload_avatar()` has no call sites -- the avatar path
goes through the pfp editor's own `upload_work` (verify-after-bool,
v0.29). If ever re-wired it would read the FULL selected file and trip
the guild's 64 KB `MAX_AVATAR_SZ` cap. Delete it, or route it through
the same 128px-JPEG scaling the editor path uses.

## 6. Server-side purge ignores link liveness (LOW, hygiene)

`_purge_subs` (sHades.py) drops subscriptions only on the 120s TTL, and
`_push_stream` refreshes `at` even when it could not find the link, so
a subscription whose link died (phone killed the socket, no teardown
seen) is immortal while its channel has traffic. Harmless to liveness
(the client re-subscribes), but it leaks one entry per vanished link.
Check the link is still in `RNS.Transport.active_links` before
refreshing/keeping a subscription.
