# Roo F01 and F11 Implementation Plan

> **For agentic workers:** Use superpowers:executing-plans inline, with a fresh final review. The user approved the revised design and recommended R1 direction. Preserve existing uncommitted work.

**Goal:** Carry source conversation context through Roo and return an application-owned honest reply for a routed unsupported committee agenda request.

**Architecture:** Add an immutable, explicitly passed RequestContext and pure untrusted-data rendering. Extend the existing respond_in_chat routing disposition with an optional enumerated resource hint; the hint identifies intent and grants no authority. The application owns the reviewed fact that committee agenda editing is not integrated, and renders its limitation/draft without a second model call. Existing business executors/receipts remain unchanged.

**Tech Stack:** Python 3.11, dataclasses, existing FastAPI/Slack adapters, pytest; no new dependencies or schema.

**Spec:** [Approved revision 2](2026-11-28-roo-f01-f11-context-design.md).

## Global constraints

- Exact source timestamps; no thread/clock substitution for missing source time.
- No new actor authority, backend request IDs, allowlists, migrations or live actions.
- Preserve explicit actor/delegation/bridge context, metadata event IDs, blocks and suppress_post.
- Ten shared evidence turns, 16 KiB rendered context ceiling; domain evidence remains separate.
- Native execution in C:/MLAI/roo-f01-f11; existing development environment is reused without copying credentials.
- Test process environment: DEBUG=false and the repository's test-only credential placeholders.
- R1 ruling: the router's resource hint is untrusted intent; the application's unsupported-resource fact controls the answer. No claim of universal LLM intent accuracy or paraphrase filtering.

## Review focus

1. An invalid model tool name echoed on retry must never become a system instruction.
2. Source anchors in long/interleaved threads must filter future turns before applying limits.
3. Legacy helper/callback callers with partial facts must remain partial and preserve request IDs.
4. A successful domain result must never be rewritten as “no action happened.”
5. Shared Roo Dev callbacks and unprepared schemas must not be modified implicitly by testing instructions.

## Task 1: Immutable request contract and metadata adapter

Files: create roo/request_context.py and tests/roo/test_request_context_contract.py; modify roo/slack_client.py.
Interfaces: ChannelMetadata(status, name, topic, purpose); EvidenceTurn; RequestContext(workspace_id, requester_id, channel_id, thread_ts, current_message_ts, timezone_name, channel_metadata, evidence, evidence_status); validate_identity and build_request_context; render_request_context.
- [ ] Add failing tests for conflict-before-I/O, deep immutable evidence, exact timestamps, unknown/invalid time, filter-before-limit and rendered size.
- [ ] Run the contract module and observe failures.
- [ ] Implement pure contract/renderer and a typed lookup adapter preserving old helpers.
- [ ] Run contract and existing Slack adapter tests that do not initialize schemas.

## Task 2: Agent/router propagation and F11 boundaries

Files: agent.py, router.py, prompts/system_prompt.md; tests test_request_context.py, test_agent_router_v2_wiring.py, test_router_v2.py, test_agent_routing.py.
Interfaces: append optional request_context keyword to agent/router/general response; pass the immutable snapshot explicitly. Preserve old domain evidence and legacy optional arguments.
- [ ] Add failing initial/retry prompt and propagation tests for responder and executor branches.
- [ ] Implement identity validation before lookups, source-based model context, explicit metadata availability, and renderer use outside system instructions.
- [ ] Replace raw retry-exception system interpolation with fixed safe instructions.
- [ ] Remove unconditional home-channel referral instruction; keep router failure outcome redesign out of scope.
- [ ] Run modules separately to avoid legacy import stubs.

## Task 3: Executor and helper forwarding

Files: skills/contracts.py, skills/executor.py, skills/executors/prompt.py, connect_users.py, watt_the_hack.py, mlai_points.py, tone_of_voice.py; agent fast helper.
Interfaces: appended SkillRequest.request_context; optional explicit helper argument. Keep event_id/current_message_ts/verified_bridge_context metadata unchanged.
- [ ] Add failing coordinator/helper/provider-option tests.
- [ ] Forward context through normal, direct fast and shared prompt helpers; avoid ambient mutable request state.
- [ ] Preserve rich/authoritative domain outputs, existing backend request IDs and dedicated provider settings.
- [ ] Run executor, agent and identity tests that are schema-free.

## Task 4: Application-owned unsupported agenda response

Files: create roo/conversation_replies.py; extend router.py and agent.py; strengthen tests/roo/test_capability_honesty.py.
Interfaces: optional RouteDecision.requested_resource limited to committee_agenda or None; optional respond_in_chat resource enum. render_unsupported_agenda(text, context) -> str. The app, not model prose/reason, states that no agenda integration executed.
- [ ] Strengthen existing xfails into final-output tests with realistic source timestamps and correction/verification turns.
- [ ] Observe the missing reply-policy failures before implementation.
- [ ] Teach routing to distinguish agenda operations from Linear tasks; render the unsupported response from application facts and quoted requester evidence.
- [ ] Never run a skill or infer a saved item from the resource hint; preserve both alternatives and avoid invented destinations/links.
- [ ] Add real-router fake-model cases plus malicious model replies; remove relevant xfail markers only when the contract is enforced.

## Task 5: Offline gates, documentation and Slack acceptance checklist

Files: .github/workflows/deploy.yml, docs/roo-f01-local-testing.md, IMPROVEMENT_LOG.md.
- [ ] Register isolated new suites; preserve pre-existing workflow/log edits.
- [ ] Document Roo Dev, development credentials, the local server/tunnel and explicit mentions in #roo-testing.
- [ ] Include initial request, correction, save-verification, DM and unrelated-user controls with expected observable behavior.
- [ ] State current schema/Linux prerequisites; do not run migrations, start services or update shared Slack callbacks.
- [ ] Run focused schema-free suites, skill lint and compilation; record unresolved Linux/security gates accurately.
- [ ] Obtain fresh final code review and fix important findings with failing tests first.

