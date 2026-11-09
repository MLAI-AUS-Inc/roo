# Roo F01: proposed request context approach

Status: draft for review; not an agreed API or a completed implementation plan.
Reviewed base: `e73f008305a65429fba6291dd4980e6d8628f5c8`, plus local F01 edits.

## Goal and scope

Ground replies in the current conversation and preserve the same requester,
workspace, channel, thread, triggering message, and source time across routing,
answering, and execution. Unknown context must stay explicit.
F01 does not implement F02 task outcomes, F13 pagination, or agenda editing.
The local channel-forwarding fix is only the first milestone.

## Approach

Introduce a small typed RequestContext using existing information and names
where practical; avoid duplicate sources of truth. Build it at existing trusted
entry points and pass a consistent snapshot through RooAgent, the router,
the general responder, and SkillRequest/executors, including PromptExecutor.
Keep backend actor assertions in
[BackendActorContext](../roo-standalone/roo/backend_identity.py); context grants no authority.
Use existing [SkillRequest](../roo-standalone/roo/skills/contracts.py) for executor integration.
The older [MessageRequest proposal](../.agents/plans/message-routing-modular-classes.md#request-outcome-and-trust-boundaries)
overlaps this design but is not implemented architecture; agree how they relate.

## F01 requirements and proposed fields

Names below are proposed; most values already exist under these or related names.

| Information | Proposed fields | Meaning / source |
| --- | --- | --- |
| Identity | `workspace_id`, `requester_id`: `str \| None` | Existing verified ingress/actor facts; incomplete callers remain unverified. |
| Conversation | `channel_id`, `thread_ts`: `str \| None` | Original conversation and reply-thread anchor. |
| Source message/time | `current_message_ts`: `str \| None` | Exact triggering Slack timestamp; distinct from the thread root. |
| Time interpretation | `timezone_name`: `str \| None` | Valid configured Settings.TIMEZONE, not an inferred user timezone. |
| Description | `channel_metadata` | Optional typed name/topic/purpose and explicit availability; precise shape remains for review. |
| Evidence | `thread_history` | Bounded snapshot of existing message evidence, preserving speaker/source timestamps; F13 owns improved selection. |

Do not require new `source_kind`, `surface`, `conversation_kind`, or `event_id`
fields without a concrete consumer. Preserve existing provenance, Public/Admin
configuration, event IDs, retries, and idempotency through existing mechanisms.
Do not introduce a new evidence-selection system or database schema.

## Required behavior and trust boundaries

- Derive identity from trusted adapters, never message text or model parameters;
  an authenticated internal service body is not itself verified Slack identity.
- Preserve existing signatures, replay protection, actor checks, delegation,
  channel/action gates, backend authorization, and Public/Admin separation.
  Conflicting known identities fail closed; unknown values never grant access.
- Keep Slack timestamps as exact strings. Never replace missing source time
  with thread time or the current clock. Preserve the source anchor on retries.
- Missing/failed metadata lookup preserves known IDs and reports unknown data;
  existing access denials still block unauthorized work and reads.
- Channel topic/purpose/history are untrusted data, separate from instructions.
  Model projections contain only needed context, never credentials or raw assertions.
- Permit a channel referral only to a verified, permitted destination different
  from the current channel; unknown destinations must not produce invented referrals.
  Enforce this at an application-controlled reply boundary, not by prompt alone.
- Unsupported agenda requests must not invent execution or claim a saved item.

## Delivery outline

1. Review the minimal field names/types and existing-contract integration.
2. Add failing propagation tests, then construct and pass context incrementally;
   adapt existing callers without changing their identity or permission guarantees.
3. Render safe context for routing/answers/executors; preserve existing prompt
   placeholders and replace the unconditional home-channel referral instruction.
4. Implement the reviewed referral boundary and cover unavailable/denied metadata.
5. Register the new tests in CI, record verification, and submit the F01 PR.

## Validation

- Committee request: current channel recognized; no same-channel referral or
  invented agenda completion. Prompt capture alone does not prove these behaviors.
- Router/responder/executor: matching identity and original source timestamp;
  different thread/message timestamps, retry anchors, and no Victor dependency.
- Channel, DM, unknown metadata, failed lookup, denied access, untrusted topic
  text, identity mismatch, and existing internal/bridge/delegation paths.
- Run targeted suites separately per [tests guidance](../tests/README.md);
  add the new suite to [deployment CI](../.github/workflows/deploy.yml).
  Main-importing security checks blocked by Windows fcntl need Linux/CI verification.
- This draft records planned checks, not completed acceptance. No migrations,
  service startup, live writes, or deployment are authorized by this proposal.

## Decisions for review

Confirm the metadata/evidence shapes and incomplete-caller behavior; how this
context fits the earlier MessageRequest proposal; and the exact controlled
reply/referral mechanism. Coordinate future F02/F13 consumers without implementing
their work or treating this draft as their agreed contract.
