# ADR 0001: the #Hermes site channel as an agent-side Micron surface

- Status: accepted (2026-12-26)
- Scope: guild hub + agent-side bridge; no client changes

## Context

The community hub runs a local hermes-agent whose interactive surface is
the Hermes webapp (`hermes webapp`), served by the gateway on loopback.
We want that agent's state visible on the hub as a first-class channel
surface next to `#ai-harness`, rendered in the guild's native Micron
publishing path rather than as embedded HTML.

Two constraints shape the design:

1. AGENTS.md forbids introducing conventional internet dependencies into
   core communication paths and forbids the hub calling into clients or
   agents. A hub→agent push lane would invert both.
2. The guild already has a server-owned display surface: `site` channel
   types store micron resources (`site/put`, `site/manifest`, blob
   store) and clients render them natively. `#ai-harness` is one such
   channel.

## Decision

1. **Surface = a `site` channel.** `#Hermes` (cid derived from
   `main_guild:Hermes`) is a site channel like `#ai-harness`; its pages
   are micron resources served by the hub. No new channel type, no hub
   feature work.
2. **Bridge = agent-side, outbound-only.** A publisher running with the
   hermes gateway renders local state to micron and writes it through
   the existing guild site API. The hub remains a passive server;
   nothing on the hub initiates contact with the agent (Discord-bot
   direction: the bot dials out).
3. **Extension point = gateway event hook.** The publisher lives in
   `~/.hermes/hooks/sHades-surface/` (HOOK.yaml + handler.py +
   surface.py). Hooks are a documented trusted-by-placement extension
   point and avoid the plugin loader's adapter contract; a Hermes
   plugin remains the alternative if plugin-managed lifecycle or tools
   are ever wanted. The direction of contact is identical either way.
4. **Identity and permissions.** The publisher authenticates with the
   operator's existing guild identity and needs moderator or a
   channel-scoped `SITE_EDIT` grant on `#Hermes` only. Revocation is
   the hub's permission model; the bridge holds no other authority.
5. **Content = micron, never HTML.** The renderer emits micron documents
   (`#!c=0` directives, headings, paragraphs); clients render them
   through the existing micron path. Webapp state is probed (loopback)
   and summarized, not proxied or framed.

## Alternatives considered

- **Hub→agent webhook/push lane**: rejected — inverts the contact
  direction and creates an inbound surface on the agent host.
- **Embedded webapp (iframe/webview)**: rejected — HTML into the guild
  surface violates the micron rendering model and adds a browser
  dependency to clients.
- **Publisher on the hub host**: rejected — the state source (gateway,
  webapp) is local to the agent machine; publishing from the hub would
  require the hub to call in, reversing the direction again.

## Consequences

- The hub needed one channel row plus its seed page; no protocol or
  storage change.
- The publisher requires hub reachability from the agent host over
  Reticulum; when the hub is unreachable the bridge surfaces the error
  in its own page state and never crashes the gateway.
- Gateway hooks load at gateway startup; enabling the surface takes a
  gateway restart (or a manual publisher run for testing).
- If the webapp is not running, the surface reports that state honestly
  instead of failing.