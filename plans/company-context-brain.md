# Company Context Brain: design and implementation plan

Prepared 10 December 2026. Proposal only: no service, migration, ingestion or
deployment is authorized by this document.

## Accepted direction and initial implementation (10 December 2026)

The user chose a fresh **public** Hindsight corpus, admin-only publication, no
separate Admin brain route in Public Roo, and grounded company lookup replacing
free-form general chat. The earlier public/private dual-corpus recommendation
below is superseded for this implementation. Existing private backend memory is
not imported or made public. The action skills retain their existing behavior.

See the [implemented service and rollout runbook](../company-context/README.md).
The first version uses text/Markdown uploads, exact source quotations, a named
admin-token portal, Hindsight PostgreSQL and a single-process file registry rather
than a second application SQL database. PDF parsing, SSO, fine-grained fact edits
and multiple service replicas remain future work. Schema initialization and live
deployment have not been performed or approved by this plan.

## Recommendation

Implementation update (14 December 2026): the portal now uses MLAI backend's
Django login with a dedicated token exchange and HttpOnly browser sessions.
See the [operations guide](../docs/company-context-operations.md) for backend-first
deployment and exact callback registration. The initial token-map design above
is historical; tiered reads and MCP remain future work.

Add a root-level `company-context/` service, with a FastAPI management/retrieval
API, a durable ingestion worker and a small authenticated portal. Run Hindsight
as a private dependency and PostgreSQL with pgvector in Docker Compose on the
same VM. Keep original uploads on a persistent volume. Use PostgreSQL for job
state; Redis and a separate vector database are unnecessary for the first release.

Hindsight owns memory extraction and retrieval. Company Context owns documents,
versions, permissions, publication state and the user experience. Roo reads through
Company Context's API; it never connects to the database or unrestricted Hindsight.

Start with human uploads, one organization and one visibility class per corpus.
Provision a public-approved corpus for Public Roo first; private company uploads
remain unavailable to Public Roo. A private corpus may be used only through a
separately authorized Admin Roo integration. Do not silently combine both.

## What exists in this checkout

- [Admin presentation](../roo-standalone/roo/admin_brain.py), the
  [backend client](../roo-standalone/roo/clients/mlai_backend.py) and
  [configuration](../roo-standalone/roo/config.py) implement an existing Admin Roo
  organizational-memory integration using `/org-memory/` backend routes and
  `ORG_BRAIN_*` settings. They do not implement the proposed Hindsight service.
- The confusing name appears in [historical company-brain documents](../docs/company-brain/2026-09-30-review-and-plan.md).
  That September audit describes memory in the separate `mlai-backend` repo;
  its production counts and security findings were not reverified for this plan.
- [Public Compose](../infra/docker-compose.yml) and
  [Admin Compose](../infra/docker-compose.admin.yml) already use separate project
  names, environments and volumes. Public Roo configuration rejects private brain
  authority. Preserve those boundaries.
- [Public deployment](../.github/workflows/deploy-roo.yml) and
  [Admin deployment](../.github/workflows/deploy-admin-production.yml) use SSH and
  Compose on DigitalOcean. Admin deployment follows successful public deployment;
  both use the `roo-production-deploy` concurrency group.
- [NGINX](../infra/nginx/roo.conf) exposes explicit routes and rejects generic
  application traffic. A portal needs a deliberate authenticated ingress path;
  adding FastAPI routes alone will not expose it. Its current 1 MB upload limit
  also needs a route-specific override for the new portal.

Use **Company Context** for the new product and `company-context` for its code and
deployment. Describe existing documentation as **Admin organizational memory**.
Keep existing runtime identifiers and historical paths initially; a global rename
would add risk without delivering the new service. No automatic old-corpus import.

## What Hindsight supplies

The current upstream documentation describes:

- `retain`, `recall` and `reflect`, PostgreSQL-backed tasks, and a Control Plane
  that explores banks, entities, ingestion operations and test queries.
  [Services](https://hindsight.ai/oss/developer/services).
- Document listing, source text/chunks, replacement via the same `document_id`,
  and deletion of a document with its associated memories.
  [Documents](https://hindsight.ai/oss/developer/api/documents).
- Fact inspection, editing and reversible invalidation. **Reprocessing resets fact
  curation**, because it extracts again from the document.
  [Memories](https://hindsight.ai/oss/developer/api/memories).
- Self-hosted PostgreSQL with a vector extension; embedded PostgreSQL is intended
  for development. [Installation](https://hindsight.ai/oss/developer/installation).

Use its Control Plane for engineers behind private access. It is useful immediately,
but the documented development/debugging interface is not evidence of a complete
business portal with our identity, upload, approval and deletion requirements.
Verify the pinned release's actual screens before duplicating useful features.

Build a thin portal for ordinary curators. Do not build a second graph viewer or
reimplement memory extraction. Pin a tested Hindsight release/image digest: these
docs track current upstream and may include features absent from an older release.

## System design

```mermaid
flowchart TD
  Human[Human curator] --> Edge[TLS and login]
  Edge --> Portal[Company Context portal]
  Portal --> API[Company Context API]
  Roo[Authorized Roo reader] --> API
  API --> Registry[(Context PostgreSQL: documents, versions, jobs, audit)]
  API --> Files[Persistent original uploads]
  Worker[Context ingestion worker] --> Registry
  Worker --> Files
  Worker --> Hindsight[Private Hindsight API and internal worker]
  API --> Hindsight
  Hindsight --> Memory[(Hindsight PostgreSQL with pgvector)]
```

The two database boxes can be two databases with distinct roles in one PostgreSQL
container for a single audience. Never edit Hindsight tables from the application.
If both public and private corpora are deployed, use separate Hindsight instances,
database credentials, queues and upload volumes; banks/tags alone are not the
security boundary. Only the narrow authorized API is reachable from a Roo runtime.

### Storage and ingestion

1. An authenticated curator uploads UTF-8 text/Markdown, pastes a note, or uploads
   a text-based PDF. Record title, owner, source date, review date and corpus.
   Defer OCR, Office files, URL crawling and external connectors.
2. Validate MIME/type, size and encoding; generate storage paths server-side.
   Parse PDF in a bounded worker process. Reject encrypted/unsupported files and
   report empty/scanned PDFs clearly. Never execute content or fetch embedded URLs.
3. Persist immutable original, checksum and version record, then atomically create
   an ingestion job. Return `202` with document/job IDs. Orphan files are cleaned
   after failed transactions; no request waits for an LLM.
4. Worker leases the job, extracts normalized text, invokes Hindsight retain with
   a deterministic version-specific document ID and records its operation ID.
   Poll operation state; do not treat an accepted HTTP response as indexing success.
5. On success, record memory count and mark the version ready for publication.
   Zero extracted memories is visible as `needs_review`, not misleading success.
   Curator publishes the reviewed version; retrieval admits only active versions.

Use version-specific IDs such as `document_uuid:version_uuid` so retries target the
same content. Serialize jobs per logical document, use bounded exponential retries,
lease expiry and reconciliation after crashes. Retain is not a distributed
transaction: reconcile timeouts before retrying, and test the selected release's
duplicate/operation behavior. Avoid duplicate facts and runaway LLM bills.

Minimum tables: `documents`, `document_versions`, `ingestion_jobs`, `audit_events`
and `deletion_requests`. Include actor, timestamps, checksum, storage key,
Hindsight IDs, operation ID, attempts, safe error code and optimistic version.
Track extraction/embedding configuration for reproducibility. Keep document
lifecycle (draft/active/archived/deleting/deleted) separate from job state
(queued/extracting/retaining/ready/needs_review/failed).

### Retrieval and removal correctness

The registry is authoritative for which document versions may be used. Resolve
the corpus server-side from authenticated scope; never accept an arbitrary bank
or caller-asserted audience. Recall must be restricted to active version IDs using
the selected release's supported filters, and results must be checked against the
registry again before leaving the service. Overfetch within a bounded budget when
filtering removes candidates. Return citations with document and version IDs.

For v1, return document-backed facts/chunks only. Disable derived observations,
mental models and `reflect` in the Roo path until dependency-aware removal is
proven. A summary assembled from several documents cannot safely be filtered by
one source ID. If pinned Hindsight cannot enforce the required source constraints,
block Roo rollout until a tested alternative exists; post-filtering opaque
generated answers is insufficient.

Replacing a source publishes a ready new version atomically in the registry and
retires the prior version; cleanup deletes old indexed versions afterward. An
archive immediately excludes all its versions and enqueues Hindsight removal;
restoring explicitly reindexes and republishes. A purge immediately denies reads,
cancels queued work, drains in-flight work under the per-document lock, deletes
every Hindsight version, and removes originals/normalized text. Recheck tombstones
before and after retain so racing work cannot resurrect deleted content. Reconcile
until upstream absence is confirmed. UI distinguishes blocked, cleanup pending and
fully purged; failures never restore visibility.

Avoid retrieval/answer caches initially. Later caches must include a corpus
revision and be invalidated on archive, replacement, permission change and purge.
Keep only content-free audit metadata after purge. Backups expire under a defined
retention policy; replay deletion tombstones before restored data can serve reads.

### API contract (proposed)

| Method/path | Purpose |
| --- | --- |
| `POST /v1/documents` | Upload file or text, metadata and idempotency key; return 202/job |
| `GET /v1/documents` | Paginated inventory, status, owner, title and review filters |
| `GET /v1/documents/{id}` | Metadata, active version, processing state and history |
| `GET /v1/documents/{id}/versions/{version}` | Authorized original/text preview |
| `POST /v1/documents/{id}/versions` | Upload corrected replacement |
| `PATCH /v1/documents/{id}` | Update title, owner or review date with optimistic lock |
| `POST /v1/documents/{id}/publish` | Publish a specified ready version |
| `POST /v1/documents/{id}/archive` | Exclude immediately and start index cleanup |
| `POST /v1/documents/{id}/restore` | Reindex archived content for review |
| `DELETE /v1/documents/{id}` | Explicit purge; return 202/deletion job |
| `POST /v1/documents/{id}/reprocess` | Explicit extraction retry, guarded by curation state |
| `GET /v1/documents/{id}/memories` | Inspect source-linked extracted facts |
| `GET /v1/jobs/{id}` | Progress, safe failure and retry state |
| `POST /v1/recall` | Authorized evidence retrieval, bounded query/token budget |
| `GET /health/live`, `GET /health/ready` | Process and dependency/schema readiness |

All object routes enforce authorization, including downloads, jobs and citations.
Roo receives recall-only authority. Curators upload/publish/archive; purge requires
an administrator. Use existing organization OIDC if available, with server-side
allowlisted membership and roles; select issuer/client registration before portal
implementation. Browser uses secure HttpOnly session cookies and CSRF protection;
service callers use distinct scoped credentials. Never put service secrets in JS.

### Portal MVP

- Library: searchable source inventory, upload date, owner, freshness, active
  version, memory count, processing failures and review reminders.
- Upload: file or pasted text, metadata, progress and explicit publish step.
- Source detail: original/text preview, extracted facts with provenance, version
  history, replace, archive/restore and separately confirmed purge with status.
- Query tester: see exactly which sources the permitted Roo reader would receive.
- Activity: who uploaded, published, replaced, archived or purged a source.

Prefer correcting the source and publishing a replacement over silently editing
individual facts. Fact-level edit/invalidate is phase two: it needs durable curation
records and a reprocessing policy. Until then, archive or replace a source containing
bad facts. Direct Control Plane mutations are restricted to operators and require
reconciliation; do not offer curators two conflicting management surfaces.

### Deployment and operations

Proposed files: `company-context/{app,tests,web,Dockerfile,pyproject.toml,.env.example,README.md}`,
`infra/docker-compose.company-context.yml`, a dedicated NGINX configuration,
`.github/workflows/company-context-ci.yml` and
`.github/workflows/deploy-company-context.yml`.

Build the static portal into the service image for v1; API and ingestion worker
use that image with different commands. Start Hindsight with its internal worker
for modest upload traffic. Give it a stable worker identity and sufficient graceful
shutdown time; separate Hindsight workers only when measured load requires it.

Use a distinct Compose project (`roo-company-context`), release directory and
environment file on the existing VM. PostgreSQL and Hindsight publish no host ports.
Join only the API to the required gateway network. Serve the portal through a
dedicated TLS hostname/reverse proxy without opening generic Public Roo routes.
Local persistent database storage is reasonable for MVP, but VM loss is a shared
failure domain: back up databases and originals off-VM, encrypt them, and rehearse
restore. Monitor disk, queue age, failed operations, memory count, provider cost,
latency and backup age. Cap upload size, worker concurrency and daily ingestion spend.

CI runs on service/Compose/workflow changes and separately tests Roo integration
changes. Deploy only an exact tested main SHA and immutable images through a
protected production environment. Use the existing deployment concurrency group
when touching the shared host/proxy, or a shared host lock if checkouts diverge.
Deploy the new Compose project only; never run another project's `--remove-orphans`.
Existing public deployment currently runs on main pushes: document and refine path
gating so context-only changes do not unnecessarily redeploy Public/Admin Roo.

Preflight approved schema version, secrets and disk; apply only a specifically
approved migration in a separate step; start services; verify readiness, release
SHA and network/credential isolation. Roll back application images to the previous
release without dropping volumes. Schema compatibility is a separate gate; image
rollback cannot reverse a database migration. Disable Hindsight startup migrations
using the pinned release's verified configuration and test that startup fails
closed on incompatible schema. No implicit schema creation on first boot or in CI.

## Implementation sequence

| Phase | Deliverable | Completion evidence | Estimate |
| --- | --- | --- | --- |
| 0: compatibility and scope | Pin Hindsight; choose portal identity, initial corpus/audience and VM resource budget; inspect Control Plane | Versioned API contract for retain, recall, operations, filters and deletion; explicit schema/migration inventory | 1–2 days |
| 1: isolated foundation | Root service, API/auth skeleton, schema proposal, Compose and CI | Offline auth/object-access tests; rendered Compose isolation; no startup migrations; obtain approval before creating any migration | 2–3 days |
| 2: ingestion and lifecycle | Originals, version registry, durable worker, retain adapter, publish/archive/replace/purge | Retry/crash recovery; concurrent replace/delete; zero facts; old/deleted source absent from recall; limits and audit | 3–5 days |
| 3: curator portal | Login, library, uploads, source/fact previews, processing status, publication and deletion | Browser acceptance from upload through query and removal; unauthorized users denied; escaped source content | 3–4 days |
| 4: Roo reader | Separate client and explicit read-only skill with citations and feature flag off by default | Skill routing and surface tests; no write authority; private canary never reaches Public Roo; timeout/empty results handled honestly | 2–3 days |
| 5: release readiness | Independent GitHub deployment, runbook, backups, restore and pilot | Approved migrations only; exact-SHA deployment; restore with tombstones; rollback; curator-reviewed question set | 2–3 days |

Budget roughly three to four working weeks for one engineer, with identity access
and knowledge-owner review available. Compatibility gaps and document parsing may
extend this. No connectors, autonomous Roo writes, OCR, broad legacy migration or
fine-grained private document ACLs in this estimate.

Use fake Hindsight/provider adapters for routine CI. Run live provider integration
checks only when specifically authorized, with synthetic documents and development
credentials. Split existing Roo tests as its workflow requires. Release gates:
correct source citations; abstention on missing evidence; deletion and replacements
visible immediately through the authorized API; no cross-audience access; durable
job recovery; measured cost/latency at representative upload volume.

Future Roo writes should create **proposals** in a review inbox, using a separate
write scope and human publication. They must not silently publish conversation
text into shared company knowledge.

## Decisions to settle before implementation

Recommended defaults are public-approved Roo context plus a separate private
curator corpus, existing organization OIDC, manual publish, and text/Markdown/PDF.
Confirm which Roo surface should read the first release, the organization login
provider, and who can publish/purge. Inspect VM capacity and choose backup retention
before deployment. These choices do not block reviewing this architecture.
