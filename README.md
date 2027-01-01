# Roo

Roo is MLAI's Slack-facing AI agent service. The active FastAPI application,
tests, skills, runtime configuration, and Docker files live under
[`roo-standalone/`](roo-standalone/).

Roo integrates with Slack, `mlai-backend`, Linear and configured AI providers.
It supports separate public and administrative surfaces; their credentials and
permissions must remain isolated. [Articles and websites](docs/articles-and-websites.md)
are in MLAI Chat.

See [verified MLAI Chat DMs](docs/mlai-chat-dms.md) for private message routing,
points authorization, and the backend-first deployment order.

Active admins and committee members can [set up a Luma event](docs/luma-event-setup.md)
by sending Roo a private brief. They review the preview and the closed draft
before opening registration on the Australian AI Events Calendar.

Approved members can [add committee agenda items](docs/committee-agenda.md)
by tagging Roo in a configured Slack channel. The optional Notion connection
adds to a dated meeting note or creates it and verifies the saved item.

For the wider platform map, start with
[`mlai-engineering`](https://github.com/MLAI-AUS-Inc/mlai-engineering). AI
coding agents must read [`.agents/AGENTS.md`](.agents/AGENTS.md). Repository
quality work is recorded in the [improvement log](IMPROVEMENT_LOG.md).

See [Community Roo conversations](docs/community-conversations.md) for the
Slack and MLAI Chat readers, room controls, model-led responses, private
Hermes reviews and verification steps. The [initial cloud review](docs/community-roo-cloud-review.md)
and [offline prototype](plans/2026-12-13-text-first-community-roo.md)
record earlier design work. The new capabilities start disabled.

## Repository layout

```text
roo/
├── company-context/         # Shared company knowledge service and curator portal
├── tests/                   # Application tests, bridge tests, and evals
├── infra/                   # Dockerfile, Compose files, and NGINX
├── roo-standalone/
│   ├── roo/                  # FastAPI application
│   ├── skills/               # Runtime skill packages
│   ├── bridge/               # Bridge adapter
│   ├── slack-app-manifests/  # Slack application definitions
│   ├── .env.example          # Public Roo configuration template
│   └── .env.admin.example    # Admin Roo configuration template
├── docs/                     # Operations and incidents
├── .agents/                  # Coding-agent instructions and plans
├── scripts/                  # Standalone utilities
└── *.md                      # Historical audits and implementation plans
```

The root planning and audit files are background context. They are not the
authoritative runtime instructions unless this README or a current service
document links to them explicitly.

Studio timesheet commands, local testing, cutoff rules and recovery are described
in [the timesheet guide](docs/studio-timesheets.md). The feature is
disabled by default and uses a separate report worker.

Member invoices to MLAI, fillable PDF details, fortnightly draft/final delivery
and recovery are described in [the invoice guide](docs/studio-invoices.md).
They extend the same private timesheet worker and are disabled by default.

Client-owned monthly usage reports, opt-in Friday reports, project/builder
breakdowns and detailed work exports are described in
[the client hours guide](docs/studio-client-hours.md).
They use a separate opt-in worker and verified client/project mappings.

Client hours used versus purchased-hour credits, with a private balance chart and
reviewed invoice/payment evidence, are described in the
[hours and purchased-hours guide](docs/studio-client-balance.md).

The [30 September company-brain review](docs/company-brain/2026-09-30-review-and-plan.md) preserves a dated, aggregate-only inspection and a proposed delivery plan. It is historical context and does not authorize changes to either runtime.

[Company Context Brain](company-context/README.md) is the shared company-knowledge
service: admin-curated public context for Roo today, with a vision for more data
sources, permission tiers and access from other AI agents through MCP. See its
[operations guide](docs/company-context-operations.md) and
[design plan](plans/company-context-brain.md). It is distinct from the existing
Admin organizational-memory integration.

## Requirements

- Python 3.11
- A virtual environment
- Docker only when working with a Compose runtime profile
- Development credentials for whichever external integration is in scope

## Local setup

Run application commands from `roo-standalone`, not the repository root:

```bash
cd roo-standalone
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
test -f .env || cp .env.example .env
```

Linear inference and meeting image extraction use GPT-6.3 Astra for all projects. See [meeting context](docs/linear-project-sources.md) for project previews, source controls and rollback. OpenAI routing and tone rewriting use GPT-6.2 Sol. Short text replies and event copy use GPT-6 Luna. Other vision extraction and the simulated patient use GPT-6.1 Terra. The router uses the Responses API for GPT-6 function calls.

At least one supported model provider must be configured for live model calls.
Slack and backend credentials are only required for features that call those
services. Use explicitly provisioned development or staging values; do not use
production credentials for routine local work.

Start the public development application with:

```bash
uvicorn roo.main:app --reload
```

## Local Postman testing

For offline and live model evaluations, see the [eval guide](tests/EVALS.md)
and run `./tests/run_evals.sh --help` from the repository root.

Import [the local Postman collection](postman/roo-dev-local.postman_collection.json).
Set its `mention_api_key` variable locally to `INTERNAL_MENTION_API_KEY` from
`roo-standalone/.env`. It includes readiness, greeting, custom prompt, and authentication
checks; the collection contains no credentials.

To reach Public Roo through a localhost-only NGINX proxy, configure a random
development `INTERNAL_MENTION_API_KEY` in `roo-standalone/.env`, then from `roo-standalone/` run:

```bash
docker network inspect roo-admin-gateway >/dev/null 2>&1 || docker network create roo-admin-gateway
docker compose --env-file .env -f ../infra/docker-compose.yml -f ../infra/docker-compose.postman.yml up --build roo nginx-postman
```

Public Roo also needs a prepared local database schema before it can start;
the coworking schema migration requires explicit approval. Use development
credentials and a local or staging backend. From a container, a backend on the
host needs a reachable host address rather than `127.0.0.1`.

The Postman override points Roo at `http://host.docker.internal:8001` and
disables scheduled jobs, moderation, introductions, link-love automation, and
contextual channel replies for local testing.

In Postman, send `POST http://127.0.0.1:8088/api/mention`, with a bearer token
matching `INTERNAL_MENTION_API_KEY` and a JSON body such as:

```json
{"text": "Hello Roo", "user_id": "U_TEST", "channel_id": "C_TEST", "post_reply": false}
```

The response is returned to Postman. Some skills still need valid Slack
identities, Slack access, or backend access, and can perform external actions;
use a harmless prompt and development services. `GET /healthz/ready` checks
readiness. Stop the services started in the foreground with Ctrl+C.

## Roo Dev in Slack

**Roo Dev** is the development Slack app connected to a locally running Roo
server. Use the private **#roo-testing** channel in the MLAI workspace for
manual integration testing. Ask a channel member for access and ensure
`@Roo Dev` is invited. Select the actual bot from Slack's mention picker.

The local Linear reader binds this channel (`C0BRM181EDV`, workspace
`T05N9C1QSJC`) to the **MLAI_TECH · Todo** queue. It supports listing issues
and reading issue details and comments. That binding does not enable issue
editing or authorize the reader in other channels. Production's
`#tech_volunteers` binding is configured separately.

### Configure the local services

Complete the local setup above, then populate the untracked
`roo-standalone/.env` in the checkout or worktree you will actually run:

```dotenv
SLACK_BOT_TOKEN=xoxb-replace-with-roo-dev-bot-token
SLACK_SIGNING_SECRET=replace-with-roo-dev-signing-secret
OPENAI_API_KEY=replace-with-development-provider-key
MLAI_BACKEND_URL=http://127.0.0.1:8001
ROO_API_KEY=replace-with-shared-local-service-key
ROO_SURFACE=public
JOBS_SCHEDULER_ENABLED=false
```

Use Roo Dev's credentials from its Slack app settings and a development AI
key. `GOOGLE_API_KEY` or `ANTHROPIC_API_KEY` can be used instead of
`OPENAI_API_KEY`. Keep credential values out of Git, chat, and logs. Each Git
worktree has its own local `.env`; switching worktrees does not copy it.

For Linear queries, configure the local backend's database, `LINEAR_API_KEY`,
channel binding, and matching `ROO_API_KEY` using the
[Linear channel reader guide](docs/linear-channel-issues.md).
Start Django from that backend checkout with its development environment active:

```bash
RUN_MIGRATIONS_ON_START=0 python manage.py runserver 127.0.0.1:8001
```

Use an already prepared development database. Never apply migrations without
explicit approval for the specific migration. The backend's local Compose web
service enables migrations on startup, so use the direct command above for
this workflow.

In another terminal, from `roo-standalone` with its virtual environment active:

```bash
uvicorn roo.main:app --reload --host 127.0.0.1 --port 8000
```

### Connect Slack to your local Roo

With `cloudflared` installed, open a third terminal and run:

```bash
cloudflared tunnel --url http://127.0.0.1:8000
```

Copy the HTTPS hostname printed by the tunnel. In the **Roo Dev** Slack app
settings, update and save these URLs, replacing `TUNNEL_HOST` with that hostname:

| Slack setting | URL |
| --- | --- |
| Event Subscriptions → Request URL | `https://TUNNEL_HOST/slack/events` |
| Interactivity & Shortcuts → Request URL | `https://TUNNEL_HOST/slack/actions` |
| Slash Commands → `/roo-dev` → Request URL | `https://TUNNEL_HOST/slack/commands` |

Keep Event Subscriptions enabled and Socket Mode disabled. Wait for Slack to
verify the event URL before saving. Reinstall the app if its scopes change.
Coordinate with other testers before changing callbacks: the shared Roo Dev
app sends events to the configured developer's tunnel.

Keep both servers, the tunnel, and your computer awake while testing. A quick
tunnel gets a new hostname when restarted; update the three callback URLs
each time. Check `/healthz/ready` on ports 8000 and 8001, and on the tunnel
hostname, to confirm the services are reachable.

### Update callbacks through the Slack API

Engineers can update the callback URLs without using the Slack settings UI
once they have an authorized **app configuration access token**. The runtime
bot token (`xoxb-`), signing secret, and app-level token (`xapp-`) do not grant
this configuration access.

To obtain configuration tokens, open [Your Apps](https://api.slack.com/apps),
scroll below the app list to **Your App Configuration Tokens**, click
**Generate Token**, and select the MLAI workspace. Prefer adding engineers as
Roo Dev collaborators so they can generate their own tokens. A configuration
token belongs to a user and workspace and can manage multiple apps; it is not
limited to Roo Dev.

Store the returned values in the running worktree's untracked
`roo-standalone/.env`:

```dotenv
SLACK_CONFIG_TOKEN=replace-with-configuration-access-token
SLACK_CONFIG_REFRESH_TOKEN=replace-with-configuration-refresh-token
```

These variables are for configuration tooling; Roo does not automatically
update Slack callbacks or refresh these tokens on startup. Load them with a
dotenv-aware tool rather than pasting credentials into terminal commands.

For Roo Dev (`A0BT0N95022`), use this API sequence:

1. Call `apps.manifest.export` with `app_id` to read the current manifest.
2. Preserve the full manifest and update only
   `settings.event_subscriptions.request_url`,
   `settings.interactivity.request_url`, and the `url` of the
   `features.slash_commands` entry whose `command` is `/roo-dev`, using the
   three tunnel URLs above.
3. Call `apps.manifest.update` with `app_id` and the complete edited manifest
   encoded as a JSON string. Send the configuration access token in the
   `Authorization: Bearer ...` header. The update replaces the manifest, so
   retain all other settings and scopes.
4. Check the response's `ok` field, then export again and verify all three
   URLs. A successful HTTP response alone does not prove Slack accepted the
   update. URL-only changes should return `permissions_updated: false`.

The access token expires after **12 hours**. Call `tooling.tokens.rotate`
with the saved `refresh_token` to obtain a new `token` and `refresh_token`,
then replace both local environment values. Treat the refresh token as a
secret too. See Slack's [configuration token and rotation guide](https://docs.slack.dev/app-manifests/configuring-apps-with-app-manifests/)
and [manifest update reference](https://docs.slack.dev/reference/methods/apps.manifest.update/).

### Test in #roo-testing

Start with a mention in the channel:

```text
@Roo Dev are you connected?
@Roo Dev what Linear issues are in the MLAI_TECH Todo list at the moment?
```

The second request should return a numbered list of current issue identifiers
and titles. Reply in that same response thread and mention Roo Dev again:

```text
@Roo Dev show me number 2
@Roo Dev tell me more about TECH-29
```

If Roo does not respond, check the Roo terminal output, current event callback
URL, tunnel readiness, and the bot's channel membership. If chat works but
Linear queries fail, check the backend terminal, matching service keys, Linear
key, and channel binding. The reader rejects requests outside its configured
channel; a successful chat reply alone does not verify the backend integration.

## Tests

From `roo-standalone`:

```bash
pytest
```

Prefer targeted tests while developing. Application tests are under
`tests/roo/`; bridge tests are under `tests/bridge/` (paths from the repository root).

Member event discounts bought with Roo Points, private confirmation and recovery
are described in [the event discount guide](docs/event-discounts.md).
The capability is disabled by default and requires the matching backend feature.

Thread commenter awards, including awards to MLAI Chat members without Slack,
are described in [the Chat points guide](docs/chat-points.md#award-everyone-who-replied-to-a-thread).

See [Points Admin management](docs/points-admin-management.md) for environment-specific
Slack authority, workspace validation and the backend-first rollout.

## Skills

See [skill development and validation](docs/skill-development.md) for the
metadata-only linter, structured load reports, and explicit executor registry.

Questions without an action skill use [public Company Context](company-context/README.md).
The [grounding prompt](roo-standalone/roo/company_context.py) selects exact passages
from admin-published sources. Missing evidence produces an abstention; service
failure produces an unavailable reply. There is no general-knowledge or private
Admin brain fallback, and Slack history is not submitted as company evidence.
The former general-chat prompt is retained only as historical reference.

When response policy allows an outage reply, router failures return
`data.outcome="unavailable"` with one safe `data.reason_code`: `provider_timeout`, `provider_transport_error`,
`invalid_tool_calls` (two failed validation attempts), or `unexpected_failure`.
SDK/HTTPX exception types determine the category; exception messages, bodies,
request details and provider metadata are discarded. Routine `ROUTER_FAILURE`
logs contain the event tag, code and attempt count (`0` for preparation/boundary
failures). Disallowed implicit replies retain the existing suppressed-response
contract.

Valid `respond_in_chat` calls may supply `reason_code="general_chat"` or
`"unsupported_capability"`. Missing, unknown and non-string codes become
`general_chat`; legacy free-text reasons are ignored. The capability hint adds
`data.fallback_reason="unsupported_capability"`, without marking the task
unavailable or enabling any skill. Both codes use the same Company Context
grounding rules. Ordinary grounded answers keep the existing `data=None`
contract. The hint cannot bypass implicit-response suppression.

This is an interim routing hint, not a verified `unsupported` TaskOutcome.
A deterministic task disposition needs an agreed capability/applicability
decision and an F02-compatible outcome contract to distinguish capability limits,
permissions, missing input and live availability; an outcome enum alone cannot
verify that distinction. Company Context failures return the knowledge-unavailable
reply. Durable task identity and authorised retry semantics remain
separate, unfinished F03 work; these error codes do not provide them.

Runtime skills are directories under `roo-standalone/skills`. Inspect the
selected skill package and its tests before changing routing or permissions.
The similarly named Python modules under `roo-standalone/roo/skills` implement
application-side behavior and are not Markdown-only skill definitions.

Skill availability is constrained by the runtime surface and configuration.
Adding a skill directory does not grant the public agent permission to perform
administrative actions.

## Public and Admin Roo

The proposed [message-routing modularisation plan](plans/message-routing-modular-classes.md)
defines SlackInterface, MessageRouter, AdminAgent, SlackReplyDelivery, SkillLoader,
and Skill boundaries. Admin authorization and transport stay internal to the
agent interface. It is a proposal, not current architecture.

- Public Roo handles approved community-facing interactions.
- Admin Roo is a separately scoped internal surface.
- Public Roo must not receive administrative organisational-memory credentials.
- Service-to-service credentials must be distinct from Slack user or bot
  credentials.
- Keep fail-closed feature flags disabled until the corresponding service and
  review gate are ready.

Use `.env.example` for public configuration and `.env.admin.example` for the
separate administrative profile. Never merge the two files into a shared
credential set.

## Docker profiles

The Compose files represent different runtime surfaces:

- `docker-compose.yml`: public Roo service
- `docker-compose.admin.yml`: administrative service
- `docker-compose.bridge.yml`: bridge adapter

Read the selected file and its referenced environment template before starting
it. Compose startup may contact external services when credentials are present.

## Slack configuration

Slack manifests live in `roo-standalone/slack-app-manifests`. Required scopes
depend on the enabled features. File handling requires `files:read`; contextual
Linear features require the appropriate channel history/read scopes plus
`users:read` and `users:read.email` for identity matching. Reinstalling a Slack
application may rotate credentials, so coordinate manifest changes with the
runtime owner.

For the local, channel-bound Linear issue reader workflow, see
[`docs/linear-channel-issues.md`](docs/linear-channel-issues.md).

Office Manager volunteering was retired on 12 October 2026; Roo still reads historical free bookings but cannot cancel them.
Victor applicant reporting was retired on the same day; see the
[Victor reporting runbook](docs/victor-ai-applications.md).
Coworking and meeting-room bookings remain supported.

## Event photo rewards

In `#boost-my-socials`, share a direct link to your own photo post and mention
the MLAI event it came from in the same message. Roo takes the description
at face value and posts a review message in the thread. An active Points Admin
reacts ✅ to Roo’s review message to approve 6 points for the author.

Other members earn 2 points each per post by replying in the thread after
engaging on the social platform. For example, reply `liked`, `commented`, or
`shared`. Replies before approval count once a Points Admin approves the post.
The engagement window uses `BOOST_LINK_LOVE_MAX_ROOT_AGE_DAYS` (7 days by
default). Roo announces awards in the thread after the points service confirms
them.

Roo classifies a member’s top-level post using GPT-6 Luna, their Slack caption,
and public listings from [Australian AI](https://luma.com/australian-ai) and
[MLAI](https://luma.com/mlai_au). The public iCalendar feeds use no API keys.
Roo verifies each calendar name, caches each successful read for 10 minutes
and retries a failed source independently. For shared event UIDs, Australian AI
takes priority. Of events that ended in the last 60 days, Roo prioritises those
with MLAI host or title evidence when picking up to 40 for the classifier.

Keep `LUMA_LEGACY_SYNC_ENABLED=true` (the default) until the final older
MLAI event has cleared its 60-day reward window. Set this repository variable
to `false` and redeploy Public Roo to stop reading the older feed. Attendee
reports and ticket discounts use mlai-backend's calendar settings separately.

Each top-level post follows one of two paths.

- **Reward path.** A recap matching an MLAI-hosted event (Luma host MLAI or MLAI
  in the event title) opens one Points Admin review. Naming MLAI without a calendar match is not enough.
  A Slack link preview counts only if it also names MLAI or the event. It is never charged.
- **Paid path.** Everything else is charged as a boost (8 Roo points, 4 with an
  approved monthly update; thread replies are free). That includes posts asking for
  likes or comments, other organisers' event recaps, bare links, posts without a
  link, unclear intent, and posts where the model or calendar lookup failed.

A saved decision keeps Slack retries, admin approvals and thread replies on the
same route.

LinkedIn’s `lnkd.in/p/…` share links and full post links identify the same post
for the reward. If the caption alone does not identify an MLAI recap, Roo checks
the title and excerpt Slack displays for that same social post, looking up to four
times, three seconds apart, before it settles the post on the paid path. Only the
original delivery charges: a preview that arrives after the charge cannot add a
review, and a preview edit can never start a charge.

To enable this on Public Roo, invite Roo to the public channel and set
`EVENT_PHOTO_SLACK_TEAM_ID` and `EVENT_PHOTO_SLACK_CHANNEL_ID` together. In
production, set them as repository variables and deploy Public Roo. Both
settings default to empty. Keep `EVENT_PHOTO_DATA_DIR` on the persistent Roo data
volume so reviews, routing decisions and queued awards survive restarts.

After the backend exposes the native Slack-route endpoint, enable
`EVENT_PHOTO_NATIVE_ROUTE_ENABLED` on Public Roo. Roo checks the original Chat
decision before classifying a Slack mirror. An approved native event recap stays
in the Chat review flow. A paid native mirror uses its existing charge for Slack
engagement. Slack retries while the bridge link is pending.

The **Check boost routing** workflow inspects a specific member's root post on
the deployed classifier and checks three comparison cases. Its separate
`request-review` mode can submit that post to the normal admin review after
an operator verifies that any previous charge has been reversed. A Points
Admin must still approve the review in Slack.

## Scheduled jobs

Builder payment reminders have a separate, opt-in worker. It DMs each configured
human member of #mlai-studio-builders their full list of open Linear tasks (or an
hours reminder when none are open) on the Thursday before a fortnightly
payment Friday. See the [payment reminder guide](docs/payment-reminders.md)
for configuration, preview, activation, and delivery recovery.

The recommended production arrangement keeps `JOBS_SCHEDULER_ENABLED=false` in
Roo. `mlai-backend` owns the 7 a.m. Melbourne schedule and Slack posting. Roo
only needs job trigger configuration when explicitly used as a manual caller.
Active Points Admins, including committee members, can DM Roo
`run the daily jobs scrape now`; Roo replies directly in the DM, while channel
requests receive a threaded reply.
