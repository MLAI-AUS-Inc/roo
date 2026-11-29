# Badge nominations and proposal buttons

Two Public Roo features for the badge system. Both are off by default and stay
off until the matching backend endpoints are deployed.

## Nominating someone for a Confirm badge

```text
@Roo badge @person <badge id> for <reason>
@Roo badge @Sam community.welcome for helping new members at the meetup
```

Use Slack's real Roo mention and pick the person from the mention picker. Roo
handles the command before AI routing, in a channel (from the `app_mention`
event) or in a DM to Roo (from `message.im`). Every reply is private to the
person who sent it. The reason is sent only to the backend, which stores it on
the proposal; Roo never posts it. Slack mention and broadcast tokens are removed
from the reason first.

The backend decides who may nominate (superuser, admin or committee) and which
badges accept nominations (the Confirm badges). Roo checks only the command
shape, refuses self-nominations, and limits the reason to 500 characters. Each
Slack message carries one idempotency key, so a redelivered event cannot create
a second proposal.

Backend call: `POST /api/v1/community-chat/volunteer/internal/badge-nominations/`
with the Roo API key and
`{nominator_slack_user_id, member_slack_user_id, badge_id, reason, idempotency_key}`.
Roo understands the outcomes `proposed` and `exists`, and the refusal codes
`not_permitted`, `nominator_not_found`, `member_not_found`, `unknown_badge`,
`not_confirm_badge`, `ineligible`, `self_nomination_forbidden`,
`invalid_reason` and `badges_disabled` (as `error` in the JSON body).

Setting: `BADGE_NOMINATIONS_ENABLED` (default `false`). With it off, the
command gets Roo's normal routing, exactly as before.

## Approve and Skip buttons in the daily badge report

The backend signs each button value when it builds the report. A click arrives
at `/slack/actions` with `action_id` `badge_proposal_approve` or
`badge_proposal_skip`. Roo checks:

1. the Slack request signature (as for every action),
2. the token signature with `BADGE_ACTION_SIGNING_SECRET`, and its expiry
   (at most 72 hours),
3. that the token's decision matches the button, and
4. that the person clicking is the person the report was sent to.

Then Roo calls
`POST /api/v1/community-chat/volunteer/internal/badge-proposals/<uuid>/decision/`
with `{slack_user_id, decision, token}` and the Roo API key. The backend checks
the token again, resolves the Slack id to an account, re-checks the admin role
and that the approver is not the nominator or the member, and returns
`{outcome}`. Every reply is private and leaves the report message unchanged.

The token format is documented in `roo-standalone/roo/badge_actions.py`; the
backend must issue the same format.

Settings: `BADGE_SLACK_ACTIONS_ENABLED` (default `false`) and
`BADGE_ACTION_SIGNING_SECRET` (shared with the backend, at least 32
characters; startup refuses the flag without it). Until the flag is on, the
report should use the v1 Review link buttons.
