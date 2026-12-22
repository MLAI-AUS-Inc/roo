# Community Roo conversations

Roo can answer a tag, recognise an invitation without a tag, and occasionally
join an open discussion. Slack and native MLAI Chat share one text policy.
[Hermes](community-hermes.md) handles separately authorised, longer reviews.
Voice and images are outside this change.

## What reaches the model

On a Slack tag in an eligible channel, Roo takes one snapshot ending immediately
before the question. The pilot classifier, router and general answer share the
same source and time boundary. Simple tags do not need an addressing model.
Recent channel messages never act as approvals or answers to a pending workflow.
A thread read stops at 24 pages of 50 messages or a three-second wait. A new
top-level request looks back up to 24 hours and 32 channel messages. Actual
provider limits can be smaller. Incomplete oldest-first thread pages are
discarded. The direct answer can still ask for clarification.

With history enabled, [room recall](community-recall.md) searches the local
index for relevant messages, thread roots, likely decisions and amendments.
Each topic digest contains original evidence. When a previous choice changes,
Roo gives extra weight to human updates and less to repeated bot quotations.
It can retain several changes from one discussion so a newer equipment
change leaves room for the earlier venue and time. Personal questions also
prioritise prior contributions from the same verified speaker. Before posting
a conversational reply in a verified Slack room, Roo rechecks selected
recent messages as well as recalled ones. A failed recheck suppresses it.
When a general answer cites an exact supplied Slack message link, Roo
renders it with a fixed Source label. The channel and timestamp must match
the verified original. Other Slack destinations keep the referral checks.
Cold reads and search results are combined in chronological order. The general
answer gets up to ten turns in a 16 KiB context including speaker IDs, roles,
thread identifiers, edit times and available verified source links. Oversized
turns are shortened before dropping whole messages. Similar wording can still
refer to different projects. A correction cue is a ranking signal only.

For a new participant, only a text decision is available. A thread follow-up
uses the last speaker in that thread even if a newer hit came from elsewhere.
The model chooses silence, an answer, help, a correction or a joke from the
permitted set. An uninvited factual reply quotes a verified short source.
Corrections additionally require an approved manager's source. Help cannot
repeat an earlier quote if a later amendment in that thread is visible.
One model call decides whether to join in and writes any joke. Roo can use
the last six turns of the thread for humour. For a new root, it uses up to
six other roots from the last ten minutes. An old unrelated tag cannot veto
a new joke. For untagged posts, Roo removes HTTP links and their Slack labels
from the current message before considering the caption. Administration,
distress and operational topics get plain treatment. A joke must be a fresh
plain-text line of at most 140 characters without mentions, links or a source.
See the [synthetic evaluations](../tests/evals/community/).

## Rollout controls

The Public Roo release workflow takes one repository variable,
`ROO_ROOM_ROLLOUT`. It defaults to `off`. Use `T123:C456` with the approved
workspace and channel IDs to enable one public pilot. After the pilot passes,
`T123:joined` allows verified joined public channels in that same workspace.
Apply a change through a checked main deployment. A variable edit alone does
not change the running process. Set it to `off` and redeploy to disable room
intake, recall, style and untagged participation. The existing narrow
requester pilot has a separate configuration.

The workflow checks the effective scope before replacing the app and again
after readiness. It refuses combined schema upgrades, an unverified task
grant, a native grant, a model override or storage outside the persistent public data
volume during a Slack rollout. Existing databases are opened read-only to
detect outdated columns before restart. The rollout does not import past
history. A new grant starts with live events and bounded context reads.

The older Points Flex table can stay in place without a column or index
upgrade. On that layout only, new threaded confirmations keep the Slack
thread timestamp in a private `.flex-threads` directory next to the receipts
database. Keep it with the database during backup and restore. It uses
hashed request IDs and the same expiry rules as the claims. The signed
confirmation remains the sole source of the posting destination.

For a live pilot use one low-impact thread with fictional details. Check a
direct tag, an updated decision, an untagged invitation, a passing reference
and a follow-up. Verify that every answer stays in the thread and is sent
once. Check that history and tone stay scoped to the allowlist. Hold expansion
if any result is missing, ambiguous, incorrect or unexpectedly public.

The manual diagnostics-only workflow counts fixed health markers from the
last 30 minutes of the running container (up to 10,000 log lines). It reports
room intake, verification, delivery, and selected failure classes. It never
copies chat text, member IDs or raw exceptions to the workflow log.

All new grants and reply switches default to off in
[the environment example](../roo-standalone/.env.example). Keep these settings
off Admin Roo. The original [requester-specific pilot](contextual-slack-responses.md)
has separate switches and an existing narrow implicit-action list. A new
speaker cannot inherit an approval. No new room decision can invoke a skill.

| Setting | Effect |
| --- | --- |
| `ROO_ROOM_TEAM_ID` and `ROO_ROOM_CHANNEL_IDS` | Authorise one Slack workspace and a comma-separated set of public channels. |
| `ROO_ROOM_ALL_PUBLIC` | Instead of listing each Slack channel, allow every verified, joined, unarchived, unshared public channel in that workspace. No automatic joining. |
| `ROO_ROOM_HISTORY_ENABLED` | Retain eligible originals and revisions locally. Live events build the archive. A manual, bounded [import](community-recall.md) can fill approved Slack history. |
| `ROO_ROOM_STATE_DIR` and `ROO_ROOM_RETENTION_DAYS` | Use persistent private storage on one host. Default retention is 30 days, configurable from 1 to 90. Idle rooms are pruned on access. |
| `ROO_ROOM_REFERENCES_ENABLED` | Allow plain-name invitations and multi-person follow-ups. Talking about Roo alone is insufficient. |
| `ROO_ROOM_CONTRIBUTIONS_ENABLED` | Allow independent help, corrections and eligible jokes. Keep off while assessing invitation quality. |
| `ROO_ROOM_MANAGERS` | Comma-separated verified user IDs or native public keys for corrections and room settings. |
| `ROO_ROOM_MODEL` | Optional decision model. Defaults to the configured router model. |
| `ROO_COMMUNITY_PERSONALITY_ENABLED`, `ROO_COMMUNITY_OPENAI_MODEL`, `ROO_COMMUNITY_PREFERENCES_FILE` | Optional comic style, OpenAI model override for decisions offering jokes and reviewed aggregate style counts. A model override never grants authority. |
| `ROO_NATIVE_GRANTS`, `ROO_NATIVE_EVENT_KEY` | Explicit [Chat grants](community-native.md) and a distinct callback credential. The private reverse proxy must forward only the exact callback path over a trusted internal connection. The backend expects an HTTPS service origin. |
| `PROACTIVE_TASKS_ENABLED` | Separate opt-in [private task admission](community-hermes.md). Requires the matching backend, personal consent and an isolated controller. |

A Slack room checks membership at intake and again before using saved text.
The 15-second observation cache is never a send grant. Use the
[public manifest](../roo-standalone/slack-app-manifests/roo-public.yaml)
with the approved installation. The backend and Chat relay changes are
separate dependencies for native rooms. Native delivery excludes mirrored
channels. It requires a registered bot, operator, channel membership, grant,
speaker consent and explicit reply permission. A signed metadata callback
contains no transcript. The adapter re-reads authorised original messages.
The relay and backend check the evidence digest again for delivery.

## Meme ratings

See the [Slack and MLAI Chat trigger audit](chat-post-triggers.md) for the
verified mirror path, delivery checks and native-only boundaries.

Public Roo can rate new, untagged, top-level image posts in MLAI's verified
public `#random-and-memes`. The deployment variable `ROO_MEME_MODE` selects
`off` (default), `ratings` or `rewards`. The public room grant, contribution
and personality switches must also be enabled. The handler checks the
workspace, channel ID, name, membership and message author. It rechecks the
caption and Slack file IDs before reading the uploads and before replying.
For Chat mirrors it rechecks the original Chat delivery, signed image
descriptors and Slack presentation instead.

Roo sends the caption and resized pixels to OpenAI `gpt-6.3-astra` in one
Responses request with storage disabled. It accepts up to three member-owned
Slack or verified Chat JPEG, PNG, GIF or WebP uploads totalling 8 MiB. Animated files use up
to three sampled frames. Links, videos and replies are outside this path.
An ordinary photo or a sensitive post should produce silence. If the model
accepts a meme, Roo posts the score and one line in its thread. Roo tags
the uploader when a verified Slack identity is available. The model cannot add mentions. Ratings
honour room mutes, tags-only mode and the shared model attempt limit.
They run independently of quiet hours and volunteer joke quotas.

The public judge uses a fixed set of eight reviewed examples distilled from
343 ratings on 50 memes. The MLAI jury's higher and lower preferences inform
Astra's judgement in the same request. The model weights stay unchanged.
Each rating ends with “this community gave hundreds of meme ratings to teach
me what’s funny”. When the ledger confirms the expected award, Roo edits
the same reply to say how many points the author earned for a funny meme.

### Refreshing the meme calibration

Run the offline tool from `roo-standalone` with a private JSON snapshot outside
the checkout. The snapshot has `memes` (ordered, unique labels) and `rows`
(one array per browser ballot in that order). Use integers 1–10 for ratings,
0 for a skip and null for an unseen image. A browser can represent more or
less than one person. Keep the ballots, media and output out of Git.

```sh
umask 077
python scripts/calibrate_meme_jury.py "$PRIVATE_JURY_SNAPSHOT" > "$PRIVATE_JURY_REPORT"
```

The fit adjusts for each judge's usual score and range using overlapping
memes. Estimates with little support move toward the overall average.
Compare raw and adjusted results in that order in `pair_accuracy` and
`rmse`. Each fold withholds one browser's entire ballot. Pair accuracy
compares unequal scores on shared images, with half credit for a predicted
tie. These measures describe the archive only. They cannot establish whether
Astra will score a new post well.

Review `stronger` and `weaker` against the images. Selection requires six or
more ratings and the same direction of preference in every fold. Update
`_JURY_GUIDE` and the disclosure in `_JURY_NOTE` only after reviewing the
summaries for privacy and accuracy. No raw uploads, names, captions, voter
keys or automatic ingestion of votes belong in the public prompt.

### Meme rewards

In `rewards` mode each rated post can earn points for its author.

| Score out of 10 | 1–5 | 6 | 7 | 8 | 9 | 10 |
| --- | --- | --- | --- | --- | --- | --- |
| Points | 0 | 1 | 2 | 3 | 4 | 10 |

Distinct memes by the same person can earn points on the same day. Roo
reserves the post and rendered image hashes under a file lock. Reposts of
rewarded images are ineligible for 30 days.
Only a confirmed ledger receipt adds the trophy to Roo's reply. Ambiguous
awards retain their reservation and require a ledger check before recovery.
The diagnostics count skips, rejected responses, posted scores, failed
notices and confirmed or uncertain awards. The rating flow saves no pixels.

## Member controls and timing

- In the relevant conversation, say “Roo, shush” to stop untagged replies
  for four hours. At top level it applies to the room. A real tag still works.
- “Roo, tags only” and “Roo, resume” are manager controls. They change the local
  reply setting and cannot expand deployment grants.
- “Roo, forget my messages” clears saved room history from that speaker and
  suppresses later capture in the same archive. The platform conversation and
  its ordinary live context are unchanged.
- “Roo, where did that come from?” can quote a recent room reply's recorded
  source in the same thread if it is still available and safe. Source receipts
  apply to the new room path. A missing or changed citation warrants no guess.
- “Roo, that's out of date” on a recorded room reply or a thumbs-down on a
  recorded Slack room post suppresses further untagged replies there for four
  hours. A correction from a member never overwrites somebody else's message.

Roo can start a joke without a tag or a previous laugh. The model uses the
room to judge timing and can draw a comparison from everyday life. It can
pass when someone is only reacting to an earlier joke. On a new
top-level post, routine admin messages older than ten minutes drop out of
the volunteer context. Recent edits, serious subjects, requests for a plain
answer and messages within the current thread keep their veto.

For a clear request like “tell us your best joke”, the router and tone checks
still see the attributed conversation. Only the final writer omits previous
messages, including earlier jokes and rating notices. A named subject, a
reference like “about that” or an ambiguous retry keeps the evidence. For
another attempt, the model is asked to change the premise and ending.
The live style lives in `roo-standalone/roo/prompts/community_personality.md`.
The older two-call evaluation uses `community_personality_trial.md` to preserve
its original prompt and recordings.

Volunteer limits use Melbourne time. An active conversation needs at least
two human speakers including the current author. Among the last six turns
there must be two distinct member messages in the preceding five minutes
or three in the preceding 15 minutes.

| Current pace | Hours | Minimum gap | Daily room limit | Jokes within that limit |
| --- | --- | --- | --- | --- |
| Ordinary | 08:00–21:00 | 30 minutes | 5 | 2 |
| Active | 08:00–23:00 | 12 minutes | 8 | 4 |

Both use the same daily totals and allow one volunteer reply per thread per day.
Jokes can go out from five seconds until just before 90 seconds after the post.
Help and corrections have a 45 to 180 second window. A new reply in the thread,
stale evidence, withdrawn access, mute or uncertain check stops delivery. Only
a joke on a new root can tolerate up to two apparently unrelated newer Slack
posts. It stays in the original thread. Background decisions are capped at six
a minute and 60 an hour per room. Invitations use a separate path. Reservations
happen before sending. Uncertain sends are never automatically repeated.

The room health summary counts fixed stage names. Compare `joke_offered`,
`joke_passed`, `joke_rejected`, `proposed_joke` and `sent_joke` with timing,
verification and interruption counts. `joke_passed` is the subset of
`model_silent` where the model could choose a joke. `sent_followup` and
`sent_reference` are mutually exclusive subsets of `sent_answer` for untagged
follow-ups and plain-name invitations. Each event can have several stages.
These counters contain no messages, member names or channel identifiers.

## Verification and limits

Run these isolated checks from `roo-standalone` with synthetic settings, a
temporary state directory and no service credentials. Do not start a server.

```sh
python -m pytest -q ../tests/community
python -m pytest -q ../tests/roo/test_room_integration.py ../tests/roo/test_conversation_snapshot.py
python -B ../tests/evals/community/week.py
python -B ../tests/evals/community/long_room.py ../tests/evals/community/long-decisions.json
python -B ../tests/evals/community/replay.py
python -B ../tests/evals/community/replay.py --held-out
```

The tests exercise a synthetic signature, replay, real SDK request construction,
the Slack send wrapper, missing and changed messages, interrupted work, owner
separation and scripted responses. The week deliberately samples decisions.
It cannot estimate precision in member channels. The file index is single-host
plaintext with per-room limits. It has no cross-host locks or guaranteed
immediate purge for idle rooms. Approval for real retention, installation
scopes, rate-limit testing and member feedback are still rollout work.

Before enabling a real room, check duplicate delivery, an invitation by a second
speaker, a correction, deletion during inference, revocation and source links
in an approved pilot. Record actual latency, missed invitations, unwanted
interruptions and feedback. For rollback, turn off contributions and references,
disable the native sender and separate worker, revoke grants and stop intake.
Turning off history stops future reads and writes. Remove the retained archive
through the authorised retention process if required.
