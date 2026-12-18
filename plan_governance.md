# sHades Governance Build Plan

**Purpose.** SECURITY.md and MODERATION.md state mechanisms the code does
not yet have. This plan turns them into code, systematically: one
primitive at a time, each milestone landing with a battery, a version
bump and green CI. A property is only claimed when a receipt exists.

**Ground rules (from the documents, and from AGENTS.md).**

- Trust is explicit and scoped; there is no universal moderator,
  reputation score, or blacklist (MODERATION.md §15).
- Identity is not personhood: attribution follows the identified link's
  viewer, never a payload-supplied identity (SECURITY.md §6).
- Automation is attributed and bounded; human decisions are never
  silently replaced (SECURITY.md §16 Automation, MODERATION.md §12).
- Every record that matters is portable and tamper-evident: a hash
  chain now (M1), signatures and key transitions later (M5).
- No unbounded buffers on network paths; every new API is rate-gated
  and size-bounded.
- Where a property is not implemented, say so (SECURITY.md §16).

## Milestones

| # | Milestone | Documents | Status |
|---|---|---|---|
| M1 | Signed portable records + review records | MODERATION.md §5.1-5.5, Stage 1-2 | **landed** (v0.36.65) |
| M2 | Portable casebooks (export/import, conflict resolution) | MODERATION.md §6 | **landed** (v0.36.66) |
| M3 | Community charter (structure, publication, revision history) | MODERATION.md §3, Stage 3 | **landed** (v0.36.67) |
| M4 | Stewardship declarations + delegation certificates | MODERATION.md §4.1-4.4, Stage 3 | **landed** (v0.36.68) |
| M5 | Key lifecycle: rotation, revocation, community-key separation | SECURITY.md §13, Stage 5 | **landed** (v0.36.69) |
| M6 | Resource-cost budgets (Sybil resistance by cost, not by gate) | SECURITY.md §7.3, §8 | **landed** (v0.36.70) |
| M7 | Trust constellations (independent sources, trust policies) | MODERATION.md §7, Stage 4 | **landed** (v0.36.71) |
| M8 | Defensive exclusion (application vs. transport) | MODERATION.md §8-9, SECURITY.md §11 | **landed** (v0.36.72) |
| M9 | Review interface (client UI) + moderation interface | MODERATION.md §11, Stage 2 | **landed** (v0.36.73) |
| M10 | Administrative observatory (console) | MODERATION.md §10 | **landed** (v0.36.74) |
| M11 | Attributed automation in the review flow | MODERATION.md §12, §4.4 | **landed** (v0.36.75) |

The ordering is deliberate: **primitives before products**. M1's
hash-chained record is the substrate for M2 (casebooks), M3 (charter
revisions), M4 (delegation certificates) and M7 (trust claims); M5's
key lifecycle is what lets those records be *signed* rather than merely
tamper-evident.

### M1 — Signed portable records + review records (landed, v0.36.65)

**What.** A review case is a private record whose history is a hash
chain, not a chat message. Cases carry evidence (each with its own
digest), independent assessments, participant counterstatements, and
preserve dissent: a revised assessment replaces the current projection
but leaves the earlier event in the chain.

**Code surface.** `store.py`: `review_cases`, `review_events`,
`review_evidence`, `review_assessments`, `review_statements` +
`review_event_hash`, `review_case_create`, `review_case_append_event`,
`review_case_verify`, and the projections. `sHades.py`: six endpoints
(`/api/v1/review/case/create|get|list|close`,
`/api/v1/review/evidence/add`, `/api/v1/review/assessment/add`,
`/api/v1/review/statement/add`).

**Acceptance (receipt: `tests/test_review_records.py`, 44/0).** A case
opens with a chain event and the chain verifies; a stranger cannot read
a case while the opener, the subject, an assessor and the moderators
can (§5.5 confidentiality); evidence attaches with a digest;
assessments are moderator-only with a bounded verdict set; two
reviewers' positions coexist and a revision keeps both events; the
subject can answer and each statement is attributed to its author;
closing is moderator-only, needs a valid outcome, freezes the record
and keeps it readable; a rewritten event breaks the chain and the break
is located; title/summary/body sizes, the subject hash format and the
case-opening rate limit all bite; every privileged action is audited.

**Not yet.** Signatures (M5), casebook export/import (M2), the client
interface (M9), reviewer delegation beyond moderators (M4).

### M2 — Portable casebooks (landed, v0.36.66)

**What.** A casebook is the portable form of a review record: the case's
fields plus its chain VERBATIM, so the receiving hub stores the
publisher's digests, not its own, and the record stays verifiable
against the publisher's chain (MODERATION.md §6.1-6.2). A chain that
diverges from the local one is reported as a CONFLICT with both heads
named and the divergence point — it is never merged silently (§6.3).

**Code surface.** `store.py`: `review_case_import` (create / extend /
duplicate / ahead / conflict), the `source_community`, `publisher` and
`imported_at` columns on `review_cases` (additive migration for hubs
that already ran M1). `sHades.py`: `/api/v1/review/casebook/export` and
`/api/v1/review/casebook/import`; the case list now carries each
record's head.

**Acceptance (receipt: `tests/test_casebooks.py`, 37/0).** A party
exports and a stranger cannot; the document declares its format and
carries the chain, the head and its publisher; export -> delete ->
import -> export round-trips with the same events and the same head,
and the imported chain verifies; a tampered document and a head that
does not match the chain are refused; re-importing is idempotent,
importing a prefix then the full record EXTENDS the chain, and a
shorter record into a longer one reports "ahead"; a divergent chain is
a 409 naming both heads and the divergence point, with the local record
untouched; the format, event-count, size, sequence and rate bounds hold;
an anonymous import is refused while an identified stranger may bring a
record in — but cannot read it; the imported record keeps its publisher
and source community; every import and every conflict is audited.

**Not yet.** Signatures on the document (M5); a casebook's *publication*
over the network (that is the distribution layer, not the record);
conflict resolution beyond reporting the divergence.

### M3 — Community charter (landed, v0.36.67)

**What.** The charter is the community's published governance document: a
chain of versions (each with its own digest) plus the explicit set of
members who accepted each version (MODERATION.md §3.2). Publishing it
confers NOTHING — the text is a document; only a code path grants a
capability (MODERATION.md §15: participation is not authority).

**Code surface.** `store.py`: `charters`, `charter_versions`,
`charter_accepts`; `charter_publish`, `charter_append_version`,
`charter_accept`, `charter_accepts`, `charter_verify`. The chain
primitive is now shared: `record_event_hash` + `chain_verify` (with an
explicit position key: "seq" for review events, "version" for charter
versions). `sHades.py`: `/api/v1/charter/publish|amend|accept|get|list`.

**Acceptance (receipt: `tests/test_charter.py`, 34/0).** An admin
publishes version 0 with a head and the chain verifies; an amendment
appends version 1 and the chain still verifies; the superseded version
stays retrievable; the accepted-by set is explicit, one row per member
per version, and accepting again is idempotent; publishing and amending
need ADMIN while acceptance is open to members; **a charter grants no
authority** — after an amendment claiming that everyone may moderate, a
plain member still cannot close a review case or use a moderator
endpoint; a rewritten version breaks the chain and the break is located;
the title/text bounds and the rate limits hold; publication, amendment
and acceptance are audited.

**Not yet.** Signatures on a published version (M5); delegated
stewardship (M4); any enforcement path that reads charter text — none
is planned without an explicit code path.

### M4 — Stewardship declarations + delegation certificates (landed, v0.36.68)

**What.** A delegation certificate is explicit: the delegator, the
delegate, the scope (a channel, or "*"), the permission bits and an
expiry. Three rules are enforced in the CODE, not by convention
(MODERATION.md §4.3, §15):
  - a certificate can never grant a bit the delegator does not hold;
  - it stops conferring the moment it is revoked, lapses, **or the
    delegator loses the underlying authority** — all three checked at
    USE time, not only at issue time;
  - a delegate cannot re-delegate what they were given (the delegator's
    authority is read from roles only, so delegation chains cannot
    form).
Stewardship is declared, not assumed (§4.1): a declaration is visible
and can be withdrawn by the steward or an admin — and it grants nothing.

**Code surface.** `store.py`: `delegations`, `delegation_events`,
`stewardships` + issue/revoke/active/find/list/verify and the
stewardship functions. `sHades.py`: `has_delegated_perm` — consulted by
`has_perm` and by `is_moderator`, so every existing capability check
honours a live certificate automatically; `/api/v1/delegation/issue|
revoke|list` and `/api/v1/stewardship/declare|revoke|list`.

**Acceptance (receipt: `tests/test_delegation.py`, 36/0).** A member
cannot delegate what they do not hold; the certificate grants the
delegate the real capability (a moderator endpoint succeeds with it,
and fails without it); the delegate sees the certificate; revocation
stops the capability IMMEDIATELY (the same action is refused the next
call); a lapsed certificate confers nothing (expiry checked at use
time); a delegator who loses the authority stops conferring it; a
delegate cannot re-delegate; only the delegator, an admin, or the
delegate (renouncing) may revoke; the certificate's chain verifies and a
rewritten event breaks it; the expiry and anonymity bounds hold; every
act is audited; a stewardship declaration is visible, grants nothing,
and can be withdrawn by its steward.

**Not yet.** Signatures on a certificate (M5); channel-scoped
delegations are issued and checked, but the moderator verbs remain
community-wide, so a channel-scoped certificate is currently only
meaningful for channel-scoped capabilities (message management, site
edit).

### M5 — Key lifecycle: rotation, revocation, community-key separation (landed, v0.36.69)

**What.** The community has its own signing key (Ed25519), created at
boot and separate from every participant's identity key. It signs the
community's records — charter versions, casebooks — and its own
lifecycle: every generation, retirement, activation and revocation is a
**signed transition event** in one chain (SECURITY.md §13).
  - rotation: the OLD key signs the retirement and the activation of the
    new key, so the chain proves the succession; the old key's public
    key is kept, so what it signed stays verifiable (historical
    verification is preserved where possible);
  - revocation is a signed transition event; the ACTIVE key cannot be
    revoked in place (rotate first);
  - a casebook carries the community signature, and an import verifies
    it — a tampered document is refused, and so is one signed by a key
    this community knows to be revoked.

**Code surface.** `governance_keys.py` (new): Ed25519 keygen/sign/verify
and `canonical_event_bytes` — the ONE serialization the chain digest and
the signature both cover, so a signature can never be detached from the
event it belongs to. `store.py`: `community_keys`, `key_transitions` +
the lifecycle functions and `key_transition_verify` (digests AND
signatures); `charter_versions` gained `signature`/`signer_key`.
`sHades.py`: `/api/v1/governance/key/status|rotate|revoke`, the boot-time
genesis, and signing wired into the charter publish/amend and the
casebook export/import.

**Acceptance (receipt: `tests/test_key_lifecycle.py`, 35/0).** The
community has an active key and a verifying, signed transition chain;
the private half lives in the guild's storage with 0600; the key is not
any participant's identity hash and rotating it changes no member's
hash; the old key signs its own retirement and the chain proves the
succession; after a rotation the new key signs new publications; the
retired key's public key is retained; the active key cannot be revoked
in place; revocation is a signed event; a tampered signed casebook is
refused at import, as is one signed by a revoked key; a rewritten
transition breaks the chain and the break is located; only an admin
rotates or revokes; the acts are audited.

**Not yet.** The hub's own RNS identity is NOT rotated by this (that
changes the guild's network addresses and is a separate, disruptive
operation); delegation certificates carry the community's chain but are
not themselves signed yet — they are attributable to the delegator's
identity hash, which the hub records.

### M6 — Resource-cost budgets (landed, v0.36.70)

**What.** Sybil resistance by COST, not by gate (SECURITY.md §7.3, §8).
Each identity holds a token bucket per operation class: the bucket
holds at most `capacity` tokens and refills at `refill_per_s` tokens
per second, so a legitimate newcomer is never blocked by someone else's
burst, and an expensive operation costs proportionally more (a large
casebook or a large upload costs more than a small one). The buckets
are persisted, so a restart does not hand everyone a fresh allowance.

**The budget REPLACES the flat rate gate on the operations it covers**
— a window gate in front of a budget would mean the budget never
binds, which is the opposite of "cost, not gate". The uncovered
operations keep their existing rate gates. The charge happens AFTER the
request is validated: a malformed request costs the identity nothing.

**Code surface.** `store.py`: `budget_buckets` + `budget_spend` (a token
bucket with an injectable clock), `budget_state`, `budget_list`,
`budget_reset`. `sHades.py`: the `BUDGETS` policy (bucket → capacity and
refill), `_budget_spend` (the refusal carries a NAMED reason and a
retry-after), `/api/v1/governance/budget` (the identity's own buckets;
an admin may refill another's), and the charges: review case creation
(1), casebook import (1 + events/16), blob upload chunk (1 + 64 KiB
chunks), delegation issue (2).

**Acceptance (receipt: `tests/test_budgets.py`, 23/0).** Every budget is
funded (capacity and refill above zero) and bounded (under the cap) —
no operation is gated by an unfunded global allowlist; a budgeted
operation spends from the identity's bucket and the identity can see
what is left; exhaustion is refused with the bucket named and a
retry-after; the bucket replenishes over time (the clock is injected,
so the bench does not sleep); one identity's burst never starves
another; the cost is proportional to the resource; an admin can refill
an identity's bucket and a member cannot; the buckets are persisted.

**Not yet.** The LLM turn path is not charged (it is served over the
site's HTTP lane rather than the RNS JSON API, so it needs its own
budget hook); the invite bucket is declared but the invite endpoint has
not been charged yet.

### M7 — Trust constellations (landed, v0.36.71)

**What.** Trust is a set of CLAIMS, each from a named source, each
verifiable — never a universal score (MODERATION.md §7.1, §7.4). A
claim grants NOTHING by itself: the community's POLICY decides what a
claim of a given kind means, which sources it accepts, and what it
grants (the existing permission bits), within a scope. Withdrawal is a
fact in the claim's own history, not a deletion — and it stops counting
at once.

**Code surface.** `store.py`: `trust_claims`, `trust_events`,
`trust_policies`, `trust_policy_versions` + the claim/policy lifecycle
and verification functions. `sHades.py`: `has_trust_perm` — consulted by
`has_perm`, so a policy-recognized claim confers exactly what the
policy says and nothing more; `/api/v1/trust/claim|withdraw|claims` and
`/api/v1/trust/policy|policy/set`.

**Acceptance (receipt: `tests/test_trust.py`, 35/0).** A claim names its
source, carries the community's signature, and its chain verifies; a
claim alone grants no capability; the policy decides — an unrecognized
claim kind does nothing, a claim from an unaccepted source does not
count, and a recognized claim from an accepted source grants exactly
the policy's bits and nothing beyond them; withdrawal stops the claim
counting at once and is recorded in its history; the schema has no
score column and nothing sums the claims into a number; a claim's
statement is private to its source, its subject and admins while other
members see only the kind and source; a rewritten claim event breaks
its chain; only an admin publishes the policy; the acts are audited.

**Not yet.** Claims from ANOTHER community are recorded with their
source named, but there is no import path for a foreign signed claim
document yet (the casebook's signed-import pattern is the template);
the trust policy is a single document per community, not a
constellation of policies.

### M8 — Defensive exclusion (landed, v0.36.72)

**What.** APPLICATION exclusion (the community's decision about a
participant's participation here) and TRANSPORT exclusion (this
operator's decision about traffic at its own infrastructure) are
different things, and the hub never converts one into the other
(MODERATION.md §8.1-8.4, §15). A transport exclusion here is an
**operator statement**: it says what this operator does, it is labelled
as one everywhere it is returned (`kind:
operator.transport_exclusion`, `community_decision: false`), and it
never springs from a ban. The cryptographic alternative is named
alongside it — rotating the community key excludes nobody.

**Code surface.** `store.py`: `transport_exclusions` +
`transport_exclusion_events` — SEPARATE tables from `banned`/`muted`
on purpose — with the issue/revoke/verify/list functions.
`sHades.py`: `/api/v1/exclusion/transport` (issue),
`/api/v1/exclusion/transport/revoke`, `/api/v1/exclusion/transport/list`
and `/api/v1/exclusion/boundary` — the hub's own statement of the
boundary, the two counts side by side, and the renewal alternative.

**Acceptance (receipt: `tests/test_exclusion.py`, 30/0).** The boundary
endpoint names both kinds and states that a ban never becomes a
blackhole; **a community ban creates NO transport exclusion and leaves
the transport exclusion list unchanged** (the boundary holds in the
data, not only in prose); the two counts are tracked separately; a
transport exclusion is labelled an operator statement everywhere, names
its issuer, is scoped to a peer and a scope, is signed, and its chain
verifies; the exclusion carries the renewal alternative; the source, the
subject-equivalent and an admin may revoke it, the revocation is in its
history, and the history still verifies; a rewritten exclusion event
breaks its chain; only an admin issues or revokes; the acts are
audited.

**Not yet.** Publishing an operator's transport exclusions to other
communities (the federated blackhole publication of MODERATION.md §9.2)
has no export path yet — the signed-document pattern of M2/M5 is the
template; the operator's actual transport-level blackholing lives in
the RNS/Reticulum node's own configuration, which this hub does not
manage and must not pretend to.

### M9 — Review interface (client UI) (landed, v0.36.73)

**What.** The client surface for the review records: the cases this
viewer may read, the case itself (evidence, assessments, statements,
the chain's verdict), and the actions they may take. Two laws:
  - the client NEVER shows a case the hub did not hand it — the hub
    decides who may read what, and a refused case is not displayed;
  - the panel is a PROJECTION of the record, not a second copy of the
    truth: every action re-reads the case from the hub, and the panel
    renders what came back.

**Code surface.** `guild_api.py`: the review methods (list, get,
create, evidence, assessment, statement, close, casebook export/import).
`app_governance.py` (new): `GovernancePanelMixin` — the state, the
actions, and the panel (case list + detail + actions). Kivy stays
optional: the module imports cleanly without it (the client's import
law) and the panel is built only when a display exists.
`kivy_client.py`: the mixin is wired into the app (init + teardown).

**Acceptance (receipt: `tests/test_governance_panel.py`, 24/0).** The
client holds exactly the hub's case list and empties when the hub's
list does; a refused case is not displayed and the refusal is shown to
the user; every action (evidence, assessment, statement, close) re-reads
the case from the hub afterwards; an unknown verdict or outcome never
reaches the hub; with no case open the actions refuse locally and
nothing is sent; the module imports without a display; the panel builds
under a display, renders the hub's cases and the open case, and shows
no case after a refusal; teardown drops the cached record.

**Not yet.** The panel is not yet mounted in the client's channel view
(it is built and driven by the app's own UI); the moderation interface
of MODERATION.md §11 (the operator's view) belongs to M10.

### M10 — Administrative observatory (landed, v0.36.74)

**What.** The console OBSERVES (MODERATION.md §10) and acts as a police
station for nobody: the seven sections of §10 — community identity,
network, stewardship, human review, trust, cryptographic state,
resource economics — plus the logs. It is **read-only by default**: it
observes the state, it does not create it, and the chain verdicts
travel with it, so a broken chain is reported as broken rather than
smoothed over. It exposes **no capability the reader does not already
hold**: the full audit log is admin-only, the moderation log is public
(as it already was), and the budget shown is the reader's own.

**Code surface.** `sHades.py`: `/api/v1/governance/observatory`.
`guild_api.py`: `governance_observatory()`.

**Acceptance (receipt: `tests/test_observatory.py`, 24/0).** Every
section is present; the community identity names the guild; the
cryptographic state names the community key and the chain verdicts
travel with the observation; **calling it changed no row in the guild's
database and wrote no audit row** — the read-only law, proven by a
row-count diff over every table; a member sees no audit log and no
other identity's budget, while an admin sees the audit log; an
anonymous observer is refused; a broken chain is reported as broken.

**Not yet.** The observatory has no client panel yet (M9's panel is
built and driven by the app's own UI; the observatory's rendering
belongs with it); the console has no write actions at all, so the
"every write it performs is audited" clause is currently satisfied
vacuously — any future action must carry that law explicitly.

### M11 — Attributed automation in the review flow (landed, v0.36.75)

**What.** Automation may ASSIST a review; it never decides one. The
mechanism is the hub's own signed grant: a request that presents a
grant IS an automation's action, it may contribute a SUGGESTION, and
every place a HUMAN decision is recorded refuses it — opening a case,
setting a verdict, closing a case. A suggestion names both the
automation and the grant it acted under, and it lives in its own table
(`review_suggestions`) — never in the assessments table — so it can
never be mistaken for a verdict; the human's assessment is stored
separately, with the human as its reviewer.

**Code surface.** `applet_grants.py`: the `review_suggest` capability
(the registry refuses any unregistered capability). `store.py`:
`review_suggestions` + `review_suggestion_events` + `automation_actions`
(the attribution log). `sHades.py`: `_automation_grant` (verifies the
grant against the hub's signing key, bound to a page and a viewer),
`_refuse_automation` (the human-decision gate),
`/api/v1/review/suggestion/add`; the case view now lists
`suggestions` separately from `assessments`.

**Acceptance (receipt: `tests/test_automation.py`, 17/0).** A suggestion
without a grant is refused, a forged grant is refused, and a grant
issued to another viewer is refused; under a valid grant an automation
contributes a suggestion that names its automation, names the grant it
acted under, and carries no verdict; the automated action is recorded
in the attribution log with its grant; **an automation cannot set a
verdict, close a case, or open a case** — each refused with
`automation: true`; the human's assessment and the automation's
suggestion are stored apart; the suggestion is audited.

**Not yet.** The applet-side SDK does not yet offer a suggestion call,
so an automation reaches the endpoint by hand; the attribution log is
per-target rather than per-case-view (the observatory does not yet
show it); a suggestion cannot be withdrawn by the automation that made
it.

## The UI layer (M12 — the governance console)

The machinery existed in the hub and was unreachable from the app. The
console is ONE sheet with ONE rail and NINE sections: cases, charter,
delegation, keys, budget, trust, exclusion, observatory, automation —
every governance surface M1-M11 exposes.

**Code surface.** `guild_api.py`: the client methods for every
governance endpoint. `app_governance.py`: `GovernanceConsoleMixin` —
the section specs (how each section is fetched, what its input line
does), the fetch/render loop, and the sheet (a horizontal rail so nine
sections fit a phone, a scrolling body, and one input line whose
meaning follows the section). `app_menus.py`: the `/governance` verb, so
the console is listed in the slash palette. `kv_md.kv`: a `Governance`
strip in the channel drawer — a fixed-height row in a vertical stack,
so it adds no width pressure on a phone.

**The laws it keeps.** The console renders what the hub answered and
nothing else; a REFUSED call shows the refusal, never an empty list
that reads like "there is nothing here"; an action re-reads its section
afterwards; an impossible input is refused LOCALLY and never reaches
the hub; Kivy stays optional (the module imports without a display and
the sheet is built only when one exists); the fetches run off the UI
thread and render through the Clock.

**Receipt (tests/test_governance_ui.py, 31/0).** All nine sections
render rows from the hub's answer; the cases, keys, observatory and
exclusion sections show what the hub actually said; a refused fetch is
reported as an error and renders no rows; an unreachable hub is
reported, not swallowed; rotating the key calls the hub and re-reads
the section; four malformed inputs are refused locally with nothing
sent; two well-formed inputs reach the hub; the slash palette lists
the verb, the verb opens the console, the drawer carries the button
and the button is wired; the sheet opens under a display and its rail
carries a button per section.

**Not yet.** The console reads and writes through the JSON API only —
there is no hub-side micron page for the observatory, so the console is
the client surface; the casebook export/import is reachable from the
client API but has no console button; an applet cannot yet obtain the
grant it needs to contribute a suggestion from inside a page.

## Deployment (the VPS guild hub)

The M1-M11 stack is DEPLOYED on the guild hub (root@199.231.189.136,
/root/sHades) and verified over the wire, not merely over the API
surface.

**Receipt (2026-12-17, v0.36.75, commit f73d661).** The pre-flight ran
the new boot path (`store.open_db` — the SCHEMA script plus the
additive migrations) against a COPY of the production database and
created all 21 governance tables: MIGRATION OK. The deploy then backed
the tree up (`/root/sHades.bak.<ts>`) and the storage up
(`/root/tmp/sHades-storage.bak.<ts>`), fast-forwarded to the release
commit and restarted the unit. Verification, all four:
`systemctl is-active` = active; port 29221 listening; LIVE announce
lines in the journal (the guild announces every 10 s — a silent
journal would have meant buffering, not a live process); and the live
database holding 53 tables of which 23 are governance tables.

**Over the wire.** An RNS probe against the RUNNING hub (the node
destination, identified on the link the way the client identifies
itself) answered on `/api/v1/governance/observatory` (`read_only:
true`, the community's own node and delivery hashes),
`/api/v1/governance/budget`, `/api/v1/trust/policy`,
`/api/v1/exclusion/boundary` and `/api/v1/review/case/list`.

**What the deployment did NOT do.** It created no governance DATA: the
trust policy has zero versions, there are no cases, no claims and no
delegations. The hub now serves the machinery; the community has not
yet used it.

## Change discipline

Each milestone lands as: code + battery + version bump (the
`SERVER_VERSION`/`APP_VERSION`/`buildozer.spec` trio) + a green CI run
on `main` + a receipt in this plan. The two documents get their status
markers as each milestone lands, so no section implies a guarantee the
code does not make (SECURITY.md §16).
