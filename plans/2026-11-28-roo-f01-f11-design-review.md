# Roo F01 and F11 design audit

28 November 2026. Reviewed the original design, archived ticket criteria and checkout `67f9459fd8792694e91aa187fcb0aac7c309884c`. This is a design review, not a production incident diagnosis or a completed fix.

**Conclusion:** the original design should not be implemented unchanged. Its shared-context direction is reasonable, but it overstates response enforcement, omits real propagation paths and misses a router retry trust boundary. The [revised design](2026-11-28-roo-f01-f11-context-design.md) corrects the implementation contracts below and exposes one remaining specification decision, R1.

The original design is preserved locally at `C:\MLAI\roo-improvement-module\design-history\2026-11-28-f01-f11-before-reaudit.md`. No application source, existing tests, deployment configuration or ticket snapshot was changed during this review.

## Findings ordered by impact

### R1 High — Free-text matching cannot satisfy the stated response guarantee

The original design retained arbitrary model prose and proposed bounded channel-reference/phrase matching. That can reject “post in <#C_CURRENT>” while missing “ask the committee elsewhere.” It also says nothing about “Done, I added it” or an invented agenda URL.

F01's acceptance criteria require the supplied committee regression to recognise its current channel and not claim agenda execution. Merely sending channel_id to a prompt does not enforce that behavior. Current generated text is returned unchanged in [agent.py](../roo-standalone/roo/agent.py#L1240). The existing [context test](../tests/roo/test_request_context.py#L70) asserts only ID presence.

**Design correction:** make response guarantees a visible approval decision. Recommend an application-owned truthful reply after the application establishes that the agenda operation is unsupported; coordinate that authoritative capability/resource signal with F02. Do not treat an LLM reason or a keyword regex as that contract. If scope stays limited to bounded guards, retain the residual risk and do not claim unconditional F01 closure.

**Status:** open decision R1; not silently resolved by the rest of the design.

### R2 High — A generic-only guard misses paths; a global fallback can conceal success

[agent.py](../roo-standalone/roo/agent.py#L224) returns router clarification directly. Fast commands return before general response; domain results return message, blocks and suppress_post independently. The proposed general-response-only guard therefore misses other generated replies.

Applying the same “no action was performed” fallback to every result would create another bug: a booking/award may already have succeeded, or a background job may have started. Hiding that result can prompt a retry and duplicate a business effect.

**Design correction:** inventory response origins. Include router clarification and prompt-only fallbacks in claimed model-output checks. Preserve domain receipts, authoritative messages, rich blocks and suppress_post. Never use a generic no-action fallback to rewrite completed or ambiguous business outcomes.

**Status:** revised design sections 5 and 9.

### R3 High — F11 missed model output elevated into router retry instructions

[router.py](../roo-standalone/roo/router.py#L307) includes an invalid model-proposed tool name in a ValueError; invalid actions are handled similarly. At line 395, the router inserts the raw exception into a new system message. A hostile/model-echoed string can therefore reach the system role even after ordinary history is moved out.

The initial router context also inserts channel_name into system text at line 240. The original statement that the router already has the correct trust boundary was incomplete.

**Design correction:** fixed trusted retry instructions and bounded application error codes. Keep any necessary raw diagnostic details in untrusted data, never system instructions. Audit the second call as well as the first. Move raw channel descriptions out of system text.

**Status:** revised design section 8. Offline prompt capture confirmed both paths; no privilege escalation was attempted or demonstrated.

### R4 High — Adding one field does not reach helpers and fast commands

[SkillRequest](../roo-standalone/roo/skills/contracts.py#L9) is a useful boundary, but not every path uses it. Fast points calls domain helpers directly in [agent.py](../roo-standalone/roo/agent.py#L1027). Shared prompt execution has additional bypasses:

- [ConnectUsers](../roo-standalone/roo/skills/executors/connect_users.py#L32) calls the prompt helper after unpacking its request.
- [Watt fallback](../roo-standalone/roo/skills/executors/watt_the_hack.py#L72) does likewise.
- [Points fallback](../roo-standalone/roo/skills/executors/mlai_points.py#L4947) calls the helper directly.
- [ToneOfVoice](../roo-standalone/roo/skills/executors/tone_of_voice.py#L7) overrides execute and constructs its own prompt.

**Design correction:** explicit forwarding inventory and tests for these paths; optional appended dataclass field and deliberate helper parameters. Preserve ToneOfVoice provider/model/options. Do not add a mutable “current request” attribute to a singleton agent, which would mix concurrent requests.

**Status:** revised design sections 3, 5 and 8.

### R5 High — Deduplicating context can break backend request IDs

The coordinator currently stores extra context in metadata at [executor.py](../roo-standalone/roo/skills/executor.py#L78). Points uses metadata event_id or current_message_ts for its request ID at [mlai_points.py](../roo-standalone/roo/skills/executors/mlai_points.py#L55). Removing all duplicate-looking identity/time metadata in favor of the new field would break that consumer and could weaken safe retries.

**Design correction:** the dedicated request_context object has one explicit field and is not also copied into metadata. Preserve existing event/source/verified-bridge metadata and its request-ID semantics. Validate consistency without inventing IDs, changing precedence or hashing the new context as a replacement.

**Status:** revised design section 4.

### R6 High — A context object is not proof of an authenticated Slack actor

The verified bridge resolver replaces the posting bot with a resolved human before [main.py](../roo-standalone/roo/main.py#L3533) binds BackendActorContext. The [internal endpoint helper](../roo-standalone/roo/internal_mentions.py#L25), authentication resume and button paths supply different subsets of facts.

A simplistic new validator could either reject legitimate partial callers or trust posted user/channel IDs as verified authority. Treating a delegated effective actor as the original requester would also change existing authorization semantics.

**Design correction:** explicit ingress trust rules and a field-conflict rule before reads/effects, including mention-cleaning helpers that may look up the bot identity. Use the existing actor/bridge verification boundaries. Partial callers remain partial; a dataclass, request body key, cache hit or nonempty ContextVar does not confer authority or authorize a new private-channel read.

**Status:** revised design sections 4–5. Existing backend authorization remains independent.

### R7 Medium — History ordering, immutability and size were underspecified

Filtering after taking the last ten messages can lose all useful evidence when many later replies arrive. Keeping unknown timestamps in an anchored window can admit evidence that was not present at the request. A frozen dataclass holding mutable dictionaries is still mutable through its contents. A ten-message cap alone does not bound prompt size.

The current adapter already [paginates thread replies](../roo-standalone/roo/slack_client.py#L308), so copying the historical one-page observation into an implementation plan would also duplicate work.

**Design correction:** copied immutable evidence records; filter exact-current/later/invalid timestamps before count limits; explicit unknown-source behavior, UTF-8 size budget and truncation status. Preserve incomplete/omitted/empty as different states. Retain current pagination and leave robust root retention/selection to F13.

**Status:** revised design sections 3 and 7. These are design risks and current integration constraints, not claims that the proposed class already exists.

### R8 Medium — One source timestamp can coexist with a contradictory clock

The router uses the current runtime date in [router.py](../roo-standalone/roo/router.py#L329). [Linear context](../roo-standalone/roo/linear_context.py#L62) can replace a missing source timestamp with thread_ts. [_resume_intent](../roo-standalone/roo/main.py#L3686) does not forward original workspace/source time. Passing a new context while retaining those as authoritative source facts would create competing timelines.

**Design correction:** exact source strings, labelled source date/timezone and no clock/root substitution when unknown. Preserve known original facts only when an existing record actually contains them. Do not promise recovery of facts never stored, or change points/coworking business-date semantics as an incidental refactor.

**Status:** revised design sections 5 and 7.

### R9 Medium — Metadata denial, stale names and DMs are different cases

[get_channel_context](../roo-standalone/roo/slack_client.py#L700) collapses failures to an empty mapping; successful metadata/name caches are process-lived. Missing-scope metadata errors do not prove a user's backend operation is forbidden. A DM without a name is not a public channel.

New enrichment could also repeat existing name/Linear lookups or slow fast commands unnecessarily. Rebuilding Linear's richer data from the small model window could remove evidence its executor needs.

**Design correction:** explicit descriptive lookup status, ID-first behavior, no permission from metadata, no permanent negative caching or gratuitous new I/O. Preserve legacy richer domain context separately; F12 scope authorization and F06 comprehensive I/O control remain separate.

**Status:** revised design sections 6–7. Existing permissive unknown-name authorization is a residual F12 gap, not something this review declares fixed.

### R10 Medium — Existing negative tests and two-turn evidence were overlooked

The repository already contains [capability honesty tests](../tests/roo/test_capability_honesty.py) and a [historical agenda report](../tests/evals/capability_honesty/2026-10-22.md). Three strict expected-failure cases inject invented success for append, same-channel correction and save verification. Those failures are tolerated by pytest, so a green process exit can still mean the bug remains.

The fixtures are synthetic and omit source timestamps; they need extension, not blind reuse or a duplicate suite. Their forced no-skill route does not prove end-to-end routing or production behavior. The current negative assertion only checks inequality with the injected string: adding a disclaimer to the same false success could make it pass. A fake model returning a compliant reply is especially weak acceptance evidence.

**Design correction:** reuse and strengthen these fixtures, remove relevant xfails only after implementation, assert delivered output against the approved reply contract plus zero agenda writes and include the explicit correction turn. A disclaimer must not coexist with a false success; require the preserved discussion content and no invented agenda link/referral. Freeze source contexts realistically. Report pass/xfail/skip/deselection separately.

An additional selection trap was confirmed during this audit: `-k "not live"` also excludes tests containing “delivered.” The first filtered run therefore exercised only the four checker tests; a corrected exact-node run exercised all three negative cases.

**Status:** revised design section 10–11.

### R11 Medium — Runtime and schema prerequisites can produce false sign-off

[Deployment Docker](../infra/Dockerfile#L1) uses Python 3.11, while [CI](../.github/workflows/deploy.yml#L31) uses 3.12. This Windows environment cannot replace Linux checks that import fcntl. Full application imports can also touch stores/schema initialization, and the repository requires specific approval for migrations, including indirect ones.

**Design correction:** validate affected gates on the deployed runtime; preserve isolated test processes; record Linux/security/schema prerequisites. Do not hide missing imports using permissive stubs, start the app to “test quickly,” or treat design approval as database approval. Avoid a broad F20 runtime/dependency overhaul.

**Status:** revised design section 11.

### R12 Low — Avoid redundant abstractions and unnecessary scope

A second event ID, a parallel task-outcome model, an ambient/mutable request-context singleton, a new pagination engine or a duplicate agenda test suite would each add a competing source of truth.

**Design correction:** reuse existing contracts, actor context, event IDs, tests and domain evidence. Introduce only the explicit request snapshot, small metadata/evidence states and a shared rendering boundary. Record the narrow F02 overlap needed for R1 rather than hiding it.

**Status:** throughout the revised design.

## Fresh verification in this review

- Offline prompt capture: model-generated invalid-tool text reached the router's retry system message.
- Offline prompt capture: raw channel-description text reached the initial router system message.
- Offline generated-answer injection: an invented agenda completion was returned unchanged.
- Existing checker tests: **4 passed**.
- Exact-node offline invented-success tests: **3 xfailed**, with append/correction/verify-save reasons shown. These are three demonstrated missing protections, not three passes.
- No live model/service calls, Slack messages, backend operations or migrations were performed.

This evidence establishes code paths and test gaps. It does not measure production hallucination frequency or prove an actual privileged-action exploit. New design protections have not been implemented or tested.

## What remains before approval

R1 is the substantive remaining decision: accept bounded response protection as a partial milestone, or agree the stronger application-owned unsupported-response boundary and its narrow F02 coordination. The recommendation is the stronger boundary for the agenda case. Do not approve the original regex-style guard as if it satisfied the literal F01/F11 response promises.

The other findings are resolved as explicit proposed design contracts, pending implementation and acceptance tests. An independent second read found those contracts adequate and caught the test-inequality loophole, which is now included above. No product code was changed for this audit.

