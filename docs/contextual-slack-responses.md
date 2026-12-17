# Context-aware Slack responses

Public Roo can classify selected channel messages and respond when a user is
clearly continuing a Roo conversation without tagging the bot. The feature is
off by default. Admin Roo cannot enable it.

This page describes the existing requester-specific pilot. The separate
[Community Roo room policy](community-conversations.md) can handle plain-name
invitations and text-only replies from new participants. It has its own switches
for intake, history and participation. A pilot session stays with its owner.
The addressing classifier identifies Roo by its verified Slack user ID.
Other assistants retain distinct speaker labels, including when Roo’s own
identity is unavailable.

## Community room scope

For a single public channel, configure `ROO_ROOM_TEAM_ID` and exactly one
`ROO_ROOM_CHANNEL_IDS` value. Keep `ROO_ROOM_ALL_PUBLIC=false`. A signed event
must pass the channel, membership and visibility checks. Selecting a room by
its name, including a channel ID in a prompt or setting the personality flag
alone cannot enable the trial. No verified room means ordinary Slack handling.
The requester-specific pilot keeps its original eight-message, one-hour
channel window outside the selected room. Its threaded classifier keeps
the original thread reader.

Public Roo can opt into the comic style for general conversation in this
verified room with `ROO_COMMUNITY_PERSONALITY_ENABLED=true` and a restart.
The default is false. It grants no new triggers, channel access or actions.
Skill results keep their own handling. Capability limitations and detected
administrative or sensitive conversations in the room get plain instructions.
The check uses the message, available channel name, topic and purpose, and up
to ten recent turns already in the request context. It makes no extra lookups.
Members can ask for a straight answer. Free-form responses still depend on model
compliance. Turn the setting off and restart to disable the comic style.

The optional `ROO_COMMUNITY_OPENAI_MODEL` applies only when this style is
enabled and OpenAI is already the selected provider. Blank keeps the usual
model. DMs, private channels and Admin Roo cannot receive the room style,
its model override or its history. The 15-second override has no SDK
retries. The [cloud review](community-roo-cloud-review.md) explains what the
offline replay and model transport tests cover. Neither setting turns on a
room listener, background job or unsolicited post. Hermes tasks have separate
workspace and channel grants. When tasks are disabled or the conversation is
outside those grants, ordinary message handling continues.

## Slack app setup

1. Replace the placeholder hostname in the
   [public manifest](../roo-standalone/slack-app-manifests/roo-public.yaml).
2. After approval, apply the manifest to the existing Public Roo Slack app.
3. Reinstall/reauthorise the app after the new history scopes are approved.
4. Update `SLACK_BOT_TOKEN` if Slack rotates it.
5. For Community Roo, invite Roo only to the approved public channel.

The relevant subscriptions are `message.channels` and `message.groups`. Keep
`app_mention` and `message.im`; the application deduplicates overlapping logical
message deliveries by workspace, channel, and Slack message timestamp.

## Enforced pilot

The first production pilot uses the following settings.

```dotenv
ROO_CONTEXTUAL_RESPONSES_ENABLED=true
ROO_CONTEXTUAL_SHADOW_MODE=false
ROO_CONTEXTUAL_CHANNEL_IDS=C09L4DMMU5N
```

The original pilot can send an untagged reply only after the allowlist, candidate prefilter,
same-user session checks, and high-confidence addressedness gate pass. Review
structured `ADDRESSING_DECISION` log lines; they contain message metadata and
decision reasons, but not Slack message text.

Run the labelled live evaluation before enabling replies:

```bash
cd roo-standalone
python ../tests/evals/run_addressing_eval.py
```

The public Compose service pins those three settings in its
[environment block](../infra/docker-compose.yml), which takes precedence
over its environment file. Leave the original pilot unchanged when testing
another channel. To stop the separate Community Roo trial, clear its channel
grants, keep all-public off, disable its history and participation switches,
and restart. Follow the approved retention process for any saved history.

## Safety policy

- Implicit messages fail closed on classifier errors or timeouts.
- Direct mentions retain the old execution path if the optional context layer
  fails.
- Only the same requester inherits an active thread/adjacency session.
- Bot messages, edits, deletes, unsupported message subtypes, and non-candidates
  are ignored before classification.
- Implicit skill execution is restricted by `ROO_IMPLICIT_ACTION_ALLOWLIST`.
  The default permits chat, balance checks, top-up checkout creation, the
  self-only `link` command, and self-only coworking bookings. Admin points
  actions and actions affecting another user still require a direct Roo mention.
- The session database stores identifiers, timestamps, state, and expiry only;
  it does not store Slack message text.
