# Company Context Brain

Company Context is MLAI's shared knowledge service. It gives Roo a foundation for
answering company questions from curated evidence, and gives administrators a
place to publish and maintain that knowledge.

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
changes Roo's general-answer path to query this service instead of answering from general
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
