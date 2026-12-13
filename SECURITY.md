# sHades Security Policy

## Security Through Sovereignty, Not Control

sHades rejects the premise that security is achieved by restricting what people are permitted to do.

Seeking control over others is fundamentally irrelevant to security. Restrictions, obfuscation, and centralized authority frequently create an illusion of safety while introducing additional complexity, dependencies, and opportunities for abuse.

Our approach is based on individual sovereignty, transparent authorization, zero-trust verification, and defensive resilience.

**The objective is not to control behavior. The objective is to preserve agency while mitigating consequences.**

This document describes the security philosophy, threat model, and architectural requirements of sHades. It distinguishes between properties the system should provide and capabilities that depend on future implementation. A documented design principle must not be mistaken for a feature that has already been implemented.

## 1. Maximum Capability by Default

Users should have the maximum capabilities available to them.

Features should not be artificially restricted because an administrator, developer, or platform operator believes users might misuse them.

Restrictions should have an identifiable technical justification, such as:

- Bandwidth consumption.
- Resource exhaustion.
- Storage limitations.
- Hardware constraints.
- Network reliability.
- Protection of independently owned resources.
- Preservation of cryptographic or data integrity.

Where restrictions are useful, they should be transparent, configurable, and opt-in whenever practical.

A capability should not be withheld merely because it could be abused.

Security should address the consequences of an operation, not presume that preventing the operation is inherently safer.

## 2. Zero Trust, Full Authorization

Zero trust means never confusing connectivity, identity, reputation, familiarity, or participation with proof of trustworthy behavior.

Verify:

- Identity and key possession.
- Message authenticity and integrity.
- Authorization.
- Delegation.
- Resource ownership.
- Cryptographic validity.
- The scope and validity of credentials.

Verification must not become an excuse for arbitrarily restricting legitimate capabilities.

Once a user authorizes an operation, the system should honor that authorization within the applicable ownership and security boundaries.

Do not confuse the ability to perform an action with an endorsement of the person performing it.

Zero trust does not mean zero capability.

It means that authority is explicit, attributable, and verifiable rather than inferred from position, reputation, or presumed goodwill.

No administrator, infrastructure operator, community steward, bot, or network peer should receive implicit authority simply because of its role.

## 3. Delegation and Automation

Bots, scripts, agents, and other automated applications are extensions of their owners.

An authorized bot should have access to everything its authorizing user has access to, subject to the same ownership and authorization boundaries.

Do not impose artificial permission hierarchies simply because an application is automated.

Automation is a first-class participant in the system.

The security model should focus on:

- Establishing who authorized an action.
- Verifying the authority being delegated.
- Maintaining attribution and accountability.
- Making delegation transparent.
- Supporting revocation.
- Limiting unintended consequences.
- Preserving the distinction between an actor and the authority behind its actions.

Delegation must not silently create authority the delegating user does not possess.

A compromised bot should not be able to expand its authority, silently acquire ownership, or escape the boundaries of its delegation.

An automated application should not receive less functionality than a human performing the same authorized operation.

## 4. Capability Mitigation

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
- Bounded queues.
- Backpressure.
- Cryptographic revocation.
- Resource pricing for expensive operations.

Mitigation should preserve useful functionality wherever possible.

Do not mistake an inability to perform an operation for security.

Where a resource is independently owned, its owner should retain authority over its consumption and availability.

A participant's freedom to communicate does not create an obligation for another participant to store, relay, process, or respond to everything they send.

## 5. Individual Responsibility and Sovereignty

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
- Meaningful control over locally owned resources.
- The ability to withdraw trust and revoke delegated authority.

The platform should not secretly manipulate, surveil, or constrain participants in the name of protecting them.

Trust is a decision made by participants. It is not a global property conferred by the platform.

## 6. Identity Is Not Personhood

Cryptographic identity establishes control of cryptographic material. It does not establish that a unique human exists behind that material.

One person may control multiple identities. Multiple people may share infrastructure. An identity may be transferred, compromised, abandoned, or replaced.

The system must not pretend these distinctions can always be resolved technically.

In particular:

- One identity does not necessarily represent one person.
- Multiple identities do not necessarily represent multiple people.
- Identity age does not establish legitimacy.
- Popularity does not establish trustworthiness.
- A large number of endorsements does not establish independent corroboration.
- Cryptographic signatures establish provenance and integrity, not truth.

Do not build security guarantees around universal one-person-one-identity assumptions.

Do not require real-world identity verification as a prerequisite for ordinary participation.

Identity continuity and history can provide useful context, but they must not become measures of human worth or automatic entitlements.

New identities should be able to participate without being treated as inherently malicious.

## 7. Sybil Resistance and Provenance

A Sybil attack attempts to multiply influence, apparent independence, or resource consumption by creating or controlling multiple identities.

The appropriate response is not to pretend that identities can be made scarce through arbitrary administrative restrictions.

Instead, distinguish between identity, continuity, independence, and authority.

### 7.1 Preserve provenance

Where practical, maintain verifiable provenance for consequential contributions:

- Which identity originated a statement or submission.
- Whether the author is acting independently or through delegation.
- Whether a contribution is original or forwarded.
- Whether multiple reports derive from the same underlying source.
- Whether a key has changed or been revoked.
- Whether a claim is a direct observation, interpretation, or repetition.

Preserve enough information to evaluate independence without requiring universal surveillance or unnecessary disclosure of personal information.

### 7.2 Count independent evidence, not identities

Ten identities repeating one allegation do not constitute ten independent witnesses.

A hundred endorsements derived from one source do not constitute a hundred independent confirmations.

Evidence should be evaluated by its provenance, independence, relevance, and verifiability.

Identity count may describe participation volume. It must not automatically determine evidentiary weight or administrative authority.

### 7.3 Use resource costs where appropriate

Expensive operations may use configurable resource costs, computational stamps, or other forms of friction.

Apply these costs to the operations that create the relevant resource burden.

Examples include:

- Creating large numbers of destinations.
- Repeatedly requesting expensive network operations.
- Submitting resource-intensive requests.
- Consuming disproportionate storage or processing capacity.

Resource costs should be proportionate, transparent, and configurable.

They should not be confused with proof of personhood, honesty, or legitimacy.

Computational expenditure is a resource measurement, not a character assessment.

### 7.4 Preserve identity continuity

Where useful, support signed continuity records, key-transition statements, revocation records, and historical provenance.

Continuity can help distinguish an established identity from an unrelated replacement, but it must not make identity replacement impossible.

Compromised identities must be recoverable.

No participant should be permanently dependent on an irrecoverable key merely to preserve their standing in a community.

## 8. Attention and Resource Exhaustion

Security includes the protection of finite resources.

These resources include:

- Network bandwidth.
- CPU time.
- Memory.
- Storage.
- Cryptographic processing.
- Relay capacity.
- Administrative availability.
- Human attention.

A system that allows one participant to consume unlimited resources from others is not resilient.

However, resource protection should not become arbitrary censorship.

Prefer:

- Bounded queues.
- Backpressure.
- Duplicate consolidation.
- Configurable request costs.
- Per-operation resource budgets.
- Asynchronous processing.
- Local filtering.
- Selective storage and retention.
- Explicit resource ownership.
- Recoverable service degradation.

A participant should be able to disengage from an interaction without losing access to unrelated functionality.

Repeated requests do not create an unlimited obligation to respond.

Repeated messages do not create an obligation to process each message as a new administrative event.

Human attention is a resource. It deserves the same consideration as bandwidth and storage.

## 9. Collective and Governance Integrity

Participation, evidence, deliberation, and authority are distinct things.

The system must preserve those distinctions.

A large number of participants may legitimately express the same opinion. Their expression should not be suppressed merely because it is coordinated.

However, message volume, identity count, synchronized activity, or repeated assertions must not automatically become administrative authority.

In particular:

- Participation does not automatically grant stewardship.
- Expression does not automatically establish evidence.
- Repetition does not automatically establish corroboration.
- Corroboration does not automatically grant administrative authority.
- Popularity does not automatically establish authorization.
- A temporary increase in activity does not automatically justify permanent governance changes.

Consequential administrative operations should rely on explicit, verifiable authority.

This includes:

- Changing community charters.
- Replacing stewards.
- Modifying administrative delegations.
- Rotating protected community keys.
- Revoking membership or access credentials.
- Changing governance procedures.
- Overriding established administrative decisions.

The relevant authority should be documented, attributable, and recoverable.

Open participation and protected administration can coexist.

The ability to speak must not be confused with the ability to silently acquire control over someone else's resources or community.

## 10. Coordinated Attack Resilience

Coordinated activity is not inherently malicious.

Communities organize. People invite one another. Groups campaign, protest, collaborate, and express shared opinions.

The system must not treat coordination, affiliation, synchronized participation, or unpopular opinions as proof of wrongdoing.

The relevant security concern is the exploitation of coordination to:

- Exhaust finite resources.
- Manufacture apparent independent corroboration.
- Disrupt communications.
- Overwhelm review processes.
- Circumvent resource boundaries.
- Compromise administrative authority.
- Acquire control without authorization.

### 10.1 Recognize coordinated patterns

Potential indicators include:

- Sudden identity-creation or membership surges.
- Repeated or synchronized submissions.
- Identical forwarded claims presented as independent evidence.
- Coordinated endorsements.
- Sudden increases in expensive operations.
- Duplicate administrative requests.
- Unusual attempts to alter governance or key membership.

These indicators are signals for investigation, not automatic proof of malicious intent.

Automated systems may identify patterns and help organize evidence. They must not independently convert those patterns into judgments of guilt.

### 10.2 Preserve ordinary communication

Protective mechanisms should target the affected resources or administrative operations.

For example, a temporary protective mode might:

- Preserve existing administrative delegations.
- Queue expensive operations.
- Consolidate duplicate submissions.
- Pause consequential governance changes pending human review.
- Preserve relevant signed records.
- Apply temporary resource-cost adjustments.
- Keep ordinary communication available.

Such measures should be:

- Visible.
- Attributable.
- Scoped to the affected resource or authority.
- Reversible.
- Reviewable.
- Limited in duration or subject to explicit renewal.

A protective mode must not become an indefinite emergency government.

### 10.3 Do not confuse defense with guilt by association

A participant must not automatically inherit suspicion from:

- Shared infrastructure.
- Common affiliations.
- Similar opinions.
- Participation in a coordinated event.
- Use of multiple identities.
- Association with a blocked identity.

Defensive decisions should be grounded in attributable behavior and relevant evidence.

## 11. Defensive and Distributed Moderation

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
- Independent review.
- Recoverable stewardship.

Where practical, exclusion should operate through cryptographic and network mechanisms rather than endless cycles of reactive enforcement.

For example, distributed key revocation or key rotation can prevent excluded participants from accessing future protected communications.

Moderation decisions should remain scoped to the authority making them.

A community's decision to exclude someone does not automatically grant that community authority over other communities.

For detailed human procedures, review, appeals, and community governance, see MODERATION.md.

### 11.1 Distinguish application exclusion from transport exclusion

Reticulum provides network-level mechanisms that operators can use to control their own infrastructure and network segments.

An operator's transport-level decision to blackhole an identity is not equivalent to a community-level membership decision.

These mechanisms have different scopes and consequences.

A community should not assume that a local membership ban automatically creates a network-wide exclusion.

Likewise, a network operator's filtering decision should not silently become a universal judgment about an identity's legitimacy.

Use the narrowest mechanism that protects the resource or authority at risk.

## 12. Reticulum Security Boundaries

Reticulum provides cryptographic identity, authenticated communication, routing, and mechanisms for operating across independently controlled network infrastructure.

It is a foundation, not a substitute for application-level security.

sHades must not assume that Reticulum automatically provides:

- Unique human identities.
- Trustworthy participants.
- Correct application authorization.
- Community membership enforcement.
- Governance integrity.
- Independent evidence.
- Protection against application-level Sybil attacks.
- Protection against every form of resource exhaustion.
- Availability of remote infrastructure.
- Confidentiality of information voluntarily disclosed to other participants.

Reticulum identities establish cryptographic identity, not personhood.

Reticulum stamps can impose computational costs on selected network operations. They are useful resource-defense mechanisms, but they do not establish trustworthiness or prevent all identity multiplication.

Reticulum's transport-level filtering mechanisms should not be confused with sHades' community-level moderation and authorization.

sHades should use the properties Reticulum provides while explicitly implementing the application-level guarantees it requires.

Do not duplicate cryptographic functionality unnecessarily, and do not assume that a lower layer has solved a higher layer's security problem.

## 13. Key Management and Recovery

Cryptographic keys are fundamental to identity, authorization, and protected communication.

Their compromise must be treated as a recoverable security event rather than an irreversible loss of personhood.

The architecture should support:

- Clear key ownership.
- Explicit key roles.
- Revocation.
- Key rotation.
- Delegation revocation.
- Signed key-transition records where appropriate.
- Recovery procedures.
- Separation of community keys from individual identity keys.
- Preservation of historical verification where possible.

A community's shared encryption keys should not become permanent instruments of administrative control.

Where membership changes require cryptographic exclusion, rotate the relevant protected keys and distribute new material only to authorized participants.

Key rotation should be scoped to the affected community or resource.

Compromise of one identity should not automatically compromise unrelated identities, communities, or independently owned infrastructure.

## 14. Transparency Over Obfuscation

Security should come from verifiable properties, not obscurity.

Prefer:

- Open protocols.
- Auditable implementations.
- Explicit authorization.
- Understandable trust boundaries.
- Documented cryptographic assumptions.
- Observable failure behavior.
- Verifiable administrative actions.
- Signed records for consequential operations.

Do not rely on hidden mechanisms or undocumented restrictions as security controls.

Assume implementation details may become public.

Transparency does not require exposing private keys, credentials, private communications, or information that participants have not authorized for disclosure.

The objective is to make authority and system behavior understandable without compromising legitimate privacy.

## 15. Resilience Over Perpetual Enforcement

No system can guarantee that vulnerabilities will never exist.

Design sHades to withstand mistakes, compromised identities, malicious participants, infrastructure failures, and unexpected operating conditions.

Prioritize:

- Containment of failures.
- Recovery of service.
- Revocation of compromised credentials.
- Key rotation.
- Data integrity.
- Independent infrastructure.
- Continued operation during network disruption.
- Recoverable administrative authority.
- Isolation of compromised components.
- Preservation of verifiable history.

No individual administrator should be indispensable.

No single identity should be capable of silently rewriting community history.

No single infrastructure provider should be assumed to be permanently available or trustworthy.

Fix vulnerabilities when they are discovered, but do not make perpetual reactive patching the entire security strategy.

The architecture should limit the consequences of failures rather than depend on perfect prevention.

## 16. Engineering Requirements

These principles are not an excuse to ignore technical security.

All implementations must consider the following.

### Identity and authorization

- Cryptographic correctness.
- Authentication and message integrity.
- Explicit authorization.
- Delegation semantics.
- Revocation semantics.
- Key compromise and recovery.
- Identity continuity and provenance.
- Separation of identity from personhood.

### Resources and availability

- Resource exhaustion.
- Bandwidth consumption.
- Storage growth.
- Queue management.
- Processing limits.
- Backpressure.
- Network disruption.
- Denial of service.
- Recovery under degraded conditions.

### Data and infrastructure

- Filesystem integrity.
- Data corruption.
- Secure storage of sensitive material.
- Protection of independently owned resources.
- Isolation between communities and participants.
- Safe handling of untrusted input.
- Dependency and supply-chain integrity.
- Configuration integrity.

### Collective and administrative integrity

- Sybil resistance.
- Evidence provenance.
- Duplicate and coordinated submission handling.
- Protection against administrative capture.
- Explicit authority for consequential operations.
- Recoverable stewardship.
- Reviewable and reversible protective measures.

### Automation

- Attribution of automated actions.
- Explicit delegation.
- Bounded authority.
- Revocation.
- Protection against compromised automation.
- Resource controls proportionate to actual consumption.

Security requirements should be testable.

Where a property is not implemented, document the limitation rather than implying that the architecture already guarantees it.

## 17. Vulnerability Reporting

Security vulnerabilities should be reported privately whenever possible.

Please do not publish exploitable vulnerability details, credentials, private keys, or sensitive user information in public issues or discussions.

Use GitHub's private vulnerability reporting feature for this repository when available.

If private reporting is unavailable, contact the project maintainers through an established project communication channel and arrange a private reporting method before sharing sensitive details.

A useful report includes:

- The affected component, version, or commit.
- The relevant configuration and environment.
- A description of the vulnerability.
- Reproduction steps or a proof of concept.
- The security impact and potential consequences.
- Any suggested mitigation.
- Whether the issue is already publicly known.

Please avoid including unrelated personal information or other participants' private data.

The maintainers will assess the report, work toward an appropriate mitigation, and coordinate disclosure with the reporter where practical.

There is no guarantee of a fixed response or remediation timeframe. Reports will be handled in good faith and with the goal of reducing risk to affected participants.

Security researchers acting in good faith are valuable contributors to the project.

## 18. Scope and Limitations

sHades cannot guarantee that:

- Every participant is honest.
- Every identity represents one person.
- Every message is truthful.
- Every community makes good decisions.
- Every network path is available.
- Every infrastructure operator is trustworthy.
- Every attack can be prevented.
- Every compromised identity can be recovered.
- Every participant will exercise good judgment.

These are not failures of the security philosophy. They are realities that the architecture must accommodate.

Security should not depend on universal trust, universal agreement, universal identity, or universal administrative authority.

The system should make it possible for participants to establish trust, withdraw trust, protect their own resources, and recover from mistakes without requiring permission from a central authority.

## Guiding Principle

sHades is not a platform that seeks to protect people by taking their capabilities away.

It is a platform that gives people capabilities, makes trust explicit, preserves individual authority, and provides the mechanisms to defend themselves.

**Identity is not personhood. Participation is not authority. Repetition is not evidence. Coordination is not guilt. Automation is not inherently untrusted.**

**Protect the ability to act.**

**Mitigate the consequences.**

**Preserve the sovereignty of participants.**

**Never confuse control with security.**

Security is not obedience.

Security is sovereignty.
