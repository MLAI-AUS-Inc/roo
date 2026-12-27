# Company Context operations

Setup, API and deployment reference for the [Company Context Brain](../company-context/README.md).
The service README describes the product and vision; dated local setup and
verification records belong in the [improvement log](../IMPROVEMENT_LOG.md).

## Components

- FastAPI API and curator portal in one image, one process.
- Hindsight Python-managed local daemon and internal worker within the Company Context container.
- Dedicated PostgreSQL/pgvector container and named volume for Hindsight memory.
- Durable JSON registry for drafts, sources, job IDs and content-free audit events.

The registry intentionally avoids a second SQL schema for this small initial VM
service. Atomic file replacement, fsync and an exclusive process lock protect its
state. Do not run multiple replicas or Uvicorn workers against the same registry.
The service holds no memory in `mlai-backend` and has no credentials for it.
Before expanding beyond 2,000 sources, move the registry to a separately approved
SQL schema and add pagination, retention and background scheduling capacity.

## Code layout

`company-context/context_service/api/` owns the HTTP API:

```text
api/
├── app.py              # App factory, lifecycle, middleware and router registration
├── authentication.py   # Backend token exchange and in-memory browser sessions
├── dependencies.py     # Admin authorization and shared registry helpers
├── schemas.py          # Validated request bodies
└── routes/
    ├── auth.py         # /auth/* (Django sign-in, callback, session and logout)
    ├── health.py       # /health/*
    ├── portal.py       # / and /portal.js, /portal.css
    ├── documents.py    # /v1/documents/*
    ├── admin.py        # /v1/admin/*
    └── recall.py       # /v1/recall
```

The Docker entry point is `context_service.api.app:app`. Ingestion and cleanup
transitions live in `context_service/worker.py`; Hindsight access and registry
persistence remain in `hindsight.py` and `storage.py`. All routers share the
app's registry, mutation lock and backend through request state.

## Administration

The portal accepts pasted text and UTF-8 `.txt`/`.md` uploads up to 24,000
characters. PDF/OCR and additional source connectors are not implemented.

Click **Sign in with MLAI**. The browser goes to MLAI's unified Django
login screen; credentials are entered there, never into Company Context. Shared login accepts active MLAI users; Company Context's admin policy requires
a current Django superuser. Staff-only accounts,
Points Admin membership and Chat credentials do not confer curator authority.

A one-time authorization code with PKCE is exchanged server-to-server for a
15-minute, Company Context-specific backend token. That token remains in process
memory. The browser receives an opaque HttpOnly, SameSite cookie (Secure over
HTTPS), not a token to paste or store. Every protected API request checks current
identity and superuser authority with the backend. Cookie-authenticated writes
also require the exact portal Origin and a per-session CSRF token. Signed-in
sessions survive page reload but expire after 15 minutes or a service restart;
sign in again to renew. Sign-out affects this portal session, not Django login
or other MLAI applications. Backend outages deny protected access.

Configure both services before rollout. In Company Context's `context.env`:

```dotenv
CONTEXT_AUTH_BACKEND_URL=https://api.example.org
CONTEXT_AUTH_ISSUER=https://api.example.org
CONTEXT_PUBLIC_URL=https://context.example.org
CONTEXT_AUTH_CLIENT_ID=company-context
```

Set `CONTEXT_AUTH_ISSUER` to the backend's exact `MLAI_UNIFIED_AUTH_ISSUER`.
If omitted, it defaults to the browser backend URL. The portal rejects callbacks
with a missing, duplicated, or different issuer before exchanging the code.

Register Company Context as a client of the shared toolkit provider:

```bash
python manage.py register_unified_auth_client --client-id company-context \
  --name "Company Context" --redirect-uri https://context.example.org/auth/callback
```

Replace the example domains with the provisioned hosts. Backend support and the
approved Django OAuth Toolkit provider schema must be deployed first. Clients,
codes, token replay protection, refresh and revocation use the toolkit's database
models. Chat keeps its current authentication flow and is not registered or migrated.
The unified provider authenticates the user; this service checks the returned
`is_superuser`, client ID and audience before permitting administration.
Remove obsolete `CONTEXT_ADMIN_TOKENS`; static admin tokens are no longer accepted.
For local Docker, use `http://host.docker.internal:8001` as `CONTEXT_AUTH_BACKEND_URL`,
`http://127.0.0.1:8001` as `CONTEXT_AUTH_BROWSER_URL`, and
`http://127.0.0.1:8090` as the public URL, with that exact callback registered.
Set the issuer to the backend's configured value; its local default is
`http://localhost:8000`, even if the browser connects through another address.
The browser URL defaults to the backend URL when omitted, which suits a shared
public HTTPS backend hostname. For an SSH tunnel on local port 8091, use `http://127.0.0.1:8091` for the public
URL and register `http://127.0.0.1:8091/auth/callback` instead. Register each permitted callback exactly; wildcard callbacks are rejected. HTTP is accepted only for local development;
use HTTPS for a public hostname. Configure ingress rate limits and redact `/auth`
query strings and backend token request/response bodies from logs.

1. Save a draft. Only authenticated admins can see drafts.
2. Review the entire text and choose **Publish publicly**, explicitly confirming
   it is suitable for anyone to read. Publication queues Hindsight extraction.
3. The worker polls every active operation and submits queued documents while
   fewer than four ingestions are active. Only completed ingestion with nonzero memories
   becomes published. Empty extraction and failed jobs stay out of answers.
4. Replace creates a new draft linked to its current published source. The old
   source remains readable until the replacement is indexed. Publication swaps
   visibility atomically and queues removal of the old index entries.
5. Remove immediately tombstones the source and clears its local title/text.
   Physical Hindsight cleanup waits for any retain operation to finish. Pending
   cleanup remains blocked from retrieval, even if upstream is unavailable.

A failed publication can be explicitly retried by the admin. Lost acknowledgements
reuse the persisted Hindsight operation UUID, preventing duplicate jobs. Transient
submission failures are bounded to three attempts, at five-second worker intervals;
terminal upstream failures require review. Physical deletion retries indefinitely
and exposes its safe error state in the portal. No fact-level edits are offered:
replace a source instead, avoiding Hindsight reprocessing undoing fact curation.

The portal uses a public library and authenticated administration. Endpoint writes
always verify backend admin identity; hiding a button is not authorization. Source content
renders with `textContent`, and Slack quotes escape mentions and link markup.
Only world/experience facts belonging to currently published registered documents
are eligible for recall. Observations and unknown/private-bank IDs are excluded.
Source eligibility is checked again after lookup and before Roo renders an answer.
No retrieval or answer caches are used.

## API

| Route | Authority | Purpose |
| --- | --- | --- |
| `GET /` | Public | Library and admin portal shell |
| `GET /auth/login` | Public | Start Unified Django sign-in with state and PKCE |
| `GET /auth/callback` | Bound one-time handoff | Exchange code; set HttpOnly session |
| `GET /auth/session` | Session cookie | Current admin identity and CSRF token |
| `POST /auth/logout` | Session and CSRF | Remove this portal session |
| `GET /v1/documents` | Public | Published source text, title and ID |
| `POST /v1/recall` | Public | `{query}` to bounded source evidence |
| `GET /v1/admin/documents` | MLAI admin session/token | Drafts and job state |
| `GET /v1/admin/audit` | MLAI admin session/token | Last 200 content-free events |
| `POST /v1/documents` | MLAI admin session/token | `{title, content, replaces?}`, with `Idempotency-Key` |
| `POST /v1/documents/{id}/publish` | MLAI admin session/token | `{confirm_public:true}`; returns 202 |
| `DELETE /v1/documents/{id}` | MLAI admin session/token | Block immediately and queue purge; returns 202 |
| `GET /health/live` | Public | Process liveness |
| `GET /health/ready` | Public | Worker, existing public bank, release SHA |

Published-source reads require no admin credentials. Protected API clients may
also present a valid dedicated backend bearer token; generic JWTs, Chat tokens
and former static admin tokens are rejected. Unknown input fields (including bank, roles
or permissions), oversized input and malformed IDs fail closed. The bank is chosen
server-side. Provision a random `CONTEXT_READ_API_KEY` of at least 32 characters
in Company Context's private environment and set the same value as
`COMPANY_CONTEXT_READ_API_KEY` in Public Roo. This key grants published-source
reads only; it cannot manage documents or access the admin API. Without it,
Roo's knowledge requests fail closed. Keep it separate from admin credentials.

## Deployment path

[Compose](../infra/docker-compose.company-context.yml) uses project
`roo-company-context` and independent `context-registry` / `context-postgres`
volumes. Only the Company Context API joins `roo-admin-gateway`; PostgreSQL and
Hindsight publish no host ports. The portal binds to `127.0.0.1:8090`. Use an SSH
tunnel for the initial portal. A public HTTPS hostname and an ingress rate limit
must be provisioned before exposing the API directly to the internet.

[Company Context CI/deploy](../.github/workflows/company-context.yml) tests and
builds on service changes. Deployment is an explicit manual dispatch from main,
protected by the `company-context-production` GitHub environment. It uses the
existing `DO_HOST`, `DO_USERNAME`, `DO_SSH_KEY` secrets and the shared production
concurrency group. Hindsight applies its schema updates on startup to the dedicated Company Context database.

The independent workflow deploys only `roo-company-context`. Existing Public Roo
and Admin Brain deployments remain enabled and are not switched over by this
release. Production Roo integration is a separate cutover.

On first deployment, [the bootstrap script](../company-context/scripts/deploy.sh):

1. Creates a dedicated mode-600 production environment with new database
   credentials. Login URLs must be provisioned explicitly before startup. It uses the existing production Roo provider key on the VM; no
   development credentials are uploaded. An operator can provision `context.env`
   in advance to use a separate production provider key.
2. Builds the pinned Hindsight Python bundle and starts dedicated PostgreSQL,
   retaining its existing volume.
3. Stops any previous standalone Hindsight container, then starts Company Context.
   Its local Hindsight daemon initializes or upgrades the dedicated database and
   creates the public bank if needed.
4. Checks readiness and the release SHA. Deployment does not ingest documents.

Hindsight runs on localhost inside Company Context. Keep database backups before
upgrades. Provider and database credentials remain on the VM; user access tokens
remain in API memory.

The portal remains bound to `127.0.0.1:8090`; exposing a public HTTPS hostname is
separate from deploying the service. Backups and broader production acceptance
checks must be completed before onboarding company data.

### Public HTTPS portal

The optional [Company Context ingress Compose file](../infra/docker-compose.company-context-ingress.yml)
adds a dedicated NGINX container on port 443. It proxies to `company-context:8010`
over the private Compose network; the existing Public Roo NGINX on port 80 is
unaffected. The portal's direct host binding stays on `127.0.0.1:8090`.

Before starting ingress, choose a hostname and have its DNS `A` record point to
the Droplet's public IPv4 address. DigitalOcean's normal Droplet IPv4 stays
assigned for the Droplet's lifetime; use a Reserved IP if the address must move
to a replacement Droplet. Make port 443 reachable through the Droplet firewall.
Provision a trusted TLS certificate for the hostname in a host directory as
`fullchain.pem` and `privkey.pem`, with renewal handled by the certificate
provider. Do not put private keys in the repository. Set these values in the
Company Context production environment:

```dotenv
CONTEXT_PUBLIC_HOST=context.mlai.au
CONTEXT_PUBLIC_URL=https://context.mlai.au
CONTEXT_TLS_CERT_DIR=/srv/roo-company-context/tls
```

Set `CONTEXT_AUTH_ISSUER` to the backend's configured OAuth issuer and register
`https://context.mlai.au/auth/callback` as the exact client callback. Start the
already approved Company Context service first, then enable ingress using both
Compose files:

```bash
docker compose --env-file context.env \
  -f infra/docker-compose.company-context.yml \
  -f infra/docker-compose.company-context-ingress.yml \
  up -d context-ingress
```

NGINX rejects a different Host, limits requests under `/auth/`, and omits access
logs so authorization codes and OAuth state do not appear in proxy logs. Verify
the certificate, portal page, login redirect and callback after DNS resolves.
The Company Context service's normal deploy leaves this optional ingress
container running; certificate renewal must reload NGINX.

## Recovery and limits

Back up both named volumes off-VM, encrypted. A consistent backup needs the service
paused while the registry is captured; use a PostgreSQL-consistent database backup.
Keep deletion records beyond backup retention. Before serving a restored snapshot,
merge later tombstones, replay upstream deletes, then verify published sources.
Never restore a pre-deletion registry directly into a serving service.

For rollback, point the dedicated Compose project at its previous release with the
same volumes and pinned Hindsight digest, restart just that project, and verify
readiness. Do not roll Public Roo back to the old free-chat/private-relay behavior
as a workaround. If Hindsight needs a new schema, image rollback alone is insufficient.

Monitor disk/backup age, processing/deleting rows, safe errors and provider spend.
The worker permits four active ingestions; large files, OCR and bulk connectors are
out of scope. Ingress rate limiting and the configured MLAI login backend must
precede a broadly exposed portal. Backend superuser identity supplies write
authority; Slack role claims do not. Fact extraction and model relevance decisions are probabilistic;
quote validation prevents invented output text but is not proof of relevance.

## Offline checks

```bash
python -m pytest company-context/tests -q
```

Roo's grounding integration and its application tests are tracked separately in
[PR #375](https://github.com/MLAI-AUS-Inc/roo/pull/375). This authentication release
does not change Roo's existing routing or community response behavior.

Install `pytest`, `pytest-asyncio` and `pyyaml` alongside the service requirements
for the service test suite. All new tests use fake memory/model adapters. No service boot, provider ingestion,
production query, database migration or deployment is needed for these checks.


### Roo response routing

The router selects `respond_in_chat` for an immediate response from the supplied
Slack context. It selects the read-only `company-context-lookup` skill when
company information needs retrieval, resolving references into a self-contained
`query`. If a reference is ambiguous, Roo asks for the missing detail. No extra
LLM routing call or agent loop is introduced. Only the resolved query is sent
to the Context API. Selected Slack context is supplied separately to the answer
model as untrusted context, and company answers remain verified published quotes.
Explicit `ROO_ENABLED_SKILLS` overrides must include `company-context-lookup`
to offer this skill; it is included in the default public catalog.
