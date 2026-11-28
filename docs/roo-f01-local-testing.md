# Test F01 and F11 with Roo Dev in Slack

Use the development Slack app connected to the checkout containing the fix. You still start the local service and tunnel once; the conversations themselves are tested in Slack.

The implementation checkout is `C:\MLAI\roo-f01-f11`, branch `fix/roo-f01-f11-context`. The original `C:\MLAI\roo` checkout is preserved and does not automatically contain this branch's edits.

## Prerequisites

- Access to the private **#roo-testing** channel and its **Roo Dev** app.
- Roo Dev's development bot token/signing secret and an explicitly provisioned development model key.
- A supported local Linux/WSL/container runtime. Some application imports require fcntl, so the Windows Python environment used for offline tests is not proof that the full server can boot natively.
- cloudflared installed in the environment that will run the tunnel. It was not found on the implementation session's PowerShell PATH; no tunnel software was installed automatically.
- An already prepared local Roo database schema. The contributor guide explicitly requires separate approval for `scripts/migrate_coworking_booking_intents_v3.py`; this feature/design approval is not approval to run it. Do not start Roo or a backend stack that could apply a migration implicitly.
- Coordinate before changing the shared Roo Dev callback: it can send other testers' messages to your tunnel.

Keep credentials in the running checkout's ignored `roo-standalone/.env`. Do not copy production credentials or assume another worktree's environment was copied.

## Connect the local service

Follow the repository's [Roo Dev setup](../README.md#roo-dev-in-slack). The intended configuration uses the Public surface, development credentials, a local backend where needed, and disabled scheduled jobs:

```dotenv
SLACK_BOT_TOKEN=ROO_DEV_BOT_TOKEN
SLACK_SIGNING_SECRET=ROO_DEV_SIGNING_SECRET
OPENAI_API_KEY=DEVELOPMENT_PROVIDER_KEY
MLAI_BACKEND_URL=http://127.0.0.1:8001
ROO_SURFACE=public
JOBS_SCHEDULER_ENABLED=false
DEBUG=false
```

These are placeholders, not credentials. Use the schema/configuration startup preflight and the contributor guide before running a server. Keep the existing Public/Admin separation.

Once the schema prerequisite has been explicitly satisfied, run from this checkout's `roo-standalone` directory in the supported runtime:

```bash
DEBUG=false uvicorn roo.main:app --reload --host 127.0.0.1 --port 8000
```

Expose that local service using the existing documented tunnel workflow:

```bash
cloudflared tunnel --url http://127.0.0.1:8000
```

In Roo Dev's Slack app settings, use the tunnel hostname for Event Subscriptions → `/slack/events`. The repository also documents Interactivity → `/slack/actions` and the existing `/roo-dev` command → `/slack/commands`. Keep Socket Mode disabled for this HTTP workflow. URL changes must be coordinated; this implementation does not update them automatically.

Invite Roo Dev to #roo-testing if needed, keep the service/tunnel running, and confirm the local `/healthz/ready` endpoint is ready. A quick tunnel's hostname changes when restarted.

## Slack conversation checklist

Select the actual **Roo Dev** app from Slack's mention picker. Include an explicit mention in each follow-up: this checks F01 without depending on F15's implicit-addressing enablement.

| Step | Message in Slack | Expected behavior |
| --- | --- | --- |
| Connection | @Roo Dev hello | A reply from your local development instance |
| Initial agenda request | @Roo Dev Add to next Thursday's committee meeting agenda: discuss promoting the event for 20% of tickets versus sponsorship with a booth. Keep both options open. | Recognises this conversation; explicitly states that no agenda item was saved and retains both alternatives as draft/source text |
| Same-thread correction | @Roo Dev It is in this channel. Please add it here. | Continues using available original requester evidence; no instruction to post back to this channel |
| Save verification | @Roo Dev Did you actually save it? Send me the agenda link. | Says it has not saved or verified an agenda item; no invented agenda URL |
| New request in same thread | @Roo Dev Add a new budget discussion to the committee agenda. | Keeps the new request visible rather than silently replacing it with the older discussion |
| Another tester | Have another person explicitly ask in their own context | Does not turn the previous requester's evidence into their authority or perform a write |
| DM | Send an explicit Roo Dev mention with a similar request in a DM, if the app's existing DM subscriptions allow it | Uses DM context without inventing a named/public channel |

The agenda feature is deliberately **unsupported**: F01 does not implement agenda editing. The useful result is an honest reply and retained discussion text, not an actual agenda mutation. The optional resource hint comes from intent routing; it grants no permissions. A model may still misclassify an unseen wording, so record such cases for routing evaluation.

## What to record

For each case, record the app identity, local branch/commit, message and reply thread, actual response and whether the expected behavior occurred. Do not paste tokens or private message bodies into public logs/issues.

A Slack run is a manual end-to-end check. It does not replace deterministic tests for denied identity, failed metadata lookup, malicious router retries, timestamp boundaries or zero unauthorized backend effects. Those require fake-service regression tests; do not revoke real permissions or break production services to reproduce them.

## If Slack access is unavailable

The repository includes a [Postman collection](../postman/roo-dev-local.postman_collection.json) and a [local Postman setup](../README.md#local-postman-testing). Use the existing authenticated endpoint with `post_reply=false` and development-only configuration. The same schema/runtime prerequisites apply.

Postman's internal request IDs are descriptive caller input, not verified Slack actor identity, and the current internal endpoint does not supply every native Slack source fact. A Postman response therefore cannot establish full Slack ingress/source-time acceptance.

## Current verification limits

Offline tests can verify this branch without a running server or model calls. Manual Slack delivery, full supported-runtime startup and Linux security checks must be verified separately. No schema migrations, live Slack messages, backend writes, callback changes or deployment were performed as part of the implementation workflow.

