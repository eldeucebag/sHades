# ADR 0002: the #Hermes surface as a hub backend script with agent-executed turns

- Status: accepted (2026-12-26)
- Supersedes: ADR 0001's publish loop (surface content becomes interactive;
  the site channel, the outbound direction law and the micron-only rule stand)

## Context

ADR 0001 made `#Hermes` a site channel whose micron pages the local agent
published. That surface is read-only: it can show liveness, but a user
cannot *use* the agent from it. The goal is browser-like interaction with
the local hermes webapp expressed in micron — the guild's own precedent is
`#ai-harness`, whose interactivity lives in hub-served dynamic routes
(`/page/sHades/llm.mu`: prompt field + send link + 2s live partial;
`llm_send.mu` executes against the model endpoint; `llm_live.mu` re-renders
the thread so tokens stream in place).

For hermes the model endpoint is not on the hub: the agent runs on the agent
host behind loopback. The hub cannot dial it (and must not: the standing
direction law is that agent-side components connect out; the hub never
calls into an agent).

## Decision

1. **Hub backend script.** A small hub-side module (`hermes_bridge.py`,
   registered with the existing `@route`/`@api_route` machinery) serves the
   dynamic micron routes, mirroring the llm contract exactly:
   - `/page/Hermes/chat.mu` — shell: live partial, `<prompt` field,
     `[Send` link carrying `prompt|token=…`, session/status links
   - `/page/Hermes/send.mu` — one-time token (`issue_token`/`check_token`),
     `rate_ok`, busy gate; appends the user turn and enqueues a command
   - `/page/Hermes/live.mu` — renders thread + in-flight draft from
     hub-side storage, so the partial refreshes without the agent
   - session pages (new/open/delete) as in llm
   Threads live under `STORAGE/hermes/<viewer-digest>.json` (script-owned),
   mirroring the llm thread layout.
2. **Agent-executed turns.** The agent host runs an executor loop (the
   existing surface daemon, extended): it *polls*
   `/api/v1/hermes/poll` with its guild identity, runs one bounded turn per
   command (`hermes chat -q <prompt> --oneshot --format stream-json
   --resume <sid> --max-turns/--run-budget` capped), and POSTs drafts and
   the final turn to `/api/v1/hermes/reply`. Draft POSTs during the stream
   give the token-by-token feel the live partial exists for.
3. **Direction law preserved.** Every connection is agent-initiated
   (poll/reply are outbound requests over the agent's existing guild
   link). The hub never opens a connection to the agent; it only answers
   requests the agent makes and renders what the agent posts.
4. **Index stays a tiny static site resource.** `#Hermes/index.mu` carries
   the header and the link into the dynamic shell — exactly how
   ai-harness's index links to `llm.mu`.
5. **Retirement.** Once the bridge lands, the publish-only
   `surface-publisher.service` loop is retired; the executor loop replaces
   it (same process, same systemd unit, new duty).

## Alternatives considered

- **Hub dynamic routes that call the agent over RNS/HTTP**: rejected —
  hub-initiated connection violates the direction law and puts an inbound
  surface on the agent host.
- **Agent-published interactive pages (ADR 0001)**: micron has no form
  execution path that reaches the agent without a hub-side executor;
  publishing alone cannot interact.
- **Clients talking to the webapp loopback directly**: clients off the
  agent host cannot reach it; breaks on phones.

## Consequences

- Hub gains a module plus routes; agent daemon gains an executor; the
  client needs no changes (it already renders micron links/fields/partial).
- Latency is poll interval + turn time; drafts keep it feeling live.
- Revocation stays the hub's identity/permission model: the executor's
  guild identity can poll/reply for its own viewer scope only.
## Extension: the webapp surface in micron (2026-12-27)

The surface grew from a single chat shell into the webapp's browseable
shape, all still micron and all still agent-initiated:

- The executor pushes an agent-owned state snapshot (sessions with
  recent messages, providers with credential state, defaults, webapp/
  gateway liveness) to `/api/v1/hermes/state`; the hub keeps it in RAM
  plus `STORAGE/hermes/_state.json` so restarts keep the last view.
- `index.mu` is the chat browser: live partial, session list with
  provider/model and recent messages, New chat / Open chat /
  Providers & models links.
- `chat.mu` renders the opened session's transcript (from the snapshot)
  above the live partial and the composer; sends resume the active
  session.
- `providers.mu` lists providers with credential state and a model
  field; `set.mu` queues a config command the executor applies with
  `hermes config set` (the hub never writes agent config), then the
  executor re-pushes the snapshot.
- `open.mu` switches the viewer's active session.

Sessions pin the provider they were created under, so resumed sessions
keep their old provider; the executor falls back to a fresh session
once when a resumed turn fails on provider/billing state and hands the
new session id back. Default model/provider live in the agent config
(`nvidia` / `qwen/qwen4-35b-a3b` at time of writing), not in the hub.

Known limits: the snapshot carries the last 12 messages per session
(not full transcripts); settings beyond provider/model, session
rename/delete and the webapp's device surfaces (mic, notifications)
are not ported.
