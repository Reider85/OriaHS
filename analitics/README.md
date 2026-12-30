# OriaHS: Complete Guide

<p align="center">
  <img alt="Python 3.11+" src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white">
  <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-async-009688?logo=fastapi&logoColor=white">
  <img alt="PostgreSQL 16" src="https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&logoColor=white">
  <img alt="Qdrant 1.x" src="https://img.shields.io/badge/Qdrant-1.x-DC382D?logo=qdrant&logoColor=white">
  <img alt="Redis 7" src="https://img.shields.io/badge/Redis-7-DC382D?logo=redis&logoColor=white">
  <img alt="OpenTelemetry" src="https://img.shields.io/badge/OpenTelemetry-tracing-425CC7?logo=opentelemetry&logoColor=white">
  <img alt="License Apache 2.0" src="https://img.shields.io/badge/License-Apache%202.0-blue.svg">
</p>

<p align="center">
  <a href="../README.md">Short README</a> |
  <a href="./ENV.md">Environment reference</a> |
  <a href="./ARCHITECT.md">Architecture specification</a> |
  <a href="../docs/schema_drift.md">Schema drift contract</a>
</p>

![OriaHS demo](../assets/demo.gif)

> **About this guide.** This is the long-form, task-oriented manual for OriaHS. It explains the search pipeline, setup, every major integration scenario, feature flags, failure behaviour, and operational workflows. For the complete list of environment variables with defaults, constraints, and examples, see [`ENV.md`](./ENV.md). For a one-page project overview, return to the [short README](../README.md).

---

## Table of contents

1. [What OriaHS is](#1-what-oriahs-is)
2. [Ways to use OriaHS](#2-ways-to-use-oriahs)
3. [Architecture and request lifecycle](#3-architecture-and-request-lifecycle)
4. [Quick start](#4-quick-start)
5. [Configuration model](#5-configuration-model)
6. [Using the API: complete scenario guide](#6-using-the-api-complete-scenario-guide)
   - [50 demo scenarios with Python examples](#67-50-demo-scenarios-with-python-examples)
7. [Search features in detail](#7-search-features-in-detail)
8. [Personalization, experiments, and diversification](#8-personalization-experiments-and-diversification)
9. [Data quality: offline evaluation](#9-data-quality-offline-evaluation)
10. [Embedding-model migrations](#10-embedding-model-migrations)
11. [Operations and observability](#11-operations-and-observability)
12. [Deployment recipes](#12-deployment-recipes)
13. [Troubleshooting and failure modes](#13-troubleshooting-and-failure-modes)
14. [Development, testing, and project layout](#14-development-testing-and-project-layout)
15. [Known boundaries and current limitations](#15-known-boundaries-and-current-limitations)
16. [Related documentation](#16-related-documentation)

---

## 1. What OriaHS is

**OriaHS** is an asynchronous hybrid-search backend written in Python. It combines:

- a **lexical channel** in PostgreSQL 16: full-text ranking (`tsvector` / `ts_rank`), trigram fuzzy matching (`pg_trgm`), JSONB and array filters;
- a **vector channel** in Qdrant: multilingual 1024-dimensional embeddings from `BAAI/bge-m3`;
- a **fusion layer**: Reciprocal Rank Fusion (RRF) by default, weighted fusion as an alternative, optional cross-encoder reranking with `BAAI/bge-reranker-v2-m3`, and MMR diversification;
- a **transactional outbox** between PostgreSQL and Qdrant, serviced by background workers with retry, backoff, dead-letter state, and an hourly dead-letter digest;
- **production safeguards**: degraded mode, circuit breaker, request deadlines, adaptive throttling, push-down filters, feature flags, and an OpenTelemetry/Prometheus/Grafana observability stack;
- **quality feedback loops**: nightly offline evaluation, A/B experiments, shadow traffic, contextual personalization, and embedding-model migration tooling.

PostgreSQL is the source of truth for documents. Qdrant is a derived index, synchronized through the outbox. Redis is used for embedding caches, throttling counters, adaptive-K statistics, and best-effort queue notifications.

| Component | Technology | Role |
|---|---|---|
| API | FastAPI + Uvicorn | `/search`, `/index`, `/experiments`, `/users`, `/health`, `/metrics` |
| Metadata store | PostgreSQL 16 + `pg_trgm` + `pgvector` extension installed | documents, outbox, search events, users, experiments, eval results |
| Vector store | Qdrant 1.x | dense-vector kNN, payload filters |
| Cache / coordination | Redis 7 | embedding cache, negative cache, pending-count cache, best-effort stream notification |
| Embeddings | `BAAI/bge-m3` (1024 dimensions) | query and document vectors |
| Reranker | `BAAI/bge-reranker-v2-m3` | optional cross-encoder reranking |
| Language ID | FastText `lid.176.ftz`, fallback `langdetect` | indexing-time language detection and mixed-query handling |
| Migrations | Alembic + async SQLAlchemy | schema evolution |
| Observability | Prometheus, Grafana, OpenTelemetry, Tempo, Loki | metrics, dashboards, traces, correlated logs |
| Offline archive | S3-compatible storage (MinIO in Compose) | search-event Parquet archive and Qdrant snapshots |

### 1.1 Core guarantees and boundaries

- **Tenant isolation.** Search filters always constrain `tenant_id`; Qdrant queries also require the active embedding model name.
- **Soft deletion.** Deleted documents are excluded from lexical and vector result loading; a delete operation is also propagated to Qdrant through the outbox.
- **Read availability under partial failure.** A failed or disabled vector channel falls back to lexical results with `degraded: true`. A channel that misses the request deadline can produce a `partial: true` response. If the entire pipeline exceeds its budget, `POST /search` returns `504`.
- **Rerank is optional and fail-open.** Reranker failures, an open circuit breaker, or `RERANK_ENABLED=false` serve fusion-only results instead of failing the request.
- **No silent schema drift.** API request/response models use Pydantic `extra="forbid"`; Qdrant collection initialization checks configuration drift instead of overwriting an existing collection.

---

## 2. Ways to use OriaHS

### 2.1 As an HTTP service

This is the primary integration surface. Start the stack with Docker Compose, or run the FastAPI app locally with `uv run uvicorn app.main:app`, and call the JSON API:

- ingest and delete documents with `/index`;
- run hybrid search with `/search`;
- report clicks with `/search/click`;
- manage A/B and shadow experiments with `/experiments`;
- expose GDPR profile actions with `/users`;
- expose health and metrics with `/health/live`, `/health/ready`, and `/metrics`.

### 2.2 As a set of background processes and jobs

The same application image runs several independent processes:

| Process | Command | Purpose |
|---|---|---|
| API | `uvicorn app.main:app` | read/write HTTP API |
| Reconciler | `python -m app.reconciler.worker` | poll the outbox, embed, upsert/delete Qdrant points |
| Dead-letter digest | `python -m app.reconciler.digest` | aggregate dead outbox rows every hour |
| Nightly eval | `python -m app.eval` | offline Recall@10 / nDCG@10 / MRR evaluation |
| Migration CLI | `python -m app.migration` | embedding-model migration lifecycle |
| Eval seeding | `python scripts/seed_eval_corpus.py` | insert a reproducible eval corpus |
| Qdrant init | `python scripts/init_qdrant.py` | create the collection and payload indexes |

### 2.3 From Python code inside this repository

Services such as `SearchOrchestrator`, `IndexingService`, `PersonalizationService`, and `ABTestingService` are async Python classes with explicit dependencies. They are used by the API routes, workers, tests, and utility scripts. Treat the HTTP API as the stable external contract; the internal service classes are implementation interfaces intended for use within this repository.

### 2.4 In different operating modes

| Mode | How to enable | Behaviour |
|---|---|---|
| Full hybrid | defaults | lexical + vector + fusion; rerank on request |
| Rerank disabled | `RERANK_ENABLED=false` | fusion-only; requests asking for rerank are served without cross-encoding |
| Vector disabled | `VECTOR_SEARCH_ENABLED=false` | lexical-only, `degraded: true` |
| Qdrant unavailable | automatic health check failure | lexical-only fallback, `degraded: true` |
| Reranker degraded | reranker timeout/error or open circuit breaker | fusion-only results, `rerank_degraded` in `explain` debug |
| Backpressure | outbox pending count above a threshold | index writes return `202` and `status: "throttled"` |
| Shadow evaluation | `SHADOW_ENABLED=true` + `SHADOW_TRAFFIC_ENABLED=true` | parallel strategy computation without changing the client response |
| CPU-only / no model download | `RERANKER_MOCK_MODE=true`, `EMBEDDING_DEVICE=cpu`, or disable rerank | suitable for development and CI |

---

## 3. Architecture and request lifecycle

```mermaid
flowchart LR
    Client([Client]) --> API[FastAPI API]
    API -->|POST /index| PG[(PostgreSQL<br/>documents + outbox)]
    API -->|XADD, best effort| Redis[(Redis<br/>cache / stream)]
    Worker[Reconciler worker] -->|claim outbox| PG
    Worker -->|embed| Emb[bge-m3]
    Worker -->|upsert / delete| QD[(Qdrant<br/>documents)]
    Worker -->|mark done / retry / dead| PG
    Digest[Digest worker] -->|aggregate dead rows| PG
    API -->|POST /search| Lex[Lexical channel]
    API -->|POST /search| Vec[Vector channel]
    Lex --> PG
    Vec -->|query embedding| Emb
    Vec --> QD
    API -->|fuse, optional rerank, diversify| API
    API --> Client
```

### 3.1 Write path: indexing and synchronization

1. `POST /index` validates an `IndexRequest` (`tenant_id`, `external_ref`, `title`, `content`, optional `language`, `tags`, `attributes`).
2. The service resolves language: an explicit `language` wins; otherwise FastText language detection runs on title + content with tenant default or `en` fallback.
3. It looks up the document by `(tenant_id, external_ref)`.
4. It computes `content_hash = sha256(title + "\n" + content)`. If the existing document has the same hash, it returns `status: "no_change"` and does not enqueue another sync.
5. Otherwise it inserts or updates the document and inserts an outbox row in the same database transaction, then commits.
6. After commit it checks outbox throttle thresholds and returns `201` (normal) or `202` (`throttled`).
7. It publishes an `upsert` (or `delete`) notification to the Redis stream `embeddings.queue` on a best-effort basis. Failure to publish does not fail the write request; durability comes from the PostgreSQL outbox.
8. The reconciler polls the outbox, processes rows with bounded parallelism, embeds document content, upserts or deletes Qdrant points, and marks rows `done`. Failures are retried with exponential backoff until `max_attempts`, after which the row becomes `dead`.
9. The digest worker periodically groups `dead` rows by tenant, model, and error type into `search_outbox_dead_digest`.

### 3.2 Read path: search

1. `POST /search` validates a `SearchRequest`; an active A/B experiment can overlay whitelisted request parameters when `experiment_id` and `user_id` are supplied.
2. Vector availability is checked: the global feature flag is consulted, and if enabled, Qdrant is health-checked.
3. Adaptive `K` is computed per tenant and query length if enabled, with a short timeout; on timeout or missing statistics, static `K` values are used.
4. Lexical and vector channels run in parallel under the request deadline. The lexical channel queries PostgreSQL; the vector channel embeds the query (cache-first) and queries Qdrant with mandatory tenant and model filters.
5. The orchestrator collects whichever channel finishes first, cancels stragglers at the deadline, and marks a partial response when appropriate.
6. Results are fused with RRF (default) or weighted fusion. Supported filters are applied as pre-filters in both channels.
7. Optional personalization re-scores fused results. Optional reranking reorders candidates, using speculative execution when configured. Optional MMR diversification runs after ranking.
8. Facets are aggregated in PostgreSQL over the top-K result IDs when requested.
9. The response reports hits, channel counts, latency, degraded/partial flags, optional personalization metadata, and optional variant information. When `explain=true`, per-hit debug fields expose channel ranks/scores and applied stages.
10. Search events are written asynchronously for analytics. Shadow traffic, when enabled and sampled, runs in the background against alternate strategies.

---

## 4. Quick start

### 4.1 Prerequisites

- Python 3.11+ (the project targets 3.12 in `.python-version`)
- [`uv`](https://docs.astral.sh/uv/) for local Python workflows
- Docker with Docker Compose v2 for the full stack
- Ports from `.env` available on the host; defaults are listed below

### 4.2 Start the full stack

From the repository root:

```bash
# bash / Git Bash / WSL
./scripts/infra_up.sh
```

```powershell
# PowerShell
.\scripts\infra_up.ps1
```

The startup script is idempotent and performs the full bootstrap:

1. copies `.env.example` to `.env` if `.env` does not exist;
2. builds the image and starts the stack;
3. waits for health checks;
4. creates the PostgreSQL `vector` extension if needed;
5. runs `alembic upgrade head`;
6. runs `scripts/init_qdrant.py` to create the collection and payload indexes;
7. verifies `GET /health/ready` and prints service URLs.

Useful flags:

```bash
./scripts/infra_up.sh --no-app              # infrastructure only
./scripts/infra_up.sh --rebuild             # rebuild image without cache
./scripts/infra_up.sh --seed-eval           # load eval corpus and wait for outbox sync
./scripts/infra_up.sh --seed-eval --nightly # also run nightly offline evaluation
```

PowerShell equivalents: `-NoApp`, `-Rebuild`, `-SeedEval`, `-Nightly`, and other flags defined by `scripts/infra_up.ps1`.

Manual equivalent without the wrapper script:

```bash
cp .env.example .env
docker compose --profile app up -d
docker compose exec postgres psql -U postgres -d orlahs -c "CREATE EXTENSION IF NOT EXISTS vector;"
docker compose run --rm migrate
docker compose run --rm init-qdrant
```

### 4.3 Run the API locally with hot reload

```bash
uv sync
uv run uvicorn app.main:app --reload --port 8000
```

With the Compose infrastructure running, the local process uses `POSTGRES_HOST=localhost` and the host-mapped ports from `.env` (the example maps PostgreSQL to host port `5433`). Inside Compose, service hostnames and container ports are injected by `docker-compose.yml`.

Verify liveness and readiness:

```bash
curl http://localhost:8000/health/live
# {"status":"alive"}

curl http://localhost:8000/health/ready
```

### 4.4 First document and first search

Use any UUID values for your own tenant and user.

```bash
TENANT_ID="11111111-1111-1111-1111-111111111111"

curl -sS -X POST http://localhost:8000/index \
  -H "Content-Type: application/json" \
  -d '{
    "tenant_id": "'"$TENANT_ID"'",
    "external_ref": "guide:hybrid-search",
    "title": "Hybrid search with PostgreSQL and Qdrant",
    "content": "Hybrid search combines lexical ranking with dense vector retrieval and fuses the result lists.",
    "language": "en",
    "tags": ["search", "postgres", "qdrant"],
    "attributes": {"category": "AI", "price": 42}
  }'
```

The response contains a `doc_id` and `wait_for_index_token` (currently the document UUID). Poll until the outbox sync is complete:

```bash
curl -sS http://localhost:8000/index/status/<DOC_ID>
# {"token":"<DOC_ID>","status":"done"}
```

Once `status` is `done`, search:

```bash
curl -sS -X POST http://localhost:8000/search \
  -H "Content-Type: application/json" \
  -d '{
    "query": "hybrid search postgres",
    "tenant_id": "'"$TENANT_ID"'",
    "top_k": 10,
    "fusion": "rrf",
    "rerank": false,
    "explain": true
  }'
```

### 4.5 Stop and reset

```bash
./scripts/infra_down.sh              # rollback schema, stop containers, keep volumes
./scripts/infra_down.sh -v           # also delete volumes (data is lost)
./scripts/infra_down.sh -v --purge   # also remove image and build cache
```

The down script runs `alembic downgrade base` before stopping containers. PostgreSQL extensions are preserved by the initial migration downgrade path.

### 4.6 Ports and services

| Service | Host port / variable | Purpose |
|---|---|---|
| API | `API_PORT=8000` | REST API, `/metrics`, `/health/*` |
| PostgreSQL | `POSTGRES_PORT=5433` (host) | documents, outbox, users, experiments, eval, events |
| Qdrant HTTP | `QDRANT_PORT=6333` | vector collection and snapshots |
| Qdrant gRPC | `QDRANT_GRPC_PORT=6334` | gRPC endpoint |
| Redis | `REDIS_PORT=6379` | caches, counters, stream notifications |
| Prometheus | `PROMETHEUS_PORT=9090` | metrics storage |
| Grafana | `GRAFANA_PORT=3000` | dashboards |
| OTel Collector | container `4317` / `4318` | OTLP ingestion |
| Tempo | internal | traces |
| Loki | internal | logs |
| MinIO | `9001` (console) | S3-compatible snapshots and event archives |

`POSTGRES_PORT=5433` is a host-side default in `.env.example` to avoid collisions with a local PostgreSQL on 5432. Inside the Compose network the application always connects to `postgres:5432`.

### 4.7 Compose profiles

| Profile | Services added / selected | Typical use |
|---|---|---|
| default | PostgreSQL, Qdrant, Redis, Prometheus, Grafana, plus unprofiled services and one-shot `migrate` / `init-qdrant` | infrastructure bootstrap |
| `app` | `api`, `reconciler`, `digest`, `profile-worker`, `scheduler` | full application stack |
| `tools` | `seed-eval` | load the deterministic eval corpus |
| `nightly` | `nightly-eval` | run offline evaluation as a one-shot job |

---

## 5. Configuration model

### 5.1 Precedence and loading

Settings are defined in `app/config.py` using `pydantic-settings`:

- priority: **OS environment variables > `.env` file > code defaults**;
- settings are loaded through `get_settings()` with `@lru_cache`, so changing `.env` requires restarting the process;
- each nested settings class reads its own prefix, for example `POSTGRES_HOST`, `SEARCH_RRF_K`, `RERANKER_MOCK_MODE`. Do not use double-underscore nesting;
- some settings (feature flags and observability) intentionally use an empty prefix and therefore read flat names such as `VECTOR_SEARCH_ENABLED`, `LOG_LEVEL`, and `METRICS_PATH`.

The complete reference, including every variable in `app/config.py` and every Compose/infrastructure variable, is in [`ENV.md`](./ENV.md).

### 5.2 Configuration groups

| Group | Prefix | Main controls |
|---|---|---|
| Application | none | `APP_NAME`, `ENVIRONMENT`, `DEBUG`, `LOG_LEVEL`, `API_PORT` |
| PostgreSQL | `POSTGRES_` | connection user/password/host/port/db; async DSN is built from parts |
| Qdrant | `QDRANT_` | URL, gRPC URL, API key, collection name, replication override |
| Redis | `REDIS_` | host, port, DB, connection pool size |
| Embeddings | `EMBEDDING_` | model name, Hugging Face model ID, dimension check, batch size, max length, device |
| Search | `SEARCH_` | channel `K` values, RRF `k`, fusion defaults |
| Reconciler | `RECONCILER_` | poll interval, batch size, retries, backoff, digest interval, parallelism |
| Observability | none / `TRACING_` | metrics path, log level, tracing endpoint/service/sample rate |
| Reranker | `RERANKER_` | model, batching, timeout, device, mock mode, speculative rerank, warmup |
| Circuit breaker | `CIRCUIT_BREAKER_` | error-rate and latency thresholds, rolling window, cooldown |
| Offline eval | `EVAL_` | dataset/baselines paths, regression thresholds, release blocking |
| Push-down | `PUSHDOWN_` | selectivity threshold, maximum candidate IDs |
| Throttling | `THROTTLE_` | warning and reindex thresholds |
| Language ID | `LANGID_` | confidence threshold, model path, auto-download, fallback language |
| Personalization | `PERSONALIZATION_` | EMA alphas, weights, cold-start, context profiles, GDPR toggle |
| A/B testing | `AB_TESTING_` | buckets, sequential testing, alpha, minimum samples, parallel budget |
| Migration | `MIGRATION_` | canary, backfill, snapshot S3, suffix, stable period |
| Search events | `SEARCH_EVENTS_` | partitioning, retention, S3 archive, query hashing, click timeout |
| Shadow traffic | `SHADOW_` | enable, experiment ID, strategies, sample rate |
| Chaos | `CHAOS_` | schedule, environment, Qdrant kill duration, reranker delay, Redis fill target |
| Adaptive K | `ADAPTIVE_K_` | tenant-size thresholds, query-length thresholds, small/large K, load timeout |
| Incremental facets | `INCREMENTAL_FACETS_` | cache TTL and key prefix (reserved) |
| Negative cache | `NEGATIVE_CACHE_` | null-result TTL and enable flag |
| MMR | `MMR_` | default lambda, adaptive adjustment, threshold, step, minimum lambda |
| Feature flags | none | global runtime kill switches for Critical and Production-Ready components |

### 5.3 Feature flags

Feature flags are global switches read from environment variables:

| Flag | Default | Effect |
|---|---|---|
| `VECTOR_SEARCH_ENABLED` | `true` | disables the vector channel when false |
| `RERANK_ENABLED` | `true` | disables cross-encoder reranking globally |
| `WEIGHTED_FUSION_ENABLED` | `true` | if false, `fusion: "weighted"` falls back to RRF |
| `PUSHDOWN_ENABLED` | `true` | disables PostgreSQL-to-Qdrant push-down prefiltering |
| `ADAPTIVE_K_ENABLED` | `true` | disables tenant/query adaptive K |
| `THROTTLE_ENABLED` | `true` | disables `202` throttling responses |
| `PERSONALIZATION_ENABLED` | `true` | gates personalized scoring and click-driven profile updates |
| `AB_TESTING_ENABLED` | `true` | gates experiment routes and variant assignment; disabled routes return `403` |
| `DIVERSIFY_ENABLED` | `true` | gates MMR diversification |
| `CONTEXT_PERSONALIZATION_ENABLED` | `true` | gates contextual profile selection/updates |
| `TRACING_ENABLED` | `true` | gates OpenTelemetry setup |
| `MIGRATION_FRAMEWORK_ENABLED` | `true` | migration-framework switch (code default) |
| `SHADOW_TRAFFIC_ENABLED` | `false` | gates shadow execution and shadow experiment route |
| `INCREMENTAL_FACETS_ENABLED` | `true` | incremental facets flag (feature is scaffolded) |
| `NEGATIVE_CACHE_ENABLED` | `true` | gates negative embedding cache |
| `ASYMMETRIC_INDEXING_ENABLED` | `true` | enables chunked document embedding with title/content sections |
| `MIXED_LANGUAGE_ENABLED` | `true` | enables mixed Latin/Cyrillic query handling |

> **Note on `.env.example` drift.** The example file predates a few settings present in `app/config.py`, such as `EMBEDDING_HF_MODEL`, `EMBEDDING_EXPECTED_DIMENSION`, `RECONCILER_PARALLELISM`, `EVAL_BLOCK_RELEASE`, `MIXED_LANGUAGE_ENABLED`, and `OTEL_ENDPOINT`. It also sets `MIGRATION_FRAMEWORK_ENABLED=false` while the code default is `true`, and uses `ADAPTIVE_K_SMALL` / `ADAPTIVE_K_LARGE` where the settings model reads `ADAPTIVE_K_K_SMALL` / `ADAPTIVE_K_K_LARGE`. [`ENV.md`](./ENV.md) documents the full matrix and calls out these differences.

### 5.4 Qdrant collection configuration

The collection is declared in `qdrant_collections.yaml` and applied by `scripts/init_qdrant.py`:

- collection name: `documents`;
- vector size: `1024`, distance: `Cosine`;
- `shard_number: 4`, `replication_factor: 2` in the YAML;
- HNSW `m=16`, `ef_construct=200`, `full_scan_threshold=10000`;
- scalar int8 quantization, `quantile=0.99`, `always_ram=true`;
- payload indexes on `tenant_id`, `language`, `tags`, `attributes.category`, `attributes.price`, `model_name`, `model_rev`, `created_at`.

For a single-node development deployment, set `QDRANT_REPLICATION_FACTOR=1`; `init_qdrant.py` reads this environment variable as an override. Re-running the initializer is idempotent, adds missing payload indexes, and reports drift without overwriting an existing collection.

---

## 6. Using the API: complete scenario guide

All request and response models forbid unknown fields. All timestamps are ISO-8601. Examples use UUID strings; generate your own tenant, user, and document identifiers in real integrations.

### 6.1 Index a new document

`POST /index`

```json
{
  "tenant_id": "11111111-1111-1111-1111-111111111111",
  "external_ref": "article:hybrid-search",
  "title": "Hybrid search with PostgreSQL and Qdrant",
  "content": "Lexical retrieval finds exact terms; vector retrieval finds semantic neighbours.",
  "language": "en",
  "tags": ["search", "postgres"],
  "attributes": {"category": "AI", "price": 42}
}
```

Fields:

| Field | Required | Notes |
|---|---|---|
| `tenant_id` | yes | UUID; all documents and searches are tenant-scoped |
| `external_ref` | yes | client-side stable identifier unique within a tenant |
| `title` | yes | indexed and returned in hits |
| `content` | yes | embedded and searched; snippets use the first 200 characters |
| `language` | no | ISO language code; if omitted, FastText detection runs |
| `tags` | no | list of strings; used in filters and facets |
| `attributes` | no | arbitrary JSON object; `category` and numeric `price` support filters |

Successful response (`201`):

```json
{
  "doc_id": "9f5e2a1c-3d7c-4f3e-9f4d-4a6f1b6c8e10",
  "status": "queued",
  "indexed_at": "2026-12-22T10:00:00Z",
  "wait_for_index_token": "9f5e2a1c-3d7c-4f3e-9f4d-4a6f1b6c8e10",
  "throttled": false
}
```

Behaviour by case:

| Case | Result |
|---|---|
| New `(tenant_id, external_ref)` | document inserted, outbox `upsert` added, `status: "queued"` |
| Same `external_ref` with identical title and content | existing `doc_id` returned, `status: "no_change"`, no new outbox work |
| Same `external_ref` with changed title or content | existing document updated, outbox `upsert` added, `status: "queued"` |
| Metadata-only change with unchanged title/content | treated as `no_change`, because the fast-path hash covers title + content only |
| Outbox backlog above the warn threshold | `202` response with `status: "throttled"` and `throttled: true`; ingestion still persists and enqueues |
| `language` omitted | FastText detection, fallback to tenant default or `en` |

> **Outbox throttling threshold.** `THROTTLE_PENDING_WARN_THRESHOLD` (default `50000`) controls the `202` response. `THROTTLE_PENDING_REINDEX_THRESHOLD` (default `100000`) logs a critical reindex warning and increments the corresponding metric; it does not replace the normal reconciler loop.

### 6.2 Poll index synchronization status

`GET /index/status/{token}`

The token is the document UUID returned by `POST /index` (also `wait_for_index_token`).

```json
{"token": "9f5e2a1c-3d7c-4f3e-9f4d-4a6f1b6c8e10", "status": "done"}
```

Status normalization:

- `pending`, `in_progress`, and `failed` are returned as `"pending"` while retries remain;
- `done` means the outbox row was successfully synchronized to Qdrant;
- `dead` means the row exhausted retries and needs investigation;
- an invalid UUID returns `422`; an unknown document/status returns `404`;
- the response carries `Cache-Control: no-store`.

Polling pattern: after `POST /index`, poll until `done` or `dead`, with a client-side timeout. Search remains available during the interval, but the new document may not appear in the vector channel until synchronization completes.

### 6.3 Update and delete documents

**Update:** send `POST /index` again with the same `tenant_id` and `external_ref`. The document keeps its original `doc_id`; title, content, language, tags, and attributes are replaced, and a new outbox upsert is scheduled. Re-indexing identical content is a no-op.

**Delete:** `DELETE /index/{doc_id}`

| Case | HTTP result |
|---|---|
| Existing document | `204 No Content`; document is soft-deleted and outbox `delete` is enqueued |
| Already soft-deleted document | `204 No Content`; idempotent no-op |
| Never-existing document | `404` |
| Malformed UUID | `422` |

The Qdrant delete is processed by the reconciler. Even before Qdrant cleanup completes, vector search loads titles/snippets from PostgreSQL and drops soft-deleted rows, so deleted documents do not surface in results.

### 6.4 Search request and response

`POST /search`

```json
{
  "query": "hybrid search postgres",
  "tenant_id": "11111111-1111-1111-1111-111111111111",
  "user_id": "22222222-2222-2222-2222-222222222222",
  "filters": {
    "language": ["en"],
    "tags_any": ["search"],
    "attributes": {
      "category": "AI",
      "price": {"gte": 10, "lte": 100}
    },
    "created_after": "2026-01-01T00:00:00Z"
  },
  "top_k": 20,
  "fusion": "rrf",
  "fusion_alpha": 0.5,
  "rerank": false,
  "explain": true,
  "timeout_ms": 200,
  "facets": ["tags", "attributes.category"],
  "facet_top_n": 20,
  "personalize": false,
  "diversify": false,
  "diversify_lambda": 0.7,
  "experiment_id": "search-quality-01",
  "context": {
    "device": "desktop",
    "session_id": "session-abc",
    "time_of_day": "morning"
  }
}
```

Key request fields:

| Field | Default / range | Meaning |
|---|---|---|
| `query` | required, 1..2048 chars | query text |
| `tenant_id` | required UUID | tenant isolation boundary |
| `user_id` | optional UUID | required for personalization and A/B assignment |
| `filters` | empty filters | `language` list, `tags_any` list, `attributes` object (`category`, `price.gte/lte`), `created_after` |
| `top_k` | `20`, range 1..100 | maximum returned hits |
| `fusion` | `"rrf"` | `"rrf"` or `"weighted"` |
| `fusion_alpha` | `0.5`, range 0..1 | lexical weight for weighted fusion; ignored by RRF |
| `rerank` | `false` | request cross-encoder reranking |
| `explain` | `false` | include per-hit debug metadata |
| `timeout_ms` | `200`, range 50..2000 | total search pipeline deadline |
| `facets` | none | supported fields: `"tags"`, `"attributes.category"` |
| `facet_top_n` | `20`, range 1..100 | buckets per facet field |
| `personalize` | `false` | apply profile re-scoring |
| `diversify` | `false` | apply MMR diversification |
| `diversify_lambda` | config default `0.7` | per-request MMR relevance/diversity balance |
| `experiment_id` | none | A/B experiment identifier |
| `context` | none | `device`, `session_id`, `time_of_day` for contextual personalization |

Response shape:

```json
{
  "hits": [
    {
      "doc_id": "9f5e2a1c-3d7c-4f3e-9f4d-4a6f1b6c8e10",
      "score": 0.03278688524590164,
      "title": "Hybrid search with PostgreSQL and Qdrant",
      "snippet": "Lexical retrieval finds exact terms; vector retrieval finds semantic neighbours.",
      "attributes": {},
      "debug": {
        "fusion_strategy": "rrf",
        "rrf_score": 0.03278688524590164,
        "lexical_rank": 1,
        "vector_rank": 2,
        "lexical_score": 0.81,
        "vector_score": 0.74,
        "rerank_applied": false,
        "rerank_degraded": false,
        "rerank_score": null
      }
    }
  ],
  "facets": {
    "tags": [{"value": "search", "count": 1}],
    "attributes.category": [{"value": "AI", "count": 1}]
  },
  "total_lexical": 1,
  "total_vector": 1,
  "latency_ms": 42,
  "degraded": false,
  "partial": false,
  "variant": null,
  "personalization": null
}
```

`explain=true` adds stage details depending on what ran:

- lexical/vector ranks and raw scores, fusion strategy and fusion score;
- `rerank_applied`, `rerank_degraded`, `rerank_score`;
- personalization flags such as `personalized`, `cold_start`, `profile_version`;
- MMR details (`diversified`, `lambda_param`, `diversity_score`, `adaptive`);
- adaptive K values (`adaptive_k_lexical`, `adaptive_k_vector`).

### 6.5 Report a click

`POST /search/click`

```json
{
  "tenant_id": "11111111-1111-1111-1111-111111111111",
  "user_id": "22222222-2222-2222-2222-222222222222",
  "query": "hybrid search postgres",
  "clicked_doc_id": "9f5e2a1c-3d7c-4f3e-9f4d-4a6f1b6c8e10",
  "position": 1,
  "experiment_id": "search-quality-01",
  "context": {
    "device": "desktop",
    "session_id": "session-abc",
    "time_of_day": "morning"
  }
}
```

Response: `{"logged": true}`. The route writes a click event to `search_events`. If personalization is enabled and `user_id` is present, it schedules a background profile update (default and, when supplied, contextual). If an A/B experiment is supplied, the variant is recomputed with the same sticky hash used by search so the click is attributed consistently.

See [Known boundaries](#15-known-boundaries-and-current-limitations) for the current status of profile-vector updates.

### 6.6 Users and GDPR endpoints

Both endpoints require tenant API-key authentication (`X-API-Key` or `Authorization: Bearer`, PS-01). A tenant key can only access users belonging to its own `tenant_id`; an unknown or cross-tenant user yields `404` (the existence of another tenant's user is never disclosed). An admin key may operate across tenants, always using the user's real `tenant_id` from the database (never `user_id` as `tenant_id`).

| Endpoint | Behaviour |
|---|---|
| `DELETE /users/{user_id}` | resets `profile_vector` to `NULL`, `click_count` to `0`, `profile_version` to `0` and deletes all `user_context_profiles`; keeps the `users` row for audit (ARCHITECT §10.4); increments `gdpr_deletes_total`; returns `200 {"deleted": true}`. Idempotent: repeating the call, or calling for an unknown user with an admin key, also returns `200 {"deleted": true}` without creating a row |
| `GET /users/{user_id}/profile` | exports the real default profile as `{"user_id", "tenant_id", "click_count", "profile_version", "profile_vector"}` (`list[float] \| None`, 1024-dim vector without distortion); `404` for unknown or cross-tenant users |

No user profile vectors are stored in Redis (`EmbeddingCache` keys are content/query-hash based and contain no `user_id`), so GDPR deletion leaves no profile vectors in caches.

### 6.7 50 demo scenarios with Python examples

There is no separate versioned Python SDK: the stable integration contract is the HTTP API. The examples below use `httpx` directly, mirroring the 50 requests in [`scripts/demo_hybrid_search.py`](../scripts/demo_hybrid_search.py). Every scenario requests `rerank: true`, so run them against an API with `RERANK_ENABLED=true`, a provisioned cross-encoder (`RERANKER_MOCK_MODE=false`), and a closed circuit breaker. With mock mode or an open breaker, requests still succeed but `debug.rerank_applied` will be `false` and `debug.rerank_degraded` will be `true`.

The corpus, clicks, and A/B experiment can be prepared by running `uv run python scripts/demo_hybrid_search.py` once (add `--skip-seed` on subsequent runs). The compact helpers below show the same preparation in code:

```python
import time
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx

BASE_URL = "http://localhost:8000"
TENANT_ID = "550e8400-e29b-41d4-a716-446655440000"
DEMO_USER_ID = "550e8400-e29b-41d4-a716-446655441001"
COLD_USER_ID = "550e8400-e29b-41d4-a716-446655449999"
EXPERIMENT_ID = "demo-ab-hybrid-rerank"
CREATED_AFTER = (datetime.now(UTC) - timedelta(days=30)).isoformat()

client = httpx.Client(base_url=BASE_URL, timeout=30.0)


def search(query: str, **overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "query": query,
        "tenant_id": TENANT_ID,
        "rerank": True,
        "top_k": 20,
        "timeout_ms": 2000,
        "explain": True,
    }
    body.update(overrides)
    response = client.post("/search", json=body)
    response.raise_for_status()
    return response.json()


def index_doc(external_ref: str, title: str, content: str, **fields: Any) -> str:
    response = client.post(
        "/index",
        json={
            "tenant_id": TENANT_ID,
            "external_ref": external_ref,
            "title": title,
            "content": content,
            **fields,
        },
    )
    response.raise_for_status()
    token = response.json()["wait_for_index_token"]
    while True:
        status_response = client.get(f"/index/status/{token}")
        status_response.raise_for_status()
        status = status_response.json()["status"]
        if status in ("done", "dead"):
            return status
        time.sleep(1.0)


def log_click(clicked_doc_id: str, position: int) -> None:
    response = client.post(
        "/search/click",
        json={
            "tenant_id": TENANT_ID,
            "user_id": DEMO_USER_ID,
            "query": "гибридный поиск",
            "clicked_doc_id": clicked_doc_id,
            "position": position,
        },
    )
    response.raise_for_status()


def create_demo_experiment() -> None:
    response = client.post(
        "/experiments",
        json={
            "experiment_id": EXPERIMENT_ID,
            "description": "demo rrf vs weighted with rerank",
            "variants": {
                "rrf": {"fusion": "rrf", "rerank": True},
                "weighted": {"fusion": "weighted", "fusion_alpha": 0.7, "rerank": True},
            },
            "weights": [0.5, 0.5],
            "start_date": date.today().isoformat(),
        },
    )
    if response.status_code != 409:
        response.raise_for_status()
```

Seed at least one document with `index_doc("demo-doc-01", ...)` using the fields from `DOCS` in `scripts/demo_hybrid_search.py` (language, tags, attributes); the full 28-document corpus makes the demo results reproducible. Call `log_click(doc_id, position)` for the first three document IDs before scenarios 40, 44, and 50, and call `create_demo_experiment()` before scenario 49. Inspect `result["hits"]`, per-hit `debug`, and top-level `facets`, `variant`, `degraded`, and `partial` as noted under each scenario.

#### Group 1: basic (scenarios 1–10)

##### 1. RU точный термин

Exact Russian term; check `hits` and per-hit lexical/vector ranks in `debug`.

```python
result = search("гибридный поиск", explain=True)
```

##### 2. EN точный термин

Exact English phrase; useful for comparing exact lexical matching with semantic neighbours.

```python
result = search("qdrant configuration best practices", explain=True)
```

##### 3. смешанный RU/EN

Mixed Russian/English query handled by the mixed-language and multilingual channels.

```python
result = search("гибридный hybrid search postgres")
```

##### 4. семантический парафраз

Paraphrase with no exact keyword overlap; the vector channel should contribute candidates.

```python
result = search("как объединить текстовый и векторный поиск")
```

##### 5. опечатка (pg_trgm)

Typo in `configuration`; trigram fuzzy matching should still find the document.

```python
result = search("qdrant configuraton best practices")
```

##### 6. одно слово

Single-word query; demonstrates short-query adaptive K adjustment in `debug`.

```python
result = search("qdrant")
```

##### 7. длинный запрос (adaptive K)

Long query; demonstrates long-query adaptive K adjustment in `debug`.

```python
result = search(
    "опиши подробно как настроить гибридный поиск в постгресе и квантре "
    "с перекрёстным реранжированием и проверкой качества на офлайн датасете"
)
```

##### 8. цифры и версия

Numeric tokens and product version are preserved by the lexical channel.

```python
result = search("PostgreSQL 16 vector extension")
```

##### 9. кириллица + латиница

Cyrillic and Latin script in one query, including a technical English term.

```python
result = search("cross-encoder reranker для релевантности")
```

##### 10. запрос без результатов

Out-of-vocabulary query returning an empty `hits` list without an error.

```python
result = search("zzzzqxxx несуществующий документ 999999", explain=True)
```

#### Group 2: fusion (scenarios 11–18)

##### 11. RRF по умолчанию

Explicit RRF fusion; `debug.fusion_strategy` is `"rrf"` and `fusion_alpha` is ignored.

```python
result = search("hybrid search architecture", fusion="rrf", explain=True)
```

##### 12. weighted alpha=0.0

Pure vector weighting in weighted fusion.

```python
result = search("hybrid search", fusion="weighted", fusion_alpha=0.0, explain=True)
```

##### 13. weighted alpha=0.3

Vector-dominant weighted fusion.

```python
result = search("hybrid search", fusion="weighted", fusion_alpha=0.3, explain=True)
```

##### 14. weighted alpha=0.5

Balanced lexical/vector weighted fusion.

```python
result = search("hybrid search", fusion="weighted", fusion_alpha=0.5, explain=True)
```

##### 15. weighted alpha=1.0

Pure lexical weighting in weighted fusion.

```python
result = search("hybrid search", fusion="weighted", fusion_alpha=1.0, explain=True)
```

##### 16. top_k=1

Single returned hit; compare ranking and `debug` for the top candidate.

```python
result = search("reranker model", top_k=1, explain=True)
```

##### 17. top_k=5

Small candidate window with explain metadata.

```python
result = search("reranker model", top_k=5, explain=True)
```

##### 18. top_k=50

Large candidate window; reranking is capped by `SEARCH_K_RERANK`.

```python
result = search("reranker model", top_k=50)
```

#### Group 3: filters (scenarios 19–26)

##### 19. language=ru

Language pre-filter applied in both lexical SQL and Qdrant payload filters.

```python
result = search("поиск", filters={"language": ["ru"]}, explain=True)
```

##### 20. language=en

English-only language pre-filter.

```python
result = search("search", filters={"language": ["en"]}, explain=True)
```

##### 21. tags_any=[guide]

Any-of tag filter.

```python
result = search("fusion", filters={"tags_any": ["guide"]})
```

##### 22. tags_any=[news, tech]

Any-of filter across two tags.

```python
result = search("observability", filters={"tags_any": ["news", "tech"]})
```

##### 23. attributes.category=AI

JSON attribute filter on `category`.

```python
result = search("fusion", filters={"attributes": {"category": "AI"}}, explain=True)
```

##### 24. created_after

Creation-time lower bound using the `CREATED_AFTER` constant from setup.

```python
result = search("pipeline", filters={"created_after": CREATED_AFTER})
```

##### 25. комбинированный фильтр

Language, tags, and category filters combined.

```python
result = search(
    "reranker",
    filters={
        "language": ["en"],
        "tags_any": ["ml", "tech"],
        "attributes": {"category": "ML"},
    },
    explain=True,
)
```

##### 26. фильтр без совпадений

Selective filter with no matching documents; empty `hits` is expected.

```python
result = search(
    "search", filters={"attributes": {"category": "NoSuchCategory"}}, explain=True
)
```

#### Group 4: rerank (scenarios 27–33)

##### 27. rerank + explain

Cross-encoder reranking with per-hit debug; check `debug.rerank_applied`.

```python
result = search("cross-encoder reranker", explain=True)
```

##### 28. rerank + weighted + explain

Weighted fusion followed by reranking.

```python
result = search("weighted fusion", fusion="weighted", fusion_alpha=0.7, explain=True)
```

##### 29. rerank + top_k=5 + explain

Reranking within a top-5 window.

```python
result = search("embedding models", top_k=5, explain=True)
```

##### 30. rerank + timeout_ms=50

Very tight deadline; the response may be `partial: true` and/or `degraded: true`.

```python
result = search("hybrid search", timeout_ms=50, explain=True)
```

##### 31. rerank + timeout_ms=2000

Relaxed deadline for the same query as scenario 30.

```python
result = search("hybrid search", timeout_ms=2000, explain=True)
```

##### 32. rerank + weighted alpha=0.8

Lexical-heavy weighted fusion plus reranking.

```python
result = search("pushdown filters", fusion="weighted", fusion_alpha=0.8, explain=True)
```

##### 33. rerank + user_id (A/B)

Passes `user_id` for sticky attribution; an active experiment also assigns `variant`.

```python
result = search("observability metrics", user_id=DEMO_USER_ID, explain=True)
```

#### Group 5: facets (scenarios 34–38)

##### 34. facets=[tags]

Tag facet buckets over top-K hits; check `result["facets"]["tags"]`.

```python
result = search("guide", facets=["tags"], facet_top_n=5)
```

##### 35. facets=[attributes.category]

Category facet buckets over top-K hits.

```python
result = search("tech", facets=["attributes.category"])
```

##### 36. facets=[tags, attributes.category]

Two facet fields computed in one request.

```python
result = search("infra", facets=["tags", "attributes.category"])
```

##### 37. facet_top_n=3

Caps the number of buckets per facet field.

```python
result = search("docs", facets=["tags"], facet_top_n=3)
```

##### 38. facets + фильтр

Facets combined with a language pre-filter and explain metadata.

```python
result = search(
    "search",
    filters={"language": ["en"]},
    facets=["attributes.category"],
    explain=True,
)
```

#### Group 6: personalization (scenarios 39–44)

##### 39. personalize, холодный старт

Fresh `COLD_USER_ID` with no profile; check `personalization.cold_start` in `debug`.

```python
result = search(
    "hybrid search",
    user_id=COLD_USER_ID,
    personalize=True,
    explain=True,
)
```

##### 40. personalize, после кликов

`DEMO_USER_ID` after `log_click` calls; check `personalization` metadata in `debug`.

```python
result = search(
    "hybrid search", user_id=DEMO_USER_ID, personalize=True, explain=True
)
```

##### 41. context.device=mobile

Contextual profile selected by `device`.

```python
result = search(
    "search",
    user_id=DEMO_USER_ID,
    personalize=True,
    context={"device": "mobile"},
)
```

##### 42. context.time_of_day=evening

Contextual profile selected by `time_of_day`.

```python
result = search(
    "search",
    user_id=DEMO_USER_ID,
    personalize=True,
    context={"time_of_day": "evening"},
)
```

##### 43. context.session_id

Session profile has priority over `device` in the context key.

```python
result = search(
    "search",
    user_id=DEMO_USER_ID,
    personalize=True,
    context={"device": "desktop", "session_id": "demo-session-1"},
)
```

##### 44. personalize + context + diversify

Personalization, contextual profile, and MMR diversification combined.

```python
result = search(
    "hybrid search",
    user_id=DEMO_USER_ID,
    personalize=True,
    diversify=True,
    context={"device": "tablet", "time_of_day": "morning"},
    explain=True,
)
```

#### Group 7: diversify (scenarios 45–48)

##### 45. diversify lambda по умолчанию

MMR with configured `MMR_DEFAULT_LAMBDA`; check `debug` for MMR fields.

```python
result = search("search", diversify=True, explain=True)
```

##### 46. diversify lambda=0.2

Low lambda favours diversity over relevance.

```python
result = search("search", diversify=True, diversify_lambda=0.2, explain=True)
```

##### 47. diversify lambda=0.9

High lambda favours relevance over diversity.

```python
result = search("search", diversify=True, diversify_lambda=0.9, explain=True)
```

##### 48. diversify + rerank + explain

MMR combined with weighted fusion and reranking.

```python
result = search(
    "hybrid",
    fusion="weighted",
    fusion_alpha=0.6,
    diversify=True,
    explain=True,
)
```

#### Group 8: ab (scenario 49)

##### 49. experiment_id A/B

Requires `create_demo_experiment()`; check the sticky `variant` in the response.

```python
result = search(
    "hybrid search",
    user_id=DEMO_USER_ID,
    experiment_id=EXPERIMENT_ID,
    explain=True,
)
```

#### Group 9: combo (scenario 50)

##### 50. всё сразу

All features in one request: weighted fusion, facets, personalization, MMR, context, and rerank.

```python
result = search(
    "гибридный поиск и реранк",
    user_id=DEMO_USER_ID,
    fusion="weighted",
    fusion_alpha=0.7,
    facets=["tags", "attributes.category"],
    personalize=True,
    diversify=True,
    diversify_lambda=0.6,
    context={"device": "desktop", "time_of_day": "afternoon"},
    top_k=10,
    timeout_ms=1500,
    explain=True,
)
```

---

## 7. Search features in detail

### 7.1 Lexical channel

- PostgreSQL `tsvector` full-text ranking blended with `pg_trgm` similarity; the lexical score is a weighted combination of text rank and trigram similarity.
- Filters are SQL pre-filters, never post-filters, with a bounded per-query `statement_timeout`.
- Soft-deleted rows are excluded.
- Mixed Latin/Cyrillic queries can use transliteration variants when `MIXED_LANGUAGE_ENABLED=true`.
- Query language detection also supports language-specific processing.

Typical cases:

- exact product names, codes, and rare terms;
- typo-tolerant matching through trigrams;
- filters on language, tags, category, price, and creation time;
- lexical-only operation when the vector channel is unavailable or disabled.

### 7.2 Vector channel

- The query is normalized (NFC), looked up in the Redis query-embedding cache, and embedded by `bge-m3` on a cache miss.
- Qdrant search always requires `tenant_id` and `model_name` payload filters.
- Language, tags, category, price ranges, and creation time are translated into Qdrant payload filters.
- Document titles and snippets are loaded from PostgreSQL after the Qdrant query; soft-deleted documents are dropped.
- A negative cache can remember invalid or unembeddable queries for a short TTL.
- Document vectors are chunked asynchronously when `ASYMMETRIC_INDEXING_ENABLED=true`; single-chunk documents keep the legacy point-id path.

### 7.3 Fusion strategies

**RRF (default):**

- each channel contributes `1 / (k + rank)`, with `k` configured by `SEARCH_RRF_K` (default 60);
- documents appearing in both lists are naturally boosted;
- `fusion_alpha` is ignored.

**Weighted fusion:**

- request `"fusion": "weighted"`;
- `fusion_alpha` is the lexical weight; the rest goes to vector similarity;
- scores are min-max normalized per channel before combining;
- if `WEIGHTED_FUSION_ENABLED=false`, the request falls back to RRF and increments the RRF usage metric.

Choose RRF for general robustness without score calibration; choose weighted fusion when lexical and semantic signals are calibrated for a specific corpus and you want explicit control over their balance.

### 7.4 Reranking and circuit breaker

Reranking is requested per search with `"rerank": true`. It runs only when all conditions hold:

- `RERANK_ENABLED=true`;
- a reranker service is injected;
- the circuit breaker is not open (and can be closed or half-open);
- for speculative reranking, the speculative reranker is available.

Reranker mechanics:

- candidates are deduplicated across lexical and vector lists and capped at `SEARCH_K_RERANK`;
- candidate text is `title + "\n" + snippet`;
- scores are raw cross-encoder logits normalized with sigmoid to `[0, 1]`;
- reranked documents are promoted ahead of non-reranked documents, ordered by reranker score; the tail keeps fusion order;
- `RERANKER_TIMEOUT_MS` bounds inference; `RERANKER_BATCH_SIZE` controls batching;
- `RERANKER_MOCK_MODE=true` returns deterministic mock scores without loading the model;
- `RERANKER_WARMUP=true` eagerly loads the model at API startup.

**Circuit breaker states:** closed -> open -> half-open -> closed. It opens when the rolling-window error rate reaches `CIRCUIT_BREAKER_ERROR_RATE_THRESHOLD` or p95 latency exceeds `CIRCUIT_BREAKER_LATENCY_P95_THRESHOLD_MS`. While open, reranking is skipped without calling the reranker. After `CIRCUIT_BREAKER_COOLDOWN_SECONDS`, a probe is allowed; a successful probe closes the breaker.

When reranking is requested but unavailable, skipped, or fails, search returns fusion-only results. With `explain=true`, per-hit debug contains `rerank_degraded: true`. This does **not** set the top-level `degraded` flag: `degraded` represents a lost search channel, not a skipped optional reranker.

### 7.5 Speculative reranking

Speculative reranking overlaps cross-encoding with the slower vector channel:

- after the lexical channel finishes, the cross-encoder starts on the lexical top `RERANKER_SPECULATIVE_TOP_N` results while Qdrant is still working;
- when vector results arrive, the remaining fusion candidates are reranked as needed;
- if the vector channel finishes first, the orchestrator falls back to reranking the fusion set;
- speculative execution is controlled by `RERANKER_SPECULATIVE_ENABLED`.

It is an optimisation, not a separate API mode: clients still send `"rerank": true`.

### 7.6 Filters and push-down

Request filters are shared by both channels:

```json
{
  "filters": {
    "language": ["en", "ru"],
    "tags_any": ["search", "release"],
    "attributes": {
      "category": "AI",
      "price": {"gte": 10, "lte": 100}
    },
    "created_after": "2026-01-01T00:00:00Z"
  }
}
```

`PUSHDOWN_ENABLED=true` enables an optimisation for highly selective filters:

1. PostgreSQL estimates filter selectivity with `EXPLAIN (FORMAT JSON)`;
2. if selectivity is below `PUSHDOWN_SELECTIVITY_THRESHOLD` (default `0.1`), matching document IDs are fetched from PostgreSQL up to `PUSHDOWN_MAX_CANDIDATE_IDS`;
3. Qdrant receives a pre-filtered `doc_id` candidate list instead of traversing the full HNSW graph.

If the candidate list is too large or filters are not selective enough, the normal Qdrant payload-filter path is used.

### 7.7 Facets

Request facets with:

```json
{"facets": ["tags", "attributes.category"], "facet_top_n": 20}
```

Facets are computed in PostgreSQL over the top-K returned document IDs. Supported fields are `tags` and `attributes.category`; unsupported field names are logged and skipped. Facet queries use a short PostgreSQL statement timeout so they do not block the search response. `top_n` caps the number of buckets per field.

### 7.8 Adaptive K

When `ADAPTIVE_K_ENABLED=true`, `K_lexical` and `K_vector` are selected from tenant size and query length:

| Condition | Effect |
|---|---|
| tenant `doc_count` below `ADAPTIVE_K_SMALL_TENANT_DOC_THRESHOLD` | base `K = ADAPTIVE_K_K_SMALL` (default 30) |
| tenant `doc_count` above `ADAPTIVE_K_LARGE_TENANT_DOC_THRESHOLD` | base `K = ADAPTIVE_K_K_LARGE` (default 100) |
| otherwise / fresh tenant | base `K = SEARCH_K_LEXICAL` (default 50) |
| query shorter than `ADAPTIVE_K_SHORT_QUERY_LEN_THRESHOLD` | lexical `+20`, vector `-10` |
| query longer than `ADAPTIVE_K_LONG_QUERY_LEN_THRESHOLD` | lexical `-10`, vector `+20` |
| hard limits | both values clamped to `[10, 200]` |

Tenant document counts are cached in Redis for one hour. Loading uses a budget of `ADAPTIVE_K_LOAD_TIMEOUT_MS`; a timeout falls back silently to static search K values.

### 7.9 Deadlines, partial results, and degraded mode

`timeout_ms` is the total pipeline deadline. The orchestrator awaits the lexical and vector channels concurrently:

- if a channel finishes before the deadline, its results are kept;
- if the deadline passes while one channel is still running, that channel is cancelled and `partial: true` is returned;
- if the vector channel fails or is unhealthy, lexical results are returned; if the lexical channel fails, vector results can still be returned;
- `degraded: true` is set when a channel was lost, vector search was disabled, Qdrant was unavailable, or the response was partial;
- if **both** channels fail to finish before the deadline, `POST /search` returns `504 Search timeout`;
- an unexpected search exception returns `500 Search failed: ...`.

`partial` and `degraded` are different signals: a partial response always marks degraded here, while `rerank_degraded` is reported only in per-hit explain debug and does not set top-level `degraded`.

### 7.10 Search event logging

Search and click events are written asynchronously to the partitioned `search_events` store for analytics, A/B attribution, and shadow comparison. Query text hashing can be enabled with `SEARCH_EVENTS_HASH_QUERY_TEXT=true` where required for PII protection. Retention, partition pre-creation, and S3 archive controls are exposed through `SEARCH_EVENTS_*` variables; see [`ENV.md`](./ENV.md).

---

## 8. Personalization, experiments, and diversification

### 8.1 Personalization

Personalization is opt-in per request: send `user_id` and `"personalize": true` to `POST /search`. It requires `PERSONALIZATION_ENABLED=true`.

Profile model:

- per-user profile vectors are 1024-dimensional and EMA-updated from click events;
- cold-start users (no profile vector or zero clicks) are served normally without personalization changes;
- EMA alpha depends on click history: `PERSONALIZATION_EMA_ALPHA_NEW` for new users, `PERSONALIZATION_EMA_ALPHA_ESTABLISHED` after `PERSONALIZATION_NEW_USER_CLICK_THRESHOLD` clicks;
- personalized score blends fused score and profile/document cosine similarity using `PERSONALIZATION_FUSED_WEIGHT` and `PERSONALIZATION_PROFILE_WEIGHT`;
- the response includes `personalization` debug metadata when a profile path runs.

Contextual personalization is selected with `context`:

- context key priority: `session_id` > `time_of_day` > `device`;
- session profiles use `PERSONALIZATION_SESSION_PROFILE_ALPHA` and expire after `PERSONALIZATION_SESSION_PROFILE_TTL_HOURS`;
- time-of-day/device profiles use `PERSONALIZATION_CONTEXT_PROFILE_ALPHA` and `PERSONALIZATION_CONTEXT_TIMEZONE`;
- contextual use is gated by `CONTEXT_PERSONALIZATION_ENABLED`;
- session profile expiration can be run with `scripts/expire_session_profiles.py`.

### 8.2 A/B testing

A/B experiments let you compare search strategies with sticky, serverless assignment by hashing `user_id:experiment_id` into `AB_TESTING_STICKY_HASH_BUCKETS` buckets. A user always gets the same variant for a given experiment; no assignment table is required.

Routes (all gated by `AB_TESTING_ENABLED`; disabled routes return `403`):

| Method and path | Purpose |
|---|---|
| `POST /experiments` | create an experiment with variants and optional weights |
| `GET /experiments` | list active experiments |
| `GET /experiments/{experiment_id}/metrics?date=YYYY-MM-DD` | daily per-variant metrics; default is yesterday |
| `POST /experiments/{experiment_id}/stop` | stop an experiment and declare a winner |

Create an experiment with parameter overlays:

```json
{
  "experiment_id": "search-quality-01",
  "description": "Compare RRF with weighted fusion and reranking",
  "variants": {
    "control": {},
    "weighted": {"fusion": "weighted", "fusion_alpha": 0.4},
    "weighted_rerank": {"fusion": "weighted", "rerank": true}
  },
  "weights": [0.5, 0.25, 0.25],
  "start_date": "2026-12-22"
}
```

Supported overlay keys applied by the orchestrator are `fusion`, `fusion_alpha`, `rerank`, `personalize`, and `diversify`. Unknown keys are ignored and never injected into the request.

Behaviour:

- at least two unique variants are required;
- duplicate experiment IDs and exceeding `AB_TESTING_MAX_PARALLEL_EXPERIMENTS` return `409`;
- validation errors return `422`;
- `AB_TESTING_SEQUENTIAL_TESTING_ENABLED`, `AB_TESTING_SIGNIFICANCE_LEVEL`, and `AB_TESTING_MIN_SAMPLES_PER_VARIANT` govern statistical checks;
- the response `variant` field reports the assigned variant when a request participates;
- `POST /search/click` recomputes the variant for click attribution rather than trusting a client-supplied value.

### 8.3 Shadow traffic

Shadow traffic computes alternative strategies alongside the production search without changing the client response. It requires both `SHADOW_TRAFFIC_ENABLED=true` and `SHADOW_ENABLED=true`, plus a configured `SHADOW_EXPERIMENT_ID` and at least one strategy in `SHADOW_STRATEGIES`.

```bash
SHADOW_ENABLED=true
SHADOW_TRAFFIC_ENABLED=true
SHADOW_EXPERIMENT_ID=shadow-01
SHADOW_STRATEGIES=["weighted+rerank"]
SHADOW_SAMPLE_RATE=0.1
SHADOW_LOG_VARIANT=true
```

Shadow experiment routes:

- `POST /experiments/shadow` creates a shadow experiment with `control` and one or more treatment strategies; requires both A/B and shadow flags;
- supported strategy tokens: `rrf`, `weighted`, `rerank`, `personalize`, `diversify`, and `alpha:<value>`;
- `GET /experiments/shadow/{experiment_id}/comparison?date_from=YYYY-MM-DD&date_to=YYYY-MM-DD` returns control/treatment comparison metrics (count, CTR, MRR, no-click rate, latency p95).

Requests that already carry an `experiment_id` skip shadow sampling to avoid attribution conflicts. The primary response remains the production result; shadow results are logged as alternate variants.

### 8.4 MMR diversification

Request `"diversify": true` to reduce near-duplicate results. MMR balances relevance against diversity:

- `MMR_DEFAULT_LAMBDA` (default `0.7`) is the default relevance weight; lower values favour diversity;
- `diversify_lambda` overrides the default per request;
- `MMR_ADAPTIVE_ENABLED` lowers lambda by `MMR_LAMBDA_STEP` when the top-K diversity score is below `MMR_DIVERSITY_THRESHOLD`, down to `MMR_MIN_LAMBDA`;
- diversification requires document vectors; the orchestrator embeds missing top documents on demand through the embedding cache;
- with `explain=true`, each hit carries MMR debug fields.

Diversification is skipped when disabled, when there is only one candidate, or when the feature flag is off. The response still succeeds.

---

## 9. Data quality: offline evaluation

OriaHS includes an offline evaluation job that runs the real search orchestration against a JSONL dataset and stores metrics in PostgreSQL.

### 9.1 Workflow

```bash
# 1. Load the evaluation corpus and filler documents, then wait for Qdrant sync
./scripts/infra_up.sh --seed-eval

# 2. Run the nightly evaluation locally (requires infrastructure)
uv run python -m app.eval

# Or run the one-shot Compose profile
docker compose --profile nightly run --rm nightly-eval
```

Dataset paths and behavior are controlled by `EVAL_*` variables:

- `EVAL_DATASET_PATH` (default `eval/datasets/baseline_v1.jsonl`);
- `EVAL_BASELINES_DIR` (default `eval/baselines/`);
- `EVAL_RECALL_REGRESSION_THRESHOLD` (default `0.02`, i.e. 2%);
- `EVAL_NDCG_REGRESSION_THRESHOLD` (default `0.01`, i.e. 1%);
- `EVAL_BLOCK_RELEASE` (default `true`) makes the job exit non-zero when a regression is detected.

The job evaluates `rrf`, `weighted`, and `weighted+rerank` strategies, computes Recall@10, nDCG@10, and MRR, stores results with the current git SHA, emits Prometheus eval metrics, and logs the worst-performing queries. `EVAL_CRON` documents the intended schedule (`0 2 * * *`); in Compose, scheduling is provided by the external nightly runner rather than an in-process scheduler.

### 9.2 Reproducibility notes

- `scripts/seed_eval_corpus.py` inserts judged documents with fixed UUIDs because the public `POST /index` API generates its own UUIDs. It also inserts low-selectivity filler documents for push-down testing.
- Re-running the seeding script is idempotent: existing document IDs are skipped.
- A meaningful evaluation requires the corpus to be synchronized to Qdrant first; otherwise the vector channel cannot contribute and scores will not represent the hybrid pipeline.

---

## 10. Embedding-model migrations

The migration framework supports blue-green embedding-model replacement with canary validation, snapshotting, backfill, promotion, and rollback. It is implemented by `MigrationService` and the CLI in `app/migration/__main__.py`.

> In the example environment, `MIGRATION_FRAMEWORK_ENABLED=false` is set to keep the migration tooling opt-in. The code default is `true`; see [`ENV.md`](./ENV.md) for the full list of migration settings.

### 10.1 Lifecycle

1. **Initialize** a migration with the new model name and dimension. A new embedding-model row and a new Qdrant collection (base name + `MIGRATION_COLLECTION_SUFFIX`) are created.
2. **Canary** a sample of documents. Canary similarity is checked against configured bounds, and at most `MIGRATION_MAX_CANARY_DOCS` documents are sampled.
3. **Snapshot** the collection before backfill. Snapshots are uploaded to the configured S3-compatible bucket; snapshot storage requires a configured S3 client in the migration runtime.
4. **Backfill** all live documents with the new model into the new collection. Backfill requires a passed canary and a recorded snapshot.
5. **Promote** the new model to default and begin dual-write/target routing.
6. **Rollback** to the previous default, optionally restoring the snapshot.
7. **Cleanup** the old collection after the stable period (`MIGRATION_STABLE_DAYS`, or `--force`).

### 10.2 Commands

```bash
# Initialize
uv run python -m app.migration init \
  --model bge-m3-v2 --dimension 1024 --hf-model BAAI/bge-m3

# Validate a small sample
uv run python -m app.migration canary <MIGRATION_ID> --percentage 0.01

# Create and upload a snapshot
uv run python -m app.migration snapshot <MIGRATION_ID>

# Backfill documents
uv run python -m app.migration backfill <MIGRATION_ID> --batch-size 50

# Check status and promote
uv run python -m app.migration status <MIGRATION_ID>
uv run python -m app.migration promote <MIGRATION_ID>

# Roll back, optionally restoring the snapshot
uv run python -m app.migration rollback <MIGRATION_ID> --restore-snapshot

# Delete the old collection after the stable period
uv run python -m app.migration cleanup <MIGRATION_ID>
# or: --force

# Full reindex from PostgreSQL
uv run python -m app.migration full-reindex --collection documents
```

Migration commands return JSON on stdout and exit non-zero on failure. Canary exits non-zero when validation fails.

### 10.3 Migration settings overview

The main configuration groups are:

- **Backfill/canary:** `MIGRATION_BACKFILL_BATCH_SIZE`, `MIGRATION_BACKFILL_SPEED_DOC_PER_HOUR`, `MIGRATION_CANARY_PERCENTAGE`, `MIGRATION_CANARY_MIN_SIMILARITY`, `MIGRATION_CANARY_MAX_SIMILARITY`, `MIGRATION_MAX_CANARY_DOCS`;
- **Collections:** `MIGRATION_COLLECTION_SUFFIX`, `MIGRATION_SEARCH_COLLECTION`;
- **Snapshots:** `MIGRATION_SNAPSHOT_S3_ENDPOINT_URL`, `MIGRATION_SNAPSHOT_S3_BUCKET`, `MIGRATION_SNAPSHOT_S3_ACCESS_KEY`, `MIGRATION_SNAPSHOT_S3_SECRET_KEY`, `MIGRATION_SNAPSHOT_RETENTION_DAYS`;
- **Rollback/cleanup:** `MIGRATION_ROLLBACK_TIMEOUT_MINUTES`, `MIGRATION_STABLE_DAYS`.

Some CLI flags have their own defaults (for example `--batch-size 50` and `--percentage 0.01`); the environment settings remain the defaults for service-level operations. See [`ENV.md`](./ENV.md) for each variable and its wiring status.

---

## 11. Operations and observability

### 11.1 Health endpoints

| Endpoint | Meaning |
|---|---|
| `GET /health/live` | process liveness; no dependency I/O; returns `{"status":"alive"}` |
| `GET /health/ready` | probes PostgreSQL (`SELECT 1`), Qdrant (collection lookup), Redis (`PING`), and outbox backlog |

Readiness grading:

- any probe with `"fail"` makes the overall status `not_ready` and returns HTTP `503`;
- outbox backlog below 1000 is `ok`;
- 1000–9999 is `degraded`, but overall readiness remains `ready` (HTTP `200`);
- 10000+ is `fail`.

### 11.2 Metrics and dashboards

Prometheus metrics are exposed at `METRICS_PATH` (default `/metrics`). Examples of observable areas:

- search latency, degraded/partial searches, fusion strategy use, push-down rate;
- embedding and query cache behavior, negative-cache events;
- Qdrant upsert errors, outbox depth, index lag, dead-letter counts, throttling, reindex triggers;
- reranker latency, circuit-breaker state and opens;
- personalization, MMR, adaptive-K, A/B assignments, shadow errors;
- eval Recall@10, nDCG@10, MRR, and last-run timestamp.

Grafana provisioning includes MVP and Critical/Production dashboards backed by Prometheus. The Prometheus data source is configured in `monitoring/prometheus/prometheus.yml`.

### 11.3 Tracing and logs

- FastAPI, SQLAlchemy, and Redis instrumentation and custom spans (`search.request`, `pg.lexical`, `qdrant.vector`, `redis.cache_lookup`, `rerank`, `personalize`, `pg.facets`, etc.) are configured with OpenTelemetry.
- `TRACING_OTEL_ENDPOINT` (default `http://otel-collector:4317`), `TRACING_SERVICE_NAME`, `TRACING_EXPORT_INTERVAL_MS`, and `TRACING_SAMPLE_RATE` control tracing.
- `TRACING_ENABLED=false` skips tracing initialization.
- Structured logs carry `request_id`, `tenant_id`, and `trace_id` through context variables; log level is controlled by `LOG_LEVEL`.

### 11.4 Background workers

- **Reconciler:** poll interval `RECONCILER_POLL_INTERVAL_SECONDS` (30s), batch size `RECONCILER_BATCH_SIZE` (500), concurrency `RECONCILER_PARALLELISM` (10), retry delays based on `RECONCILER_BASE_BACKOFF_SECONDS` and `RECONCILER_MAX_BACKOFF_SECONDS`, dead after `RECONCILER_MAX_ATTEMPTS` (20).
- **Digest:** runs every `RECONCILER_DIGEST_INTERVAL_MINUTES` (60 minutes), aggregates dead rows and preserves the raw rows for audit.
- Workers handle SIGTERM/SIGINT gracefully and finish the current batch before exiting. On Windows, Python signal-handler installation may be unavailable; use normal process termination.

### 11.5 Chaos engineering

Chaos scenarios and scripts are provided under `tests/chaos/` and `scripts/run_chaos_weekly.py`. Configuration is grouped under `CHAOS_*`:

- `CHAOS_SCHEDULE_CRON`, `CHAOS_ENVIRONMENT`;
- `CHAOS_QDRANT_KILL_SECONDS`;
- `CHAOS_RERANKER_DELAY_MS`;
- `CHAOS_REDIS_FILL_PERCENTAGE`.

Use chaos experiments against staging or disposable environments only. The intended checks verify postconditions such as recovery after Qdrant loss, degraded reranker behavior, and recovery from Redis pressure.

### 11.6 Search-event lifecycle

Search events are stored in daily partitions. Relevant settings:

- `SEARCH_EVENTS_RETENTION_DAYS`, `SEARCH_EVENTS_PARTITION_AHEAD_DAYS`, `SEARCH_EVENTS_MIGRATION_PARTITION_DAYS`;
- `SEARCH_EVENTS_S3_*` for Parquet archival;
- `SEARCH_EVENTS_HASH_QUERY_TEXT` for privacy-preserving query storage;
- `SEARCH_EVENTS_CLICK_STATEMENT_TIMEOUT_MS` to bound click inserts.

Partition maintenance and archival can be driven by `scripts/run_partition_management.py`.

---

## 12. Deployment recipes

### 12.1 Development stack (default)

```dotenv
ENVIRONMENT=dev
DEBUG=true
LOG_LEVEL=INFO
POSTGRES_PORT=5433
QDRANT_REPLICATION_FACTOR=1
EMBEDDING_DEVICE=cpu
RERANKER_MOCK_MODE=true
RERANKER_WARMUP=false
```

This avoids requiring a GPU or downloading the cross-encoder for routine development. For real reranking tests, set `RERANKER_MOCK_MODE=false` and provide the model cache (or allow Hugging Face download).

### 12.2 Full GPU-enabled stack

```dotenv
EMBEDDING_DEVICE=cuda
RERANKER_DEVICE=cuda
RERANKER_MOCK_MODE=false
RERANKER_WARMUP=true
RERANKER_SPECULATIVE_ENABLED=true
```

The embedding model loads lazily on first use unless your own process workflow warms it. Reranker warmup is controlled explicitly and can add startup time while the model loads.

### 12.3 Lexical-only emergency mode

```dotenv
VECTOR_SEARCH_ENABLED=false
```

Search returns `degraded: true` and lexical results. Writes still enqueue and synchronize normally; the vector index catches up when Qdrant is re-enabled.

### 12.4 Rerank kill switch

```dotenv
RERANK_ENABLED=false
```

Requests with `rerank: true` are still accepted but served fusion-only. Individual request debug (with `explain=true`) reports `rerank_degraded: true`.

### 12.5 Quality experiment stack

```dotenv
AB_TESTING_ENABLED=true
AB_TESTING_SEQUENTIAL_TESTING_ENABLED=true
SHADOW_TRAFFIC_ENABLED=true
SHADOW_ENABLED=true
SHADOW_EXPERIMENT_ID=shadow-01
SHADOW_STRATEGIES=["weighted+rerank","personalize"]
SHADOW_SAMPLE_RATE=0.1
```

Check both feature flags and the `SHADOW_*` configuration before creating shadow experiments. They are independent gates.

### 12.6 Hermetic / no-download mode

For CI or offline environments:

```dotenv
RERANKER_MOCK_MODE=true
RERANKER_WARMUP=false
LANGID_AUTO_DOWNLOAD=false
LANGID_MODEL_PATH=/path/to/lid.176.ftz
HF_HOME=/path/to/cache
```

If `LANGID_AUTO_DOWNLOAD=false` and the model path is unavailable, language detection falls back to `langdetect` and then the configured fallback language. Embedding calls still require a locally available embedding model when the vector channel is exercised.

### 12.7 Observability-focused profile

```dotenv
TRACING_ENABLED=true
TRACING_OTEL_ENDPOINT=http://otel-collector:4317
TRACING_SERVICE_NAME=oriahs
TRACING_SAMPLE_RATE=0.2
METRICS_PATH=/metrics
LOG_LEVEL=INFO
```

For local bare-metal runs, replace `otel-collector` with a reachable collector address. Set `TRACING_SAMPLE_RATE` lower under high traffic if trace volume needs reduction.

---

## 13. Troubleshooting and failure modes

| Symptom | Likely cause | What to check / do |
|---|---|---|
| Document accepted but not searchable | outbox not processed yet, or worker down | poll `/index/status/{doc_id}`; inspect reconciler logs; check `/health/ready` outbox lag |
| Status stays `pending` | reconciler unavailable, embedding model errors, Qdrant unavailable | check reconciler container/process, outbox `last_error`, Qdrant connectivity |
| Status becomes `dead` | retry budget exceeded | inspect `search_outbox.last_error` and dead digest; fix root cause, then re-queue/recreate document |
| `/index` returns `202` | pending outbox backlog above warn threshold | expected backpressure signal; monitor reconciler throughput and outbox metrics |
| Search sets `degraded: true` | vector disabled, Qdrant health check failed, or one channel failed | check `VECTOR_SEARCH_ENABLED`, Qdrant connectivity, collection initialization |
| Search sets `partial: true` | deadline cut off a straggler channel | raise `timeout_ms` if appropriate, or inspect channel latency; verify `degraded` semantics |
| Search returns `504` | both channels exceeded `timeout_ms` | inspect PostgreSQL/Qdrant latency, model load/cold-start, timeout budget |
| Rerank requested but no effect | `RERANK_ENABLED=false`, reranker not available, or breaker open | inspect `explain=true` debug (`rerank_degraded`), breaker state metric, reranker logs |
| Requests with `fusion: "weighted"` behave like RRF | `WEIGHTED_FUSION_ENABLED=false` | check flag; inspect `explain` fusion metadata |
| Personalization does not change order | cold-start profile, flag disabled, missing `user_id`, or missing profile vector | check `personalization` metadata and user click history |
| A/B routes return `403` | `AB_TESTING_ENABLED=false` | enable flag; shadow routes also require `SHADOW_TRAFFIC_ENABLED=true` |
| Experiment create returns `409` | duplicate ID or parallel experiment budget exhausted | list active experiments; inspect `AB_TESTING_MAX_PARALLEL_EXPERIMENTS` |
| Shadow experiment create returns `403` | shadow or A/B flag disabled | enable both flags; set `SHADOW_ENABLED=true` and a valid experiment ID/strategies for sampling |
| Schema drift warning from `init_qdrant` | existing collection differs from YAML | do not overwrite; plan a reindex/migration |
| `RuntimeError: Model dimension mismatch` | embedding model output differs from expected dimension | verify `EMBEDDING_HF_MODEL` and `EMBEDDING_EXPECTED_DIMENSION`; collection dimension is 1024 |
| Model downloads fail at startup | no internet/HF cache, or `HF_HOME` missing | pre-populate cache or set `RERANKER_MOCK_MODE=true` / disable vector operations as appropriate |
| Readiness returns `503` | one of PostgreSQL, Qdrant, Redis, or outbox backlog is failing | inspect `/health/ready` check details; backlog 10000+ is `fail` |
| Nightly eval scores are zero or too low | eval corpus was not seeded/synced to Qdrant | run `--seed-eval`, wait for outbox, then rerun evaluation |
| Config changes have no effect | settings are cached for process lifetime | restart API and worker processes after editing `.env` or environment |

---

## 14. Development, testing, and project layout

### 14.1 Commands

```bash
uv sync                                      # install dependencies
uv run ruff check app/ tests/ scripts/       # lint
uv run ruff format app/ tests/               # format
uv run mypy app/                             # strict typecheck
uv run pytest                                 # all tests (default excludes slow)
uv run pytest tests/unit/                     # unit tests without infrastructure
uv run pytest -m "not slow"                   # skip slow/Docker tests
```

Verification recipes from the project guide:

```bash
# Fast CI-like check (no Docker)
uv run ruff check app/ tests/ scripts/ && uv run mypy app/ && uv run pytest tests/unit/ -m "not slow"

# Integration tests (Docker required)
uv run pytest tests/integration/ -m "not slow"
```

### 14.2 Test categories

| Type | Location | What it covers |
|---|---|---|
| Unit | `tests/unit/` | business logic with mocks/fakeredis, no Docker |
| Integration | `tests/integration/` | PostgreSQL/Qdrant/Redis integration via containers |
| E2E | `tests/e2e/` | full-stack scenarios |
| Contract | `tests/contract/` | `QdrantPayload` ↔ PostgreSQL schema drift |
| Chaos | `tests/chaos/` | dependency failure and recovery scenarios |

Test files follow the `test_<area>_test.py` naming pattern. The `slow` marker is used for model loads and Docker-dependent tests.

### 14.3 Project layout

```text
app/
  main.py                 FastAPI app factory and lifespan
  config.py               pydantic-settings configuration
  api/routes/             index, search, health, users, experiments
  api/schemas.py          request/response models
  search/                 orchestrator, channels, fusion, facets, pushdown,
                          diversify, adaptive_k, langid, speculative rerank
  embedding/              model service, cache, chunking, negative cache
  reranker/               cross-encoder service, circuit breaker
  services/               indexing, qdrant, throttle, personalization,
                          A/B testing, migration, shadow traffic
  reconciler/             outbox worker and dead-letter digest
  eval/                   nightly evaluation and metrics
  migration/              migration CLI, collection, canary, snapshots
  observability/          metrics, tracing, logging, health
  db/                     async session, models, raw-SQL query helpers
alembic/versions/         database migrations
eval/                     datasets and baselines
scripts/                  infrastructure, seeding, init, chaos, DoD helpers
grafana/provisioning/     dashboards and data sources
monitoring/               Prometheus, OTel Collector, Tempo, Loki configs
qdrant_collections.yaml   declarative collection configuration
tests/                    unit, integration, e2e, contract, chaos
```

### 14.4 Conventions

- async-only SQLAlchemy with asyncpg; no sync engine;
- all environment-dependent settings come from `app/config.py`;
- schema changes go through Alembic with downgrade paths;
- Pydantic request/response models use `extra="forbid"`;
- structured JSON logs with request/tenant/trace context;
- code comments reference architecture sections and roadmap items where applicable.

---

## 15. Known boundaries and current limitations

The following points are important when planning a production integration:

- **Personalization updates are code-complete but awaiting the Stage DoD gate (PS-04/PS-05/PS-20).** The click endpoint logs events and enqueues a `profile_updates` Redis Stream entry for `app.services.profile_worker`; `PersonalizationService.update_on_click` uses real tenant-scoped document embeddings and EMA (no random/placeholder vectors). Full-stack Docker verification of the worker belongs to the PS-20 gate.
- **GDPR profile export and deletion are tenant-authenticated (PS-06).** `GET /users/{user_id}/profile` reads the real default profile from PostgreSQL; `DELETE /users/{user_id}` resets the default and all contextual profiles while keeping the `users` row for audit. Tenant keys are strictly scoped to their own tenant (`404` otherwise); admin keys are trusted operators and can act across tenants.
- **Some settings are reserved or not yet wired into every runtime path.** Examples include `SEARCH_K_FINAL`, `SEARCH_DEFAULT_FUSION`, `SEARCH_WEIGHTED_ALPHA`, `EMBEDDING_HF_MODEL_V2`, and several migration knobs. The current normative behavior is in the routes/services; [`ENV.md`](./ENV.md) marks settings that are configuration surface or used by specific workflows rather than every request.
- **Reranker model provisioning is external to the application.** The cross-encoder is not bundled; first use may trigger a model download into the Hugging Face cache (`HF_HOME`). Use mock mode for CI or pre-provision the cache for production.
- **Redis stream publication is best effort.** The reconciler/outbox is the durability mechanism; do not build integrations that assume the Redis stream itself is a durable task queue.
- **Evaluation scheduling is handled by the `scheduler` service (PS-17), not by the API process.** `nightly_eval` runs on `EVAL_CRON` / `SCHEDULER_NIGHTLY_EVAL_CRON` under a session advisory lock; alternatively use the Compose `nightly` profile or an external scheduler.
- **Search hit `attributes` may be empty.** The orchestrator currently emits hits with an empty `attributes` object; do not treat it as a full copy of document metadata unless you extend the orchestrator.
- **No separate HTTP client SDK.** The stable integration contract is the HTTP API; the published `oriahs` PyPI package (PS-13) exposes a stable Python facade (`create_app`, `get_settings`, schemas, `__version__`) and CLI scripts, while `app.*` remains internal.

---

## 16. Related documentation

| Document | Purpose |
|---|---|
| [`ENV.md`](./ENV.md) | complete environment-variable reference with defaults, constraints, examples, and Compose-only variables |
| [`ARCHITECT.md`](./ARCHITECT.md) | architecture specification and design decisions |
| [`ROADMAP.md`](./ROADMAP.md) | phased roadmap and NFR targets |
| [`BACKLOG.md`](./BACKLOG.md) | consolidated task matrix and statuses |
| [`PROD-STAGE-PROMPTS.md`](./PROD-STAGE-PROMPTS.md) | Production Stage hardening prompts PS-01..PS-20 |
| [`../docs/schema_drift.md`](../docs/schema_drift.md) | schema drift contract between `QdrantPayload` and PostgreSQL |
| [`../docs/observability.md`](../docs/observability.md) | metric/label policy, alert rules and dashboards (PS-18) |
| [`../docs/public_api.md`](../docs/public_api.md) | stable `oriahs.*` facade and console scripts (PS-13) |
| [`../docs/installer.md`](../docs/installer.md) | one-file installer usage, upgrade, uninstall (PS-15) |
| [`../docs/maintenance_scheduler.md`](../docs/maintenance_scheduler.md) | scheduled maintenance jobs and k8s CronJob example (PS-17) |
| [`../README.md`](../README.md) | short project overview, quick start, and badges |
| [`../CONTRIBUTING.md`](../CONTRIBUTING.md) | contribution guidelines |
| [`../SECURITY.md`](../SECURITY.md) | supported versions, private vulnerability disclosure, supply-chain |
| [`../CHANGELOG.md`](../CHANGELOG.md) | release history and SemVer rules |
| [`../AGENTS.md`](../AGENTS.md) | repository workflow notes for automated agents |

---

Made with care for hybrid search. For platform issues, see the repository issue tracker; for a concise overview, go back to the [short README](../README.md).
