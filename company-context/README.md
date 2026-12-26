# Company Context Brain

Company Context is MLAI's shared knowledge service. It gives Roo a foundation for
answering company questions from curated evidence, and gives administrators a
place to publish and maintain that knowledge.

The management portal is a Next.js application in `frontend/`, served by the
Company Context API. To build it locally (Node.js 22.12+ required):

```bash
cd company-context/frontend
npm ci
npm run build
```

Then start the API from the `company-context` directory with
`uvicorn context_service.api.app:app --host 127.0.0.1 --port 8090` and open
`http://127.0.0.1:8090`. Rebuild after changing the frontend. The Docker image
builds the portal automatically. Configure authentication, storage, and
Hindsight as described in the operations guide before managing knowledge.

The portal includes Hindsight Control Plane Constellation, button, card, input,
textarea, tabs and table components from upstream commit
`1c80461ed96d35b879595406b55045b8a9b3055a`.
Their copyright and MIT license are in `frontend/HINDSIGHT-LICENSE`.
The browser sends an HttpOnly session cookie to Company Context; the service
holds the MLAI access token and validates it with Unified Auth for every
protected request. Cookie-authenticated mutations also require an origin and
CSRF token check. Published read and recall endpoints require the separate
read-only service key for Roo, or an authenticated admin session.
The server keeps access and rotating refresh tokens in process memory; the
browser receives an opaque HttpOnly cookie. Access tokens refresh as needed for
up to 24 hours and admin authority is revalidated on each protected request.
Logout attempts to revoke the refresh token. Restarting the service clears all
sessions and requires sign-in again.

Signed-in administrators can inspect a published document's stored memories,
run a recall query against published sources, and review publication activity.
Memory inspection requires Hindsight's `memories/list` endpoint. Recall displays
matching memory facts; it does not generate an answer from Roo.
The Memories, Graph and Entities views span published sources; graph nodes are
independently checked against published memory IDs. Operations lists only
documents managed by Company Context, with sanitized upstream status details.
The bank views inspect up to 1,000 memories.
Hindsight is configured with `HINDSIGHT_API_LLM_OUTPUT_LANGUAGE=English` so
generated facts and entity names stay in English. Original uploaded text is
retained separately. Changing this setting does not rewrite existing memories;
affected documents must be reprocessed.
Memory tags can be filtered in the portal. Entity relationships show
co-occurrence in published memories with supporting evidence; they are not
claims of a verified relationship. Operation history is paginated from
Hindsight and restricted to records that can be associated with Company
Context documents. Unattributed operations are omitted.

For frontend development, start the API from the repository root with
`./company-context/scripts/run-local.sh`, then run `npm run dev` from
`company-context/frontend` and open the Next.js URL. The script uses
`company-context/.venv`, or an active Python virtual environment;
install `company-context/requirements.txt` and then `hindsight-all==1.3.1` with `--no-deps` in that interpreter first. It uses
local Django on port 8000 and stores the registry in `company-context/data`.
Its environment variables can be overridden before starting it. Next.js
proxies API and login requests to port 8010. To test sign-in through Next.js,
set the API's `CONTEXT_PUBLIC_URL` to the exact frontend origin and register that
origin's `/auth/callback` with Unified Auth. Set `HINDSIGHT_API_DATABASE_URL`
to the dedicated local PostgreSQL database and configure the provider credentials.
The Python package starts Hindsight on localhost inside the service container.

## Service architecture

```mermaid
flowchart LR
    subgraph sources["Knowledge sources"]
        uploads["Text & Markdown uploads"]
        feeds["Documents, meeting notes<br/>and project updates"]
    end

    subgraph clients["People & agents"]
        portal["Data management portal"]
        roo["Roo"]
        agents["Personal AI agents"]
    end

    login["MLAI backend<br/>Django sign-in + admin identity<br/>Shared identity with MLAI Chat"]

    subgraph context["Company Context service"]
        publish["Curate & approve<br/>Admin-only publication"]
        ingest["Ingestion worker<br/>Versioned sources & provenance"]
        access["Knowledge API<br/>Public, team & admin permissions"]
        memory["Hindsight<br/>Structured memory & retrieval"]
    end

    db[("PostgreSQL<br/>Company memory")]

    uploads --> portal
    feeds -->|Approved connectors| publish
    portal -->|Create, publish, replace, remove| publish
    publish --> ingest
    ingest -->|Retain approved content| memory
    roo <-->|Questions & source evidence| access
    portal <-->|Browse published knowledge| access
    agents <-->|MCP| access
    login -->|Verified identity & admin rights| publish
    login -->|Identity for restricted access| access
    access <-->|Search permitted sources| memory
    memory <--> db

    classDef service fill:#e8f5ee,stroke:#26715b,color:#153e32
    classDef identity fill:#f3efff,stroke:#8875b5,color:#463665
    classDef storage fill:#eaf2fb,stroke:#547ba6,color:#203e60
    class uploads,feeds,portal,roo,agents,publish,ingest,access,memory service
    class login identity
    class db storage
    style sources fill:#fafbf8,stroke:#d5dfd3
    style clients fill:#fafbf8,stroke:#d5dfd3
    style context fill:#f5faf7,stroke:#26715b
```

Data sources feed a shared ingestion and curation pipeline. MLAI backend sign-in
supplies user identity and admin rights, using the same authentication foundation
as MLAI Chat. Roo, personal agents and the management portal access knowledge
through the service, which enforces permissions before returning evidence.

## Purpose

- **Reliable company answers.** Questions about MLAI's history, projects, policies
  and decisions draw on published sources, with provenance people can inspect.
- **Clear ownership.** Administrators curate what becomes company knowledge and
  can replace or remove information as it changes.
- **Structured company memory.** Hindsight organizes published material into
  searchable memories, while the service manages curation, access and provenance.
- **A reusable foundation.** More sources and consumers can use the same service
  without building a new ingestion and retrieval system for every agent.
- **A dedicated service.** Its API, storage and deployment path live in this
  monorepo and support integrations beyond Roo's Slack interface.

## What it does today

Administrators use the portal to add text or Markdown, review a draft and publish
it as public MLAI knowledge. Hindsight processes the published material into
structured memories that help locate relevant sources. The portal also supports
replacement, removal and processing-status inspection.

The separate [Roo grounding integration](https://github.com/MLAI-AUS-Inc/roo/pull/375)
adds the company-context-lookup skill to retrieve missing company facts. respond_in_chat uses supplied Slack conversation context instead of requiring a lookup. Retrieval answers never fall back to general
model knowledge. It selects exact passages from published sources, validates the
quotes and source IDs, and includes source titles. Missing evidence produces an
honest “I don't have that information”; service failures produce an unavailable
reply. Existing action skills keep their own execution and authorization rules.

For example:

- “When do Project A invoices go out?” can return the published invoicing rule.
- “Give me a recipe for dinner” has no relevant company evidence, so Roo abstains.

Published information is readable without admin access. Only administrators can
create drafts, publish, replace or remove sources. Administrators sign in through MLAI backend’s unified Django login and OAuth provider. The service
checks active superuser authority with backend-issued, short-lived tokens held
server-side; the browser uses an HttpOnly session cookie. It runs as a
single-process service backed by Hindsight and PostgreSQL.

## Roadmap

### More sources, one ingestion pipeline

Bring approved documents, meeting notes, project updates and other organizational
sources into the same pipeline. Preserve where information came from, when it
changed and who is responsible for it. Connectors should reuse the publication,
freshness and removal rules rather than create independent knowledge silos.

### Multiple consumers, including personal AI agents

Let Roo, internal portals and people's own AI agents access the same knowledge.
A future MCP interface on the Company Context service would expose tools such as
company search and source retrieval to compatible agents. People would connect
their agent and sign in; the service would enforce their permitted access.

MCP provides a standard connection interface. Our service would still enforce
identity, permissions and publication rules; agents would not connect directly
to an unrestricted Hindsight endpoint. Any future agent-authored updates would
enter a review workflow rather than silently become published knowledge.

### Tiered access through a shared permission layer

Start with public knowledge and expand toward team and administrator access.
Reuse the same service, ingestion pipeline and retrieval logic across those tiers,
instead of duplicating entire brain implementations for each audience.

Permissions must filter evidence before it reaches an answer model, including
summaries derived from restricted sources. A connected agent must never gain
more access than its authenticated user or service identity permits.

## Current scope and next steps

The public corpus, admin curation portal and Hindsight integration are implemented.
Roo lookup is reviewed separately in PR #375; this login release does not change
Roo routing or the Community Roo pilot. MLAI backend sign-in requires the companion unified backend provider, approved provider schema
and exact client registration before rollout. Multi-source
connectors, tiered read permissions, MCP access through our service and
agent-authored proposals remain future work and need access-boundary testing.

For setup, MLAI sign-in configuration, API endpoints, deployment, recovery and
checks, see the [operations guide](../docs/company-context-operations.md).
The [design and implementation plan](../plans/company-context-brain.md) records
the architectural decisions and proposed delivery phases.

---

**Transition note:** The roadmap brings together curated company knowledge,
multiple data sources, tiered permissions and access through Roo, portals and
personal AI agents. As the required capabilities are delivered and validated,
we should sunset the older Company Admin Brain implementation in `mlai-backend`.
Any transfer of existing knowledge must be explicitly reviewed; private records
must not become public through that transition.
