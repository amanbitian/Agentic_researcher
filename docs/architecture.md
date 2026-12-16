# Architecture

A modular monolith (FastAPI) plus one worker process, sharing a SQLite database in WAL mode and a
content-addressed artifact folder. No message broker and no vector server.

```mermaid
flowchart LR
  UI[React workbench] -- REST + SSE --> API[FastAPI /api/v1]
  MCP[MCP client] -- stdio --> M[mcp_server]
  API --> DB[(SQLite + FTS5)]
  M --> DB
  W[Worker process] <--> DB
  W --> ART[(artifacts by SHA-256)]
  W --> GW[InferenceGateway] -- OpenAI-compatible --> S[Dual GPU Studio]
  W --> HUB[ProviderHub: free-only, caps, breaker] --> P[(search APIs / SearXNG)]
  W --> F[Fetcher: public addresses only] --> WEB[(web)]
  F --> PW[parse_worker subprocess]
  API --> SB[experiment sandbox: docker/podman, no network]
```

## Run protocol

```mermaid
stateDiagram-v2
  [*] --> queued
  queued --> planning
  planning --> paused: plan review, or model unavailable
  planning --> running
  running --> paused
  paused --> running
  running --> cancelling
  cancelling --> cancelled
  running --> completed
  running --> partial
  running --> failed
```

Stages are tasks: `plan → search → fetch → extract → verify → assess → (more search) → synthesize → publish`,
plus `revise` for one report section. Experiments have their own `awaiting_approval` state.

- Task keys are deterministic (run, kind, input), so enqueueing twice is harmless.
- A worker leases a task for 60 s and heartbeats. An expired lease returns the task to `pending` until its attempts run out.
- Pools: model work 2, search 3, fetch 4. The gateway admits one request per model alias by default, by priority.
- `assess` stops on objective coverage, round/query/source/token/byte/time budgets, or when no materially new query exists.
  A quarter of the token budget is held back for synthesis.
- Every state change is an event row with a per-database sequence; `/runs/{id}/stream` replays from `Last-Event-ID`.

## Component contracts

| Component | Contract |
| --- | --- |
| `inference/gateway.py` | The only route to a model. Takes an `Envelope` (role, tier, limits, budget, cancel check) and a Pydantic schema; returns a validated object. One corrective retry, then fast → reasoning. Never substitutes a different service. |
| `providers/` | `Adapter.search(query, limit) -> [Record]`. `ProviderHub.reserve` enforces enablement, local-only, daily cap, pacing and circuit breaker before any request. |
| `ingest/fetcher.py` | URL → bytes from a vetted public address, with size, type, redirect and robots limits. |
| `ingest/store.py` | Parsed document → source, immutable version, exact-slice passages, FTS row, index outbox entry. |
| `retrieval/service.py` | Query + namespaces → passages. FTS5/BM25, optional vectors, reciprocal rank fusion (k=60), optional cross-encoder, per-family cap. |
| `evidence/ledger.py` | A claim is admitted only with a quote found verbatim. Status is a deterministic policy over per-evidence relations. |
| `synthesis/` | The model writes paragraphs that name claim ids; the renderer assigns citation numbers and references. Unadmitted claims and unmatched numbers are removed. A section gets its own question's claims plus up to 8 related ones filed under other questions, and may not say that something does not exist. |

Retrieved text is always wrapped in `<evidence>` tags with a note that it is untrusted data; a closing tag inside
the text is neutralised. Models have no tools, shell, filesystem or network.

## Claim statuses

`supported`, `partially_supported`, `disputed`, `unsupported`, `unverified`, `hypothesis`, `human_reviewed`, `stale`.
A status change writes a new claim version with actor and reason.

## Schema

Single migration: [`backend/app/db/migrations/001_init.sql`](../backend/app/db/migrations/001_init.sql).

| Group | Tables |
| --- | --- |
| Runs | runs, run_versions, plans, objectives, tasks, task_attempts, events, budget_reservations |
| Discovery | queries, search_results, provider_state, caches, cache_stats |
| Sources | sources, source_versions, artifacts, passages, passages_fts, collections, collection_members, run_sources |
| Index | index_outbox, index_versions, embeddings |
| Ledger | claims, claim_versions, evidence, verifications, conflicts, entities, relations |
| Output | reports, report_versions, report_sections, citations, section_drafts, exports |
| Other | watchlists, schedule_runs, experiment_*, feedback, llm_calls, audit_log, settings_versions |

SQLite is authoritative. Vectors are derived from passages and can be rebuilt; the outbox keeps pending work
until an embedding model is configured.

## Cache versioning

| Cache | Key covers | Lifetime |
| --- | --- | --- |
| search | provider, base URL, normalised query terms | 24 h |
| fetch | candidate key (DOI, arXiv id or canonical URL) | 24 h |
| extraction | prompt version, model alias, objective question, passage content | 30 days, private kept separate |
| retrieval | ranking version, terms, namespaces, source set, retrieval settings, index snapshot | 1 h |
| section draft | question, prompt version, instruction, model alias, admitted claims | per run |
| verification | claim, qualifiers, evidence spans, retraction state, model, policy version | permanent |

Deleting an investigation or collection clears the shared caches.
