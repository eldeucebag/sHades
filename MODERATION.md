# sHades — Distributed Stewardship, Human Review & Defensive Administration

## 1. Philosophy

sHades does not treat moderation as behavioral enforcement.

It treats moderation as the maintenance of relationships, boundaries, resources, and voluntary associations.

The platform does not own its participants. Administrators do not own their communities. Communities do not own the identities of their members.

Individuals are free to associate, disagree, create, automate, communicate, leave, and establish independent communities.

A community is equally free to determine who can access resources it operates.

These principles are reciprocal.

The purpose of moderation is to preserve agency, not to impose obedience.

sHades favors:

- Individual sovereignty.
- Maximum authorized capability.
- Explicit and verifiable authority.
- Distributed administration.
- Independent human judgment.
- Transparent decisions.
- Cryptographic accountability.
- Defensive exclusion.
- Resource mitigation.
- Recoverability.
- Voluntary trust relationships.

There is no universal moderator, universal blacklist, universal reputation score, or universal definition of acceptable behavior.

## 2. Reticulum Is an Architectural Opportunity

sHades is built on Reticulum. Its administrative and moderation architecture should take advantage of that fact.

Reticulum provides capabilities that make conventional centralized moderation models unnecessary.

Relevant primitives include:

| Reticulum capability | Potential sHades application |
| --- | --- |
| Cryptographic identities | Verifiable human, service, and bot identities |
| Multiple destinations per identity | Separate community, administration, and messaging endpoints |
| Signed announces | Public community discovery and charter announcements |
| Authenticated links | Private administrative sessions and human review |
| Anonymous link initiation | Confidential reports and private submissions |
| Resources | Transfer of evidence bundles and administrative artifacts |
| LXMF | Asynchronous administrative messages and review distribution |
| Propagation nodes | Store-and-forward administrative communication |
| Cryptographic stamps | Resource pricing and spam friction |
| Blackhole management | Infrastructure-level defensive exclusion |
| Interface filtering and QoS | Infrastructure resource management |

These capabilities are provided by Reticulum and associated application protocols. The moderation functionality described here is an application-level design built on top of them.

Do not attempt to reproduce these networking primitives unnecessarily.

Do not assume Reticulum itself provides community roles, moderation consensus, universal identity revocation, or application-level membership management.

## 3. The Community as a Cryptographic Charter

### 3.1 Community Identity

A guild should have an identity independent of any particular administrator or hosting machine.

The community's identity represents its continuing existence and authority over its own resources.

Its identity should be associated with:

- A founding cryptographic identity.
- A signed community charter.
- Current stewardship information.
- Administrative destinations.
- Resource ownership declarations.
- Membership and key-epoch information.
- Charter revision history.

A community should be able to move between machines and infrastructure providers without losing its identity or history.

The administrator's personal identity must not become synonymous with the guild.

### 3.2 The Living Charter

Every guild should maintain a signed, versioned charter.

The charter is a declaration of how the community operates, who maintains its resources, and how authority is delegated.

It may contain:

- Community identity and description.
- Founding authority.
- Current stewards.
- Resource ownership.
- Participation expectations.
- Administrative capabilities.
- Review methodology.
- Revocation procedures.
- Recovery arrangements.
- Current charter revision.
- Previous revision hashes.

A charter is not a universal constitution imposed on participants.

It describes the commitments and administrative arrangements of the people operating the community.

Participants should be able to inspect the charter before joining and retain copies of previous revisions.

### 3.3 Charter Announcements

Use Reticulum announces to advertise compact, public community information.

A guild announce may identify:

- Guild destination.
- Charter revision.
- Charter digest.
- Public description.
- Current administrative discovery destination.
- Supported protocol version.

The full charter should be retrievable through an authenticated link.

Do not place private membership information, moderation allegations, or confidential case material in announce application data.

Announces are for discovery, not confidential administration.

### 3.4 Charter Changes

Charter changes should be signed and attributable.

The community should define how changes are authorized.

Possible models:

- Single founding authority.
- Multiple independent stewards.
- Configurable threshold approval.
- Resource-specific ownership approval.
- Delegated revision authority.

Threshold approval is an application-level mechanism, not an inherent Reticulum feature.

Do not impose one mandatory governance model on every guild.

A small private community may prefer one administrator. A larger cooperative may prefer several independent stewards.

Both are legitimate.

The important requirement is that authority be explicit, verifiable, and recoverable.

## 4. Stewardship Instead of Administrative Hierarchy

### 4.1 Stewards

A steward maintains resources and responsibilities.

Stewardship is a relationship with a resource, not a social rank.

Examples:

| Stewardship | Responsibility |
| --- | --- |
| Guild steward | Community-wide infrastructure |
| Channel steward | Channel maintenance |
| Site steward | Publishing and shared pages |
| Voice steward | Voice resources |
| Network steward | Transport infrastructure |
| Archive steward | Community records |
| Review steward | Human review coordination |

A person may hold several responsibilities or none.

A steward's authority should derive from ownership or explicit delegation.

### 4.2 Resource Ownership

Make ownership explicit.

Examples:

- A guild owns its guild configuration.
- A participant owns their identity.
- A participant owns their private conversation history.
- A channel is governed by its community-defined ownership arrangement.
- A participant controls their own blocking and filtering preferences.
- A network operator controls their transport infrastructure.

A person cannot grant authority over resources they do not own or control.

Community administration does not imply ownership of member identities or private communications.

### 4.3 Capability Delegation

Authority should be represented through explicit delegation.

A delegation identifies:

- Delegating identity.
- Recipient identity.
- Authorized resource.
- Granted capabilities.
- Creation and expiration conditions, if applicable.
- Revocation information.

Delegation should be independently verifiable.

Avoid treating a role hierarchy as the fundamental source of authority.

Roles may remain convenient collections of capabilities, but their underlying meaning should be resource-specific delegation.

### 4.4 Bots and Agents

Bots, scripts, and autonomous agents are first-class participants.

An authorized bot inherits the capabilities of its authorizing user.

Do not impose artificial restrictions merely because an actor is automated.

A bot should have the same legitimate access to its owner's resources that the owner has.

A distinct bot identity is preferable for attribution.

Its delegation should cryptographically identify the owner and bot, while preserving the owner's effective authority.

The system should support:

- Attribution to the bot.
- Attribution to its owner.
- Inspection of actions.
- Revocation of delegation.
- Recovery from compromised bot credentials.

Revocation of an owner's authority should also affect derived authority delegated to their bots.

Resource ceilings should be configurable for operational reasons, not imposed as an arbitrary bot-specific limitation.

## 5. Human Review

Human review is the heart of sHades moderation.

The platform should provide tools for people to understand what happened, examine evidence, communicate with affected participants, and make independent judgments.

It should not silently convert accusations into punishments.

### 5.1 Review Cases

A moderation case is a structured collection of observations, evidence, statements, and decisions.

It is not merely a ban record.

A case may contain:

- Case identifier.
- Relevant identities.
- Affected resources.
- Reporting party.
- Observations.
- Evidence references.
- Evidence integrity hashes.
- Participant statements.
- Counterstatements.
- Reviewer assessments.
- Decisions.
- Dissenting opinions.
- Resulting defensive actions.
- Review history.

Each addition should be attributable.

### 5.2 Evidence Is Not Interpretation

Keep observations separate from conclusions.

For example:

- Observation: A participant submitted repeated messages to a channel.
- Evidence: Message identifiers, timestamps, signed message material, and delivery records.
- Interpretation: Reviewers disagree about whether the activity was disruptive.
- Decision: The channel steward chooses to exclude the identity from that channel.

These are different things.

A cryptographic signature establishes provenance and integrity, not the truth of every assertion made by its signer.

Do not turn signed accusations into unquestionable facts.

### 5.3 Parallel Review

Cases should support independent, concurrent human review.

Multiple reviewers may examine the same case without requiring a hierarchical approval chain.

Each reviewer should be able to submit:

- Independent findings.
- Supporting evidence.
- Counterevidence.
- Confidence or uncertainty.
- Recommendations.
- Dissent.

Reviewers should not be required to agree.

Disagreement is useful information.

Preserve independent assessments rather than overwriting them with a single consolidated verdict.

Communities may establish optional quorum requirements for particularly consequential actions, but the platform should not impose universal committee approval.

An authorized resource owner must retain the ability to take immediate defensive action.

### 5.4 Participant Response

Where practical, affected participants should have the opportunity to provide their account of events.

A response can include:

- Additional context.
- Supporting evidence.
- Corrections.
- Identity compromise claims.
- Technical explanations.
- Disagreement with the interpretation.
- Requests for reconsideration.

Responses should be attached to the same case without overwriting earlier material.

A participant's disagreement does not invalidate a decision, but their response should remain part of the record.

### 5.5 Confidential Review

Not every report should become public.

Reticulum links provide an interesting mechanism for confidential submissions.

An initiating participant can establish a link without revealing their identity to intermediate transport nodes.

They may also choose to authenticate within the encrypted link, revealing their identity to the destination.

This permits several reporting arrangements:

- Identified reports.
- Pseudonymous reports.
- Anonymous reports.
- Confidential witness statements.
- Private evidence submissions.

Anonymous reports may initiate investigation, but anonymity alone should never establish the truth of an allegation.

Sensitive evidence should be encrypted for its intended reviewers.

Do not expose confidential case material through public announces or unrestricted community feeds.

## 6. Portable Casebooks

### 6.1 Casebooks as Signed Records

Moderation cases should eventually be portable beyond their original server.

A casebook consists of individually attributable events linked into a verifiable history.

Conceptually:

- Case creation.
- Evidence submission.
- Reviewer observation.
- Participant response.
- Review assessment.
- Defensive decision.
- Revocation or reconsideration.
- Case closure.

Each event should identify its author and reference the preceding event or relevant case revision.

A hash-linked event structure makes unauthorized modification detectable.

It does not prove that the recorded observations are truthful.

### 6.2 Distributed Synchronization

Casebooks should not depend on every reviewer being online simultaneously.

Use LXMF for asynchronous delivery of case updates and administrative notices.

Use Reticulum Links and Resources when transferring larger evidence collections.

Use propagation infrastructure where appropriate to make administrative communication resilient to offline participants.

A delivery receipt establishes delivery, not agreement or approval.

### 6.3 Conflicting Histories

Disconnected communities and reviewers may produce different observations or decisions.

Do not automatically discard one history because another arrived later.

Preserve conflicting branches.

Reconciliation should produce a new, attributable event explaining how the histories were combined or why one authority's decision governs a particular resource.

Do not use wall-clock timestamps as the sole authority for resolving conflicts.

Reticulum networks are asynchronous and may experience clock differences and prolonged disconnection.

### 6.4 Evidence Preservation

Evidence should be handled according to its sensitivity and ownership.

Possible arrangements:

- Local-only evidence.
- Encrypted reviewer-only evidence.
- Community-visible summaries.
- Publicly verifiable evidence hashes.
- Participant-controlled retention.
- Explicitly published casebooks.

A content hash can establish that a later file matches an earlier commitment.

It cannot establish the truth of the file's contents.

Never assume that a portable casebook must contain every original private message or attachment.

## 7. Trust Constellations

### 7.1 No Universal Reputation

Do not create a universal reputation score.

An identity can be trusted for one purpose and distrusted for another.

Someone may be:

- A trusted transport operator.
- An unreliable community moderator.
- A valued contributor.
- An unknown private correspondent.
- A capable software maintainer.

These relationships are not contradictory.

Trust should be contextual.

### 7.2 Independent Trust Sources

Participants should be able to subscribe to independent sources of information.

Examples:

- Community-maintained security advisories.
- Transport-operator blackhole publications.
- Identity compromise notifications.
- Software vulnerability announcements.
- Community-specific membership notices.
- Personal trust lists.

Each source should have:

- A verifiable publisher identity.
- A declared purpose.
- A declared scope.
- Publication history.
- Revision information.
- An expiration or refresh policy where appropriate.

### 7.3 Trust Policies

Subscription should be a conscious decision.

A participant may choose to:

- Observe a source without taking action.
- Display its findings as contextual information.
- Use its findings for local filtering.
- Apply its findings to a particular community.
- Subscribe to its infrastructure blackhole list.

These are different trust relationships.

Do not silently turn an informational subscription into an enforcement mechanism.

### 7.4 Reputation as Claims

Instead of numerical reputation, consider typed, attributable claims.

Examples:

- Operates a reliable transport node.
- Maintains a useful propagation service.
- Has published reproducible security research.
- Has successfully maintained a community.
- Has had a credential compromised.
- Has received a community-specific exclusion.

Claims should retain provenance and scope.

Participants decide how much weight to assign them.

## 8. Defensive Exclusion

Exclusion is a legitimate defensive mechanism.

It should be scoped to the resources and authority involved.

### 8.1 Individual Exclusion

Individuals may block, mute, ignore, and filter other identities.

These actions should be immediate and independent of community administrators.

### 8.2 Community Exclusion

A community may withdraw access to its resources.

This may include:

- Guild membership.
- Channel access.
- Site editing.
- Voice participation.
- Community applets.
- Administrative delegation.
- Future protected communications.

A community exclusion does not constitute a universal network ban.

### 8.3 Cryptographic Renewal

When membership changes, communities may rotate their communication keys.

A proposed key-epoch mechanism:

- Establish the current authorized membership set.
- Create a new random epoch secret.
- Distribute that secret individually to remaining authorized identities.
- Publish the new epoch and its verifiable membership revision.
- Retire the previous epoch for future communications.
- Preserve historical material according to its existing ownership and retention rules.

For distribution, prefer individually encrypted delivery to authenticated single destinations, using Links or suitable LXMF delivery.

Do not assume a shared Reticulum Group destination provides forward secrecy. Group destinations use a shared symmetric key and have different security properties from single destinations.

Group communication and membership revocation therefore require deliberate application-level key management.

### 8.4 Key Drop Limitations

Key rotation cannot:

- Erase previously decrypted messages.
- Remove copies already retained by participants.
- Prevent someone from disclosing information they legitimately received.
- Guarantee that every offline participant immediately learns about a revocation.

Design for these realities.

The objective is to protect future communications, not pretend that information can be recalled.

## 9. Reticulum Infrastructure Defense

Community moderation and infrastructure moderation must remain separate.

Reticulum provides infrastructure operators with their own defensive mechanisms.

sHades should integrate with these mechanisms where appropriate rather than inventing competing network-level enforcement.

### 9.1 Blackhole Management

Reticulum's blackhole system can prevent a node from transporting traffic associated with specified transport identities.

This is appropriate for infrastructure-level concerns such as:

- Misbehaving transport nodes.
- Infrastructure abuse.
- Broken routing services.
- Persistent announce flooding.
- Unwanted transport-level traffic.

It is not an ordinary guild membership ban.

Never automatically translate a guild ban into a transport-level blackhole.

The identity types and consequences differ.

### 9.2 Federated Blackhole Publications

Reticulum supports publishing and subscribing to blackhole lists maintained by trusted transport identities.

sHades should provide a human-readable interface for infrastructure operators to:

- Inspect subscribed publishers.
- Review their identities.
- Inspect published entries.
- Understand their scope.
- View reasons and expiration information.
- Publish locally maintained infrastructure exclusions.
- Withdraw trust in a publisher.

Subscribing to a blackhole publisher is a consequential trust decision because its list can affect local transport behavior.

Make this explicit.

Do not conflate Reticulum's infrastructure blackhole database with sHades' application-level moderation advisories.

### 9.3 Cryptographic Stamps

Reticulum 1.6.2 supports active network stamp enforcement.

sHades should understand and expose the relevant resource economics.

Potential uses include:

- Adjustable destination announcement costs.
- Link-request costs on exposed community endpoints.
- Resource-specific application stamps.
- LXMF proof-of-work friction where appropriate.

Stamps should be used to price resource consumption, not assign moral worth or reputation.

Do not impose excessive costs on low-powered devices or slow radio networks without considering their consequences.

### 9.4 Adaptive Resource Protection

Where supported by the Reticulum APIs, community endpoints may adjust link-request costs during periods of unusual resource pressure.

Possible signals include:

- Concurrent session counts.
- Resource exhaustion.
- Excessive request volume.
- Large transfer demand.
- Persistent connection abuse.

Such changes should be observable and reversible.

Reticulum requires announce updates for changed destination signalling. Preserve sensible announce cadence rather than repeatedly announcing every transient fluctuation.

### 9.5 Interface and QoS Management

Transport operators should retain control over their own hardware and resources.

Use interface-level filtering, hop limits, announce controls, and QoS to manage operational constraints.

A radio operator should not have to carry unlimited high-bandwidth traffic simply because another participant considers unrestricted access philosophically desirable.

Infrastructure sovereignty includes the right to determine what resources an operator is willing to provide.

## 10. Administrative Console: An Observatory, Not a Police Station

The sHades administrative interface should evolve beyond a conventional list of members, bans, roles, and configuration toggles.

It should become an operational observatory.

Suggested sections:

### Community identity

- Charter and revision history.
- Guild identity.
- Destination information.
- Stewardship relationships.
- Resource ownership.

### Network

- Reticulum connectivity.
- Destination reachability.
- Active links.
- Propagation status.
- Interface information where available.
- Resource utilization.

### Stewardship

- Current stewards.
- Delegated authorities.
- Bot identities.
- Ownership relationships.
- Delegation history.
- Revocation status.

### Human review

- Open cases.
- Pending evidence.
- Reviewer assessments.
- Participant responses.
- Dissenting opinions.
- Decisions and defensive actions.

### Trust

- Subscribed sources.
- Published advisories.
- Local trust relationships.
- Source history.
- Infrastructure blackhole subscriptions.

### Cryptographic state

- Current key epoch.
- Previous epochs.
- Pending key distribution.
- Revocation events.
- Recovery status.

### Resource economics

- Storage consumption.
- Bandwidth consumption.
- Transfer activity.
- Stamp requirements.
- Resource budgets.
- Optional operational limits.

The interface should communicate the state of the community and its infrastructure, not merely provide buttons for controlling participants.

## 11. Moderation Interface and Human Experience

Human reviewers need context, not severity scores.

A review screen should make it easy to understand:

- Who made a claim.
- What actually happened.
- Which evidence supports it.
- What remains uncertain.
- What the affected participant says.
- What independent reviewers think.
- Which resources are involved.
- What consequences an intervention would have.

Avoid:

- Universal reputation rankings.
- Opaque automated trust scores.
- Automatic accusation-to-ban pipelines.
- Unexplained sanctions.
- Artificially escalating enforcement levels.
- Permanent punitive records without a legitimate purpose.

A human should be able to understand a case without becoming a cryptographic protocol expert.

Provide technical detail for those who want it without making ordinary review inaccessible.

## 12. Automation and AI-Assisted Review

Automation is welcome.

Artificial intelligence, bots, and analysis tools can assist human reviewers without becoming the authority over them.

Possible capabilities:

- Organizing evidence chronologically.
- Identifying duplicate reports.
- Comparing signed statements.
- Finding contradictions.
- Summarizing long case histories.
- Detecting technical anomalies.
- Identifying compromised or impersonated identities.
- Preparing case summaries.
- Suggesting relevant defensive mechanisms.

AI-generated interpretations must remain distinguishable from original evidence and human findings.

Never present an AI inference as a signed observation from a human witness.

Never let an automated reputation score silently determine a participant's status.

Authorized automation may execute delegated actions, but its actions should remain attributable to the authorizing identity.

## 13. Privacy and Data Ownership

Moderation must not become an excuse for unrestricted surveillance.

Preserve:

- Private direct messages.
- Participant-controlled local histories.
- Confidential reports.
- Restricted evidence access.
- Explicit evidence publication.
- Appropriate retention policies.
- Participant ownership of personal data.

A guild administrator should not automatically gain access to private client-to-client conversations.

A reviewer should only receive evidence that has been legitimately submitted or made available to them.

A casebook should not become an excuse to retain unrelated personal information indefinitely.

Prefer preserving the integrity of relevant evidence while minimizing unnecessary collection.

## 14. Development Roadmap

The following is a proposed architectural direction, not a description of existing functionality.

### Stage 1 — Foundations

- Distinguish Reticulum identities from destination identifiers.
- Document community charter structure.
- Establish resource ownership semantics.
- Define stewardship and delegation.
- Preserve existing ban, mute, and role functionality during migration.
- Introduce structured review records.

### Stage 2 — Human Review

- Case creation and evidence attachment.
- Independent reviewer assessments.
- Participant counterstatements.
- Signed review events.
- Dissent preservation.
- Review interface.

### Stage 3 — Distributed Administration

- Signed charter publication.
- Charter revision history.
- Stewardship declarations.
- Delegation certificates.
- Portable administrative records.
- Asynchronous review distribution over LXMF.

### Stage 4 — Trust Constellations

- Independent advisory sources.
- Source-specific trust subscriptions.
- Typed claims.
- Local policy evaluation.
- Human-readable provenance.

### Stage 5 — Cryptographic Defense

- Community key epochs.
- Membership change events.
- Distributed revocation.
- Key renewal and recovery.
- Infrastructure blackhole integration.

### Stage 6 — Resilient Community Operations

- Offline administrative workflows.
- Propagation-aware synchronization.
- Conflict-preserving review histories.
- Multi-steward recovery.
- Resource economics and adaptive operational controls.

Each stage should be independently useful.

Do not delay useful defensive mechanisms until the entire architecture has been implemented.

## 15. Non-Negotiable Architectural Rules

- No universal moderator.
- No universal reputation score.
- No universal blacklist.
- No automatic conversion of community bans into transport blackholes.
- No assumption that a bot deserves fewer capabilities than its owner.
- No assumption that a signed allegation is necessarily true.
- No silent replacement of human decisions with automated judgments.
- No centralized dependency for distributed community administration.
- No claim that key revocation erases historical knowledge.
- No assumption that disconnected participants share an immediately consistent state.
- No assumption that all communities must adopt the same governance model.
- No authority over resources that the delegating identity does not own or control.

## 16. Guiding Principle

A community is not a kingdom.

An administrator is not a sovereign.

A moderator is not a judge of universal truth.

A bot is not a second-class participant.

A network is not a prison.

sHades should give people the tools to establish relationships, maintain communities, protect their resources, and defend their independence.

Trust should be explicit.

Authority should be attributable.

Decisions should remain human.

Infrastructure should be resilient.

Exclusion should be scoped.

Disagreement should remain possible.

Build communities that can govern themselves without governing everyone else.

## 17. Coordinated Abuse and Deliberative Integrity

sHades is permissionless at the networking layer and voluntary at the community layer.

This openness must not be confused with an obligation to treat every identity, assertion, or interaction as independent evidence or administrative authority.

The system must account for coordinated manipulation while preserving the ability of legitimate newcomers to participate.

Three threats receive particular consideration:

- Sybil attacks.
- Sealioning and attention exhaustion.
- Brigading and coordinated governance manipulation.

These threats can occur independently or as parts of a coordinated operation.

### 17.1 Identity Is Not Personhood

A cryptographic identity proves control of a key, not the existence of a unique human.

Participants may legitimately operate multiple identities, services, destinations, and bots.

Do not attempt to enforce one identity per human through mandatory identification.

Instead, distinguish:

- Cryptographic identity.
- Identity continuity.
- Delegated authority.
- Contribution provenance.
- Independent corroboration.
- Human uniqueness, which cannot generally be established by the networking layer.

Multiple identities controlled by one participant do not automatically constitute multiple independent witnesses.

Multiple destinations associated with one identity do not constitute multiple independent participants.

### 17.2 Sybil Resistance

Sybil resistance should make manufactured influence expensive or detectable without making ordinary participation inaccessible.

Prefer:

- Cryptographic identity verification.
- Signed identity continuity records.
- Explicit delegation relationships.
- Reticulum destination stamps.
- Resource-specific proof of work.
- Provenance-aware evidence.
- Duplicate detection.
- Independent corroboration.
- Contextual trust relationships.

Do not use account age, popularity, message count, or identity count as universal measures of legitimacy.

New identities should retain the ability to participate, communicate, contribute evidence, and establish trust.

A newly observed identity has less available history, not less inherent worth.

### 17.3 Contribution Provenance

Every consequential contribution should retain its origin.

Where practical, record:

- Author identity.
- Signing identity.
- Delegating authority.
- Original source.
- Whether the contribution is firsthand or forwarded.
- Related evidence references.
- Whether it derives from an existing assertion.

Do not count repeated copies of the same assertion as independent corroboration.

Distinguish independent observations from independent interpretations of shared information.

Cryptographic signatures establish provenance and integrity, not factual accuracy.

### 17.4 Human Attention Is a Protected Resource

No participant owes another participant unlimited attention.

No reviewer is obligated to respond indefinitely to repeated demands.

Moderation systems should prevent repetitive interactions from consuming disproportionate administrative resources.

Prefer:

- Duplicate issue detection.
- Semantic grouping.
- Case consolidation.
- Asynchronous review.
- Explicit case status.
- Evidence-based reconsideration.
- Reviewer-controlled availability.
- Deferral of repetitive submissions.

New evidence must remain admissible even when a case is otherwise closed.

Disagreement alone does not create an obligation to reopen a case.

### 17.5 Bounded Deliberation

Review cases should have identifiable scopes and states.

Suggested states:

- Submitted.
- Gathering evidence.
- Awaiting participant response.
- Under review.
- Assessment published.
- Decision recorded.
- Deferred.
- Closed.
- Reopened on material new evidence.

Closing a case means the community has concluded its review process.

It does not mean the underlying subject is forbidden from discussion.

Preserve the original case history and all attributable responses.

### 17.6 Attention Accounting

Administrative attention is a finite resource.

Consider tracking:

- Number of distinct issues.
- Duplicate submissions.
- New evidence submissions.
- Reviewer workload.
- Repeated requests.
- Time spent awaiting responses.
- Case reopening frequency.

Use this information to organize and prioritize review work.

Do not turn attention accounting into a universal user reputation score.

Do not punish participants merely for submitting many legitimate reports.

### 17.7 Brigading Resistance

Incoming participation must not automatically confer administrative influence.

Distinguish public expression from consequential authority.

A participant may express an opinion without receiving authority to:

- Replace stewards.
- Alter the charter.
- Transfer community ownership.
- Revoke unrelated delegations.
- Control cryptographic community credentials.
- Overwrite existing review records.

These capabilities require explicit authorization under the current charter and ownership arrangements.

Membership count alone is not an administrative credential.

### 17.8 Coordinated Activity Detection

The system may identify suspicious patterns, including:

- Sudden identity creation and joining.
- Repeated identical submissions.
- Coordinated endorsements.
- Shared external referral patterns.
- Synchronized activity.
- Rapid administrative proposals.
- Repeated invitations.
- Unusual resource consumption.

Such patterns are indicators, not proof of malicious intent.

Legitimate community events, protests, campaigns, and coordinated participation can produce similar patterns.

Detection systems should provide evidence and context to human reviewers rather than automatically determining guilt.

### 17.9 Deliberation Membrane

Communities may establish a temporary protective mode when unusual coordinated activity threatens their administrative integrity.

Possible effects:

- Preserve existing stewardship and delegation arrangements.
- Require existing charter-defined authority for consequential changes.
- Consolidate duplicate submissions.
- Queue expensive resource operations.
- Apply temporary resource-specific stamp costs.
- Preserve incoming evidence.
- Maintain ordinary communication.
- Notify stewards and reviewers.

Protective mode must be:

- Explicitly activated.
- Attributable.
- Visible to affected participants.
- Scoped to the relevant resources.
- Reversible.
- Subject to review.

It must not become an indefinite emergency authority.

### 17.10 No Automatic Guilt by Association

Do not infer that an identity is malicious merely because it:

- Joined during a surge.
- Shares opinions with other participants.
- Belongs to an external community.
- Was invited by another identity.
- Participated in coordinated advocacy.
- Uses multiple identities.
- Is newly created.

Coordination is not inherently abuse.

The relevant question is whether the activity is manipulating evidence, exhausting resources, interfering with independently owned resources, or attempting to acquire authority without authorization.

### 17.11 Recovery and Appeal

Protective actions should be reversible wherever possible.

Provide mechanisms to:

- Correct identity attribution.
- Remove erroneous trust claims.
- Restore incorrectly excluded participants.
- Reconsider mistaken decisions.
- Revoke malicious delegations.
- Recover compromised community authority.
- Reconcile conflicting offline records.

A false positive should not become a permanent identity judgment.

### 17.12 Governing Principle

Open participation does not require indiscriminate influence.

Cryptographic identity does not establish human uniqueness.

Volume does not establish truth.

Repetition does not establish evidence.

Popularity does not establish authority.

Disagreement does not create an unlimited obligation to respond.

**Preserve participation. Protect attention. Verify provenance. Defend deliberation.**
