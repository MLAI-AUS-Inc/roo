# MLAI Chat coworking replies

Public Roo's existing bearer-authenticated `POST /api/mention` supports an
optional `post_reply: true` for the MLAI Chat coworking bridge. Existing callers
retain the response-only behavior when this option is absent.

The option requires a UUID `request_id`, a Slack member `user_id`, public Slack
`channel_id` and `thread_ts`. The backend obtains the member from the signed
MLAI Chat sender's verified account link, posts/checkpoints the Slack root, and
passes a frozen-date command such as `Please book me in on 2026-09-08.`. This
uses Roo's existing coworking shortcut and booking checks.

Roo posts its result using its own Slack identity, the provided root thread and
a stable `client_msg_id`. `suppress_post` responses retain their normal delivery
behavior. Empty responses and Slack failures return 503 instead of a delivered
acknowledgement. Successful handling returns `reply_delivered: true`; this
acknowledges the reply, not a successful booking. The reply may explain that a
booking is unavailable or still pending.

The endpoint stays disabled on Admin Roo, and on Public Roo when
`INTERNAL_MENTION_API_KEY` is unset. The backend's
`ROO_INTERNAL_MENTION_API_KEY` must match this Public Roo service credential.
Deploy this endpoint before enabling the backend handoff. No administrative key
belongs in this flow. No live service or booking is used by the new tests.

Run `roo/tests/test_internal_mentions.py` and `roo/tests/test_slack_security.py`
with synthetic test settings to cover the reply contract, preserved bearer and
surface gates, and the existing coworking shortcut.

## Last committee opener cancellation

When the cancellation API returns HTTP 409 with
`code: last_committee_cancellation_blocked`, Roo displays the backend's full
instructions. The committee member first seeks a replacement who books the
same date. If nobody can open, they notify attendees in
`#cowork-and-chill-melbourne` and privately, then ask everyone to cancel their
own booking.

The backend unlocks cancellation when an eligible replacement is booked or no
other bookings remain. Roo does not ask for proof of notifications, send those
notices, or automatically cancel attendees' bookings. A refusal does not report
successful cancellation or a refund. Refunds retain the existing cutoff rules.

## Public request for an opener

When a Roo booking receives the backend's `committee_booking_required` refusal,
Roo keeps the existing reply to the requester and also posts a new top-level
notice in the configured coworking channel:

> Committee opener needed for **[date]**. A member couldn’t book because no
> committee member is booked yet. If you can open, please book that date so
> others can book too.

The destination is `COWORKING_REPORT_SLACK_CHANNEL_ID` in
`COWORKING_REPORT_SLACK_TEAM_ID`; configure these as the Slack workspace and
public `#cowork-and-chill-melbourne` channel. Roo checks its bot token's workspace
before posting. It never uses the requester's source channel as the destination
and does not post member identities, balances, or group mentions.

The notice covers direct, profile, group and queued Roo booking refusals.
Confirmed receipts under `coworking-coverage-notices/` beside
`COWORKING_INTENTS_DB_PATH` limit posting to once per booking date across users,
retries and restarts on the shared data volume. Slack receives a stable message
ID for an ambiguous retry. A failed notice leaves the member's reply intact;
another refusal can retry it. There is no separate delivery worker for notices.
Past dates are skipped. A notice reports a refused attempt; it is not a live
availability display and is not automatically edited if a committee member books.

`COWORKING_COVERAGE_NOTICE_ENABLED` defaults to true. Set the matching GitHub
repository variable (or the local environment value) to false to stop these
notices. Missing channel configuration or Admin Roo also disables posting.
The existing data volume holds file receipts; no database migration is added.
Bookings through Chat's native **Book today** endpoint do not pass through Roo
and are outside this notice path.
