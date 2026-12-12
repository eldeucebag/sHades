# AGENTS.md
# sHades — Project Engineering Guidelines

This document defines the architectural principles, engineering conventions, and development practices for sHades.

It applies to all automated coding agents, AI assistants, contributors, and maintainers working in this repository.

These instructions are intended to preserve project cohesion as the codebase grows. They are not a substitute for understanding the existing implementation.

---

# 1. Project Identity

## What we are building

sHades is a self-hostable, mesh-native communications platform for decentralized communities.

It combines community chat, private messaging, voice communication, shared publishing spaces, interactive content, and community administration into a single application.

Its networking foundation is Reticulum, with LXMF providing messaging capabilities.

The project is built around a few fundamental ideas:

- Communities should be able to operate their own infrastructure.
- Communication should not depend on a centralized commercial platform.
- Users should retain control over their identities and private conversations.
- Networks should remain useful when conventional internet connectivity is unavailable.
- Software should be extensible without sacrificing security or simplicity.
- The application should be approachable to ordinary users without hiding its underlying capabilities.

sHades is not simply a Discord clone implemented over another transport.

Do not reduce architectural decisions to conventional centralized-chat patterns.

## Project philosophy

Prefer:

- Decentralization over unnecessary centralization.
- Explicit interfaces over implicit coupling.
- Simple, understandable implementations over unnecessary abstraction.
- Local ownership over external service dependencies.
- Secure defaults over convenience shortcuts.
- Consistency over novelty.
- Working functionality over speculative infrastructure.

Do not introduce complexity merely because a framework or library makes it possible.

---

# 2. Understand Before Changing

Before modifying anything:

1. Inspect the existing implementation.
2. Identify the actual entry points and dependencies.
3. Trace the relevant functionality across modules.
4. Read applicable documentation and design specifications.
5. Identify existing tests and behavioral expectations.
6. Understand the effects of the proposed change on other subsystems.

Never assume that documentation, TODO lists, historical plans, or previous AI-generated descriptions accurately represent the current implementation.

The source code and its verified runtime behavior are authoritative.

When documentation and implementation disagree:
- Identify the discrepancy.
- Determine whether the implementation or documentation is outdated.
- Avoid silently changing established behavior.
- Update the appropriate documentation when the discrepancy is resolved.

Do not invent functions, classes, modules, configuration options, API endpoints, or library capabilities.

Verify APIs against the installed dependency versions and existing usage in this repository.

---

# 3. Architectural Principles

## 3.1 Networking: Reticulum is foundational

Reticulum is the underlying networking infrastructure.

It is not merely a transport adapter that can casually be replaced with HTTP, WebSockets, or conventional TCP networking.

Preserve the existing Reticulum networking model.

Important distinctions:

- Reticulum provides the underlying network and identity infrastructure.
- LXMF provides messaging and delivery capabilities.
- RNS Links provide client/server communication.
- NomadNet provides the Micron page environment used by the existing publishing system.

Do not introduce conventional internet dependencies into core communication paths without an explicit architectural reason and approval.

Do not assume that IP connectivity is available between participants.

Design for:
- Delayed connectivity.
- Missing direct paths.
- Message propagation.
- Independent network segments.
- Reconnection and recovery.
- Potentially slow or unreliable links.

Do not block the application indefinitely waiting for network availability.

## 3.2 Communities (guilds)

A guild is an independently operated community instance.

The guild is responsible for its own community-level functionality, including:

- Channels.
- Membership.
- Moderation.
- Roles and permissions.
- Community configuration.
- Message persistence.
- Shared publishing resources.
- Administrative operations.

Do not move responsibilities between the guild and client without considering the architectural implications.

A guild should not become an unnecessary intermediary for functionality explicitly designed to operate independently.

## 3.3 Client/server separation

Maintain a clear distinction between client responsibilities and server responsibilities.

**Server responsibilities include:**
- Community state and persistence.
- Membership and authorization.
- Channel access enforcement.
- Message ingestion and event distribution.
- Moderation.
- Community administration.
- Shared resources and server-managed content.

**Client responsibilities include:**
- User interface and interaction.
- Local preferences and presentation.
- Local identity handling.
- Client-side private messaging.
- Friends and local conversation state.
- Rendering shared content.
- Voice interaction and device management.

These are conceptual boundaries, not permission to duplicate functionality.

Security-sensitive decisions must be enforced by the authoritative server, not merely hidden or disabled in the client.

## 3.4 Direct messages

Private messaging is client-to-client LXMF.

The community server is not a participant in these conversations.

Preserve this separation.

Do not route DMs through guild storage, guild message ledgers, or guild APIs.

Respect the distinction between:
- Community messages.
- Direct messages.
- Local client conversation history.
- Network-level message delivery.

Failure to initialize the client's LXMF router should not unnecessarily prevent ordinary guild chat from working.

## 3.5 Channel types

Channels are not all equivalent.

The existing architecture distinguishes:

| Channel type | Purpose |
|---|---|
| `chat` | Persistent community conversations |
| `site` | Shared publishing and Micron content |
| `term` | Restricted interactive community console |
| `announce` | Announcements only: posting requires explicit grants — the open default never confers POST on an announce channel |
| `voice` | Live voice rooms: the guild holds a roster directory, audio (and video tracks) run peer-to-peer over member links |

Preserve these distinctions in server logic, API responses, permissions, and client navigation.

Do not force every channel through the ordinary message-ledger rendering path.

New channel types must have clearly defined:
- Purpose.
- Persistence model.
- Permissions.
- Client rendering behavior.
- Server lifecycle.
- Event semantics.

## 3.6 Publishing and interactive content

The publishing system uses Micron and the existing NomadNet-compatible rendering path.

Do not casually replace Micron with HTML, a browser engine, or an unrelated content framework.

Applet execution must remain isolated from the main application.

Treat community-provided content as untrusted.

Preserve:
- Explicit capability grants.
- Restricted execution.
- Permission checks.
- Resource boundaries.
- Clear separation between applet execution and application internals.

Never turn an applet into an unrestricted execution environment.

## 3.7 Terminal channels

Terminal channels are restricted application-level consoles.

They are not shell access.

The existing command dispatcher defines the available command surface.

Preserve the restrictions:
- No unrestricted shell.
- No arbitrary subprocess execution.
- No pseudo-terminal access.
- Server-side authorization.
- Input validation.
- Rate limiting.
- Session ownership and expiration.
- Bounded resource consumption.

Do not introduce shell execution as a shortcut for implementing commands.

---

# 4. Security and Trust Boundaries

Security is an architectural requirement, not a final development phase.

Treat all external inputs as untrusted, including:
- Network messages.
- LXMF payloads.
- Client API requests.
- Uploaded files.
- Community pages.
- Applet content.
- Usernames and profile information.
- Invitations.
- Terminal input.

## Authentication and authorization

- Authenticate using the established Reticulum identity mechanisms.
- Never trust identity hashes supplied by an untrusted request payload when the authenticated link identity is available.
- Enforce permissions on the server.
- Never assume that hiding a client-side control provides authorization.
- Validate resource ownership before modifying or deleting resources.
- Keep administrative and moderation privileges distinct.

## Storage and filesystem safety

- Validate all paths originating from users or network requests.
- Prevent directory traversal.
- Avoid arbitrary filesystem access.
- Use atomic writes where appropriate.
- Preserve existing data formats unless a migration is explicitly designed.
- Do not overwrite user configuration during upgrades.
- Never log private keys, credentials, or sensitive identity material.

## Resource limits

Networked applications must account for hostile or malformed input.

Preserve and extend appropriate limits on:
- Message sizes.
- Attachment sizes.
- Uploads and downloads.
- Polling and request timeouts.
- Session counts.
- Command frequency.
- In-memory queues.
- Retained event history.

Never introduce an unbounded operation into a network-facing code path without justification.

## Failure behavior

Failures should be isolated.

A failure in voice initialization, direct messaging, an applet, or another optional subsystem should not unnecessarily bring down the main application.

Prefer graceful degradation and useful diagnostics over silent failure.

---

# 5. User Interface and Experience

The graphical client is a major part of sHades.

Treat its consistency and usability as first-class engineering concerns.

The authoritative visual specification is `DESIGN.md`.

Read it before making significant UI changes.

## Visual identity

The established interface uses a midnight-blue palette:

- Deep blue and near-black backgrounds.
- Warm white for readable content.
- Amber for primary actions and selected navigation.
- Teal for live network and presence indicators.

Maintain the established color tokens and typography.

Do not introduce arbitrary colors, fonts, spacing systems, or competing component styles.

## UI conventions

- Reuse existing widgets and shared components.
- Keep interactions consistent across screens.
- Maintain readable contrast.
- Preserve responsive desktop and Android layouts.
- Avoid overlapping controls.
- Keep interactive elements large enough to use comfortably.
- Provide appropriate feedback for loading, connection, and failure states.
- Preserve user-configurable themes.
- Respect reduced-motion settings.

## Kivy-specific considerations

This project uses Kivy/KivyMD.

Do not assume that conventional browser or Qt behavior applies.

Before modifying widgets, investigate existing patterns in:
- `kivy_client.py`
- `client_widgets.py`
- `ui_geom.py`
- `ui_fx.py`
- `ui_theme.py`
- `ui_scale.py`

Important established lessons:

- Unsupported symbol glyphs should be drawn using the existing geometry utilities rather than inserted into labels.
- Multi-line-capable fields need appropriate height constraints.
- Widget geometry must be checked after layout.
- KivyMD properties and widget APIs must be verified against the installed version.
- Theme changes must preserve existing saved customizations.
- Drawer and navigation behavior must remain coherent across screen sizes.

Do not solve layout problems with arbitrary fixed offsets without understanding the layout hierarchy.

---

# 6. Code Organization and Maintainability

The repository has several modules that divide functionality by responsibility.

Preserve this modularity.

Examples include:

| Module | Responsibility |
|---|---|
| `sHades.py` | Community server |
| `main.py` | Application entry point |
| `kivy_client.py` | Main client application |
| `guild_api.py` | Guild API functionality |
| `store.py` | Persistent server storage |
| `offline_store.py` | Offline/local storage functionality |
| `dms.py` | Direct messaging |
| `invite.py` | Invitation parsing and handling |
| `micron.py` | Micron parsing and rendering support |
| `client_voice.py` | Client voice integration |
| `client_voice_core.py` | Shared voice functionality |
| `client_applets.py` | Client applet management |
| `client_sandbox.py` | Applet isolation |
| `applet_grants.py` | Applet permissions |
| `ui_theme.py` | Theme functionality |
| `ui_geom.py` | Custom interface geometry |
| `ui_fx.py` | Interface effects |

This table is an orientation guide, not an exhaustive or immutable module specification.

Inspect actual imports and call paths before deciding where new functionality belongs.

## General rules

- Keep modules focused.
- Avoid unnecessary circular imports.
- Avoid duplicating business logic.
- Prefer shared utilities when multiple modules genuinely need the same functionality.
- Avoid oversized classes and god objects.
- Keep network operations out of UI rendering code where practical.
- Keep UI-specific dependencies out of modules intended to be independently testable.
- Avoid unnecessary dependencies.
- Do not introduce frameworks to solve problems that existing libraries already handle.

Prefer clear, maintainable Python over clever or excessively compressed implementations.

Use descriptive names and meaningful error handling.

Follow the existing formatting and style conventions. Consult `.flake8` before changing lint-related conventions.

---

# 7. API and Protocol Compatibility

The existing API is a protocol boundary between independently evolving components.

Treat it accordingly.

There are legacy `/api/*` surfaces and JSON-based `/api/v1/*` surfaces.

Do not casually break either.

Before changing an endpoint:
1. Find all server-side implementations.
2. Find all client-side callers.
3. Identify authentication requirements.
4. Identify permission checks.
5. Identify payload and response formats.
6. Identify associated stream events.
7. Check tests and compatibility expectations.

Preserve established semantics unless a deliberate migration is required.

## Stream behavior

The stream system coordinates messages and other community events.

Preserve the existing subscription, cursor, replay, and recovery semantics.

Consider:
- Duplicate events.
- Missing events.
- Stale cursors.
- Reconnection.
- Expired subscriptions.
- Client resynchronization.
- Event ordering.
- Bounded replay history.

Do not assume that network delivery is instantaneous or perfectly reliable.

## Message history

Message edits and deletions must retain their established persistence and synchronization semantics.

Do not silently remove tombstone behavior or invalidate message identifiers and cursors.

---

# 8. Persistence and Data Integrity

SQLite is used for community persistence.

Local client data also includes client-side files and configuration.

Before modifying persistence:

- Inspect the existing schema.
- Understand existing migrations or initialization behavior.
- Identify all readers and writers.
- Preserve existing data.
- Consider interrupted writes.
- Consider older installations.
- Test upgrade and recovery behavior.

Do not casually rename database fields or change serialized formats.

Never assume that a clean installation is the only deployment scenario.

Existing communities may contain valuable message histories, user settings, identities, and uploaded resources.

Data loss is a serious regression.

---

# 9. Testing and Verification

Every meaningful behavioral change should have corresponding verification.

The repository contains both isolated unit tests and integration tests.

Use the narrowest relevant test first, then expand coverage.

## Existing verification entry points

Integration test:

```bash
/usr/bin/python3 tests/integ_test.py
```

Relevant focused tests include:

```bash
/usr/bin/python3 tests/test_moderation.py
/usr/bin/python3 tests/test_presence.py
/usr/bin/python3 tests/test_streams.py
/usr/bin/python3 tests/test_blobs_site.py
/usr/bin/python3 tests/test_micron_render.py
/usr/bin/python3 tests/test_term.py
/usr/bin/python3 tests/test_invite.py
/usr/bin/python3 tests/test_dms.py
/usr/bin/python3 tests/test_ui_layout.py
```

Check the current test directory before relying on this list. Tests may be added, renamed, or removed.

## Testing expectations

For server changes:
- Test authorization.
- Test invalid inputs.
- Test persistence.
- Test failure behavior.
- Test compatibility with existing clients.

For networking changes:
- Test missing paths.
- Test reconnection.
- Test delivery and propagation behavior.
- Test malformed payloads.
- Test timeouts and resource limits.

For UI changes:
- Test layout.
- Test narrow and wide windows.
- Test navigation.
- Test disabled and loading states.
- Test theme behavior.
- Test Android-specific behavior when applicable.

For applet changes:
- Test permission enforcement.
- Test isolation.
- Test malformed or hostile content.
- Test resource limits.

For storage changes:
- Test existing databases.
- Test fresh initialization.
- Test recovery and interrupted operations.
- Test preservation of existing data.

Never claim that a test passed unless it was actually executed and passed.

If a test cannot be run, explain why.

Do not weaken, delete, or bypass tests merely to make a change pass.

---

# 10. Documentation

Documentation is part of the implementation.

Keep it consistent with actual behavior.

The repository's documentation has different audiences:

| Document | Purpose |
|---|---|
| `README.md` | Human-readable project introduction |
| `AGENTS.md` | Engineering and architectural instructions |
| `DESIGN.md` | Visual design specification |
| `TODO.md` | Outstanding work |
| `REVIEW.md` | Review findings |
| API documentation | Developer-facing protocol reference |

Do not turn the README into an implementation dump.

Keep technical specifications in appropriate developer documentation.

When changing a documented feature:
- Update the relevant documentation.
- Remove obsolete instructions.
- Avoid documenting planned functionality as implemented.
- Avoid promising behavior that has not been verified.

Use ordinary language wherever possible.

Documentation should help someone understand the project, not force them to reverse-engineer its vocabulary.

---

# 11. Development Workflow

For every assigned task, follow this sequence.

## Phase 1: Reconnaissance

- Inspect the repository state.
- Read relevant modules.
- Read applicable documentation.
- Identify dependencies and call sites.
- Identify tests.
- Establish existing behavior.

Do not start rewriting files based solely on their names.

## Phase 2: Plan

Determine:

- What behavior needs to change?
- Which modules own that behavior?
- What interfaces are affected?
- What existing functionality must remain unchanged?
- What security implications exist?
- What tests will demonstrate correctness?

Prefer the smallest coherent change.

## Phase 3: Implementation

- Make focused changes.
- Reuse existing patterns.
- Preserve architectural boundaries.
- Avoid unrelated cleanup.
- Avoid speculative features.
- Keep backward compatibility where practical.

Do not rewrite entire modules when a targeted change is sufficient.

When a larger refactor is necessary, explain why and preserve behavior through tests.

## Phase 4: Verification

- Run relevant tests.
- Check syntax and imports.
- Review error handling.
- Check for accidental regressions.
- Inspect the final diff.
- Confirm that no unintended files were changed.

## Phase 5: Report

Every completed task should include:

1. What changed.
2. Which files were affected.
3. Why the implementation was chosen.
4. Which tests were executed.
5. Test results.
6. Any known limitations or remaining work.

Be precise about what was actually accomplished.

---

# 12. Things Agents Must Not Do

The following are prohibited without explicit justification and approval:

- Replace Reticulum networking with conventional HTTP/WebSocket infrastructure.
- Route private messages through community servers.
- Treat all channel types as ordinary chat channels.
- Turn terminal channels into unrestricted shell access.
- Bypass applet sandboxing or permission grants.
- Move security enforcement exclusively into the client.
- Trust user-supplied identity information over authenticated network identity.
- Remove persistence or compatibility behavior without a migration plan.
- Replace established UI components with competing design systems.
- Overwrite user configuration during upgrades.
- Introduce arbitrary external service dependencies.
- Invent APIs, functions, or dependency behavior.
- Remove tests to conceal regressions.
- Make unrelated changes during a focused task.
- Claim untested functionality works.
- Treat historical plans as proof of current implementation.

Do not introduce breaking changes simply because they make the implementation easier.

---

# 13. Architectural Change Management

Some changes affect the fundamental design of sHades.

Examples include:

- Changing the Reticulum/LXMF communication model.
- Changing the guild/client responsibility boundary.
- Changing direct-message routing.
- Replacing the Micron publishing system.
- Changing the applet execution model.
- Changing the API protocol.
- Changing persistence formats.
- Introducing a new authentication or authorization model.

These require deliberate architectural consideration.

Before implementing such a change:

1. Describe the existing architecture.
2. Explain the problem with the current approach.
3. Describe the proposed alternative.
4. Identify compatibility and migration implications.
5. Identify security and operational consequences.
6. Update architectural documentation.
7. Add appropriate tests.

Do not silently redefine the project while implementing an unrelated feature.

---

# 14. Definition of Done

A change is complete when:

- It solves the requested problem.
- It respects existing architectural boundaries.
- It does not introduce avoidable security regressions.
- It preserves existing functionality unless explicitly changed.
- It has appropriate tests.
- Relevant tests have actually been executed.
- Documentation reflects the new behavior.
- The final diff contains no unrelated changes.
- Remaining limitations are clearly communicated.

---

# 15. The Guiding Principle

Build sHades as one coherent system.

Not a pile of independently generated features.

Every new capability should fit the networking model, security model, user experience, and philosophy of the project.

Understand the existing system before changing it.

Prefer thoughtful engineering over unnecessary cleverness.

**The goal is not to make the code look impressive. The goal is to make the platform work, remain understandable, and belong to the people who use it.**