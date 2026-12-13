# AGENTS.md
# sHades — Project Engineering Guidelines

This document defines the architectural principles, engineering conventions, security philosophy, and development practices for sHades.

It applies to all automated coding agents, AI assistants, contributors, and maintainers working in this repository.

These instructions exist to preserve project cohesion as the codebase evolves. They are not a substitute for understanding the existing implementation.

---

# 1. Project Identity

## What We Are Building

sHades is a self-hostable, mesh-native communications platform for decentralized communities.

It combines community chat, private messaging, voice communication, shared publishing spaces, interactive content, and community administration into a single application.

Its networking foundation is Reticulum, with LXMF providing messaging capabilities.

The project is built around several fundamental ideas:

- Communities should be able to operate their own infrastructure.
- Communication should not depend on centralized commercial platforms.
- Users should retain control over their identities, resources, and private conversations.
- Networks should remain useful when conventional internet connectivity is unavailable.
- Software should be extensible without sacrificing security or simplicity.
- Users should have meaningful control over their own capabilities.
- Trust should be explicit, verifiable, and independently established.

sHades is not simply a Discord clone implemented over another transport.

Do not reduce architectural decisions to conventional centralized-chat patterns.

## Project Philosophy

Prefer:

- Decentralization over unnecessary centralization.
- Individual sovereignty over imposed control.
- Maximum user-authorized capabilities over artificial restrictions.
- Explicit interfaces over implicit coupling.
- Simple, understandable implementations over unnecessary abstraction.
- Transparency over security through obscurity.
- Resilience and recoverability over assumptions of perfect prevention.
- Consistency over novelty.
- Working functionality over speculative infrastructure.

Do not introduce complexity merely because a framework or library makes it possible.

---

# 2. Understand Before Changing

Before modifying anything:

1. Inspect the existing implementation.
2. Identify actual entry points and dependencies.
3. Trace relevant functionality across modules.
4. Read applicable documentation and design specifications.
5. Identify existing tests and behavioral expectations.
6. Understand the effects of the proposed change on other subsystems.

Never assume documentation, TODO lists, historical plans, or previous AI-generated descriptions accurately represent the current implementation.

The source code and verified runtime behavior are authoritative.

When documentation and implementation disagree:

- Identify the discrepancy.
- Determine whether implementation or documentation is outdated.
- Avoid silently changing established behavior.
- Update appropriate documentation when the discrepancy is resolved.

Do not invent functions, classes, modules, configuration options, API endpoints, or library capabilities.

Verify APIs against installed dependency versions and existing usage in this repository.

Historical planning documents are not authoritative implementation specifications.

---

# 3. Architectural Principles

## 3.1 Networking: Reticulum Is Foundational

Reticulum is the underlying networking infrastructure.

It is not merely a transport adapter that can casually be replaced with HTTP, WebSockets, or conventional TCP networking.

Preserve the existing Reticulum networking model.

Important distinctions:

- Reticulum provides underlying network and identity infrastructure.
- LXMF provides messaging and delivery capabilities.
- RNS Links provide client/server communication.
- NomadNet provides the Micron page environment used by the existing publishing system.

Do not introduce conventional internet dependencies into core communication paths without an explicit architectural reason.

Do not assume IP connectivity is available between participants.

Design for:

- Delayed connectivity.
- Missing direct paths.
- Message propagation.
- Independent network segments.
- Reconnection and recovery.
- Potentially slow or unreliable links.

Do not block the application indefinitely waiting for network availability.

## 3.2 Communities (Guilds)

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

Do not move responsibilities between the guild and client without considering architectural implications.

A guild should not become an unnecessary intermediary for functionality explicitly designed to operate independently.

A guild's authority is scoped to its own resources and participants. It does not confer authority over unrelated communities or independently owned infrastructure.

## 3.3 Client/Server Separation

Maintain a clear distinction between client responsibilities and server responsibilities.

**Server responsibilities include:**

- Community state and persistence.
- Membership and authorization.
- Channel access.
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

Security-sensitive decisions concerning server-owned resources must be enforced by the authoritative resource owner.

Do not confuse this with restricting clients unnecessarily. Clients should retain the capabilities legitimately delegated to them.

## 3.4 Direct Messages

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

## 3.5 Channel Types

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

## 3.6 Publishing and Interactive Content

The publishing system uses Micron and the existing NomadNet-compatible rendering path.

Do not casually replace Micron with HTML, a browser engine, or an unrelated content framework.

Applet execution should preserve separation from the main application and independently owned resources.

Treat community-provided content as untrusted.

The applet model should emphasize transparent capability delegation rather than arbitrary paternalistic restrictions.

Preserve:

- Explicit capability grants.
- Understandable execution boundaries.
- User-controlled authorization.
- Revocable delegation.
- Resource accounting.
- Isolation where necessary to protect independently owned resources or system integrity.

Do not silently grant community content authority over resources belonging to other participants.

Do not confuse isolation with an obligation to cripple functionality.

## 3.7 Terminal Channels

Terminal channels are application-level interactive consoles.

They are not automatically equivalent to unrestricted shell access.

The existing command dispatcher defines the available command surface.

Preserve clearly defined execution semantics, ownership, and authorization.

Do not introduce shell execution as a shortcut for implementing commands.

Where expanded execution capabilities are desired, treat them as an explicit architectural decision involving delegation, resource ownership, accountability, and operational consequences.

---

# 4. Security Philosophy

## Security Through Sovereignty, Not Control

sHades rejects the premise that security is achieved by restricting what people are permitted to do.

Seeking control over others is fundamentally irrelevant to security. Restrictions, obfuscation, and centralized authority can create an illusion of safety while introducing additional complexity, dependencies, and opportunities for abuse.

Our approach is based on:

- Individual sovereignty.
- Maximum authorized capability.
- Zero-trust verification.
- Transparent delegation.
- Individual responsibility.
- Capability mitigation.
- Defensive resilience.
- Distributed trust and revocation.

**The objective is not to control behavior. The objective is to preserve agency while mitigating consequences.**

## 4.1 Maximum Capability by Default

Users should have the maximum capabilities available to them.

Do not artificially restrict functionality because an administrator, developer, or platform operator believes users might misuse it.

Restrictions should have an identifiable technical justification, such as:

- Bandwidth consumption.
- Resource exhaustion.
- Storage limitations.
- Hardware constraints.
- Network reliability.
- Protection of independently owned resources.
- Preservation of system integrity.

Where restrictions are useful, prefer transparent, configurable, opt-in controls whenever practical.

Do not withhold a capability merely because it could be abused.

A capability restriction must have a clear purpose and documented rationale.

## 4.2 Zero Trust Does Not Mean Zero Permissions

Never confuse connectivity, identity, reputation, familiarity, or possession of a credential with proof of trustworthy behavior.

Verify:

- Identity.
- Message authenticity.
- Authorization.
- Delegation.
- Resource ownership.
- Cryptographic integrity.
- Revocation state where applicable.

However, verification must not become an excuse for arbitrarily restricting legitimate capabilities.

Once a user authorizes an operation within their authority, the system should honor that authorization.

**Trust the authorization; verify the execution.**

Do not confuse the ability to perform an action with an endorsement of the person performing it.

## 4.3 Delegation and Automation

Bots, scripts, agents, and other automated applications are extensions of their owners.

An authorized bot should have access to everything its authorizing user has access to, within the scope of that user's authority.

Do not impose artificial permission hierarchies simply because an application is automated.

Automation should be a first-class participant in the system.

The security model should focus on:

- Establishing who authorized an action.
- Verifying the authority being delegated.
- Preserving the owner's intended capabilities.
- Maintaining accountability.
- Making delegation transparent.
- Supporting revocation.
- Mitigating unintended consequences.

Do not silently cripple automated applications relative to humans performing equivalent authorized operations.

Do not assume that a bot is inherently less trustworthy than a human.

Conversely, do not allow a bot to acquire authority over resources its owner cannot legitimately control.

## 4.4 Capability Mitigation

Prefer mitigating the consequences of capabilities over arbitrarily removing those capabilities.

Examples include:

- Resource quotas.
- Bandwidth controls.
- Configurable execution limits.
- Recoverable operations.
- Atomic writes.
- Independent resource ownership.
- Transparent activity records.
- Revocable authorization.
- Fault isolation.
- Resource accounting.

Mitigation should preserve useful functionality wherever possible.

Do not mistake an inability to perform an operation for security.

## 4.5 Individual Responsibility

Users are individuals, not subjects of a platform.

sHades does not attempt to guarantee desirable behavior through technological paternalism.

Individuals are responsible for their actions and for the trust they extend to others.

The platform should provide the information and mechanisms necessary for participants to make informed decisions.

This includes:

- Transparent identity information.
- Verifiable communication.
- Clear authorization.
- Observable system behavior.
- Independent trust decisions.
- Practical defensive mechanisms.

Do not secretly manipulate, surveil, or constrain participants in the name of protecting them.

## 4.6 Defensive and Distributed Moderation

Moderation is primarily defensive.

Its purpose is to preserve the ability of participants to communicate and operate their communities, not to impose behavioral control across the network.

Prefer:

- Independently managed trust.
- Distributed revocation information.
- Cryptographic exclusion mechanisms.
- Key rotation.
- Local blocking.
- Community-controlled membership.
- Defensive filtering.
- Participant-controlled trust relationships.

Where practical, exclusion should operate through cryptographic and network mechanisms rather than endless cycles of reactive enforcement.

For example, distributed key revocation or key rotation can prevent excluded participants from accessing future protected communications.

Consider distributed key drops and independent membership-state propagation where appropriate.

Moderation decisions should remain scoped to the authority making them.

A community's decision to exclude someone does not automatically grant that community authority over other communities.

Remember:

- Revocation cannot erase information already received or decrypted.
- Shared keys require careful rotation when membership changes.
- Historical message access and future access are separate concerns.
- Distributed revocation must account for stale, conflicting, and replayed information.
- Participants retain independent authority over their own resources.

## 4.7 Transparency Over Obfuscation

Security should come from verifiable properties, not obscurity.

Prefer:

- Open protocols.
- Auditable implementations.
- Explicit authorization.
- Understandable trust boundaries.
- Documented cryptographic assumptions.
- Observable failure behavior.

Do not rely on hidden mechanisms or undocumented restrictions as security controls.

Assume implementation details may become public.

## 4.8 Resilience Over Perpetual Enforcement

No system can guarantee that vulnerabilities will never exist.

Design sHades to withstand mistakes, compromised identities, malicious participants, and unexpected operating conditions.

Prioritize:

- Containment of failures.
- Recovery of service.
- Revocation of compromised credentials.
- Key rotation.
- Data integrity.
- Independent infrastructure.
- Continued operation during network disruption.

Fix vulnerabilities when discovered, but do not make perpetual reactive patching the entire security strategy.

The architecture should limit the consequences of failures rather than depend on perfect prevention.

## 4.9 Security Engineering Requirements

These principles are not an excuse to ignore technical security.

All implementations must still consider:

- Cryptographic correctness.
- Authentication and message integrity.
- Resource exhaustion.
- Filesystem integrity.
- Data corruption.
- Unauthorized access to independently owned resources.
- Identity compromise.
- Denial of service.
- Delegation and revocation semantics.
- Recovery from compromised infrastructure.

The distinction is between protecting the integrity and sovereignty of participants and attempting to control their behavior.

Protect the ability to act. Mitigate the consequences. Never confuse control with security.

---

# 5. UI and User Experience

The graphical client is a major part of sHades.

Treat its consistency and usability as first-class engineering concerns.

The authoritative visual specification is `DESIGN.md`.

Read it before making significant UI changes.

## 5.1 Visual Identity

The established interface uses a midnight-blue palette:

- Deep blue and near-black backgrounds.
- Warm white for readable content.
- Amber for primary actions and selected navigation.
- Teal for live network and presence indicators.

Maintain established color tokens and typography.

Do not introduce arbitrary colors, fonts, spacing systems, or competing component styles.

## 5.2 UI Conventions

- Reuse existing widgets and shared components.
- Keep interactions consistent across screens.
- Maintain readable contrast.
- Preserve responsive desktop and Android layouts.
- Avoid overlapping controls.
- Keep interactive elements comfortable to use.
- Provide appropriate feedback for loading, connection, and failure states.
- Preserve user-configurable themes.
- Respect reduced-motion settings.

Do not confuse a clean interface with a restricted interface.

Where advanced capabilities are available, make them discoverable without unnecessarily cluttering ordinary workflows.

## 5.3 Kivy-Specific Considerations

This project uses Kivy/KivyMD.

Do not assume conventional browser or Qt behavior applies.

Before modifying widgets, investigate existing patterns in:

- `kivy_client.py`
- `client_widgets.py`
- `ui_geom.py`
- `ui_fx.py`
- `ui_theme.py`
- `ui_scale.py`

Important established lessons:

- Unsupported symbol glyphs should be drawn using existing geometry utilities rather than inserted into labels.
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

## General Rules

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

Follow existing formatting and style conventions. Consult `.flake8` before changing lint-related conventions.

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
4. Identify authorization and ownership semantics.
5. Identify payload and response formats.
6. Identify associated stream events.
7. Check tests and compatibility expectations.

Preserve established semantics unless a deliberate migration is required.

## 7.1 Stream Behavior

The stream system coordinates messages and other community events.

Preserve existing subscription, cursor, replay, and recovery semantics.

Consider:

- Duplicate events.
- Missing events.
- Stale cursors.
- Reconnection.
- Expired subscriptions.
- Client resynchronization.
- Event ordering.
- Bounded replay history.

Do not assume network delivery is instantaneous or perfectly reliable.

## 7.2 Message History

Message edits and deletions must retain established persistence and synchronization semantics.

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

Never assume a clean installation is the only deployment scenario.

Existing communities may contain valuable message histories, user settings, identities, and uploaded resources.

Data loss is a serious regression.

---

# 9. Testing and Verification

Every meaningful behavioral change should have corresponding verification.

The repository contains both isolated unit tests and integration tests.

Use the narrowest relevant test first, then expand coverage.

## 9.1 Existing Verification Entry Points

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

## 9.2 Testing Expectations

For server changes:

- Test authorization and ownership boundaries.
- Test invalid inputs.
- Test persistence.
- Test failure behavior.
- Test compatibility with existing clients.

For networking changes:

- Test missing paths.
- Test reconnection.
- Test delivery and propagation behavior.
- Test malformed payloads.
- Test timeouts and resource consumption.

For UI changes:

- Test layout.
- Test narrow and wide windows.
- Test navigation.
- Test disabled and loading states.
- Test theme behavior.
- Test Android-specific behavior when applicable.

For applet changes:

- Test capability delegation.
- Test isolation boundaries.
- Test malformed or hostile content.
- Test resource accounting.
- Test revocation.

For storage changes:

- Test existing databases.
- Test fresh initialization.
- Test recovery and interrupted operations.
- Test preservation of existing data.

For security-related changes:

- Verify cryptographic assumptions.
- Verify identity and authorization semantics.
- Verify delegation boundaries.
- Verify revocation behavior.
- Verify failure recovery.
- Verify that security improvements do not introduce unnecessary capability restrictions.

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
| `SECURITY.md` | Security philosophy and security reporting |
| `TODO.md` | Outstanding work |
| `REVIEW.md` | Review findings |
| `docs/ARCHITECTURE.md` | System architecture |
| `docs/FEATURES.md` | Implemented and planned functionality |
| `docs/adr/` | Architectural decision records |
| API documentation | Developer-facing protocol reference |

Do not turn the README into an implementation dump.

Keep technical specifications in appropriate developer documentation.

When changing a documented feature:

- Update relevant documentation.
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
- What ownership boundaries are involved?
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
4. Which architectural boundaries were affected.
5. Which tests were executed.
6. Test results.
7. Any known limitations or remaining work.

Be precise about what was actually accomplished.

## Scope Discipline

Do not silently expand the scope of a task.

If an unrelated architectural problem is discovered, report it rather than opportunistically rewriting unrelated functionality.

If a requested change conflicts with an established architectural decision, explain the conflict before proceeding.

---

# 12. Things Agents Must Not Do

The following require explicit architectural justification:

- Replace Reticulum networking with conventional HTTP/WebSocket infrastructure.
- Route private messages through community servers.
- Treat all channel types as ordinary chat channels.
- Introduce unrestricted execution into terminal channels without an explicit design.
- Remove applet capability boundaries without understanding their purpose.
- Give an application authority over independently owned resources without authorization.
- Centralize authority that currently belongs to independent participants.
- Replace established UI components with competing design systems.
- Overwrite user configuration during upgrades.
- Introduce arbitrary external service dependencies.
- Invent APIs, functions, or dependency behavior.
- Remove tests to conceal regressions.
- Make unrelated changes during a focused task.
- Claim untested functionality works.
- Treat historical plans as proof of current implementation.

Do not introduce breaking changes simply because they make implementation easier.

Do not impose arbitrary restrictions on user-authorized capabilities merely because a conventional platform would do so.

Do not mistake control, obscurity, or restricted functionality for security.

---

# 13. Architectural Change Management

Some changes affect the fundamental design of sHades.

Examples include:

- Changing the Reticulum/LXMF communication model.
- Changing guild/client responsibility boundaries.
- Changing direct-message routing.
- Changing delegation semantics.
- Changing distributed revocation.
- Replacing the Micron publishing system.
- Changing applet execution and capability models.
- Changing the API protocol.
- Changing persistence formats.
- Introducing a new identity or authorization model.

These require deliberate architectural consideration.

Before implementing such a change:

1. Describe the existing architecture.
2. Explain the problem with the current approach.
3. Describe the proposed alternative.
4. Identify compatibility and migration implications.
5. Identify security and operational consequences.
6. Explain how individual sovereignty is preserved.
7. Update architectural documentation.
8. Add appropriate tests.

Do not silently redefine the project while implementing an unrelated feature.

Architectural decisions should be documented through ADRs.

---

# 14. Definition of Done

A change is complete when:

- It solves the requested problem.
- It respects existing architectural boundaries.
- It preserves individual authority and resource ownership.
- It does not introduce avoidable security regressions.
- It preserves existing functionality unless explicitly changed.
- It has appropriate tests.
- Relevant tests have actually been executed.
- Documentation reflects new behavior.
- The final diff contains no unrelated changes.
- Remaining limitations are clearly communicated.

---

# 15. The Guiding Principle

Build sHades as one coherent system.

Not a pile of independently generated features.

Every new capability should fit the networking model, ownership model, security philosophy, user experience, and overall purpose of the project.

Understand the existing system before changing it.

Prefer thoughtful engineering over unnecessary cleverness.

Do not confuse security with control.

Do not confuse authorization with trust.

Do not confuse restriction with protection.

**Protect individual sovereignty. Preserve authorized capabilities. Make trust explicit. Mitigate consequences. Build for resilience.**

The goal is not to make the code look impressive.

The goal is to make the platform work, remain understandable, and belong to the people who use it.