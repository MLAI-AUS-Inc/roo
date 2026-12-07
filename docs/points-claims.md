# Tagged volunteer-time claims ("@Roo points for ...")

Members claim volunteer time by tagging Roo in a shared channel or thread, in
Slack or from MLAI Chat. Roo files the claim in the same manual-time review
queue as the `/roo request points` form, so Points Admins review both the same
way and every request carries an activity, minutes and, where given, the event.

## How a claim runs

1. `request_points` (including "award me N points" self-requests) calls
   `points_claims.start_claim` when `ROO_POINTS_CLAIMS_ENABLED` is on.
2. One structured model call (`ROO_POINTS_CLAIM_MODEL`, default `ROUTER_MODEL`,
   bounded by `ROO_POINTS_CLAIM_TIMEOUT_SECONDS`) reads the message against the
   backend catalogue: kind, event, clear activity ids, likely ids and stated
   minutes. Points amounts in the message are ignored; Roo is 1 per 10 minutes.
3. Refunds, corrections and non-volunteering messages return to the older
   free-text request flow unchanged.
4. If the activity and time are both clear, Roo files the request in its first
   reply. Otherwise it asks only for what is missing: up to four likely
   activities plus "Something else", and the catalogue's time choices plus
   "Other". "Volunteering at <event>" always asks for the role, with
   "Helped at an event (general crew)" offered first.
5. Taps update the same message. Typed answers work in the thread: Slack
   members can reply plainly, MLAI Chat members reply with @Roo. A reply after
   filing can correct the claim (Roo withdraws and refiles it) or "cancel" it.
6. If the model call fails, Roo still asks both questions with default choices.

MLAI Chat shows the buttons as chips through the existing Roo card actions
(`/api/chat-actions`); the backend allowlist must include
`points_claim_(activity|time)_N` before Chat taps reach Roo.

Open claim state (one per member per thread, 30 minutes) lives in the
`points_claims` and `points_claim_replies` tables of the Slack receipts SQLite
file, created on first use like the meeting-room clarification table.

## Release order and switches

1. Backend: event/source fields, the `event.crew` activity, the `withdraw`
   operation and the Chat allowlist. No migration.
2. Roo with `ROO_POINTS_CLAIMS_ENABLED` unset or `false`.
3. Turn on the GitHub variable `ROO_POINTS_CLAIMS_ENABLED=true` and redeploy.
   It needs the existing `ROO_MANUAL_TIME_*` settings and the backend's
   `ROO_MANUAL_TIME_ENABLED`.

Logs: `POINTS_CLAIM_READ` (model latency), `POINTS_CLAIM_FIRST_REPLY`
(tag-to-first-reply time and what was asked), `POINTS_CLAIM_SUBMITTED`,
`POINTS_CLAIM_HANDED_BACK`, `POINTS_CLAIM_READ_FAILED`.

Tests: `tests/roo/test_points_claims.py` and
`tests/roo/test_points_requests.py -k claim_flow`.
