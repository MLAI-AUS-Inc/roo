# Roo post triggers in Slack and MLAI Chat

## Audit on 22 December 2026

This covers new posts that reach Public Roo through a shared public community
channel or a verified one-to-one DM. It is a code and offline test audit.
It does not confirm production switches, delivery latency or wallet balances.

The [Slack subscriptions](../roo-standalone/slack-app-manifests/roo-public.yaml)
deliver both messages and app mentions to [the webhook](../roo-standalone/roo/main.py).
A Chat post can appear under the member's Slack account with an app marker or
under the bridge bot. Both failed the old human-only room intake. A second
mismatch affected memes. The bridge normally puts images in Slack blocks,
where the Slack rater expected hosted files. Copying the displayed text also
introduced a sender header and sometimes a link into the caption.

| Slack trigger | What happens for a Chat post |
| --- | --- |
| Top-level untagged upload in `#random-and-memes` | The [post adapter](../roo-standalone/roo/community/bridge_posts.py) reads signed Chat attachments. The [same rater](../roo-standalone/roo/community/memes.py) applies room permission, freshness, mute, model, safety, 1–10 scoring, reward thresholds and duplicate-image controls. |
| Plain-name invitation, conversation starter, thread follow-up, joke, help or correction | The same room decision policy runs on the original text. The shared Slack root, time window, evidence checks, pacing and delivery reservation still apply. A decision may be silent. |
| Shush, tags only, resume, forget, source or dispute | Tagged and untagged controls use the same room and manager checks. A display name cannot confer a manager role. |
| `@Roo` question or skill, including points, bookings, Linear, meeting requests and approved background tasks | The explicit [mention resolver](mlai-chat-mentions.md) still verifies the selected Roo tag, linked human and recipients. A message-only delivery can recover that tag. The verified source ID shares one receipt with the app mention. Existing skill and task permissions apply. |
| Untagged contextual pilot, reply to a pending claim or meeting room choice | Linked members enter the same channel pilot and thread handlers. The requester, thread, workspace, feature switches and allowed implicit actions still apply. A profile without a verified Slack link cannot answer a Slack workflow. |
| First introduction in `#_start-here` | A newly verified linked author reaches the existing classifier. Chat-only authors retain the [native receipt path](chat-points.md) with its own enablement and eligibility rules. The backend owns the once-per-member award. |
| Boost root or event recap | Native Chat admission and recap review retain ownership. Chat uses its own publish and review sequence. Reclassifying a bot mirror as a new Slack promotion risks charging twice. |
| Engagement reply in a boost thread | The [link-love verifier](mlai-chat-link-love.md) checks the original author, account and thread. An existing Slack event-photo review now receives verified engagement replies too. It still requires approval and excludes the original author. |
| Exact coworking report, badge, timesheet or invoice command | Evaluate the original command after verified mention or [DM ownership](mlai-chat-dms.md). Badge nominations remain private. Report permissions, queue identity and private destination rules are unchanged. |
| Ordinary DM | Only a verified owner delivery enters normal DM skills. Private mirrors do not enter public room participation or meme scoring. |

## Identity and image checks

The backend checks a completed delivery, original poster, active public
mapping, source device, consent and the exact workspace, channel, timestamp,
thread and sender. An observation does not grant explicit command authority.
A real tag requires a separate signed mention lookup. Unknown apps and
unverified senders cannot fall through as humans. A pending delivery can
retry through Slack's fenced receipt.

The backend selects up to three signed JPEG, PNG, GIF or WebP images totalling
at most 8 MiB from the original post. Roo never follows a URL from Slack
blocks. It verifies type, size and digest, then uses the existing bounded
decoder. It checks the Slack presentation and the Chat source again before
replying. The Slack timestamp identifies one rating across deliveries.
Both transports use the same rendered-image hashes and ledger operation.
A linked author gets a Slack mention. For a Chat-only author the score goes
in the same thread without tagging the bridge bot. Only a matching profile
and ledger receipt allow the points notice.

## Limits and rollout

* This path requires a completed public mirror. [Native-only rooms](community-native.md)
  use separate grants and text-only capabilities. Private groups, Members
  streams, Admin Roo and the [private committee agenda](committee-agenda.md)
  keep their existing boundaries.
* Reactions, buttons, slash commands, schedules, edits and deletions have
  separate owners. They are outside the new-post comparison. A Chat edit
  does not trigger a second rating or replay an introduction. A mirrored
  link is not a Slack file upload for file-specific skills.
* Earlier Slack history retains its existing attribution rules. This change
  does not import Chat history or reinterpret arbitrary historical bot text
  as human evidence. Slack-only ephemeral notices may be invisible in Chat.
* Release the backend first, then Public Roo. No new scopes, secrets or
  migrations are required. Check the approved room grant, contributions,
  personality and [meme mode](community-conversations.md#meme-ratings).
  The native introduction, boost and recap switches are separate.
* For authorised live verification, use fresh Slack and Chat posts with
  distinct images. Check one reply in the original thread in each client,
  one ledger entry for each eligible score, and no award to the bridge.
  Confirm a plain-name invitation and an explicit tag from a linked member.
  Compare `chat_post_verified`, `chat_meme_candidate`, `sent_chat_meme` and
  `chat_meme_reward_confirmed` in room diagnostics. Those counters alone do
  not establish client delivery or wallet credit. Never replay historical
  posts as a deployment step.

## Offline evidence

[Signed post tests](../tests/roo/test_chat_post_triggers.py) exercise both
poster modes, repeated callbacks, mismatched identity, changed images,
withdrawn evidence, commands and shared reward limits. The
[photo tests](../tests/roo/test_event_photos.py) cover approval and self-replies.
Run the following from `roo-standalone` with synthetic credentials.

```sh
export SLACK_BOT_TOKEN=test SLACK_SIGNING_SECRET=test OPENAI_API_KEY=test
export FOUNDER_TOOLS_LINK_ORIGINS=https://mlai.au
.venv/bin/python -m pytest -q ../tests/roo/test_chat_post_triggers.py
.venv/bin/python -m pytest -q ../tests/community
.venv/bin/python -m pytest -q ../tests/roo/test_chat_link_love.py ../tests/roo/test_event_photos.py
```
