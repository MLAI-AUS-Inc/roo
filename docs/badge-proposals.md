# Badge nominations and proposal buttons

Public Roo features for the badge system. They are off by default and stay off
until the matching backend endpoints are deployed.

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
