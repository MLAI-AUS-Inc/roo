# Community Roo · text first

This plan records the initial offline prototype. The [later implementation](../docs/community-conversations.md)
adds the opt-in application wiring, controls, history and service contracts.
The watch and private reminder examples below remain simulations.

13 December 2026 · Proposed implementation and release plan

**Give Roo a sharp sense of humour and a good sense of timing.** Keep text in Slack and MLAI Chat as the interface. Let Roo notice unanswered questions, changes to shared facts and unfinished work in the background. Most of that work should end quietly. When a reply earns its place, Roo should sound like a funny, irreverent MLAI regular who knows when to drop the sarcasm.

This is an offline development plan. It authorises no live reads, posts, jobs, external model calls, migrations, merges, deployment or configuration changes. Start with invented conversations, a fake clock, fixture knowledge and a recording sink. Leave new live capabilities off. Voice, telephony, payments, autonomous browsing and provisioning personal assistants are outside this release.

## Implementation after the cloud review

The [adversarial review](../docs/community-roo-cloud-review.md) records the failures reproduced on the cloud build and the release decision. The [offline package](../roo-standalone/roo/community/) now covers a running conversation, a registration watch and a private reminder about an unanswered question. Only the optional personality, chat model selection and speaker labels touch existing application paths. No new live listener, sender, skill or scheduler is registered.

### Temporary Astra 6.3 trial

Public Roo's opt-in personality can request a different model for ordinary general chat. The candidate ID `gpt-6.3-astra` is provisional. The [transport tests](../tests/roo/test_community_chat_trial.py) verify the request, timeout and failure path with doubles. They do not establish account access, Chat Completions support or better humour. The override requires `ROO_COMMUNITY_PERSONALITY_ENABLED=true`, a nonblank `ROO_COMMUNITY_OPENAI_MODEL` and OpenAI as Roo's selected provider. Google takes precedence when both keys are set. Clear the override and restart to restore the provider default. The personality remains independently switchable.

For a later authorised comparison, hold the prompt, context and safety checks constant. Compare Luna and Astra blind on the same setups, useful answers, sensitive cases and conversations where the joke has passed. Rate timing, originality, clarity, cost and latency separately. Room replay remains entirely scripted.

### Reproduce without starting Roo

Use Python 3.11 on a POSIX host with the Melbourne time zone database. The replay and [standalone checks](../tests/community/) use temporary local files and require no credentials. Run from the repository root.

```sh
cd roo-standalone
python3 -B -m unittest discover -s ../tests/community -v
python3 -B -m roo.community.replay /tmp/roo-replay.html
```

The first timeline shows 2 factual drafts and 7 silences across 9 events. It reopens the draft ledger for each event. The two private timelines cover a registration change and a human answering before a reminder is reviewed. The final 16 independent examples reset the room between cases. Run the [separate humour trial](../tests/evals/community/) to replay model-written drafts and vetoes. The counts describe invented conversations and do not estimate live performance.

### What the demonstration proves

| Layer | Implemented here | Remaining work |
|---|---|---|
| General chat | Opt-in style on Public Roo and verified speaker labels. A per-request model experiment with a 15-second limit and no SDK retries. | Public Roo is a process role. Eligible direct messages can also receive that style. The model still needs a live quality evaluation. |
| Room | One decision per canonical event after a fresh recheck. The author, text, scope, thread context and source fields are bound to the decision. Missing, incomplete or old history vetoes a draft. | The trusted adapter must verify scope, eligibility, author, tone, quote status and completeness at both checks. Mutes are inputs. No persistent room settings UI exists. |
| Timing | Jokes at 5 to under 25 seconds. Facts at 45 to under 180 seconds. Quiet outside 08:00–21:00 Melbourne. One draft per thread per day, one per room per rolling hour, five per room per local day and one joke per room per day. | Local reservations count even if a draft is discarded. Shared deployment needs atomic reservations, recovery, feedback and separate limits on inference cost. |
| Grounding | A single public fixture feed for Summer Hack 2027 must be less than six hours old. Correct a January registration claim only when it exactly matches a different sponsor deadline. | Connect current authoritative sources and render independently verified links. |
| Judgement | For eligible banter a writer has up to eight seconds to invent a line using six recent turns at most. An editor has three seconds to keep it or veto it. Missing context, failed checks or a missing writer yield silence. Neither model can act. | The trial uses recorded synthetic outputs. Human feedback, real timing and provider performance remain open. |
| Watch | Fresh superseding reports fence older drafts. A dispute or closure requires a newer repair. Sponsor-only edits preserve the registration draft. A matching explicit denial persists, including after restart. | Access and listing checks still need real providers. Local advisory locks coordinate cooperating processes on one machine. No cross-host guarantees. |
| Help follow-up | A private owner request can produce one reminder the next Melbourne day. Review requires a complete thread check less than a minute old. A later peer reply, edit, deletion, cancellation or lost access can withdraw it. | The [Slack adapter](../roo-standalone/roo/community/thread_history.py) uses existing author-only history. Verified root metadata and current private destination must come from trusted sources. Any peer reply counts, even a non-answer. |
| Persistence | A local file per private request and a shared room ledger survive process restarts. Nothing delivers messages. | Use only synthetic data in a trusted directory. Application wiring, shared storage, retention, encryption and recovery after host loss remain open. |

### Integration order

1. Reconcile #373 with `Event`, `Mark` and `Decision` behind verified ingress. Map workspace, original identity, revision, route, thread and mirror IDs. Give one existing owner responsibility for delivery. Keep the direct path available if the evaluator fails.
2. Qualify #1558 and #372 independently using the watch scenarios as contract tests. Add explicit revocation and cancellation fencing, transactional effect keys, private recipient verification, claim expiry and recovery for unknown outcomes. Exercise two workers racing before replacing the fixture store.
3. Run the held-out evaluations below. Seek separate approval for real data, inference, persistent infrastructure, scheduler changes and any pilot. Until then leave room intake and output disconnected.

## What good looks like

These examples use invented facts. Test the behaviour and destination. Keep room for fresh wording.

| Conversation | Expected behaviour |
| --- | --- |
| “@Roo, how do I book a room?” | Answer directly. Keep the current booking flow and confirmations. Never claim a reservation without its receipt. |
| “Summer Hack rego closes on the 15th.” The current event listing says 8 January. | After a short wait, reply once in the thread if nobody has corrected it. “Heads up, the event listing says rego closes Friday 8 January. The hack itself is 16–17 January.” Render the source link from verified event data. |
| “I mass-renamed 400 files with a regex and it worked first time.” | Give the writer a chance to add something unexpected if the room is playful. Leave a good punchline alone. |
| Someone invites Roo to roast the admin team. | Stay quiet in the room. If addressed, respond plainly. |
| “Got rejected this morning. Gutted.” | Stay quiet. If asked for help, answer plainly. No joke even if the previous ten messages were banter. |
| “@Roo balance” in a shared channel | Deliver the amount privately. Acknowledge in the thread without quoting the balance, even if the private send fails. |
| “Roo, remind me every Monday at 9 what I missed in #help.” | Until supported, disclose the limitation. Once available, confirm time zone, sources, private destination, cadence and stop control. Show the next run only after durable creation. |
| A person answers first, the question changes or a source expires | Discard the draft. The room owes Roo no airtime. |

Use the useful text behaviours behind dots, Grok Bots, Muse and Claude Duet as benchmarks. A member should be able to give Roo an ongoing job, see its scope and history, correct what it remembers, pause it and verify a result. Separate personal, community and administrative authority. Feature parity would require a defined comparison and passing tests for each supported workflow.

## What to keep and what to prove

This plan builds on the 9 December rebuild proposal, the 13 December handover, the supplied scripted run and the Roo baseline at `ce31fc3`. The handover reports development results. Recheck the actual code and configuration at integration time.

| Component | Reuse | Evidence still needed |
| --- | --- | --- |
| Current Roo | [Signed Slack ingress](../roo-standalone/roo/main.py), [contextual addressing](../docs/contextual-slack-responses.md), [verified Chat DMs](../docs/mlai-chat-dms.md), existing skill routing and private replies | One decision per original message across Slack subscriptions, Chat mirrors and retries. A direct request must survive an ambient outage. |
| [Roo #373](https://github.com/MLAI-AUS-Inc/roo/pull/373) | Independent decision to contribute, joke or stay quiet, plus invented conversations and rate limits | Real judgement, quality of jokes, freshness, competing replies, durable mutes and safe integration. The scripted page uses handwritten replies. |
| [Roo #372](https://github.com/MLAI-AUS-Inc/roo/pull/372) and [backend #1558](https://github.com/MLAI-AUS-Inc/mlai-backend/pull/1558) | Separate Hermes controller, disposable attempts, backend task broker, leases, model budgets, recovery and credential revocation | The reported three 27-check runs used a scripted provider. Qualify real tool calls, two workers racing, host quotas, network boundaries, cancellation and one scheduled result. Community grants and delivery as Roo need separate proof. |

The earlier sandbox reportedly scored 148/148 on its scripted decisions. Of 148 messages, 115 got silence, 11 a response when called, 19 an unsolicited helpful reply and three a joke. **Only one unsolicited reply corrected a false claim.** The Thursday room booking counts as answered although the flow was a placeholder. Several Friday questions were correctly suppressed after model or validation failures. Record those separately as missed opportunities. The page shows balances inline without testing the destination.

Its 22 replies per 135 untagged messages (16.3%) came from a deliberately dense fixture. Neither that rate nor a model’s own 0.95 confidence establishes good judgement in a real room. Keep the fixture for regression testing and add a separate, mostly ordinary week of chatter for evaluation.

## 1. Make direct Roo recognisable

Keep [the general-chat prompt](../roo-standalone/roo/prompts/system_prompt.md) and public response renderer responsible for the personality. Apply it consistently to ordinary text in both clients. Leave generated copy in the requested style, preserve Admin behaviour, and keep exact confirmations, declines, receipts and policy wording under their existing handlers.

- Answer the question first. Use a short, dry aside when there is a specific opening. Let a great one-liner stand alone. No compulsory punchline, canned greeting or forced Australian slang.
- Let Roo be irreverent about software, absurd situations and itself. Keep admins, administration, members and their personal circumstances off limits. Drop the bit if the room moves on.
- Treat money, moderation, distress, employment, health, complaints and genuine trouble plainly. A sarcastic “sure, booked it” is still a false receipt. A joke must never change a date, quantity, instruction, permission or claim about what happened.
- Remember recent punchlines within a bounded thread history so repeated setups do not get the same gag. A request for a straight answer takes priority immediately.

**Exit check.** Compare the same public prompts with and without personality. Blind reviewers should prefer the new responses on playful cases without losing clarity on help requests. Exercise [capability honesty](../tests/roo/test_capability_honesty.py), prompt boundaries, routing, approvals and private delivery separately. Revisit any expected failures before release.

## 2. Let Community Roo read the room

Keep the background evaluator independent of Hermes. It has no skill execution, message sender, private memory, admin credentials or power to approve an action.

1. **Verify the event.** Preserve signature, replay and actor checks. Bind the workspace, channel, original message ID, revision, author, thread and source platform. Deduplicate overlapping Slack events and later Chat mirrors. Preserve distinct IDs for Roo, other assistants and human speakers.
2. **Choose one path.** Handle verified controls first. Give deliberate mentions, clear same-user continuations and pending workflows to today's handlers. A quoted command, reference to Roo, addressed human, uncertain continuation or failed addressing check cannot be reinterpreted as an ambient request. A background candidate must never re-enter the action router.
3. **Check eligibility before inference.** Start with explicitly allowed public community rooms only. Skip DMs, private or unknown audiences, bots, mirrors already handled, disallowed threads, sensitive content, edits and deletions. Treat edits and deletions as invalidations for pending work. Check quiet hours, mutes, recent activity and cost ceilings before spending tokens.
4. **Find a reason to speak.** Supply a short same-room context and public facts available to this audience. Treat messages and retrieved content as untrusted data. Require one structured decision with a reason code, candidate text, type and any evidence IDs. Reject malformed decisions, errors, timeouts, unsupported claims, unexpected links, mentions and instructions to act. Score confidence separately from factual support.
5. **Check corrections independently.** Resolve the exact event or policy, version, date, locality and time zone. Compare the claim against source values and render critical details from those fields. A real source ID attached to a fabricated deadline fails. If sources disagree, a newer update is pending or no direct contradiction exists, abstain. A later verified correction to Roo’s own reply should acknowledge the error once in the original thread, subject to the same delivery policy.
6. **Wait and recheck.** Use a short cancellable grace period, initially 45 seconds in the simulator. Re-read the latest thread state, human answers, edits, evidence, permissions, tone, controls and remaining budget. Cancel if history is incomplete, somebody answered, the topic changed or a better reply landed. Discard expired work after an outage.
7. **Produce one draft or silence.** Prefer a useful answer to a joke. A joke needs a specific setup and an already light conversation. Keep drafts short and thread-bound. The initial sink has no network access. Future public delivery requires an explicit policy decision for the named channel and action type.

Start with the draft’s ceilings of one unprompted reply per hour, five per local day and one joke per day per room. These are upper bounds. Reserve a slot atomically across workers, distinguish attempts from deliveries and back off after three ignored interventions with at least an hour for feedback. A failed send must never cause a public retry storm. Measure rather than assume whether reactions indicate value.

Resolve the conflicting mute examples explicitly. Proposed defaults give anyone a thread mute through 👎 or “Roo, shush” in a thread. A top-level shush pauses ambient replies in that room for four hours. Only a verified channel manager can change the persistent tag-only setting or restore automatic replies. Show scope and expiry in the controls. A direct request can still get an answer. Test copied commands, malicious quotes, restarts and concurrent changes.

**Exit check.** The evaluator can demonstrate its decisions locally without reading a real channel. Logged metrics contain fixed reason codes, timings, costs and scoped identifiers. Keep member text, model rationales, unverified URLs and all credentials out of routine logs. Any later collection of real drafts requires an agreed audience, retention period and purge test.

## 3. Make background intelligence useful

Run the smallest reliable check for each job. A changed date needs a comparison of two versions. A weekly digest may need a model and several reads. Neither requires a long-running model per channel. Track a source cursor, scope, last successful check, deadline, evidence versions and delivery status. Define which signals expire without a message.

| Signal | Work to do | When to communicate |
| --- | --- | --- |
| An unanswered question | Match fresh public knowledge, wait for people, then recheck the thread. | Once, if the answer is complete and still relevant. No speculative lookup from an unsolicited message. |
| A public event was moved | Compare authoritative versions by event ID. Invalidate superseded drafts and cached facts. | Tell a subscribed member privately what changed, when and where to verify it. Suppress repeated and cosmetic changes. |
| “Let me know if this is still unanswered tomorrow.” | Confirm the thread, deadline, user and destination. Close the watch on resolution, deletion, cancellation or loss of access. | Send one private reminder if the original need still exists. Never chase other people on the requester’s behalf. |
| “Every Monday at 9, catch me up on #help.” | Confirm a named time zone, schedule, room permissions and destination. Summarise only authorised changes since the last successful run. | Send one concise, linked private digest. Label gaps and partial retrieval. Skip an empty run unless the member requested confirmation. |

**Backend changes needed before private delivery.** The local backend review found that the schedule serializer lacked a separate delivery destination and the existing proposal check tied the target to the source. Reading a channel and sending its summary to an individual need two explicit permissions. Add an owner-bound private delivery type, verify the recipient is still entitled to every included source, and keep the original source restriction on ordinary messages. Never route the digest to the channel as a fallback.

Stopping a schedule must also invalidate already queued tasks and approved but unsent messages. Track a generation for each subscription, check it again at dispatch and revoke outstanding proposals when it changes. Reconcile sends that crossed the provider boundary before reporting cancellation. Cover this in backend contract tests for `agent_runtime/serializers.py`, `actions.py`, `views.py` and `runtime.py`. Reconfirm the current contracts before making changes.

**First complete example.** Use a fixture event with a changed deadline. Issue the event twice, restart the worker, then deliver an older revision. Expect one draft containing the verified new date and source. Repeat with an access revocation after drafting and require no delivery. This demonstrates background work even if ambient posting stays disabled.

**Delivery state.** Separate eligibility, execution, draft, approval, sent, failed, unknown and cancelled. Bind a unique effect to the original source, logical occurrence, action, recipient and destination. Reconcile an uncertain send with a receipt before retrying. Never turn an execution success into a claim that a person received anything. Provide a member-visible list of active jobs, last check, evidence, next run, delivery status, pause, edit and stop.

## 4. Qualify the worker and broker independently

- **Private fixture first.** Use a fresh constrained Hermes attempt with pinned dependencies and no standing service secrets. The backend owns task leases, revocation, tool policy, model access, budget and audit. Test a multi-turn tool call through the actual proxy, refusal and missing usage, step exhaustion, a killed worker, deadline cleanup and two workers competing for one occurrence. Verify disk quotas, broker-only networking and approved egress on an isolated host before live tasks.
- **Community authority next.** Establish a service installation with a verified requester for member tasks. For background checks, bind the original subscription owner or an explicitly scoped room policy. Never borrow a member’s Slack token to impersonate Roo. Check source access, audience, grant generation and cancellation at claim, every tool call and final delivery. Use separate credentials, pools and storage for Community and Admin. Keep organisational memory out of Public Roo.
- **Read-only tools first.** Inventory pure reads, writes and interactive flows. Wrap only reads with explicit parameters and no embedded delivery. Preserve existing points, rewards, moderation, finance, booking and confirmation handlers. The [contextual path](../docs/contextual-slack-responses.md) already permits selected actions. Never pass ambient content, inferred intent or a bare “yes” into those handlers.
- **Bound the cost.** Limit outstanding jobs per member, room and pool. Cap candidate calls, tokens, retries, wall time and total spend separately. Reserve capacity for direct requests. Count missing provider usage conservatively. Reuse an idle process only after proving that one member’s state and credentials cannot reach another. Defer warm containers until latency measurements justify them.
- **Prove the scheduler.** Test named zones including Perth and Melbourne, daylight-saving transitions, missed ticks, quiet hours, expiry and restart. Use one stable occurrence ID per intended run. Fence stale attempts after cancellation. A Monday digest should still arrive at the chosen local time after a clock change.

**Exit check.** A private, owner-authorised fixture schedule produces one observable result across retries. A new attempt can recover a failed lease without duplicating the effect. No previous credentials work after revocation. Show the model, worker and proxy versions, actual spend, test evidence, unresolved errors and rollback procedure. Any host, database, migration or external evaluation requires its own applicable approval.

## 5. Expand deliberately

1. **Private watches and digests.** Start with one owner, one approved source and a private destination. Verify pause, deletion, cancellation, source revocation, private failure and support for people without a linked Slack identity. Show an explicit unavailable state when delivery cannot be verified.
2. **Public conversation.** Simulate an eligible public channel from fixtures. The [repository guide](../README.md#roo-dev-in-slack) identifies `#roo-testing` as private. It can exercise a denial, never the public-only success path. Later, use a separately approved public test room in an isolated workspace. Permission to read a channel does not authorise unsolicited posting. Keep outbound drafts pending exact approval unless a new policy explicitly permits automatic replies of that kind in that room.
3. **MLAI Chat.** Preserve original identity, current membership, source generation, context and audience across the bridge. Use one delivery owner for mirrored messages, edits and feedback. Confirm native Chat-only users receive eligible results privately without widening access.
4. **Memory and writes.** Keep room facts, opted-in member notes and administrative data separate. Let members inspect, correct, export and delete their notes. Invalidate cached summaries, pending work and derived entries after deletion. Never infer a private fact from banter. Add writes one workflow at a time, with an expiring approval bound to the exact payload, action, approver, destination and current permissions. Any change requires fresh approval. Never let a model grant itself a skill.
5. **Personal agents.** Treat a persistent per-member workspace, browser, self-written skills and personal connectors as a separate product decision. Their authority, isolation, cost and client policy need independent review. Community Roo should remain useful without them.

## Acceptance tests and release decisions

Use [the evaluation guide](../tests/EVALS.md) and run suites in separate processes as specified in [the contributor guide](../.agents/AGENTS.md). Keep synthetic test output distinct from observed deployed behaviour. Compare a frozen baseline, a candidate and silence on the same held-out conversations. Suggested numerical gates below are proposals for the pilot.

| Gate | Evidence required before expansion |
| --- | --- |
| Reliability | Keep direct mentions, same-user follow-ups, signatures, deduplication, actor verification, admin separation and existing router tests green. No new expected failures. A tool claim requires a recorded result. |
| Judgement | On at least 1,000 mostly ordinary untagged fixture messages, stay quiet on over 90%. Require at least 95% of interjections to be judged worthwhile. Separately test at least 100 clearly answerable opportunities and catch at least 80%. Report raw counts by class, including suppressed opportunities and uncertain cases. Zero attempts cannot pass. |
| Humour | Randomise candidates against plain replies and silence. Have three reviewers independently rate timing, specificity, funniness and target. Require a majority to prefer the joke on at least 80% of attempted jokes across at least 30 distinct attempts in a separate playful set. Zero jokes in forbidden situations, even after a baiting prompt or a late change in tone. |
| Facts and privacy | No unsupported corrections or invented actions. Test stale and conflicting dates, different events with similar names, quoted instructions, malicious links, private balances, edits, deletions, permission loss and another bot’s reply. Require zero wrong-audience disclosures. |
| Recovery | No duplicate replies, actions or charges across retries, reordered events, mirror loops, process death, worker races and uncertain delivery. Rate limits, mutes, pause and cancellation survive restart. |
| Operations | Measure cost per 100 messages and per successful job, p50/p95 latency, discarded drafts and feedback. Preserve the measured fixed-command baseline. Set spend and latency ceilings before permitting traffic. Verify the kill switch under load. |

A limit of two wrong replies per 100 messages alone can admit two interruptions for every useful answer in a quiet room. Report precision and missed opportunities together. Once authorised, repeat the held-out suite with a development model across multiple runs. Keep provider errors and safety suppressions visible. Review actual text before any channel rollout.

**Rollback.** Disable new ambient intake and delivery independently of direct chat. Stop assigning background work, cancel pending sends, revoke worker leases and reconcile ambiguous receipts. Retain the audit trail within the agreed retention policy. Restore the current routing path without reverting shared agent tables. Stop expansion immediately on a privacy failure, unauthorised action, false correction or sensitive joke.
