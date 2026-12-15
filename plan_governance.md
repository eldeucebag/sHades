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
| M2 | Portable casebooks (export/import, conflict resolution) | MODERATION.md §6 | planned |
| M3 | Community charter (structure, publication, revision history) | MODERATION.md §3, Stage 3 | planned |
| M4 | Stewardship declarations + delegation certificates | MODERATION.md §4.1-4.4, Stage 3 | planned |
| M5 | Key lifecycle: rotation, revocation, community-key separation | SECURITY.md §13, Stage 5 | planned |
| M6 | Resource-cost budgets (Sybil resistance by cost, not by gate) | SECURITY.md §7.3, §8 | planned |
| M7 | Trust constellations (independent sources, trust policies) | MODERATION.md §7, Stage 4 | planned |
| M8 | Defensive exclusion (application vs. transport) | MODERATION.md §8-9, SECURITY.md §11 | planned |
| M9 | Review interface (client UI) + moderation interface | MODERATION.md §11, Stage 2 | planned |
| M10 | Administrative observatory (console) | MODERATION.md §10 | planned |
| M11 | Attributed automation in the review flow | MODERATION.md §12, §4.4 | planned |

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

### M2 — Portable casebooks (planned)

Casebooks are signed records that travel between communities
(MODERATION.md §6): export a case's chain as a portable document,
import it into another hub, and reconcile conflicting histories
explicitly rather than silently. Depends on M1 (the chain) and M5
(signing). Acceptance: a casebook export/import round-trips byte-for-byte;
a conflicting import is reported as a conflict with both heads named;
import is rate-gated and bounded; an imported casebook is attributable
to its publisher.

### M3 — Community charter (planned)

A charter is the community's published governance document: a versioned
record of rules, amendments and the hashes of the members who accepted
each version (MODERATION.md §3). Depends on M1 (versioned chain) and M5
(signed publication). Acceptance: a charter version is published with a
head hash; amendments append to the chain; the accepted-by set is
explicit; a superseded version stays retrievable; no automatic
enforcement of charter text without a code path.

### M4 — Stewardship declarations + delegation certificates (planned)

Stewardship is declared, not assumed; delegation is an explicit,
revocable certificate naming the delegator, the delegate, the scope and
the expiry (MODERATION.md §4.1, §4.3). Depends on M1 and M5.
Acceptance: a delegation can be issued, is visible to the delegate, can
be revoked, and stops conferring the capability immediately; a
certificate cannot exceed the delegator's own authority (MODERATION.md
§15); bots hold the same capability model as their owner (§4.4).

### M5 — Key lifecycle: rotation, revocation, community-key separation (planned)

SECURITY.md §13 asks for rotation, revocation and the separation of
community keys from individual identity keys. The repo has
`recovery.py` (a portable passphrase-encrypted identity kit) but no
rotation or revocation. Acceptance: a community's shared material can be
rotated and the old material stops being accepted for new membership;
an individual's compromise does not affect unrelated communities;
revocation is recorded as a transition event; historical verification is
preserved where possible.

### M6 — Resource-cost budgets (planned)

Sybil resistance by cost rather than by gate (SECURITY.md §7.3, §8):
expensive operations (destination creation, large uploads, review-case
creation, relay publication) consume a per-identity budget that
replenishes over time, so a legitimate newcomer is not blocked by a
single actor's burst. Acceptance: budgets are per identity and
replenishing; exceeding one is refused with a named reason and a
retry-after; the cost of an operation is proportional to the resource
it consumes; no operation is gated by an unfunded global allowlist.

### M7 — Trust constellations (planned)

Independent advisory sources, explicit trust policies, and reputation
as *claims* rather than a universal score (MODERATION.md §7). Depends
on M1, M3, M5. Acceptance: a trust claim names its source and is
verifiable against that source; the community's policy decides what to
do with a claim; no global reputation number exists anywhere in the
code; withdrawing trust is possible and is recorded.

### M8 — Defensive exclusion (planned)

Application-level exclusion (a ban) and transport-level exclusion (an
operator blackholing a peer) are different things and must never be
converted into each other automatically (MODERATION.md §8.1-8.4, §9,
§15). The repo currently has application-level bans only.
Acceptance: a community ban never changes transport state; a peer's
own transport decisions are never published as community decisions;
exclusion is scoped, revocable, and attributable; key rotation (M5) is
offered as the cryptographic alternative to exclusion.

### M9 — Review interface (client UI) (planned)

The client surface for M1-M3: a case list, the case view (evidence,
assessments, statements, chain), and the actions. Acceptance: the
client never shows a case the viewer may not read; the UI is a
projection of the record, not a second copy of the truth; the client
CI import law holds (optional imports stay optional).

### M10 — Administrative observatory (planned)

A console that observes: membership, roles, audit and moderation logs,
resource budgets, chain heads — and does not act as a police station
(MODERATION.md §10). Acceptance: read-only by default; every write it
performs is audited and attributable; it exposes no capability the
operator does not already hold.

### M11 — Attributed automation in the review flow (planned)

Automation may assist a review — triage, similarity detection, record
summarisation — but its output is an *input to a human*, never a
verdict (MODERATION.md §12, §4.4; SECURITY.md §16 Automation).
Acceptance: every automated contribution names its automation and the
grant it acted under; automated output cannot close a case or set a
verdict; the human's assessment is stored separately from the
automation's suggestion.

## Change discipline

Each milestone lands as: code + battery + version bump (the
`SERVER_VERSION`/`APP_VERSION`/`buildozer.spec` trio) + a green CI run
on `main` + a receipt in this plan. The two documents get their status
markers as each milestone lands, so no section implies a guarantee the
code does not make (SECURITY.md §16).
