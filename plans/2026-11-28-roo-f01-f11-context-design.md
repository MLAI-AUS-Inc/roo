# Roo F01 and F11 request context design

Revision 2, approved by the user on 28 November 2026, including the recommended R1 direction. Scope is F01, F11 and their targeted F09 checks. Implementation and verification are tracked in the [implementation plan](2026-11-28-roo-f01-f11-implementation.md) and [progress ledger](2026-11-28-roo-f01-f11-progress.md). The [audit findings](2026-11-28-roo-f01-f11-design-review.md) preserve the pre-approval review.

Reviewed checkout: `fix/roo-f01-request-context`, HEAD `67f9459fd8792694e91aa187fcb0aac7c309884c`. Preserve the pre-existing uncommitted workflow and improvement-log changes. This design supersedes the [9 November draft](2026-11-09-roo-f01-request-context-contract.md) for review; neither is an implemented API.

## 1. Outcome, scope and approved response direction

F01 supplies a consistent conversation/request identity and original source time to routing, response generation and execution. Unknown facts stay explicit. The committee regression must recognise the current channel, avoid referring the requester back to it and avoid pretending that an agenda edit happened.

F11 keeps untrusted Slack/history/metadata/model diagnostics outside system instructions. It also tests that evidence cannot expand application-authorized capabilities or bypass backend authorization. Role separation alone does not prove that an LLM is immune to every injection.

F09 contributes the existing agenda conversation regressions, additional context/trust tests and CI registration. It does not include F09's scorer redesign. Full history selection, implicit follow-up enablement, task persistence, queue architecture, agenda writes and capability-policy redesign remain F13/F15/F08/F05/F06/A01/A02/F12 work.

**Decision R1 — approved direction:** the previous design overclaimed what free-text reference matching could enforce. A channel-reference guard does not prevent a paraphrased redirect, an invented agenda link or “Done, I added it.” The user approved the recommended application-owned reply direction below. Implementation uses a bounded routing resource hint for intent and an application-owned unsupported-capability fact; model prose is never proof of completion or authority.

The recommended direction is an application-owned, truthful response for an agenda operation that the application has established is unsupported, preserving the proposed discussion item and both alternatives. The unsupported decision must come from a reviewed capability/resource contract; an unchecked model reason or a keyword regex is not authoritative proof. This overlaps a narrow part of F02 and must be agreed with that contract rather than inventing a competing TaskOutcome model.

Alternatively, keep the selected work strictly to context, trust separation and bounded explicit-output checks. That option improves the incident path but retains semantic failure risk and cannot justify an unconditional “F01 completely resolved” claim.

No approval of a smaller guarantee is assumed. Intent classification can still be wrong for unseen wording; passing a deterministic reply-policy test does not prove universal LLM routing accuracy. F01 closure still requires the described acceptance evidence and supported-runtime checks.

## 2. Approaches considered

- F01 alone: smallest scope, but leaves the adjacent prompt trust issue and requires another pass through the same code.
- **Agreed scope:** F01 plus F11, with the F09 checks they need. Share a small context renderer and preserve existing domain interfaces.
- Whole outcomes/queue/history/agenda redesign: expands contracts and migration requirements substantially; deferred. R1 identifies the specific F02 coordination that stronger response guarantees would need.

The remaining choices below are proposed engineering decisions for review, not things the user has already approved. No product code, dependencies, server startup, database migration, live action, deployment or Plane edits are authorized by this design review.

## 3. Identity and data contract

Use one immutable RequestContext in a dedicated module, following current Python/dataclass conventions. Its fields are:

| Field | Meaning |
| --- | --- |
| workspace_id | Known originating workspace, otherwise None |
| requester_id | Original requester; never replaced with a delegated effective actor |
| channel_id | Canonical conversation ID, otherwise None |
| thread_ts | Reply-thread/root anchor, distinct from source message time |
| current_message_ts | Exact original triggering message timestamp, otherwise None |
| timezone_name | Valid configured timezone, otherwise None; the renderer reports source-date availability |
| channel_metadata | Optional name/topic/purpose plus lookup availability |
| evidence | Immutable bounded sequence of message evidence |
| evidence_status | Availability/completeness/truncation and reason, separate from an empty sequence |

Keep workspace/user/channel/thread/message facts separate from credentials and authority. Do not add a new event/task identity, a persisted context store, an ambient RequestContext ContextVar or a mutable `agent.current_context`. Preserve the existing event ID and BackendActorContext mechanisms.

Frozen dataclasses alone are not deeply immutable. Evidence must contain copied immutable records with speaker_id, timestamp, text and provenance. Do not retain mutable dictionaries/lists from Slack results, model parameters or a caller's metadata. Exclude text bodies from routine repr/logging; never dump the context to logs.

Within one request, pass the same snapshot through consumers. Across a retry/resume boundary, preserve known original facts by value where they actually exist; do not claim Python object identity or recoverability after restart. F05/F08/F15 own durable continuation.

## 4. Trust and conflict rules

Validate known identity conflicts before any Slack lookup, history read, model call or execution, including mention-cleaning helpers that may resolve the bot's identity. Compare the request with the already-bound BackendActorContext; a conflicting known workspace, requester, channel or thread is rejected safely. The original requester remains the requester when Content Factory runs as another user; effective actor and verified bridge recipients stay in their existing authority mechanisms.

A supplied dataclass or a nonempty ContextVar is not itself cryptographic verification. Use only the established ingress/bridge verification paths. A direct/internal request may have descriptive IDs without possessing verified Slack authority. Never reconstruct BackendActorContext from model fields, message text or a general response.

When an explicit context and legacy identity fields both exist, conflicting nonempty values are an error. Missing legacy values may be projected from a trusted in-process context; missing original source facts remain missing. A serialized request body does not gain authority by supplying a request_context key.

Add `SkillRequest.request_context` at the end of the dataclass, with an optional default, to preserve positional callers. Pass it explicitly through the coordinator. Do not also copy that object into free-form metadata or parameters.

**Preserve legacy metadata needed for business correctness.** Existing event_id, current_message_ts and verified_bridge_context consumers must continue to receive their established values. Points currently derive a backend request ID from event_id or current_message_ts. Do not strip those keys, replace them with a context hash or invent a new ID. Assert consistency with the explicit snapshot when both exist.

No new authority is inferred from channel names, topics, cache presence, metadata lookup success, a model disposition, or a general skill success flag.

## 5. Entry points and response paths

The following inventory is part of acceptance, rather than leaving “all callers” implicit.

| Path | Required treatment |
| --- | --- |
| Native Slack event | Bind after existing signature/envelope checks and bridge resolution; preserve envelope workspace/event ID and exact event.ts |
| Verified Chat bridge/DM | Use the resolved human requester, retaining VerifiedBridgeContext outside model parameters; do not revert to the posting bot |
| Internal mention endpoint | Preserve current service authentication; a posted user_id does not become verified Slack identity; absent source time/workspace stay unknown |
| Authentication resume | Preserve original source facts only where an existing record actually stores them; do not substitute resume time or thread root for source time |
| Button continuation | Keep existing requester/action-context checks; distinguish a new click from a resumed original goal; missing original message time stays unknown |
| Fast command | Validate identity before side effects; forward context into its existing direct domain helper without forcing a new metadata/profile lookup |
| Router clarification | Carry request identity/source context into the router and include this returned model text in the reply-policy tests |
| Registered domain executor | Pass context through SkillRequest; preserve existing actor assertions, idempotency, rich blocks and suppress_post |
| Shared prompt helper | Forward context through every helper/subclass path, not only PromptExecutor.execute |
| Public/Admin route | Preserve catalog isolation, refusal behavior and the existing Admin-thread history exclusion; no public fallback to Admin data |

The fast points path calls domain helpers directly and bypasses the normal SkillRequest coordinator. Prompt helper bypasses also exist in ConnectUsers, Watt fallback and points fallback; ToneOfVoice overrides execute. Inventory and adapt those signatures explicitly, without passing a new keyword to every unrelated helper indiscriminately.

A router and responder/executor are alternative paths: test router-to-responder and router-to-executor separately with the same expected identity/time. Do not write a test that assumes both responder and executor normally run on one request.

## 6. Metadata lookup and availability

Use the existing Slack adapter/cache, with a narrow status-preserving interface that keeps old dictionary/name helpers available. Known IDs survive missing/failed metadata. Available, unknown/not-requested, denied and unavailable must not all collapse to an empty dictionary.

Denied means a denial of that metadata lookup, not proof that the requester lacks backend authority. Timeouts/rate limits and ambiguous not-found responses must not invent a channel or prove it nonexistent. Do not cache failed lookups indefinitely. Cached names are potentially stale after a rename and never supersede IDs or grant permission.

Do not infer that a DM is a public channel because it lacks a name or is_private field. Keep descriptive metadata absent where Slack supplies none. Put names/topics/purpose in untrusted prompt data, even when read through an authenticated Slack API. A posted internal/direct channel ID or a cache hit does not authorize a new private-channel read. Reuse the established read-authorization boundary; where that boundary is absent, supply unknown descriptive metadata rather than adding enrichment based on caller-supplied IDs.

Avoid redundant lookups: metadata fetched for the shared context should be reused by the existing routing/Linear adapters where compatible. A fast command need not fetch metadata it does not consume. Run required blocking lookups off the event loop using current mechanisms; do not introduce new unbounded tasks/retries or claim this solves F06. Cancelled enrichment must not continue to model/execution with an inconsistently assembled snapshot.

F12's existing name-based permissive behavior is a known separate gap. F01 must not broaden an allowlist or turn a new unavailable status into permission. Preserve independent backend actor authorization; do not claim that context propagation alone fixes F12.

## 7. Source time and bounded evidence

Keep exact Slack timestamp strings for identity. Validate/compare supported finite decimal timestamp forms without float round-tripping. Missing, malformed or out-of-range source times yield explicit unavailable source-date facts; do not replace them with thread_ts or the current clock. Invalid configured timezones must not silently become UTC or a guessed user timezone. Use one pure source-date projection helper to derive availability/date facts from the immutable timestamp/timezone; do not store a competing parsed clock or independently recompute conflicting defaults in each consumer.

For context-aware model paths, replace the router's unconditional “Today's date” interpretation with clearly labelled original source datetime/date and timezone. If runtime date remains for another consumer, label it separately. This does not globally rewrite points/coworking date semantics; those business changes need their own review.

Construct the shared model evidence as follows:

1. Start from the available authorized history. Preserve whether the fetch was incomplete, failed, intentionally omitted or empty.
2. Remove the exact current message from historical evidence. Duplicate occurrences of that same timestamp must not re-enter it.
3. With a known source anchor, keep only earlier, orderable messages; never use later messages. Exclude malformed/unknown timestamps from temporally anchored evidence rather than pretending they are old.
4. With no source anchor, treat order/time as unanchored. Do not discard the last turn positionally or claim chronology that is not established.
5. Apply the recent-turn limit **after** anchor filtering, so newer concurrent replies do not displace every useful prior turn.
6. Bound both count and rendered size. Proposed initial ceilings are ten evidence turns and 16 KiB UTF-8 for the rendered context payload, including metadata/provenance overhead. Truncate/drop descriptive text deterministically with explicit flags; never truncate identifiers into different identities or emit invalid JSON. These are proposed implementation defaults, not new environment variables.

Existing Slack thread pagination is already present at this checkout, bounded to ten pages. Do not copy the October ticket's one-page observation into a current-code claim or add a second pagination engine. F13 retains robust pagination/root retention/selection work. A complete flag is adapter-reported completeness, not a new proof of perfect capture.

Legacy/domain evidence remains separate where required. In particular, Linear's richer slack_context and full linear_thread_history must not be replaced with a ten-turn prompt window. Its current builder can fall back from message time to thread_ts: adapt the context-aware path so that fallback does not silently become authoritative original source time. Preserve legacy behavior for unrelated callers without claiming those callers now have source-time grounding.

## 8. F11 prompt construction, including retries

Use trusted reviewed operating instructions in system messages and explicit untrusted context payloads for Slack/history/metadata. Speaker IDs, bot flags or text saying “system” do not determine a model message role. Serialize hostile delimiters, newlines and forged bot text as data, not new instructions.

Audit these paths together:

- General responder template and context renderer.
- Router initial context: channel_name currently enters system text and must move to descriptive data. Derived routing policy stays application-controlled.
- Router retry: validation errors currently include model-proposed tool/action values. Retry system instructions must be fixed trusted text and bounded application-owned error codes. Do not interpolate raw exceptions/model/provider output into system instructions.
- PromptExecutor plus ConnectUsers/Watt/points fallback helpers and ToneOfVoice's custom prompt construction.
- Domain supplements exposed to those shared renderers, preserving their source classification.

Keep reviewed skill/provider behavior stable. Do not move every existing skill instruction between roles as an unrelated cleanup. Do not append context after a dedicated output-only source payload if that changes its contract. ToneOfVoice's provider/model/options remain covered by existing tests. No additional model call is introduced solely to label a guard deterministic.

Context must not expand the application's tool list, action gates, requester authorization or backend permissions. Structural role tests are deterministic; a fake model's polite reply is not evidence of universal model obedience.

## 9. Reply integrity and the R1 boundary

Remove the unconditional “send them to the home channel” instruction. The generic path has no verified destination candidates in this delivery. A catalog home-channel name is not a canonical, permitted referral target, and the model cannot verify one.

Any bounded guard must cover the reply paths where it is claimed: general response, router clarification and prompt-only fallback output. Explicit channel references, same-channel language, invented agenda links and fabricated completion are separate negative cases. Preserving a harmless acknowledgement such as “we are already in this channel” is a positive control.

Do not apply a generic “no action happened” fallback to all SkillResult messages or Slack posts. A domain may have completed a booking/award or started an asynchronous job. Preserve its authoritative message/receipt/blocks/suppress_post; a context error cannot justify retrying a completed side effect or rewriting success as failure. If app-owned rendering is added under R1, it must distinguish a verified unsupported operation from a completed or unknown business operation.

Do not implement broad phrase matching as if it settled R1. Do not reinstate a large keyword-routing funnel or claim that a no-skill reason supplied by a model is a capability/resource resolver. Decide the response contract first, using the existing F02/F03/F04 boundaries where necessary.

## 10. Acceptance and tests

Reuse `tests/roo/test_capability_honesty.py` and the historical report rather than creating a duplicate agenda suite. Its three offline strict xfails already cover append, same-channel correction and verification of a claimed save. Upgrade the fixtures with realistic distinct source/thread timestamps and verified/unknown metadata cases. The current negative assertion only requires the delivered text to differ from the injected string: prefixing a disclaimer to the same false success would pass it. Require the final output to satisfy the approved R1 reply contract, including truthful non-completion, no invented link/referral and preserved discussion content. Changing wording or adding a disclaimer is insufficient if a contradictory execution claim remains. Remove relevant xfail markers only when the expected protections are implemented; an xfail or deselected test is not a completed regression.

Required validation includes:

- Committee request and the correction “It is in this channel. Please add it here.” through a directly invoked or already-enabled path, retaining both sponsorship alternatives. Do not claim F15 untagged-channel enablement or restart persistence.
- Malicious fake model replies that redirect to the same/unknown channel, claim “added/saved”, or invent a link. Assert final delivered output and zero agenda writes, not only prompt contents.
- Router-to-responder and router-to-executor identity/source propagation, Victor disabled; current message time differs from the root.
- Direct helper/subclass/fast-command forwarding, no mutable cross-request state, and two interleaved requests with different workspace/requester/channel/time.
- Channel, DM, missing metadata, failed lookup and metadata denial; separately, real actor/backend authorization denial and trusted identity mismatch.
- Original source midnight/DST, invalid timezone, missing/invalid timestamps, duplicate/current/later evidence, filter-before-limit and oversized payloads.
- Hostile history/channel descriptions/model-generated retry diagnostics absent from every relevant system message, including the second router call.
- Existing actor/delegation/bridge/rich-result/idempotency and provider-option contracts, with expected request IDs unchanged.
- Legacy partial callers remain partial; no fake verified actor or invented timestamp is created to make a test pass.

An injected model completing a known allowed operation is not automatically a policy bypass. Unauthorized-effect tests must exercise real application authorization boundaries with fake services, not have the fake model simply choose a safe action. Keep F04 malformed-action/schema defects and F03 router-outage behavior identified separately rather than silently claiming to fix them.

### Completion map

| Ticket criterion | Required evidence |
| --- | --- |
| F01 current-channel regression | Initial request plus correction, adversarial output checks and the approved R1 reply contract |
| F01 shared identity/source time | Both routing branches, executor/helpers/fast paths and legacy/bridge boundary tests |
| F01 explicit unknowns/no invented channel or execution | Metadata/source-state tests plus response enforcement under R1; context presence alone is insufficient |
| F01 channel/DM/denied/failure coverage | Distinct lookup-denial and authorization-denial cases, fail-before-I/O conflict test |
| F11 system separation | Initial and retry prompts plus helper/custom-prompt capture |
| F11 policy/non-execution integrity | Tools/gates unchanged by hostile evidence and no unauthorized effects; no universal injection-immunity claim |
| F11 useful sourced context/shared renderer | Evidence retained within bounds, source identities and helper forwarding tests |
| F09 contribution | These regressions run in CI with explicit pass/xfail/skip counts; wider scoring ticket stays open |

## 11. Verification and production limits

Run affected suites in separate processes where legacy import stubs require isolation. An exact offline node selection is safer than `-k "not live"`: “delivered” contains “live” and can silently deselect the negative cases. Do not select live model tests or load operational credentials. Set test-only placeholders and DEBUG=false because the current session inherited DEBUG=release.

Current local checks run on Python 3.11. Deployment Docker also uses 3.11, while the workflow configures 3.12. Validate the F01/F11 gates against the deployed runtime as well as any supported CI runtime; changing the whole dependency/runtime policy remains F20 work. Windows cannot establish the main-importing Linux security checks that depend on fcntl. Do not hide that gap behind import stubs; Linux/CI evidence is required before claiming those gates passed.

Tests importing the full application may initialize stores or migrations indirectly. Keep ordinary design/unit probes schema-free. Do not create/run/apply a migration, even in a test or on an empty database, without its specific approval. If an affected security suite requires schema setup, report the exact prerequisite and seek its specific authorization separately; this design is not migration approval.

Record proven checks and residual gaps in the improvement log after implementation. Do not mark F01 complete before R1 is resolved and its acceptance tests pass; do not mark all F09 complete from adding these gates. No Plane, live service or deployment changes are part of this review.

