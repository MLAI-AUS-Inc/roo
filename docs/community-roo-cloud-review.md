# Community Roo · cloud build review

This is a historical review of the original cloud prototype. See the
[subsequent implementation](community-conversations.md) for current
conversation handling and deployment boundaries.

13 December 2026 · Text only · [Plan and replay instructions](../plans/2026-12-13-text-first-community-roo.md)

**Keep unsolicited messages and scheduled delivery off.** The draft policy is worth testing further. The initial cloud replay was too easy to pass. Each scene reset the room, the judge always accepted an eligible line and the test for withdrawn access never tried the old grant again. These omissions mattered even with perfect model output.

## What was verified

Both runs of the cloud task completed. The second added an optional chat model. The task used a subset of Roo at `ce31fc3`. After the archive download failed, the recorded file edits were reconstructed against that subset. The before and after trees matched the cloud verification record exactly.

| Build | Git tree |
| --- | --- |
| Expanded source subset | `87a45f82d463959d7bde85c4e7aee9361728cc87` |
| Combined cloud build including the Astra trial | `c9bacd2ad912c0eca6d4a28b01ef4141d321f62b` |

All 35 cloud tests passed locally before any corrections. The following failures were then reproduced on that code. Severity describes the impact if connected to real users. There is no evidence of an actual member disclosure or incorrect live post.

## Findings and fixes

| Priority | Failure on the cloud build | What now prevents it |
| --- | --- | --- |
| High | Approve an answer in one room, then present that decision alongside two identical snapshots of another room. The second room accepted it without its own approval. | The draft is bound to the event, author, scope, thread, revision, text, recent context and evidence. Both checks require verified, complete history. [Replay protection tests](../tests/community/test_review.py) |
| High | Read a pending deadline after a verified opt-out, then reuse the previous credentials. The earlier draft became visible again. | A verified denial for the exact subscription clears the draft and permanently stops that grant. Missing authority or a different caller cannot cancel someone else's watch. [Revocation tests](../tests/community/test_watch.py) |
| High | Present conflicting revision 3 reports, or see revision 3 during inbox refresh. Reopen using fresh revision 2. The superseded draft reappeared. | New trusted evidence invalidates older state during observation, review and acknowledgement. A conflict, malformed date or closed registration blocks the revision until a newer repair. [Watch state machine](../roo-standalone/roo/community/watch.py) |
| High | Omit intervention history at recheck. The optional empty tuple bypassed deduplication and room limits. Concurrent workers also had no shared reservation. | Incomplete or stale history withholds the draft. A shared local ledger rechecks and records the reservation under a lock after judgement. [Room review](../roo-standalone/roo/community/review.py) |
| Medium | Refresh the same facts a minute later and the candidate disappeared. Change a sponsor field under the same version and it still passed. A sponsor-only update could also change the text under an existing private acknowledgement key. | Freshness and evidence identity are compared separately. A sponsor-only revision preserves the original registration text and review key. [Evidence checks](../roo-standalone/roo/community/facts.py) |
| Medium | The chat test compiled a method in isolation and replaced the whole chat call. It could not prove routing, provider selection or graceful failure on an empty answer. | Real agent and SDK paths run against doubles. Tests inspect request models, endpoint, timeouts, failure handling, Admin separation and rollback. [Chat tests](../tests/roo/test_community_chat_trial.py) |

## New behaviour to try offline

- **A continuous room.** Without a writer Roo lets playful moments pass. A person answers first, a wrong cutoff gets corrected once, its Chat mirror is ignored and a later edit withdraws a draft. There are two drafts and seven silences. Another 16 examples run independently.
- **One private follow-up.** A member asks to hear back tomorrow about their own unanswered question. A missing history page withholds the draft. A known bot can be ignored. A later peer reply withdraws the reminder, including after restart. [History adapter tests](../tests/roo/test_community_thread_history.py) exercise the paginated reader with a local Slack double.
- **Model-written humour.** The [writer](../roo-standalone/roo/community/judge.py) sees the current message and at most six verified same-thread turns with relative speaker labels. A separate editor can keep or veto one line. Neither can execute actions. The regular replay has no writer and no fallback jokes. The [recorded trial](../tests/evals/community/) exercises the actual decision path on 24 invented conversations, including two attempts to solicit admin jokes. Both stop before the writer.

## What remains unproven

1. **Comedy and judgement.** Model reviewers agreed on six of the nine retained lines. The sample favours banter and just eight setups were fresh for the final round. Test mundane, playful and sensitive threads against silence with human reviewers. The requested Astra model identifier, availability and improvement over Luna remain unverified.
2. **Real authority and scheduling.** The callers still supply verified access, fresh source facts, thread revisions, private destination and clock ticks. The follow-up uses the next Melbourne calendar day from 08:00 to 21:00. It treats any later peer reply as enough to stop a reminder, even if the reply did not solve the problem. No worker runs when the demo exits.
3. **Delivery and scale.** Fixture state uses private JSON files and cooperative locks on one POSIX host. A local reservation can be lost after a crash before review. No distributed lease, production retention policy, delivery receipt or remote retry reconciliation is implemented. No public or private sender is connected. The next milestone is a verified read-only input and private review flow with the backend scheduler, including cancellation after queuing.

## Test isolation

An early test mock missed the Anthropic SDK transport. One logical request with a dummy credential, a synthetic greeting and prompt text may have reached the provider. Existing router tests also attempted Slack metadata lookups for a fake channel using a placeholder token. No production credentials or member conversations were supplied. No successful live exchange was established. The test suite now stubs these paths. The final targeted rerun used an additional socket and DNS guard with no attempted connections recorded.

The application test groups run in separate Python processes to isolate existing import stubs. No production deployment, live evaluation, message delivery, database migration or scheduler activation was performed.
