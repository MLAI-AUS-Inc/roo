# AI agent contributor guide

Read [`../README.md`](../README.md) before working in this repository. The active
application root is `roo-standalone`; do not assume commands run from the Git
repository root.

## Safety and trust boundaries

- Keep Public Roo and Admin Roo credentials, configuration, and permissions
  separate.
- Never place `ORG_BRAIN_API_KEY` or equivalent administrative authority in the
  public runtime.
- Never send Slack messages, create Linear issues, moderate content, trigger
  jobs, or call live external services unless the user explicitly requests the
  external action.
- Never use production tokens in tests or local development.
- Never create, run, or apply a database migration without explicit approval
  for that specific migration, including migrations invoked indirectly.
- Treat runtime skills as executable capabilities, not passive prompt text.

## Working directory and commands

Run Python application commands from `roo-standalone`:

```bash
cd roo-standalone
source .venv/bin/activate
pytest
uvicorn roo.main:app --reload
```

Do not start a server for a documentation-only task. Prefer targeted tests for
the module or skill in scope.

## Code and documentation map

- `roo-standalone/roo/main.py`: FastAPI composition root
- `roo-standalone/roo/router.py`: request and intent routing
- `roo-standalone/roo/config.py`: runtime configuration
- `tests/roo`: application tests
- `roo-standalone/skills`: runtime skill packages
- `roo-standalone/bridge`: bridge service
- `tests/bridge`: bridge tests
- `tests/evals`: routing and addressing evals, and the fake-community sandbox
  for unprompted replies (`docs/roo-reads-the-room.md`)
- `infra`: Compose files and NGINX configuration
- `roo-standalone/slack-app-manifests`: requested Slack scopes and events
- `docs`: service operations and incident notes

Root-level plans and audits may be historical. Verify their claims against the
current application and configuration before using them as instructions.
Create new repository plans in [`plans/`](plans/) and link to them from
relevant documentation. Plans describe proposed work; they do not override
this contributor guide or authorize external actions.

## Change expectations

- Record completed cleanup, testing, security, and delivery work concisely in
  [`../IMPROVEMENT_LOG.md`](../IMPROVEMENT_LOG.md), including relevant checks.
- Preserve signature validation, replay protection, identity matching, channel
  allowlists, and explicit action gates.
- Keep external side effects behind reviewed, testable boundaries.
- Update the relevant environment example and documentation when configuration
  changes.
- Update skill routing tests when triggers, permissions, or side effects change.
- For documentation-only changes, validate paths and links without contacting
  external services.

## Cursor Cloud specific instructions

- Run application commands from `roo-standalone` with its Python 3.11 `.venv`.
- `pytest` imports settings at collection time. Use the same non-production
  placeholders as `.github/workflows/deploy.yml`: `SLACK_BOT_TOKEN=test`,
  `SLACK_SIGNING_SECRET=test`, `OPENAI_API_KEY=test`, and
  `FOUNDER_TOOLS_LINK_ORIGINS=https://mlai.au`. Keep the suites split the way
  that workflow does; some modules stub imports for the rest of the process.
- `mlai-backend` is a separate public repository,
  `github.com/MLAI-AUS-Inc/mlai-backend`, checked out at `/opt/mlai-backend`.
  Roo calls it over HTTP. Local `MLAI_BACKEND_URL` is `http://127.0.0.1:8001`.
  Do not point routine local work at `https://api.mlai.au`.
- Do not start the backend Compose stack or run `manage.py migrate`. That web
  service applies migrations on startup. Safe backend checks are
  `makemigrations --check --dry-run` and `manage.py check` with a SQLite
  `DATABASE_URL`, after that repo's own dependencies are installed.
- Do not start `uvicorn` until `scripts/migrate_coworking_booking_intents_v3.py`
  has explicit approval. Public Roo refuses to boot until that local SQLite
  schema exists, and the script is a database migration.
