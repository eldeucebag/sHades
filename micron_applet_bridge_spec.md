# Micron Applet Bridge — Import Allowlist Spec (v0)

Status: PROPOSED. Companion to plan.md's site/channel design. Affects the
kivy client only; the server never executes page-supplied code (it already
does not: `micron.py` is a pure parser).

## 1. Purpose

Micron pages served over channels (gopher-style, top-down, via `site_get`)
gain a limited client-side compute surface. Compute runs as WebAssembly
applets embedded in the page payload, executed by the kivy client inside the
wasmtime sandbox. The sandbox is the boundary; the allowlist below is the
boundary in words.

Design lineage: NomadNet's own dynamic pages run a shebang interpreter ON THE
NODE with full ambient authority (executable bit + `#!/usr/bin/python3`).
This spec moves interactive compute to the CLIENT under a real sandbox, so
the client never runs ambient code for stranger content and the node never
runs stranger code.

## 2. Threat model

- A page is untrusted input, same class as a stranger message. It may be
  hostile. The question is never "is this page safe"; it is "what can a
  hostile page reach".
- Reachable: CPU (fuel), wall clock (epoch), linear memory (capped), the
  host imports named in its grant, and nothing else.
- Not reachable: filesystem, network, RNS identity keys, other channels'
  state, the user's terminal, other processes, native code.

## 3. Module contract (v0)

A page applet is a WebAssembly core module (no WASI imports):

- Required export: `mem` (Memory), used by the host to deliver page input
  bytes at offset 0 (input region), size carried by the page manifest.
- Required export: `run(state: i32) -> i32` (offset of first output run, or
  a bridge-defined status). Host calls it once per render tick.
- Optional export: none beyond `mem`/`run` in v0. Extra exports are ignored,
  not trusted.

## 4. Import allowlist (v0)

The host binds these, and only these. A module requesting anything else is
refused at load time, BEFORE instantiation (unknown-import refusal, never a
runtime trap for the user to puzzle over).

| Import                  | Signature                 | Grant  | v0 behavior                                    |
|-------------------------|---------------------------|--------|------------------------------------------------|
| `env.render_runs`       | (ptr: i32, len: i32)      | always | Host reads `len` bytes at `ptr` from the applet's own linear memory and appends them to the page's rendered output. |
| `env.get_state`         | reserved (not bound v0)   | -      | Not offered. Requesting it = refusal until v1. |
| `env.set_state`         | reserved (not bound v0)   | -      | Not offered. Requesting it = refusal until v1. |
| `env.fetch_page`        | reserved (not bound v0)   | -      | Not offered. Requesting it = refusal until v1. Reserved for signed capability grants. |

Rule: the allowlist is closed under naming. There is no dynamic import
resolution, no WASI, no `wasi_*`, no `wasi_unstable`, no host environment
leakage. A v1 module that needs state or paging gets it through signed
per-page capability grants declared in the channel manifest, never ambient.
(Section 11 specifies those grants; they are implemented.)

## 5. Resource budgets (v0 defaults)

| Resource    | Law                            | Default       |
|-------------|--------------------------------|---------------|
| CPU         | wasmtime fuel per `run` call   | 1,000,000     |
| Wall clock  | epoch deadline per `run` call  | 20 ticks (2 s at 100 ms increments) |
| Linear memory | `Store.set_limits(memory_size)` | 16 MiB     |
| Module size | sha256-verified manifest bound | 256 KiB       |
| Render call | one `render_runs` read         | 64 KiB        |
| Render tick | total output per `run` call (incl. WASI stdout) | 256 KiB |

The render caps exist because fuel meters WASM INSTRUCTIONS, not host
work: measured on a 16 MiB guest, a `render_runs` loop accumulated
~1.5 MB of host memory per fuel unit — a full-fuel tick could demand
terabytes and OOM the client (v0.36.55). A cap trip sets `render_error`
(never raises) and rides the tick result.

Fuel exhaustion and epoch deadline are both traps surfaced to the user as
"page compute exceeded its budget", and the page still renders its static
micron content (compute failure must never blank the page).

## 6. Load pipeline (ordered, fail-closed)

1. Hash: module bytes sha256 must equal the manifest's recorded hash, else REFUSED.
2. Size: module bytes must be <= manifest size bound, else REFUSED.
3. Imports: enumerate module imports; every (module, name) must be in the
   allowlist; else REFUSED (documented listing, no instantiation).
4. Instantiate with the store already limited (memory cap), fuel preloaded
   (wasmtime v50 charges fuel to instantiation itself; default store fuel is
   0 and dies as "all fuel consumed" at instantiate), else TRAP surfaced.
5. Per call: set fuel to budget, set epoch deadline, call `run` once.
6. Output: bytes collected through `render_runs` are appended to the page
   render; the bridge never writes to disk. Every load-time REFUSAL runs
   through one cleanup path (v0.36.55): it stops the epoch thread, removes
   any WASI root/tap and closes the bridge BEFORE raising — a refused
   applet leaks neither threads nor tempdirs, the client host keeps the
   refusal's provenance, and `run_tick` afterwards reports the refusal as
   a renderable result instead of raising. Host callbacks resolve the
   calling module's memory as "mem" OR "memory" (the WASI contract) —
   load() accepts either, so every callback must too (v0.36.56); a
   module exporting neither fails clean into render_error. The tick's
   render_error rides `call_run`'s result and the client surfaces each
   error on the page exactly ONCE (first error wins: a root cause is
   never clobbered by a downstream consequence), then keeps rendering —
   a page must never crash the client, only explain itself.

## 7. Failure taxonomy (user-visible)

- REFUSED: page ships fine, applet banner "applet refused: <reason>".
- TRAP: page ships fine, applet banner "page compute stopped: <trap reason>".
- Neither blocks static micron rendering, channel messages, or other channels.

## 8. Transport

Applet bytes ride the existing partial mechanism: a micron partial whose
target has an `.wasm` media extension is fetched in chunks through
`site_get(channel, path, offset, length)`, reassembled, hash-checked, then
loaded. Chunk sizes follow existing site blob limits. The host renders ONLY
after hash verification passes.

Implemented (v1 transport): a `.wasm` link in a page is an APPLET
reference. The client fetches the module bytes with the usual chunked
site read and the manifest from a dedicated endpoint,
`/api/v1/site/applet_manifest` — the hub signs the manifest's declared
capabilities for THIS viewer (scope: the wasm path) and returns them
inline. A manifest with no registered capability comes back UNSIGNED, and
the client refuses the applet. The client verifies the grant against the
verification secret it fetched from `/api/v1/applets/key`, hash-checks the
bytes against the manifest, and runs the applet locally; the server never
executes page code. The manifest file sits beside the module:
`foo.wasm` -> `foo.applet.json`.

## 9. Open questions for the owner

1. ~~Should applets be opt-in per channel (manifest flag) or global
   default-off?~~ RESOLVED: **per channel, default off.** A site channel
   opts in with `{"applets": true}` in its channel manifest; without it the
   hub signs nothing (the manifest endpoint answers 403 "applets are
   disabled for this channel") and the client refuses.
2. v1 state model: channel-scoped kv with per-page namespaces, signed grants?
3. Cache policy: keep verified modules in memory only (no disk cache) unless
   the owner prefers disk under the existing blobs directory rules?

## 10. Implementation receipt

Spike: `applet_bridge.py` + `tests/test_applet_bridge.py` (engine-agnostic
CLI test, `wasmtime` pinned in CI's server-tests deps). Six checks: allowlist
bind + echo output, unknown-import refusal pre-instantiation, fuel-exhaustion
trap, hash mismatch refusal, memory-cap enforcement, epoch deadline trip.

## 11. v1 — capability grants, approval floor, provenance (implemented)

The reserved imports bind under TWO gates, both required:

1. **Hub-signed grant** (`applet_grants.py`). The page's applet manifest
   declares `capabilities`; the hub signs
   `v2.<b64url(payload)>.<b64url ed25519 signature>` over the payload
   `{p: page, v: viewer, c: sorted caps, x: expiry, n: nonce}` with a
   private key in `server_config` (`applet_signing_key`, an Ed25519 seed
   generated once at boot, persisted across restarts). Signing is
   ASYMMETRIC since v0.36.55: clients hold only the PUBLIC verify key,
   served by `/api/v1/applets/key` — possession of the client-side key
   cannot mint a grant, so a hostile page (or member) cannot forge one
   and the per-channel opt-in holds. (`/api/v1/applets/key` MUST keep
   the `wrap_json_api` six-argument signature: RNS dispatches response
   generators on arity, and the endpoint once sat unwrapped with two
   parameters — never called, every applet 'unavailable', every
   battery green.) `sign_manifest()` attaches the token and filters
   declared capabilities to the registry (`get_state`, `set_state`,
   `fetch_page`, `wasi`); the manifest's hash/size/budget fields are
   untouched. `verify_grant` NEVER raises on hostile tokens (non-ASCII
   bytes, signed non-dict payloads, unusable keys all refuse with a
   reason) — the token can be page-supplied through the
   unsigned-manifest path.
2. **User approval floor** (the bridge's `decide(capability) -> bool`).
   A granted capability binds only when the user allows it. The floor is
   called with the grant's PAGE (v0.36.55: `self.grant` is only assigned
   after a successful load, so the page must come from `load()`'s grant
   argument — otherwise "always"/"deny" collapse to session-global).
   Decisions are remembered per bridge instance; a denial refuses at load exactly like
   an ungranted import (pre-instantiation, section 6 step 3), and
   `reset_denials()` is the breaker. With no `decide` wired, everything
   reserved is refused — fail-closed, the v0 posture preserved.

Import signatures (buffers live in the applet's OWN linear memory; every
access is bounds-checked; keys ≤ 256 B, values/pages ≤ 4096 B):

| Import | Signature | Behavior |
|---|---|---|
| `env.get_state` | (key_ptr, key_len, out_ptr, out_cap) -> out_len \| -1 | per-page kv in the bridge instance's namespace, never on disk |
| `env.set_state` | (key_ptr, key_len, val_ptr, val_len) -> 0 \| -1 | ditto; `close()` wipes the namespace |
| `env.fetch_page` | (path_ptr, path_len, out_ptr, out_cap) -> out_len \| -1 | rides the host's `page_fetcher` (the client's site cache); the sandbox itself stays network-free |

Every floor decision — allow, deny, remembered denial, breaker reset — is
appended to `bridge.provenance` (`{ts, event, cap}`): the
approval-provenance rule, sized to the client.

The floor's UI (client side, `ui_applet_approval.py`): the request is
raised from the load worker, the modal is built on the MAIN thread
(Clock.schedule_once), and the answer travels back over an Event. Three
answers: **Allow once**, **Always** (remembered for the client session,
per page+capability), **Deny** (remembered the same way). Asking from the
UI thread itself fails closed with a short leash rather than deadlocking.

Receipt: `tests/test_applet_grants.py` (20 checks: secret lifecycle,
round-trip, tamper-fails-closed, scope, expiry, registry filtering,
manifest signing, nonce uniqueness) and `tests/test_applet_bridge.py`
sections 7–11 (two-gate matrix: ungranted refused, granted-but-denied
refused with provenance, fail-closed default, per-page state namespacing
with close-wipe, fetch_page through the host fetcher plus the clean
no-fetcher error). Section 9.2 resolved: state is CLIENT-side per-page kv;
the grant scope is (page, viewer). Section 9.1 (opt-in per channel) remains
with the owner; the transport integration of signed manifests rides the
site-partial work (section 8) and lands with the client's manifest fetch.

## 12. v2 — WASI: the "Linux in wasm" surface (implemented)

The user's direction: applets get a Linux-like surface client-side. WASI
(`wasi_snapshot_preview1`) is bound as a WHOLE NAMESPACE under ONE registry
capability, `"wasi"` — one gate for the whole surface, not one per syscall.
The v0 rule "no WASI" is superseded by the v2 two-gate rule; everything
else about the sandbox stands.

- **Gate**: a module importing `wasi_snapshot_preview1` binds only when the
  hub-signed grant carries `"wasi"` AND the user's floor allows — otherwise
  REFUSED before instantiation, exactly like every other gated import
  (v0 posture preserved when the capability is absent).
- **Filesystem**: `WasiConfig.preopen_dir(root, "/")` with a per-applet
  tempdir as the preopened root. The preopen IS the sandbox boundary: no
  host paths, no other channels' state, and `close()` removes the root —
  nothing an applet writes outlives the page.
- **stdio**: stdin is `/dev/null`; stdout and stderr are tapped into the
  page's render buffer (drained per `run` call, so each tick reports only
  fresh output).
- **Budgets unchanged**: fuel, epoch deadline, and the linear-memory cap
  apply to WASI modules exactly as to v0 modules.
- **Module contract reconciliation**: WASI's own contract requires the
  memory export to be named `memory`; v0 pages export `mem`. The bridge
  accepts either (`mem` preferred, `memory` for WASI modules).

Receipt: `tests/test_applet_bridge.py` sections 12–14 — ungranted wasi
REFUSED, granted-but-denied REFUSED with provenance, and the allowed path
(`fd_write` stdout landing in the render buffer, the preopened root
existing for the applet's lifetime, `close()` wiping it); grants battery
covers the registry extension.
