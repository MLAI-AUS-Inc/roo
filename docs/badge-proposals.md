# Badge nominations and proposal buttons

Two Public Roo features for the badge system. Both are off by default and stay
off until the matching backend endpoints are deployed.

## Nominating someone for a Confirm badge

```text
@Roo badge @person <badge id> for <reason>
@Roo badge @Sam community.welcome for helping new members at the meetup
```

Send it in a DM to Roo (`message.im`), using Slack's real Roo mention, and pick
the person from the mention picker. Roo handles the command before AI routing,
and only when the leading mention is this Roo; a message that starts by
mentioning someone else, or a question such as `@Roo badge progress?`, keeps
normal routing. Nominations are private (some Confirm badges, such as
`studio.apply`, are private badges), so in a channel (`app_mention`) Roo sends
nothing to the backend and privately asks the sender to use a DM instead.
Every reply is private to the person who sent it. The reason is sent only to
the backend, which stores it on the proposal; Roo never posts it. Slack mention
and broadcast tokens are removed from the reason first.

The backend decides who may nominate (superuser, admin or committee) and which
badges accept nominations (the Confirm badges). Roo checks only the command
shape, refuses self-nominations, and requires a reason of 3 to 500 characters
after whitespace is normalised (the same rule as the backend). Each
Slack message carries one idempotency key, so a redelivered event cannot create
a second proposal.

Backend call: `POST /api/v1/community-chat/volunteer/internal/badge-nominations/`
with the Roo API key and
`{nominator_slack_user_id, member_slack_user_id, badge_id, reason, idempotency_key}`.
Roo understands the outcomes `proposed` and `exists`, and the refusal codes
`not_permitted`, `nominator_not_found`, `member_not_found`, `unknown_badge`,
`not_confirm_badge`, `ineligible`, `self_nomination_forbidden`,
`invalid_reason` and `badges_disabled` (as `error` in the JSON body).
`not_permitted` and `member_not_found` get the same reply, because the backend
resolves both Slack accounts before it checks the nominator's role; a distinct
reply would let anyone learn whether another member has linked MLAI Chat.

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
Roo understands the refusal codes `already_decided`, `version_conflict`,
`ineligible` (the member can no longer receive the badge),
`self_approval_forbidden`, `nominator_cannot_approve`, `not_permitted`,
`account_not_found`, `not_found`, `expired_token`, `invalid_token` and
`badges_disabled`.

The token format is documented in `roo-standalone/roo/badge_actions.py`; the
backend must issue the same format.

Settings: `BADGE_SLACK_ACTIONS_ENABLED` (default `false`) and
`BADGE_ACTION_SIGNING_SECRET` (shared with the backend, at least 32
characters; startup refuses the flag without it). Until the flag is on, the
report should use the v1 Review link buttons.

For the Public Roo production workflow, use the GitHub repository variables
`BADGE_SLACK_ACTIONS_ENABLED` and `BADGE_NOMINATIONS_ENABLED` with values
`true` or `false`. Store the shared URL-safe signing token in the protected
GitHub secret `BADGE_ACTION_SIGNING_SECRET`. Missing variables and an absent
secret preserve their existing values in the Public Roo environment. The
workflow checks the active flags after deployment.

**Rollout order.** The backend renders signed Approve and Skip buttons whenever
its own `COMMUNITY_CHAT_BADGES_SLACK_DECISIONS_ENABLED` is on and its secret is
set; it does not know Roo's flag. If the backend flag is on while Roo's is off,
every button only answers "Approving from Slack isn't switched on yet." So:

1. Set the same `BADGE_ACTION_SIGNING_SECRET` on both sides.
2. Turn on Roo's `BADGE_SLACK_ACTIONS_ENABLED` and deploy Roo.
3. Then turn on the backend's `COMMUNITY_CHAT_BADGES_SLACK_DECISIONS_ENABLED`.

To roll back, reverse it: turn the backend flag off first, then Roo's. Buttons
already sent keep working until their token expires (72 hours) only while
Roo's flag stays on.
