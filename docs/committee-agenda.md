# Adding committee agenda items from Slack

In the configured private committee channel, mention the actual Roo bot and include the date
and a topic, link or upload in one message. For example,

- `Hey @Roo, can we add this to the agenda for the committee meeting tonight? https://example.org/proposal`
- `https://example.org/proposal Hey @Roo, can we add this to tonight's committee agenda?`
- `@Roo put the venue quote on tomorrow's committee agenda`
- `@Roo add this screenshot to tonight's agenda` with the image attached
- `@Roo add to next Thursday's committee meeting agenda: discuss sponsorship options`
- `@Roo add to the committee agenda for 2027-01-12: confirm the AGM date`

An approved member's explicit request authorizes one addition. Roo uses the Slack
message timestamp in `TIMEZONE` (default `Australia/Melbourne`). “Next Thursday”
means the next occurrence strictly after the message date. For uncertain dates,
use YYYY-MM-DD. If the request is missing a date or item, send another complete
mention. Roo only uses the current message.
Links can come before the greeting or after the request, including on another
line in the same message. Slack's shortened label keeps its original URL.

## What goes in the note

Each bullet starts with the requester's Slack display name in square brackets
and one sentence. The first indented bullet contains the supplied references
and a link to the request.
For example, a message with a proposal and an uploaded floor plan might produce

- \[Taylor\] Discuss whether to book the venue.
  - [Proposal](https://example.org/proposal) · Floor plan · Slack request

Include a few words about the decision or topic for the most useful summary.
Roo can use a matching Slack preview title, link label or filename. With an
unlabelled link it describes what was shared, such as a Claude artifact.
It never opens the destination or downloads the files. File links use the
original workspace permissions. When a file has no verified Slack permalink,
open the Slack request to see the attachments. If the display name is
unavailable, the label is \[Slack member\].

Short topics are formatted locally. For longer or multi-sentence topics,
Roo sends just the topic text to its configured text model without tools.
Names from profiles, reference URLs, previews and file metadata stay out of
that prompt. A timeout or invalid sentence falls back to a short local
version. The model cannot choose the person credited, meeting, links,
permissions, action or Slack response.

## Where Roo saves the item

Roo looks in one Notion data source for the ISO date in the `Name` title.
The creation timestamp can precede the meeting by weeks. The expected title is
`YYYY-MM-DD Meeting Notes`. Ambiguous results, conflicting titles, locked pages
and ambiguous Agenda headings stop the write. Keep this naming convention,
since a differently formatted date could be missed.

- With a match, Roo inserts a bullet at the end of the top-level Agenda section,
  before any following heading. If Agenda is absent, Roo appends the heading too.
- With no match, Roo creates the dated note with the Agenda heading and first
  bullet together. This reproduces the structure of Pre Meeting Notes without
  applying an asynchronous template.
- Roo writes both levels together and checks the sentence, references and
  Slack request in Notion before
  replying in the originating thread with a link to the verified bullet. The
  reply contains no other meeting content. An identical Roo topic and links
  already present on that date get the existing link and keep the original
  credit, even if another member asks. For a standalone
  web link, the URL identifies the item even when its display label changes.
  Roo also recognises earlier inline references when checking for repeats.

## Setup

This is a separate, disabled-by-default Public Roo command. DMs, implicit
responses, bot messages, Chat relays, model tool calls, Admin Roo and the internal
mention endpoint have no write path. The signed Slack event handler checks the
workspace, private channel, actual app identity, current bot membership, sharing status,
member allowlist and Slack permalink. Use a channel whose full audience may
receive links to committee notes. Use a Notion destination whose audience may
see the supplied item and its Slack source. Review the member list when roles
change. Existing Slack scopes cover the command.

1. Create a dedicated [internal Notion connection](https://developers.notion.com/guides/connections-and-tokens/internal-connections)
   with only [Read content and Insert content](https://developers.notion.com/reference/capabilities).
   Grant it access only to the Meeting Notes database. Keep personal MCP access,
   administrative credentials and other integrations separate.
2. From the database's data sources, copy the ID of the Meeting Notes data source
   whose title property is `Name`. Use the data source UUID, distinct from
   the database, view and template IDs. Never accept a destination from Slack.
3. Configure the [public environment](../roo-standalone/.env.example) using
   the approved Slack team, one channel and comma-separated member IDs.
   Keep the feature off during setup.

```dotenv
COMMITTEE_AGENDA_ENABLED=false
COMMITTEE_AGENDA_SLACK_TEAM_ID=
COMMITTEE_AGENDA_SLACK_CHANNEL_ID=
COMMITTEE_AGENDA_SLACK_USER_IDS=
COMMITTEE_AGENDA_DATA_SOURCE_ID=
COMMITTEE_AGENDA_DIR=data/committee-agenda
```

4. Provision the connection token as a single line in `notion-token` in that
   private directory (directory mode 0700, file mode 0600, owned by Roo).
   The [public Compose service](../infra/docker-compose.yml) uses
   `/app/data/committee-agenda/notion-token` on the existing persistent volume.
   Keep the token out of chat, Git, shared environment files, logs and shell
   history. Use separate development credentials and a disposable notes database
   for any approved integration test.
5. Set `COMMITTEE_AGENDA_ENABLED=true` for the approved deployment and
   recreate the public service through its normal release process. No schema
   change is needed. Disable the flag and redeploy to stop new commands.
   Revoke the Notion connection to withdraw access.

The API client pins `2026-03-11` and uses the
[data source query](https://developers.notion.com/reference/query-a-data-source),
[create page](https://developers.notion.com/reference/post-page) and
[append block children](https://developers.notion.com/reference/patch-block-children)
endpoints. It never replaces the page or modifies existing blocks.

## Production release

The [deployment workflow](../.github/workflows/deploy-roo.yml) manages these flags.
For the first release, set two GitHub Actions secrets through a secure input.

- Keep `ROO_AGENDA_GRANT` in the form
  `TEAM_ID:PRIVATE_CHANNEL_ID:USER_ID,USER_ID:DATA_SOURCE_UUID`.
  It fixes the roster for future releases. Review changes to that list before
  redeploying. Removing this secret and redeploying disables new requests.
- Set `ROO_AGENDA_BOOTSTRAP` to the dedicated Notion key for the first
  deployment only. Delete this secret after the release passes. The workflow
  sends the key on standard input to Public Roo, which validates access before
  installing it in private storage. Read-only checks run again in the started
  container. Future releases use the existing file. The installer refuses to
  replace a different key. Rotate through the server's private file while the
  feature is disabled and verify the new key before revoking the old one.

No grant means disabled. The workflow rejects a bootstrap key without a
grant and rejects combining an enabled rollout with the schema migration.

## Recovery and checks

The diagnostics-only workflow reports aggregate counts for the last 30 minutes.
`agenda_draft` counts channel requests handled by the chat fallback.
`agenda_link_first_thread_draft` counts the subset of threaded drafts that
start with a redacted URL or a domain and path. `agenda_command` counts
requests that entered the signed handler. `agenda_denied`, `agenda_clarify`
and `agenda_notion` distinguish rejected requests, requests needing details
and calls to the Notion handler. Only a verified bullet confirms a successful
addition. When the command parser or handler changes, deployment also counts
the previous container's last hour of logs before restarting.

Use a single host with a shared persistent directory for all Roo writers. A
per-date lock serializes additions. Before a write, Roo saves a digest of the
expected item in `<data-source-uuid>-<YYYY-MM-DD>.pending`. A timeout, failed
read-back or interruption leaves the reservation in place. The next request
rechecks the agenda. If the expected item is visible, normal operation resumes.
If not, Roo pauses additions for that date. An operator should inspect the
correct note and Slack request, confirm the original write has finished and
resolve any partial content before clearing that specific reservation while
writes are disabled. Keep the directory across restarts.

Roo keeps a private `.topic` file for each new item alongside the reservation.
It maps a digest of the topic and references to a digest of the rendered
bullet. It contains no raw topic, names or links. Roo checks the live Agenda
section for that exact bullet before recognising a repeat.

Run the offline tests with the repository's test environment from `roo-standalone`.

```sh
python -m pytest ../tests/roo/test_committee_agenda.py ../tests/roo/test_agenda_release.py -q
python -m pytest ../tests/roo/test_conversation_replies.py -q
```
