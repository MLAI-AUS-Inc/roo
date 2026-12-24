# Repository improvement log

A short record of repository cleanup, testing, security, and delivery changes.
Each entry states what changed and how it was checked. Findings without fixes
are labelled as such.

## 2026-12-24

- Use Australian AI first for public recap evidence and keep MLAI enabled
  during migration. Merge matching UIDs and preserve the MLAI host check.
  The standalone finance helper selects the managing calendar and leaves
  ambiguous ticket matches for review. Verified 241 offline tests, public
  skill lint, workflow and shell syntax, and a mock reconciliation pack.
  A public read found 130 unique entries with 28 shared UIDs. No guest
  records, live payments, messages or reward writes were used.

## 2026-12-23

- Read the current Users and teams role on each delegated coworking request.
  Send the original requester on retries so the backend can block a new
  charge after removal. Release the backend first. Verified 530 offline Roo
  tests, 40 database-free backend tests and a synthetic exchange between
  both services. The exchange allowed one booking after a grant and blocked
  both a new request and a queued retry after removal.

- Route explicit Slack `check in @member`, `check @member in` and tagged group
  check-ins through the same Points Admin check as `book @member`. Explain
  which roles qualify if Roo cannot verify the sender. Signed Slack replays
  covered channel and thread bookings, prior refusals, duplicate deliveries,
  role denials and one batch for distinct attendees. All 500 targeted offline
  tests passed and public skill lint found no errors. No live bookings or messages.

## 2026-12-22

- Route verified MLAI Chat posts through Public Roo's Slack handlers.
  Use original Chat images for meme scores and share receipts across
  deliveries. The [trigger audit](docs/chat-post-triggers.md) covers
  permissions, exceptions and rollout. Verified 1,537 offline Roo tests,
  143 backend tests and a synthetic cross-service replay with one score,
  one threaded reply and one points request. No live posts or awards.

- Add project-scoped Linear meeting briefs with dated updates, verified
  context excerpts, optional approved sources and a review-first preview.
  Verified 346 offline Linear and deployment tests, public skill lint,
  workflow YAML and shell syntax. Live model quality remains unmeasured.

- Run the full Points request suite in CI and replay signed self-bookings,
  cancellations, private balance requests and thread awards against fake
  Slack and backend services. Removing the booking route in a local test
  failed on the missing booking POST. Reproduced and fixed exact shortfalls
  in shared award and reward rejection messages. Added a tagged booking to
  the opt-in model checks. No live inference or transactions were used.

- Route explicit Slack `book @member` and `book in @member` commands to the
  existing Points Admin check-in. Use the current speaker and tagged member
  even after a refusal in the thread. Verified signed channel and thread
  replays, repeated deliveries, role checks, booking dates and private
  balances with a mock backend and Slack delivery doubles.

- Use GPT-6.3 Astra across Linear inference and meeting image reading. Remove
  the project pilot setting and verify the model in deployment checks. Document
  the proposed meeting context improvements. All 306 local Linear and deployment
  tests passed with dummy credentials. Live provider calls remain unverified.

## 2026-12-21

- Preserve the saved action and delegate through a signed confirmation and
  check the resulting request at the mocked backend. Keep Chat in charge of
  Slack delivery, including when replies are disabled. Reject repeated clicks
  on the same prerequisite and late scan or scaffold callbacks. Retain retired
  prerequisite job IDs in this worker for 30 minutes to ignore completion retries.
  Offline Linux checks with Python 3.11.18 passed across eight focused suites
  (678 on the contributor snapshot and 681 with upstream caae3a20). Both runs
  excluded 23 cases whose setup invokes a database migration.
## 2026-12-21 (local F04 audit)

- Bound newly issued repeat-scan cards to the saved owner revision and a unique
  card ID, including the GitHub Integration producer. A repeat-scan click retires
  that exact card under the thread lock before requesting another scan; old
  revisionless buttons now fail closed. Scaffold action buttons carry the same
  generation fields, and scaffold clicks now retire the exact card before the
  backend mutation. Direct Slack and resumed-intent card posts track delivery
  until the ownership binding finishes. The repeat-scan callback, scaffold
  callback and delivery races still require Linux verification because Windows
  cannot import the application entry point's Unix-only `fcntl` dependency.
- Classify backend connection establishment and pool timeouts as known
  non-submissions for publish retry, while preserving the claim after read
  timeouts or other ambiguous outcomes. Show backend connection guidance for
  this rejection instead of GitHub authorization guidance. Offline Windows
  checks passed: skill executor 39, backend client 108, callback security 71
  with 4 Unix-only cases deselected, and router v2 45. The fork's standard
  deploy workflow still lacks the isolated callback-security invocation;
  automatic approval review blocked that workflow edit pending approval.
- Route publish, prerequisite scan and prerequisite scaffold clicks through the
  tracked Slack action lifecycle so `/slack/actions` acknowledges before slow
  verification or backend work. Ephemeral denials and unexpected failures are
  posted after acknowledgement without exposing exception details. Added a
  separate read-only `F04 callback security` pull-request check; branch
  protection still needs a maintainer to mark that check required. The new
  scan/scaffold slow-backend regressions require Linux because Windows cannot
  import the application entry point's Unix-only `fcntl` dependency. Card
  delivery waiters and the tracked action set remain process-local; a worker
  restart or callback routed to another worker therefore fails closed rather
  than recovering the in-flight action. Durable cross-worker action state is
  not introduced by this localized fix and needs an explicit deployment
  decision.

## 2026-12-17

- Wake prerequisite-card delivery waiters on ownership-binding errors, and
  track Chat caller delivery until posting and binding finish or are cancelled.
  Recheck ownership after scan and GitHub authorization awaits, and guard the
  pending-intent write against concurrent owner changes. Limit the inline
  delivery wait to one second and tell users to retry on timeout. Three offline Chat
  tests cover successful, failed and cancelled delivery; the scaffold race,
  timeout and backend integration cases require Linux because Windows lacks
  `fcntl`.

- Associate intent-bearing prerequisite scan cards with a unique per-request
  identifier stored only on successful confirmation binding; require both the
  identifier and saved revision at callback authorization. Added concurrent and
  discarded-context regressions. Skill executor tests passed (38); the card
  integration tests require Linux because Windows cannot import `fcntl`.

- Bind scaffold/write prerequisite-scan buttons to the next saved Content
  Factory identity revision using RooAgent runtime metadata, and reject
  intent-bearing callbacks with missing or stale revisions before Slack or
  backend side effects. Added preflight/HTTP 412 coverage for same-user
  replacement and A→B→A ownership; the article-flow module remains blocked on
  Windows by its `fcntl` import. Skill executor classes passed (38); Python
  3.11 AST validation (17 changed Python files) and `git diff --check` passed.
  Linux execution of the new callback regression remains required.

- Keep remaining Roo Points and exact shortfall amounts out of shared
  coworking replies, including admin check-ins and queued retries. Keep the
  booking outcome and charge visible and the member's balance in their DM.
  A failed DM does not disclose the balance in-channel. Covered with mocked
  Slack and backend tests; no live messages or bookings were sent.

- Let Roo start fresh when explicitly asked for a standalone joke. Keep the
  full conversation for routing, sensitivity checks and topic-specific replies.
  Give the model room to change subjects, retire a failed bit and stay quiet
  on feedback. Preserve the historical two-call trial prompt for replay.
- Verified 858 offline tests and 124 subtests, including synthetic tagged and
  untagged requests, sensitive replies, implicit follow-ups and source checks.
  Compared the twenty long-room inputs before updating the offline prompt
  digest. All conversation data, choices and recorded answers stayed the same.
  Replayed the synthetic week, both humour sets and both conversation recordings.
  These checks exercise what the model receives and can return. They do not
  measure audience response. No live messages or awards were used as tests.
- Let Public Roo offer a specific first joke during an untagged exchange.
  Count short exchanges between different speakers as active and omit stale
  admin chatter from new topics. Split model passes, untagged follow-ups
  and name invitations in the aggregate diagnostics.
- Tag the verified meme uploader, explain confirmed funny-meme points in the
  original reply and describe the community's hundreds of ratings accurately.
  The reward scale and duplicate protections are unchanged.
- Passed 448 community tests, 124 subtests, 47 snapshot and integration tests
  and 35 deployment checks. Compared the 20 synthetic long-room cases before
  refreshing the offline prompt digest. The evidence, speakers, choices,
  cloud digest and recorded answers stayed unchanged. Replayed the synthetic
  week, original and held-out humour cases and recorded conversations offline.
  No live Slack posts or awards were used as tests.

## 2026-12-16

- Reconciled the 43 Run #19 failures: repaired saved-generation pricing and
  topic fixtures, restored actual RooAgent state in four callback fixtures,
  fixed a progress-helper generation argument and stale-result expectations,
  and fenced `write_first_article` before submission and after awaits so an
  accepted job cannot be lost or replace a newer workflow. Windows/Python
  3.11.9 checks passed for skill executor classes (38) and backend client
  (107). Price-consent had 53 passing cases; its remaining 49 collection or
  import failures, along with article-flow, callback integration, router
  wiring and internal-mention integration cases, are blocked by Unix-only
  `fcntl`. The Run #19 fixes still require Linux regression execution; no
  Linux pass is claimed.

- Preserve signed Content Factory confirmation action and declared arguments in
  trusted callback context, bypassing a second model route only after callback
  authentication, owner/location checks and strict schema validation. Make
  local confirmation ownership delivery-gated with the existing identity
  revision fence; offload direct Slack card delivery. Track publish outcomes as
  not-started, rejected, accepted or ambiguous and release fenced claims only
  for known non-submissions/rejections. Windows checks: callback regressions
  10 passed, skill executor 38 passed, backend client 107 passed, selected
  internal mention tests 11 passed, and skill behavior 7 passed. Full
  Content Factory/article, router-wiring, Slack/surface and agent integration
  coverage remains for Linux: Windows collection is blocked by Unix-only
  `fcntl` imports; no fake module was installed.

- Bind delivered article price confirmations to the captured Content Factory
  identity revision so superseded tokens cannot authorize submission; cover
  stale-owner rejection, scaffold prerequisite delivery and ambiguous publish
  interruption. The initial system Python 3.14 lacked Roo dependencies; the
  existing project Python 3.11.9 environment was then located and used for
  targeted tests. Windows still blocks main/article integration collection on
  Unix-only `fcntl`.

- Carry the click's saved workflow revision across price-refresh backend waits.
  Recheck before posting and at token binding, and invalidate a superseded or
  undelivered refresh token without changing the newer workflow owner.
  Five refresh-race cases, three pricing-generation cases, six publish outcome
  cases and 38 executor tests passed on Windows/Python 3.11.9. Syntax parsing
  and `git diff --check` passed; scaffold integration remains Linux-only due to
  `fcntl`.

- Fence delayed article-response state updates against the saved workflow
  generation. A stale accepted response now reports historical status without
  replacing the newer thread job or issuing delivery controls; delivery-mode
  cards carry the saved revision and callbacks compare it with trusted thread
  state. Late progress-message attachment uses the same atomic revision check
  after its backend await. The focused generation, stale-response, normal
  delivery, UI-retry and concurrent-update tests passed (18 passed) on
  Windows/Python 3.11.9.

- Calibrated the meme judge with eight reviewed contrasts from 343 community
  ratings, and added one disclosure below each reply and confirmed award.
  Verified 442 community tests, 124 subtests and 47 snapshot and room tests
  offline. The private calibration held out each ballot in turn. No live
  Slack posts or point awards were used as tests.
- Set the meme awards to 1, 2, 3, 4 and 10 points for scores from 6 through
  10. Checked each amount, the lower scores, concurrent retries, reposts
  and distinct submissions by one member.
- Added [Astra meme ratings](docs/community-conversations.md#meme-ratings)
  and limited high-score awards for MLAI's public meme channel. Verified
  both Slack upload formats through the offline Responses client, duplicate
  deliveries, changed uploads, concurrent claims and missing ledger receipts.
  The offline checks use synthetic media and scripted model decisions.

## 2026-12-15

- Public Roo now decides when to join a conversation and writes the line in
  one call. Added activity-based limits, thread interruption checks and
  anonymous counts for silence and delivery. Verified 379 community tests,
  124 subtests and 45 snapshot and room integration tests offline. Replayed
  the original 20 decisions against the updated prompt and synthetic history.
  These checks do not measure how often members will find Roo funny.
- Matched the committee note's indented reference layout. All 139 offline
  agenda and release cases passed, including retries against inline and
  nested references and checks for incorrect child blocks.
- Added requester names, one-sentence topics and linked references to
  [committee agenda items](docs/committee-agenda.md). Verified 136 offline
  agenda and release cases, including signed uploads, bounded summaries,
  legacy entries, repeated requests and exact Notion read-back.
- Fixed signed agenda requests starting with web links, including Slack's
  shortened display labels and threaded replies. Added aggregate routing
  diagnostics. Reproduced eight failures on the old parser, then passed 741
  offline checks including signed create, append and repeat requests.
- Added [committee agenda additions](docs/committee-agenda.md) for signed
  Slack mentions by approved members. Verified the Notion title and heading
  structure read-only. The new offline suite covers the dated note, link
  preservation, read-back, access checks, concurrent requests and interrupted
  writes. Added private channel validation, one-time credential installation
  and read-only production checks. All 82 agenda and release cases passed
  offline. The default is disabled and the deployment requires a separate grant.

## 2026-12-14

- Set the isolated GPT-5.4 mini worker's reasoning effort to `none`. A
  synthetic provider check reproduced the HTTP 400 with `medium` and
  returned a tool choice with `none`. Covered the generated task config
  and the existing defaults for other models.

- Enabled explicit per-channel Hermes rollout checks for a joined workspace.
  Verified channel isolation, bot membership loss, duplicate IDs, throttled
  readiness probes and public acknowledgement suppression with offline doubles.

- Used the four read tools directly in an isolated Hermes worker. With a
  synthetic broker and model the thread read took two model requests
  instead of three. Live provider acceptance remains unverified.

- Require a healthy Hermes broker before worker polls. Added six broker
  failure cases and a disposable Docker check for the broker and ACP startup.

- Added independent single-channel Hermes admission alongside public
  conversations. Tested mismatched grants, worker outages, credential
  removal and the fixed read-only readiness endpoint with synthetic data.
- Made Points Flex compatible with the original table without an automatic
  upgrade. Verified concurrent claims, retries, thread conflicts, deletion,
  expiry and write failures on disposable fixtures with unchanged SQLite
  schema versions and existing shares.
- Scoped the Community Roo reader, style and reply policy to verified rooms.
  Added a single-channel public release setting, a separate joined-public
  setting, rollback to off and read-only checks for older database layouts.
  Tested the rollout settings, isolation and synthetic Slack replies offline.
- Checked current channel access before using history and rechecked the
  question before sending a conversational answer. A failed preflight now
  restores the previous checkout and image without restarting live services.
  Added tests for withdrawn access, changed triggers, rollback and aggregate
  diagnostics that keep raw Slack logs out of public release runs.

## 2026-12-13

- Shared one anchored Slack context across the classifier and answer. Added
  scoped room history, multi-speaker follow-ups, native public Chat callbacks,
  and separate private Hermes task admission. [Verification and limits](docs/community-conversations.md)
  include replay, late edits, interrupted deliveries, and a synthetic week.
  No production switch, database schema or membership changed.

- Removed stock replies from room banter. A model can write a line from
  recent public context and a second pass can veto it. Admin and sensitive
  contexts get plain handling. [Replayed 24 synthetic conversations](tests/evals/community/)
  with recorded responses and checked the writer and editor offline.
- [Reviewed Community Roo](docs/community-roo-cloud-review.md) and added opt-in
  humour, per-request chat model selection and distinct bot speaker labels.
  Tested real routing and request construction with mocked transports.
- Bound room decisions to fresh evidence and added local draft reservations,
  durable revocation, registration watches and private help reminders. Offline
  checks cover concurrent access, restarts, pagination, changed audiences and
  late replies. No background listener, inference trial or delivery enabled.

- Delegated Content Factory callbacks now derive runtime identity from the
  authenticated callback context after saved-workflow ownership checks, so an
  intervening routing hint cannot drop it. Chat confirmation delivery now runs
  in a worker thread and binds ownership only after Slack confirms delivery.
  Windows regressions passed. Focused Linux run #14 passed (1 test); full Linux
  run #15 passed (639 tests, 0 failed). Both ran against pre-merge validation
  snapshot `b6ec7698b883e67fd956222fd516e8d9fb78e9fa` and do not validate this
  upstream merge.

## 2026-12-11

- Added an opt-in native boost route lookup for the shared Slack boost room.
  Offline tests cover paid mirrors, reviewed recaps and a pending bridge link.
- Content Factory confirmation preserves its declared action through routing.
  Publish clicks now keep verification and execution in one tracked task, release
  fenced reservations after known pre-submission failures, and retain them after
  ambiguous submissions. Content Factory now signals workflow establishment
  through its structured executor result before Roo rebinds saved identity;
  unavailable responses, failed validation and callbacks do not rebind it.
  Locally built article-direction and repeat-scan buttons now bind the new
  owner only after confirmed Slack delivery; backend-created jobs retain
  ownership even when notification fails. Chat's optional Slack reply follows
  the same delivery boundary. Offline callback, router and Chat tests cover
  stale confirmations, delegated identities and a complete publish retry
  through the agent and executor; Linux article-flow coverage remains to be
  rerun.
## 2026-12-08

- #boost-my-socials posts that were not a recognised MLAI event recap were left
  uncharged since 6 Dec when the classifier said "unclear" or "other_event", or
  when the model call failed. Every root now takes exactly one path: MLAI recap
  claims that match an MLAI-hosted event on MLAI's Luma calendar (last 60
  days) go to Points Admin review, everything else is charged as a boost. Roo
  logs `BOOST_ROUTE ts=… kind=…` for each root. Offline tests cover each
  classifier verdict, model failure, posts without a link, early and late link
  previews and duplicate charging.
- Added tagged thread awards for Slack and verified MLAI Chat commenters.
  Offline mention and delivery tests cover pagination, mixed identities,
  duplicate comments, permissions, ledger receipts, allowance failures and replay.

## 2026-12-07

- Mixed-group confirmations include opening-time guidance for profile attendees.
  Queued replies explain how each attendee gets their details, delayed receipts
  label counts as a snapshot, and availability distinguishes empty desks from
  bookable days. Tests cover immediate and delayed delivery, refusal privacy,
  and compatibility with availability responses that omit the booking flag.

- Shared batch attendee key handling across Roo's API client and retry store.
  The backend resolves attendees before booking and reuses the same key format
  for receipts. Passed 471 Roo checks and 50 backend booking API tests.

- Roo sends mixed Slack and MLAI Chat groups through one backend transaction.
  Retries preserve every attendee and the operation ID. Roo sends private
  receipts for Slack attendees and confirms recovered profile groups to the
  requester. Passed 543 focused Roo checks and 49 backend booking API tests
  covering opener selection, ledger rollback, replay, and legacy Slack batches.

- The initial review fix rejected mixed coworking groups before creating
  bookings, charges, or retry intents. Batch
  confirmations keep each attendee's cost in their private receipt, including
  when the requester attends. Passed 595 focused Roo tests across booking,
  points, backend-client, and delivery suites. Two allowance-routing failures
  in the broader points suite also reproduce on `origin/main`.

- Added tagged volunteer-time claims behind `ROO_POINTS_CLAIMS_ENABLED`
  (default off). One bounded model read decides whether the activity and time
  are clear; Roo asks only for what is missing, with buttons that MLAI Chat can
  tap, and files into the manual-time review queue with the event name.
  Refunds and non-volunteering keep the older flow. A back test of 349 past
  requests shaped the defaults. Offline tests cover filing, partial questions,
  taps, typed replies, duplicate events, corrections, cancellation, model
  failure and owner checks. See `docs/points-claims.md`.

## 2026-12-06

- Roo revisits unclear posts when Slack supplies a matching social preview.
  Preview evidence can open one admin review and recover early engagement
  confirmations. Tested immediate and delayed previews, old receipts, duplicate
  events, source identity and the boundary around paid promotions.

- Routed shared-channel posts through GPT-6 Luna with recent public MLAI Luma
  listings. Stored the classification per Slack root, resolved LinkedIn share
  URLs to one reward identity, and kept ambiguous decisions outside billing.
  Offline regressions cover named MLAI recaps, third-party events, promotions,
  model and calendar responses, duplicates, and the Hacks of Kindness short link.

## 2026-12-05

- App-attributed event photo claims in the shared boost channel exit before
  the startup charge path. The signed Slack routing test covers this case.

- Event photo reviews and startup boosts can run in the same Slack channel.
  Tests cover routing each kind of post and keeping existing reaction approval
  paths available. Public Roo deployment sets and verifies the channel IDs.

- Verified Chat self-requests phrased as “award me” now enter the pending
  review flow. Public Roo also sends the requester a private receipt when
  the backend confirms a Chat-origin approval. Offline tests cover the
  self-request, checkmark approvals and confirmation recovery.

- Public Roo queues 6 points for an MLAI event photo after an active Points
  Admin checks Roo’s review message. Other members can earn 2 points for
  confirming social engagement in the thread. Offline tests cover signed Slack
  approvals, role checks, early replies, duplicate links, and award retries.

## 2026-12-02

- Integrated router failure handling with attributed Slack context. Offline router
  and agent tests cover bounded failure codes, chat hints and resource handling.
  A regression test keeps editing advice intact across sentence boundaries.

## 2026-12-01

- Roo explains who opens the coworking space and where early arrivals can ask
  about opening time. Confirmations sent by DM link back to the booking channel
  when available. The 91 focused booking, retry, and private delivery tests passed.

## 2026-11-30

- Roo explains the Stone & Chalk access rule in immediate and queued refusals
  and adds the arrival reminder when the backend flags a booking.
  Checked with the focused coverage, date parsing, and backend-client tests.

- Fixed coworking refusal dates to use Slack bold formatting. Verified the
  single-booking and batch refusal text in the focused Roo tests.

- Verified Chat awards accept a purpose after the amount, such as “24 points to
  try coworking.” Award tests cover the canonical beneficiary and exclude people
  mentioned only in the purpose.

- The Public Roo deployment accepts GitHub settings for signed badge decisions
  and nominations and verifies the resulting flags. Missing inputs preserve
  the host's current badge configuration. The deployment tests cover the
  configuration and retention paths.

## 2026-11-29

- F01/F11: carry immutable source context through routing, response rendering
  and executors; keep Slack history outside system instructions and retain
  source attribution at the Content Factory handoff. Preserve actor/action
  gates, fill missing timezones without replacing explicit values, and log
  unsupported agenda dispositions. Review regressions verified implicit-chat
  suppression and provenance preservation; removed unused prompt scaffolding.
  Validation after review follow-up: offline WSL Python 3.11 workflow, 3,333 passing test executions
  (including repeated suites), one skipped and 77 deselected; skill lint,
  compilation and whitespace checks passed. User Slack checks and four
  gpt-4.1-mini adversarial probes passed; follow-up review found no blocker.
  PR cleanup removed the manual live probe and unrelated README change,
  and consolidated the fallback regression. Review follow-up screens general
  responses and router clarifications before delivery; all 142 targeted
  checks pass, including referrals without an agenda hint, normal drafts,
  clarification questions and current-request selection over stale history.
  Second follow-up: the screen also blocks prose referrals to channel names the
  model was shown: hyphenated channel mentions from the topic, purpose or thread
  anywhere, and the current channel (including single words such as
  "committee") or exclusive skill channels after a referral cue, so event and
  skill names stay usable. Router clarifications receive the skill channels,
  connect-users replies are screened, "best place to post" phrasing is caught,
  and "#1", "post-event" and generic send/move/go-to prose are no longer
  blocked. Names the model was never shown, in plain prose, are not caught;
  that scope needs maintainer agreement. Maintainer review kept the
  deterministic guard: "channel" and "DM" now count only after a referral cue
  ("ask in the committee channel", "continue in DMs", "DM the organisers",
  "send me a DM"), so explanations such as "draft a DM", "Roo works in DMs"
  or "join a channel first" are delivered unchanged. "This", "the same" and
  "the current" channel count as the current conversation; "send a DM" needs
  a named recipient; unknown names after "post/put/submit" must be within two
  words, so "post it on LinkedIn to promote the event" is delivered. Agenda
  replies quote earlier text as the requester's only when the requester ID is
  known. Known limits: "share files in DMs", "try Canva for the slides" and
  "submit it to get feedback" are still replaced; referrals to people ("DM
  Callum", "message the organisers directly") and unknown names further from
  the verb are not screened.
  Targeted request-context, reply, trust-boundary, routing and executor suites
  pass on Windows Python 3.11 (one pre-existing POSIX-only `fcntl` import
  failure). Hosted CI and maintainer review remain pending; downstream Content Factory
  prompt roles and other models remain outside the verified scope.

- Badge review fixes. Nominations are accepted only in a DM to Roo; in a
  channel Roo asks for a DM and sends nothing to the backend. The intercept now
  claims only commands whose leading mention is this Roo, and `@Roo badge`
  questions keep normal routing. Reasons need 3 to 500 characters, as the
  backend requires; role and account-lookup refusals share one reply. Approve
  and Skip map `ineligible` and `version_conflict`. The rollout order for the
  two button flags is documented. Tested with the nomination and button suites
  and the main deploy pytest group.

- Badge nominations (Roo side, off by default). `@Roo badge @person <id> for
  <reason>` sends a committee nomination for a Confirm badge to the backend and
  answers only the nominator; the reason is never posted. Flag
  `BADGE_NOMINATIONS_ENABLED`; see `docs/badge-proposals.md`. Tested with the
  new nomination suite and the main deploy pytest group.

- Badge proposal buttons (Roo side, off by default). Signed Approve and Skip
  buttons in the daily badge report are verified (signature, expiry, decision,
  clicker) before the backend decides. Flag `BADGE_SLACK_ACTIONS_ENABLED`; see
  `docs/badge-proposals.md`. Tested with the new button suite and the main
  deploy pytest group.

- Office Manager removal (Roo side). Removed the Office Manager runbook and
  collapsed the README note to one line; the Victor runbook no longer repeats
  the Office Manager text. Cancelling a historical Office Manager booking now
  gets a plain reply when the backend refuses it with 409
  `historical_booking`; other refusals keep their existing handling.
  Historical free booking receipts are still accepted. Tested with the
  surface-security and coworking client/executor suites.

- Boost admissions keep retrying while mlai-backend answers 503
  `native_mirror_pending` for an MLAI Chat post whose Slack mirror is still
  being linked. Roo now retries at the backend's `retry_after_seconds` until its
  `retry_window_seconds` (15 minutes) plus two minutes have passed, instead of
  blocking after five attempts. It posts no "approval is pending" thread reply
  for this case. Other 503 answers keep the existing retry budget. The boost
  moderation and backend client suites passed 120 tests.

## 2026-11-27

- Studio payment burndowns list all verified projects and show recorded work
  awaiting paid-hour credits or the remaining credits. Unavailable project
  hours are labelled in partial reports. Routing coverage includes requests
  for unpaid hours across all of a client's projects.

- Studio worker-breakdown requests render a monthly contributor chart from scoped
  report rows. A private worker watches new chart requests while finance and
  scheduled reports run. DM requests receive the chart in their originating
  private thread after recipient verification. Tested the original Slack wording,
  trailing months, partial and unallocated hours, queue wakeup and delivery retries.
  The Studio, timesheet, invoice worker and payment reminder suites passed 926
  tests. The skill executor suites passed 34 tests and the skill linter passed.

## 2026-11-26

- F03 Phase 2 returns four allowlisted failure codes based on SDK/HTTPX
  exception types. Router logs, repair prompts and fallback error logs discard
  exception details. A bounded chat hint reaches rendering without treating a
  model-selected capability limit as a verified TaskOutcome or provider outage.
  Phase 1's strict validation and response suppression remain intact. Added
  isolated CI invocations and documented the interim contract in README.
  Regressions reproduced 47 expected failures against the hash-verified Phase 1
  source; two boundary controls passed. Final isolated checks: 39 router,
  46 agent wiring, 15 agent plumbing, 19 addressing, 6 Admin routing, 4 catalog,
  8 LLM adapter and one affected caller test (138 passed). Dummy credentials,
  disabled dotenv and blocked service connections; no service or POSIX-lock
  calls. Validation used Windows Python 3.14 and the supported OpenAI 2.54 SDK.
  Python 3.11/3.12 and full Linux CI remain to validate. Durable task identity,
  authorised retry and F02's verified unsupported outcome are still outstanding.

- F03 Phase 1 rejects unknown or missing router actions on both attempts,
  and applies the existing implicit-chat suppression guard to router failures.
  New regressions first reproduced six expected failures. Offline checks passed:
  15 router, 21 agent wiring, 15 agent plumbing, 19 addressing and one affected
  validator-caller test (71 total), with dummy credentials and no service
  connections. Windows Python 3.14 needed an import-only POSIX locking stand-in;
  no locking calls occurred. F02, durable retry identity, safe failure codes
  and fallback-reason rendering remain outside this phase.

- Audited draft Roo PR #341 against the contributor report waiting notice.
  Its 59 contributor, refresh and daily-worker tests passed. A separate
  offline queue check reproduced the three simultaneous review gaps and zero
  chart uploads. The [source fix plan](plans/2026-11-26-studio-contributor-report-source.md)
  records the remaining backend, worker and private review work.

- On-demand contributor charts use a signed hours source independent of
  customer payment verification. The worker verifies scope, review coverage
  and the frozen cutoff. Client balance reports now account for verified
  credit notes without converting their value to purchased hours.

- Contributor chart footers show the complete review cutoff and latest
  included work date from the signed report. Tests cover both exports.

## 2026-11-25

- Points Admin promotion, revocation and allowance changes require a configured
  member/workspace pair and verified Slack actor context. Roo forwards that
  context with its dedicated service key; missing or invalid configuration
  denies access. Environment examples, production deployment wiring and rollout
  guidance cover matching backend settings. Focused offline authorization,
  client and existing command tests cover both allowed and denied requests.
  Validation: 146 authorization/client/identity tests and 11 management-command
  tests passed; deployment YAML/shell syntax and `git diff --check` passed.

## 2026-11-23

- Roo retries rejected Boost My Startup deletions from its durable admission
  store and checks for due removals when the same post is edited. Offline
  moderation tests cover Slack timeouts, restarts, file shares and edits
  without a second points charge. After Slack confirms removal, Roo retries
  handing it to the Chat bridge until the backend acknowledges the receipt.

- Studio hours reports can chart hours by contributor across a client's
  projects or for one verified project. The bars and cumulative lines use
  the same work rows as the detailed report. Offline tests cover source
  attribution, date coverage, project grants and private delivery retries.

## 2026-11-21

- Roo accepts volunteer-time requests and direct awards through native Slack
  forms. Tests cover duration presets, exact credits, draft identity and
  recovery of private review messages.

- Public Roo recovers Slack approval confirmations from the backend queue after
  a restart. Retries check the original thread and bridge receipt before
  posting again. Offline points tests cover the missing-message and lost-receipt
  cases alongside the existing reaction approvals.

## 2026-11-20

- Large meeting requests reconcile tasks and update evidence in separate
  bounded groups. Roo attaches the original action evidence in code, keeps
  duplicate checks across groups, and combines anchored facts into one update.
  Publication requires consistent, explicitly reported project health.
- Combined update requests recognize “extract and assign” as a request for
  proposals with suggested owners. Large meeting reconciliations preserve
  source evidence and all shortlisted issue IDs while shortening issue
  descriptions to fit the context budget. Large reconciliations have a
  bounded three-minute inference deadline, including structured retries.
- Preserved grounded new commitments when the project inventory only has
  non-exact keyword matches. Exact-title matches, explicit issue relationships
  and backend write checks still apply. The extended offline repeat-meeting
  replay covers repeated work and an optional invitation. Roo prioritizes
  delivery progress in drafts, matches a supported full name before partial
  names, and retries unverifiable transcript quotes at smaller scopes.
- Roo reconciles transcript commitments with paged Linear project history before
  drafting an update or suggesting tasks. Sol reads each source once. Opted-in
  projects use Astra for complex reconciliation. Linear publication requires
  explicit intent and evidence of project health. The backend rechecks meeting
  proposals at approval and uses durable receipts to recover uncertain writes.
  Offline replay covered a first meeting, a paraphrased repeat with one new
  deliverable, and an unchanged resubmission.

## 2026-11-19

- Roo always answers an explicit @Roo mention again. Once #327 fixed the
  addressing classifier's model calls, the classifier could veto direct
  mentions at 90% confidence, and in a 14:10 burst of "@Roo book" requests in
  #cowork-and-chill-melbourne it silently skipped three. The model now only
  decides implicit follow-ups. The deterministic check still ignores mentions
  that teach the command ("you'll need to say @Roo topup"). Removed the unused
  `ROO_CONTEXTUAL_INDIRECT_MENTION_CONFIDENCE` setting. The full `tests/roo`
  suite passes offline: 3256 passed.
- Roo now shows the numbers when a booking or award fails for lack of Roo
  Points: "Not enough Roo Points: **3** available, **8** needed. DM Roo
  `topup` to add more." Previously Roo hid the numbers and said only "There
  are not enough Roo Points for this action". A booking rejected on a
  background retry also keeps its shortfall (`insufficient_points:3:8`)
  instead of saying only "contact an MLAI admin".
- Coworking confirmations in the channel now show the remaining balance
  ("Balance remaining: 9 points", or "Their balance: 13 pts" for admin
  check-ins). Before, it went only by DM. A check-in by MLAI profile uses the
  backend's new `points_balance`. The full `tests/roo` suite passes offline:
  3255 passed.

## 2026-11-18

- Updated OpenAI model roles and migrated GPT-6 tool selection to Responses. Added request-shape coverage for required tools and optional arguments.

## 2026-11-17

- Admins can check in MLAI Chat members who have no linked Slack account.
  Bridged coworking check-ins take targets only from the backend-verified
  recipients. A recipient without a Slack ID is booked by MLAI profile through
  the backend, which re-checks the Points Admin role. Model-extracted names are
  no longer treated as Slack IDs: previously "book in @Isaak" queued an endless
  retry for `slack_user_id="Isaak Eriksson"`. Backend profile booking deploys
  first. 72 coworking, 54 bridge-mention, 11 admin-batch, 158 points/internal
  and 71 skill-contract tests pass offline.

## 2026-11-16

- Standard-price coworking confirmations link to the Pulse update editor in MLAI
  Chat. Eleven offline coworking booking regressions passed.

## 2026-11-09

- Initial F01 checkpoint (`d6cd932`): general-response prompts now receive the
  current Slack channel ID. Added prompt-capture and fallback wiring coverage;
  registered context and wiring suites as separate CI commands. Workflow YAML
  and paths checked; all 24 targeted tests passed locally in separate Python
  3.11 processes with synthetic configuration. This was an initial checkpoint;
  subsequent F01/F11 validation is recorded in the 29 November entry above.

## 2026-11-05

- Added verified MLAI Chat link-love replies in the configured boost channel,
  including members without Slack accounts. Reward-only resolution preserves
  completed delivery proof, account/device consent, channel allowlists, self
  reward rejection, signed-event retries and canonical recipient keys. Names
  are escaped for notifications. No schema changes. Offline regression checks
  cover bridged/native replies, restarts, duplicates and the prior DM path.
- Fixed Slack manual award replies claiming success when every recipient was
  rejected. Replies now distinguish confirmed, partial, rejected and unconfirmed
  outcomes, show recognized backend rejection reasons, and keep raw diagnostics
  and private balances out of public replies. Existing allowances, request
  idempotency and recipient DM/replay behavior are unchanged.
- Added 27 offline award-result regressions to the deployment gate; all pass.
  The pre-fix run reproduced 17 reporting failures. Another 91 award/privacy
  regressions pass. The independent review found local validation errors were
  incorrectly marked uncertain; a typed client rejection preserves `ValueError`
  compatibility while distinguishing preflight failure from response decoding.
  Six real-client regressions reproduced that finding before the fix; all 125
  result/client checks pass. See the [approved plan](plans/2026-11-05-award-result-reporting.md).

## 2026-11-02

- Removed the redundant monthly chart axis title, which overlapped source
  notes when seven or more month labels rotated. Existing chart and daily
  refresh regressions cover the renderer; the live seven-month chart was
  inspected during the daily refresh rollout.

- Daily Studio publication now refuses to overwrite a newer finance snapshot
  or manual work review, including a review published while charts render.
  A synthetic race regression verifies the newer file remains unchanged.

- Added an opt-in daily 06:00 Melbourne private Xero refresh with durable
  per-owner/day receipts, provider backoff, atomic publication and chart files.
  Latest on-demand views distinguish current finance from reviewed work and
  pending invoice emails; Friday reports retain strict source coverage gates.
  Expense reimbursements remain cash without creating purchased-hour credits.
  Synthetic tests cover restart deduplication, failed publication, source scope,
  partial data, receipt allocation, month/year rollover and both DST changes.
  The complete 884-test reporting/worker selection passed; subsequent partial
  rendering and manual catch-up cases pass in the focused daily/finance suite.

- Fixed on-demand Studio hours and purchased-hours reports bypassing the
  enabled private source refresh. Each permitted finance owner now gets a
  signed preparation at the request cutoff; delivery retries reuse the frozen
  projection. Historical fallback cannot replace a failed live read. Missing
  coverage and provider rate limits produce specific durable notices. Source
  timestamps and coverage are validated independently of readiness claims.
  All 722 Studio/timesheet regressions pass with synthetic credentials, including
  new on-demand, multi-owner, access, stale-source and retry cases. Production
  diagnosis and remaining source dependencies are recorded in
  [the incident note](docs/incidents/2026-11-02-studio-source-freshness.md).

- Added reviewed agreement-based Studio allowance cycles, anchored to the
  commencement date with monthly renewal, capped rollover consumed first and
  expiry after one cycle. Calendar usage remains separate; summaries, charts
  and cycle CSVs use the same calculation and opening history. Missing task
  evidence withholds affected balances/rollover. New owner setup can require
  signed agreement provenance and exact project scope, with an explicit Mark
  Ghiasy exemption preserving existing behavior. Study Nash's approved terms
  are 16 October commencement, 40h/month and 50% rollover capped at 20h.
  All 635 targeted reporting, source, finance, access and cycle tests pass with
  synthetic credentials; chart layout visually checked. Private configuration
  and production verification are part of the authorized release handoff.

- Extended explicit owner effort reviews to bind a size label added before
  first completion, preserving the existing same-event default. The selected
  label must be present at completion, both history events must match, and
  incomplete tasks remain excluded. This supports Sam's confirmed M review for
  Alan's remaining ambiguous October task: Alan 5.25h plus Shan 2.75h, 8h
  across nine completed tasks. All 299 targeted reporting, grant isolation,
  finance-overlay and burndown tests pass with synthetic credentials.

## 2026-10-30

- Repaired Study Nash project-name selectors after production routing passed
  the project title as the client filter. Added explicit verified project aliases
  to the private owner mapping without changing project access, and regression
  checks for the exact queue-to-DM route and cross-client denial (106 targeted
  tests passed). Recovered the latest original rejected request with its actor,
  selector and earlier notice receipt preserved; Slack confirmed the summary,
  usage/burndown charts and exceptions export delivered privately.
- Added an explicit, private Linear source policy and project-history boundary
  for Study Nash usage reports, with monthly base-allowance task burndowns.
  Preserved other clients' reviewed sources, private delivery and access checks;
  missing task evidence remains partial or blocks the report.
- Adapted the new reporting tests and documentation to the consolidated
  repository layout. All 551 reporting, chart, balance and routing regressions
  passed with synthetic credentials; added the new source-policy and burndown
  suites to the isolated reporting CI group (768 passed) and validated
  documentation links.
- Activated the approved single-project mapping and reporting grant, preserving
  other client mappings, schedules, queue/data volumes and Public Roo's current
  application image. The updated worker and restarted Public Roo passed health
  checks; a report preview reads Linear without posting a Slack test message.

## 2026-10-28

- Fixed the Roo account-link rollout gate to query dependency health inside
  the running container with an eight-second timeout. It no longer relies on
  host Python or a private health route being exposed by NGINX. Preserved
  capability validation and rollback, checked the running release and flag,
  and added a public dependency-health 404 check.
- Verified the deployment probe with offline shell/HTTP boundary tests,
  including disabled flags, transport and contract failures, and mismatched
  runtime release/flag values: 26 deployment tests and 45 account-link tests
  passed. Full isolated regression checks run in the release workflow.

## 2026-10-22

- Moved the coding-agent guide, Roo Code reconciliation rule, and Roo agent
  setup note into `agents/`. Kept `AGENTS.md` and
  `.roo/rules/00-mlai-reconciliation.md` as symlinks so agent discovery and Roo
  Code rule loading still work. Updated the README link.
- Reviewed `.github/workflows/deploy-admin-production.yml` (findings only; no
  workflow change): add SSH host fingerprint verification, pin the SSH action,
  constrain the dispatch secret to a single-line format, and make Public Roo
  environment updates atomic.
- Classified the routing, bridge, and Slack-to-Linear plans and routing audit
  as historical design records rather than coding-agent instructions. The
  plans now live in `agents/plans/`; the audit lives in `docs/`.
- Moved the Luma–Stripe–Xero reconciliation plan to `agents/plans/`, updated
  its references, and instructed coding agents to put new plans there.
- Removed the unused root `pyproject.toml` and `uv.lock`. They were untracked,
  had no application dependencies, and specified Python 3.12 while Roo runs on
  Python 3.11.
- Moved the historical routing probe to `scripts/`, marked its limitations,
  and updated references. Its cases remain in the current routing eval set.
- Scoped the Roo Code reconciliation rule to the reconciliation workspace and
  updated its setup instructions and file paths.
- Added an opt-in, localhost-only NGINX proxy for testing the authenticated
  Public Roo mention endpoint with Postman.
- Fixed the Postman proxy mount, disabled background automations for local
  testing, generated a local endpoint key, and applied the approved Roo SQLite
  v3 migration. Roo readiness and proxy authentication checks pass. Started
  local backend web/PostgreSQL and applied its 364 migrations after approval;
  backend readiness and the no-pending-migrations check pass. Verified an
  authenticated Postman greeting returns HTTP 200 using the development
  OpenAI key, with no Slack reply.
- Added an importable local Postman collection with readiness, agent, and
  authentication checks, parameterized URLs, and an empty API-key variable.
- Documented Postman startup, import, variables, troubleshooting, and shutdown
  in `postman/README.md`.
- Added `roo-standalone/scripts/run_evals.sh` with offline routing gates and explicit live
  routing/addressing modes, plus an eval guide describing datasets and limits.
  Verified shell syntax and all three offline routing gates in Docker.
- Repaired the root `AGENTS.md` symlink after the instructions folder moved to
  `.agents/`; updated the README entry point.
- Consolidated application/bridge tests and routing/addressing evals under
  `tests/`, with a shared pytest configuration and `tests/run_evals.sh`.
  Moved Compose and NGINX into `infra/`; updated workflows, operations scripts,
  documentation, and relative mounts. All 90 test modules pass individually;
  eight Compose configurations render and production NGINX syntax passes.
  Deployment caveat: an existing server checkout using `roo-standalone/`
  needs a transition for local env/data paths and rollback before deployment.
- Moved quest documentation to `docs/QUESTS.md` and marked its handler as
  inactive. Verified linked source paths; no runtime changes.
- Moved the application Dockerfile into `infra/`, preserving the `roo-standalone/` build
  context; updated all six Compose builds, the security test reference, and docs.
  Consolidated application/bridge ignore rules into root `.gitignore`, including
  local env files, caches, and editor files while retaining env templates.
  Validated all six rendered build paths, ignore behavior, and diff whitespace.
- Rebuilt the relocated Dockerfile and restarted local Roo/Postman successfully.
  Offline evals: 3 passed. Public CI test groups: 2,013 passed; Admin: 213;
  payment reminders: 85. The Docker-only queue test skipped inside the image
  passed separately against the host Compose CLI. Python compilation passes.
  Roo readiness returns 200, missing authentication returns 401, unknown proxy
  routes return 404, and NGINX syntax passes; backend/database remain healthy.
  No migrations, live model evals, Slack actions, or production deployment run.
- Fixed the reported coworking clarification for “Thursday, 22 October from
  1pm to 5pm”: the parser incorrectly counted weekday and calendar date as
  separate dates. Matching weekday/date pairs now resolve together; conflicting
  weekdays, invalid dates, and multiple-date requests still require clarification.
  All 180 date/booking regression tests pass offline, including the exact report
  with absent, ISO, and natural-language router dates. No real booking made.

- Restored the application directory name to `roo-standalone` and updated CI,
  Compose, test imports, scripts, and documentation. Kept tests and infrastructure
  in their dedicated folders. Deployment now discovers the previous Compose
  layout when capturing rollback state and restarting the bridge.
  Validation: 41 targeted deployment/skill tests passed; all Compose profiles
  rendered with empty test environments; workflow YAML and SSH shell syntax
  checks passed. No deployment or live service calls performed.

- Updated article quote consent PR #302 for current `main`: preserved the
  executor facade and ported the gate into `ContentFactoryExecutor`; moved its
  documentation/tests into the current repository layout and retained the
  isolated CI consent group. Article/client/Chat regressions: 269 passed;
  executor regressions: 34 passed; surface boundary checks: 30 passed; Slack,
  internal-mention and backend-identity regressions: 58 passed. Skill
  configuration lint and Python compilation pass. Verified the quote/replay
  contract and Chat bridge action in backend deployment `faaeac1`, plus the
  desktop/mobile action allowlists on Chat main. Sam authorised admin merges
  of #311 and #302 on 30 October; no database migration is part of this change.

- Added private, owner-scoped effort reviews for Study Nash's two conflicting
  October task labels, using the S and XS sizes confirmed by Sam. Each review
  must match its historical project and first-completion label-change event;
  ambiguous unreviewed work stays excluded. Staff views inherit only granted
  reviews, and review changes invalidate saved deliveries. Summaries, detail
  and CSV explain the reviewed size basis. All 286 targeted policy, reporting,
  isolation, finance-overlay and burndown tests pass. A complete production
  source read found five eligible October tasks: 2.75 estimated hours after
  correction, versus the previous partial 1.5 hours. No additional eligible
  October completion explains the proposed 5 hours.

- Fixed Public Roo ignoring owner-authored MLAI Chat DMs marked with Slack
  bot/app metadata. Private delivery verification now precedes normal routing,
  binds the signed body to the acknowledged digest and canonical owner, and
  preserves source-based award/reply idempotency and durable retries. Unrelated
  bots and Admin Roo cannot delegate through this path. Backend deploys first;
  historical requests are not replayed. Offline validation: 73 private/public
  bridge tests, 87 points-award tests and 77 Slack/identity/private-delivery tests
  passed; skill lint passed. Companion backend: 87 database-free authorization,
  provider receipt and mention tests passed; model checks show no migrations.

- 2026-11-14. Private Studio reports validate submitted work and cached finance
  independently, preserve strict weekly checks and display the last verified
  receipt. Synthetic source, daily refresh and chart tests cover the new path.

- 2026-11-29. Preserve pending Chat boost mirror retries through the backend's
  full delivery window and across worker restarts. Approval confirms the earlier
  Chat debit. The boost moderation and backend client suites passed locally.

- Added explicit composer commands to Public Roo with a conversation-free payload,
  verified award recipients and duplicate suppression. The internal mention and
  Chat award suites passed with synthetic accounts.
- Reloaded bind-mounted NGINX configuration when the route files change so the
  private command and public isolation checks see the exact deployed proxy.
