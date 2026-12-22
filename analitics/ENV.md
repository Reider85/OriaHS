# OriaHS Environment Reference

<p align="center">
  <img alt="Environment variables" src="https://img.shields.io/badge/env-variables-0ea5e9">
  <img alt="pydantic-settings" src="https://img.shields.io/badge/config-pydantic--settings-e92063">
  <img alt="Docker Compose" src="https://img.shields.io/badge/deploy-Docker%20Compose-2496ED?logo=docker&logoColor=white">
  <img alt="License Apache 2.0" src="https://img.shields.io/badge/License-Apache%202.0-blue.svg">
</p>

<p align="center">
  <a href="./README.md">Long-form guide</a> |
  <a href="../README.md">Short README</a> |
  <a href="./ARCHITECT.md">Architecture specification</a>
</p>

> **Purpose.** This document is the complete reference for every environment variable used by OriaHS: settings defined in `app/config.py`, variables consumed only by Docker Compose/scripts, and external cache/observability variables. Each entry includes the default from the code, type/constraints, what it controls, and an example. For task-oriented usage, see the [long-form guide](./README.md).

---

## Table of contents

1. [How configuration works](#1-how-configuration-works)
2. [Parsing rules and syntax](#2-parsing-rules-and-syntax)
3. [Application and infrastructure](#3-application-and-infrastructure)
4. [Databases and cache](#4-databases-and-cache)
5. [Embeddings and search](#5-embeddings-and-search)
6. [Reconciliation, reranking, and resilience](#6-reconciliation-reranking-and-resilience)
7. [Evaluation and search quality](#7-evaluation-and-search-quality)
8. [Personalization, A/B testing, and shadow traffic](#8-personalization-ab-testing-and-shadow-traffic)
9. [Migration, events, chaos, and adaptive behavior](#9-migration-events-chaos-and-adaptive-behavior)
10. [Language ID and MMR](#10-language-id-and-mmr)
11. [Feature flags](#11-feature-flags)
12. [Configuration recipes](#12-configuration-recipes)
13. [Drift between code and `.env.example`](#13-drift-between-code-and-envexample)
14. [Troubleshooting configuration](#14-troubleshooting-configuration)

---

## 1. How configuration works

### 1.1 Source of truth and precedence

Settings live in [`app/config.py`](../app/config.py) as Pydantic settings classes. The effective value is resolved in this order:

1. **Operating-system environment** (highest priority);
2. **`.env` file** in the repository/process working directory;
3. **Code default** in the Pydantic model.

`AppConfig` aggregates nested settings classes (`postgres`, `qdrant`, `redis`, `embedding`, `search`, `reconciler`, `observability`, `reranker`, `circuit_breaker`, `eval`, `pushdown`, `throttle`, `langid`, `personalization`, `ab_testing`, `tracing`, `migration`, `search_events`, `shadow_traffic`, `chaos`, `adaptive_k`, `incremental_facets`, `negative_cache`, `mmr`, `feature_flags`).

Each nested settings class reads environment variables directly using its own `env_prefix`:

| Settings class | Environment prefix | Example |
|---|---|---|
| `AppConfig` | none | `APP_NAME`, `API_PORT` |
| `PostgresConfig` | `POSTGRES_` | `POSTGRES_HOST` |
| `QdrantConfig` | `QDRANT_` | `QDRANT_URL` |
| `RedisConfig` | `REDIS_` | `REDIS_POOL_SIZE` |
| `EmbeddingConfig` | `EMBEDDING_` | `EMBEDDING_BATCH_SIZE` |
| `SearchConfig` | `SEARCH_` | `SEARCH_RRF_K` |
| `ReconcilerConfig` | `RECONCILER_` | `RECONCILER_POLL_INTERVAL_SECONDS` |
| `ObservabilityConfig` | none | `METRICS_PATH`, `LOG_LEVEL` |
| `RerankerConfig` | `RERANKER_` | `RERANKER_TIMEOUT_MS` |
| `CircuitBreakerConfig` | `CIRCUIT_BREAKER_` | `CIRCUIT_BREAKER_COOLDOWN_SECONDS` |
| `EvalConfig` | `EVAL_` | `EVAL_RECALL_REGRESSION_THRESHOLD` |
| `PushdownConfig` | `PUSHDOWN_` | `PUSHDOWN_SELECTIVITY_THRESHOLD` |
| `ThrottleConfig` | `THROTTLE_` | `THROTTLE_PENDING_WARN_THRESHOLD` |
| `LangIdConfig` | `LANGID_` | `LANGID_FALLBACK_LANGUAGE` |
| `PersonalizationConfig` | `PERSONALIZATION_` | `PERSONALIZATION_PROFILE_WEIGHT` |
| `ABTestingConfig` | `AB_TESTING_` | `AB_TESTING_STICKY_HASH_BUCKETS` |
| `TracingConfig` | `TRACING_` | `TRACING_OTEL_ENDPOINT` |
| `MigrationConfig` | `MIGRATION_` | `MIGRATION_COLLECTION_SUFFIX` |
| `SearchEventsConfig` | `SEARCH_EVENTS_` | `SEARCH_EVENTS_RETENTION_DAYS` |
| `ShadowTrafficConfig` | `SHADOW_` | `SHADOW_SAMPLE_RATE` |
| `ChaosConfig` | `CHAOS_` | `CHAOS_QDRANT_KILL_SECONDS` |
| `AdaptiveKConfig` | `ADAPTIVE_K_` | `ADAPTIVE_K_K_SMALL` |
| `IncrementalFacetsConfig` | `INCREMENTAL_FACETS_` | `INCREMENTAL_FACETS_CACHE_TTL_SECONDS` |
| `NegativeCacheConfig` | `NEGATIVE_CACHE_` | `NEGATIVE_CACHE_NULL_TTL_SECONDS` |
| `MMRConfig` | `MMR_` | `MMR_DEFAULT_LAMBDA` |
| `FeatureFlags` | none | `VECTOR_SEARCH_ENABLED` |

Do **not** use double-underscore nested names such as `POSTGRES__HOST`; the nested models read their prefixed names directly.

### 1.2 When changes take effect

`get_settings()` is cached with `@lru_cache`. Settings are loaded when the process imports/configures the app and are reused for the life of that process. After editing `.env` or environment variables:

- restart the API process (`uvicorn` or the `api` container);
- restart `reconciler`, `digest`, and any one-shot jobs that should see the new values;
- remember that different Compose services have independent environments.

### 1.3 Secrets and production safety

- Never commit a real `.env` file or production credentials.
- Replace every default credential before exposing the stack: PostgreSQL, Grafana, MinIO/S3 keys, Qdrant API key (if used).
- `.env.example` contains development-only placeholders such as `postgres`, `admin`, and `minioadmin`.
- Values in tables below are code defaults, which are not necessarily safe production values.

---

## 2. Parsing rules and syntax

| Type | Syntax | Example |
|---|---|---|
| Boolean | Pydantic boolean parsing: `true` / `false` (case-insensitive) | `DEBUG=false` |
| Integer | plain digits | `SEARCH_K_LEXICAL=50` |
| Float | decimal point | `MMR_DEFAULT_LAMBDA=0.7` |
| String | unquoted or quoted | `APP_NAME=OriaHS` |
| Optional string | omit or empty for “not set” | `QDRANT_API_KEY=` |
| JSON list | JSON array syntax | `SHADOW_STRATEGIES=["weighted+rerank"]` |
| Cron / spaced string | quote when the value contains spaces | `EVAL_CRON="0 2 * * *"` |
| Path | relative to process working directory or absolute | `EVAL_DATASET_PATH=eval/datasets/baseline_v1.jsonl` |

Notes:

- Empty optional strings are generally treated as falsey by the consuming code. For example, `QDRANT_API_KEY=` is ignored by the Qdrant client because the client adds an API key only when the value is truthy.
- Lists must use JSON syntax; comma-separated lists are not parsed as Python lists.
- `.env` parsing strips quotes around quoted values. Quote cron expressions for clarity when using tools that split unquoted values.
- Boolean thresholds and ranges are validated by Pydantic; invalid values fail at startup rather than silently applying.

---

## 3. Application and infrastructure

### 3.1 Application core (`AppConfig`, `ObservabilityConfig`)

| Variable | Default | Type / constraints | Purpose | Example |
|---|---|---|---|---|
| `APP_NAME` | `OriaHS` | string | FastAPI title / application name | `APP_NAME=OriaHS` |
| `ENVIRONMENT` | `dev` | string | Deployment environment label | `ENVIRONMENT=production` |
| `DEBUG` | `true` | bool | FastAPI debug mode and SQL echo in the engine factory | `DEBUG=false` |
| `LOG_LEVEL` | `INFO` | string | Log level used by structlog/stdlib setup; read by both app and observability settings | `LOG_LEVEL=INFO` |
| `API_PORT` | `8000` | int | Host/API port exposed by Compose; also present in app settings | `API_PORT=8000` |
| `METRICS_PATH` | `/metrics` | string | Prometheus exposition endpoint and excluded path for instrumentation | `METRICS_PATH=/metrics` |
| `OTEL_ENDPOINT` | `http://otel-collector:4317` | string | Defined by `ObservabilityConfig`; tracing setup uses `TRACING_OTEL_ENDPOINT` instead | `OTEL_ENDPOINT=http://otel-collector:4317` |

### 3.2 Compose and infrastructure-only variables

These are consumed by `docker-compose.yml` or scripts, not by the Pydantic application settings unless also listed above.

| Variable | Default | Type | Purpose | Example |
|---|---|---|---|---|
| `POSTGRES_PORT` | `5432` in code; `5433` in `.env.example` | int | Host port mapped to PostgreSQL `5432`; local app processes also connect to this host port | `POSTGRES_PORT=5433` |
| `QDRANT_PORT` | `6333` | int | Host port mapped to Qdrant HTTP `6333` | `QDRANT_PORT=6333` |
| `QDRANT_GRPC_PORT` | `6334` | int | Host port mapped to Qdrant gRPC `6334` | `QDRANT_GRPC_PORT=6334` |
| `REDIS_PORT` | `6379` | int | Host port mapped to Redis; also read by `RedisConfig` | `REDIS_PORT=6379` |
| `API_WORKERS` | `1` | int | Number of Uvicorn worker processes in the Compose `api` service | `API_WORKERS=2` |
| `PROMETHEUS_PORT` | `9090` | int | Host port for Prometheus | `PROMETHEUS_PORT=9090` |
| `PROMETHEUS_RETENTION_TIME` | `7d` | Prometheus duration | TSDB retention period passed to Prometheus | `PROMETHEUS_RETENTION_TIME=14d` |
| `GRAFANA_PORT` | `3000` | int | Host port for Grafana | `GRAFANA_PORT=3000` |
| `GRAFANA_PASSWORD` | `admin` | string | Grafana admin password injected into the container; change in real deployments | `GRAFANA_PASSWORD=change-me` |
| `APP_IMAGE` | `oriahs:dev` | string | Shared application image tag for API, workers, and one-shot jobs | `APP_IMAGE=oriahs:2026.12` |
| `SEED_FILLER_DOCS` | `200` | int | Number of synthetic filler documents added by the eval seeding tool | `SEED_FILLER_DOCS=500` |
| `HF_HOME` | `.cache/huggingface` in `.env.example`; Compose overrides to `/cache/huggingface` | path | Hugging Face model cache location for locally downloaded models | `HF_HOME=.cache/huggingface` |

### 3.3 Compose environment overrides

When a service is launched through Compose, `x-app-base` injects network-internal hostnames and fixed container ports regardless of the host-side `.env` values:

```yaml
POSTGRES_HOST: postgres
POSTGRES_PORT: "5432"
REDIS_HOST: redis
REDIS_PORT: "6379"
QDRANT_URL: http://qdrant:6333
QDRANT_GRPC_URL: grpc://qdrant:6334
HF_HOME: /cache/huggingface
```

The host-side `POSTGRES_PORT` (`5433` by default), `QDRANT_PORT`, and `REDIS_PORT` are for clients running on the host (including a locally started `uvicorn`). This avoids conflicts with a locally installed PostgreSQL.

### 3.4 Tracing (`TracingConfig`)

| Variable | Default | Type | Purpose | Example |
|---|---|---|---|---|
| `TRACING_OTEL_ENDPOINT` | `http://otel-collector:4317` | URL | OTLP gRPC endpoint used by the OpenTelemetry span exporter | `TRACING_OTEL_ENDPOINT=http://otel-collector:4317` |
| `TRACING_SERVICE_NAME` | `oriahs` | string | `service.name` resource attribute and exporter job label | `TRACING_SERVICE_NAME=oriahs` |
| `TRACING_EXPORT_INTERVAL_MS` | `5000` | int | Passed as the batch span processor export timeout (milliseconds) in the current tracing setup | `TRACING_EXPORT_INTERVAL_MS=5000` |
| `TRACING_SAMPLE_RATE` | `1.0` | float (sampling ratio) | Ratio-based sampler rate for new traces | `TRACING_SAMPLE_RATE=0.2` |

Tracing is additionally gated by the feature flag `TRACING_ENABLED`. The exporter uses an insecure gRPC connection to `TRACING_OTEL_ENDPOINT`, so use a reachable collector address for local and production deployments. `OTEL_ENDPOINT` from `ObservabilityConfig` is a separate legacy setting and is not the endpoint used by the tracing setup.

---

## 4. Databases and cache

### 4.1 PostgreSQL (`PostgresConfig`)

| Variable | Default | Type | Purpose | Example |
|---|---|---|---|---|
| `POSTGRES_USER` | `postgres` | string | PostgreSQL user | `POSTGRES_USER=oriahs` |
| `POSTGRES_PASSWORD` | `postgres` | string | PostgreSQL password | `POSTGRES_PASSWORD=change-me` |
| `POSTGRES_HOST` | `localhost` | string | PostgreSQL host; Compose overrides to `postgres` | `POSTGRES_HOST=localhost` |
| `POSTGRES_PORT` | `5432` | int | PostgreSQL port; `.env.example` uses `5433` on the host | `POSTGRES_PORT=5433` |
| `POSTGRES_DB` | `orlahs` | string | Database name | `POSTGRES_DB=orlahs` |

The async SQLAlchemy DSN is constructed by the application:

```text
postgresql+asyncpg://<POSTGRES_USER>:<POSTGRES_PASSWORD>@<POSTGRES_HOST>:<POSTGRES_PORT>/<POSTGRES_DB>
```

`DATABASE_URL` is shown commented in `.env.example` and is **not** read by the current settings model; configure the individual parts instead.

### 4.2 Qdrant (`QdrantConfig`)

| Variable | Default | Type | Purpose | Example |
|---|---|---|---|---|
| `QDRANT_URL` | `http://localhost:6333` | URL | Qdrant HTTP endpoint used by async/sync clients | `QDRANT_URL=http://qdrant:6333` |
| `QDRANT_GRPC_URL` | `grpc://localhost:6334` | URL | Qdrant gRPC URL configured for deployments/tools | `QDRANT_GRPC_URL=grpc://qdrant:6334` |
| `QDRANT_API_KEY` | `None` (empty in `.env.example`) | optional string | API key for secured Qdrant deployments; omitted from the client when empty | `QDRANT_API_KEY=change-me` |
| `QDRANT_COLLECTION` | `documents` | string | Collection used by the application | `QDRANT_COLLECTION=documents` |
| `QDRANT_REPLICATION_FACTOR` | `1` | int | Replication factor override; `qdrant_collections.yaml` declares `2`, while the dev stack and `.env.example` use `1` | `QDRANT_REPLICATION_FACTOR=1` |

Important:

- `scripts/init_qdrant.py` reads `QDRANT_REPLICATION_FACTOR` directly from the process environment to override the YAML value. For a single-node development setup, use `1`; set it to the intended cluster replication factor in production.
- The collection vector size is fixed at `1024` by `qdrant_collections.yaml`; embedding configuration must produce 1024-dimensional vectors unless the collection and migration strategy are changed together.

### 4.3 Redis (`RedisConfig`)

| Variable | Default | Type / constraints | Purpose | Example |
|---|---|---|---|---|
| `REDIS_HOST` | `localhost` | string | Redis host; Compose overrides to `redis` | `REDIS_HOST=localhost` |
| `REDIS_PORT` | `6379` | int | Redis port | `REDIS_PORT=6379` |
| `REDIS_DB` | `0` | int | Redis database index | `REDIS_DB=0` |
| `REDIS_POOL_SIZE` | `10` | int | Maximum connections in the async connection pool | `REDIS_POOL_SIZE=20` |

Redis stores content/query embedding caches and negative-cache entries, throttling pending-count cache, adaptive-K stats cache, and best-effort stream notifications (`embeddings.queue`). Losing Redis degrades performance and caching; it does not change the PostgreSQL source of truth.

---

## 5. Embeddings and search

### 5.1 Embeddings (`EmbeddingConfig`)

| Variable | Default | Type / constraints | Purpose | Example |
|---|---|---|---|---|
| `EMBEDDING_MODEL_NAME` | `bge-m3-v1` | string | Logical embedding model name stored with documents and used in cache keys | `EMBEDDING_MODEL_NAME=bge-m3-v1` |
| `EMBEDDING_HF_MODEL` | `BAAI/bge-m3` | string | Hugging Face / SentenceTransformers model identifier | `EMBEDDING_HF_MODEL=BAAI/bge-m3` |
| `EMBEDDING_EXPECTED_DIMENSION` | `None` (effective `1024`) | optional int | Expected embedding dimension; mismatch raises an error at load | `EMBEDDING_EXPECTED_DIMENSION=1024` |
| `EMBEDDING_BATCH_SIZE` | `32` | int, `>= 1` | Batch size for encoding | `EMBEDDING_BATCH_SIZE=64` |
| `EMBEDDING_MAX_LENGTH` | `512` | int, `>= 1` | Model max sequence length and query length guard | `EMBEDDING_MAX_LENGTH=512` |
| `EMBEDDING_CACHE_TTL_SECONDS` | `2592000` (30 days) | int, `>= 0` | Configured embedding cache TTL setting; current cache implementation uses module constants (30 days for content embeddings, 1 hour for query embeddings) | `EMBEDDING_CACHE_TTL_SECONDS=2592000` |
| `EMBEDDING_DEVICE` | `auto` | `auto` / `cuda` / `cpu` | Device selection for the embedding model; `auto` chooses CUDA when available | `EMBEDDING_DEVICE=cpu` |
| `EMBEDDING_HF_MODEL_V2` | `BAAI/bge-m3` | string | Reserved model identifier for v2 migration workflows | `EMBEDDING_HF_MODEL_V2=BAAI/bge-m3` |

Additional Hugging Face behavior is controlled by the external `HF_HOME` variable. In Compose, `HF_HOME=/cache/huggingface` points at a named volume so downloaded models persist across image rebuilds.

### 5.2 Search (`SearchConfig`)

| Variable | Default | Type | Purpose | Example |
|---|---|---|---|---|
| `SEARCH_K_LEXICAL` | `50` | int | Lexical candidate count `K` when adaptive K is disabled or unavailable | `SEARCH_K_LEXICAL=50` |
| `SEARCH_K_VECTOR` | `50` | int | Vector candidate count `K` when adaptive K is disabled or unavailable | `SEARCH_K_VECTOR=50` |
| `SEARCH_K_RERANK` | `50` | int | Maximum number of fusion candidates sent to reranking | `SEARCH_K_RERANK=50` |
| `SEARCH_K_FINAL` | `20` | int | Final result count setting; request `top_k` controls returned hits (default 20) | `SEARCH_K_FINAL=20` |
| `SEARCH_DEFAULT_FUSION` | `rrf` | string | Default fusion setting; API request default is `rrf` in `SearchRequest` | `SEARCH_DEFAULT_FUSION=rrf` |
| `SEARCH_RRF_K` | `60` | int | Constant `k` in RRF score `1 / (k + rank)` | `SEARCH_RRF_K=60` |
| `SEARCH_WEIGHTED_ALPHA` | `0.5` | float | Default lexical weight setting; API request `fusion_alpha` defaults to `0.5` | `SEARCH_WEIGHTED_ALPHA=0.5` |

Per-request controls such as `top_k`, `fusion`, `fusion_alpha`, `rerank`, `explain`, and `timeout_ms` are defined on `SearchRequest` in `app/api/schemas.py`. Some `SEARCH_*` defaults are configuration surface and are not currently read by the API request path; use request fields to change per-query behavior.

---

## 6. Reconciliation, reranking, and resilience

### 6.1 Reconciler (`ReconcilerConfig`)

| Variable | Default | Type | Purpose | Example |
|---|---|---|---|---|
| `RECONCILER_POLL_INTERVAL_SECONDS` | `30` | int | Delay between polls when the outbox has no work | `RECONCILER_POLL_INTERVAL_SECONDS=30` |
| `RECONCILER_BATCH_SIZE` | `500` | int | Maximum outbox rows claimed per poll | `RECONCILER_BATCH_SIZE=500` |
| `RECONCILER_MAX_ATTEMPTS` | `20` | int | Attempts before an outbox row becomes `dead` | `RECONCILER_MAX_ATTEMPTS=20` |
| `RECONCILER_BASE_BACKOFF_SECONDS` | `10` | int | Base delay for exponential retry backoff | `RECONCILER_BASE_BACKOFF_SECONDS=10` |
| `RECONCILER_MAX_BACKOFF_SECONDS` | `3600` | int | Maximum retry delay | `RECONCILER_MAX_BACKOFF_SECONDS=3600` |
| `RECONCILER_DIGEST_INTERVAL_MINUTES` | `60` | int | Dead-letter digest aggregation interval | `RECONCILER_DIGEST_INTERVAL_MINUTES=60` |
| `RECONCILER_PARALLELISM` | `10` | int | Maximum concurrent row-processing tasks in one batch | `RECONCILER_PARALLELISM=10` |

The reconciler uses `FOR UPDATE SKIP LOCKED` to claim work, so multiple worker instances can safely poll the same outbox.

### 6.2 Reranker (`RerankerConfig`)

| Variable | Default | Type / constraints | Purpose | Example |
|---|---|---|---|---|
| `RERANKER_MODEL_NAME` | `BAAI/bge-reranker-v2-m3` | string | Hugging Face cross-encoder model identifier | `RERANKER_MODEL_NAME=BAAI/bge-reranker-v2-m3` |
| `RERANKER_BATCH_SIZE` | `32` | int, `>= 1` | Inference batch size | `RERANKER_BATCH_SIZE=32` |
| `RERANKER_MAX_LENGTH` | `512` | int, `>= 1` | Configured maximum sequence length for reranker settings (reserved in the current service implementation) | `RERANKER_MAX_LENGTH=512` |
| `RERANKER_DEVICE` | `auto` | `auto` / `cuda` / `cpu` | Device selection for cross-encoder inference; `auto` chooses CUDA if available | `RERANKER_DEVICE=cpu` |
| `RERANKER_MOCK_MODE` | `false` | bool | Return deterministic mock scores without loading the real model | `RERANKER_MOCK_MODE=true` |
| `RERANKER_TIMEOUT_MS` | `500` | int, `>= 1` | Inference timeout; timeouts degrade to fusion-only | `RERANKER_TIMEOUT_MS=500` |
| `RERANKER_SPECULATIVE_TOP_N` | `10` | int, `>= 1` | Number of lexical results used to start speculative reranking | `RERANKER_SPECULATIVE_TOP_N=10` |
| `RERANKER_SPECULATIVE_ENABLED` | `true` | bool | Enables speculative reranking when requested and available | `RERANKER_SPECULATIVE_ENABLED=true` |
| `RERANKER_WARMUP` | `false` | bool | Eagerly load the reranker model during API startup | `RERANKER_WARMUP=true` |

### 6.3 Circuit breaker (`CircuitBreakerConfig`)

| Variable | Default | Type / constraints | Purpose | Example |
|---|---|---|---|---|
| `CIRCUIT_BREAKER_ERROR_RATE_THRESHOLD` | `0.05` | float, `0.0..1.0` | Error-rate threshold at which the breaker opens | `CIRCUIT_BREAKER_ERROR_RATE_THRESHOLD=0.05` |
| `CIRCUIT_BREAKER_LATENCY_P95_THRESHOLD_MS` | `500` | int, `>= 1` | p95 latency threshold at which the breaker opens | `CIRCUIT_BREAKER_LATENCY_P95_THRESHOLD_MS=500` |
| `CIRCUIT_BREAKER_WINDOW_SECONDS` | `60.0` | float, `> 0` | Rolling observation window | `CIRCUIT_BREAKER_WINDOW_SECONDS=60` |
| `CIRCUIT_BREAKER_COOLDOWN_SECONDS` | `60.0` | float, `>= 0` | Time the breaker stays open before a half-open probe | `CIRCUIT_BREAKER_COOLDOWN_SECONDS=60` |

The circuit breaker protects the read path from repeated reranker timeouts/errors. It is not a circuit breaker for Qdrant; vector failures use health checks and degraded mode.

### 6.4 Push-down filters (`PushdownConfig`)

| Variable | Default | Type / constraints | Purpose | Example |
|---|---|---|---|---|
| `PUSHDOWN_SELECTIVITY_THRESHOLD` | `0.1` | float, `0.0..1.0` | Filter selectivity ratio below which PostgreSQL-to-Qdrant push-down is considered | `PUSHDOWN_SELECTIVITY_THRESHOLD=0.1` |
| `PUSHDOWN_MAX_CANDIDATE_IDS` | `5000` | int, `>= 1` | Maximum matching IDs allowed for push-down; larger sets fall back to normal payload filters | `PUSHDOWN_MAX_CANDIDATE_IDS=5000` |

### 6.5 Throttling (`ThrottleConfig`)

| Variable | Default | Type / constraints | Purpose | Example |
|---|---|---|---|---|
| `THROTTLE_PENDING_WARN_THRESHOLD` | `50000` | int, `>= 1` | Pending outbox count above which new index requests return `202` / `throttled` | `THROTTLE_PENDING_WARN_THRESHOLD=50000` |
| `THROTTLE_PENDING_REINDEX_THRESHOLD` | `100000` | int, `>= 1` | Pending count above which a critical reindex warning and metric increment are emitted | `THROTTLE_PENDING_REINDEX_THRESHOLD=100000` |

Throttling gates on `THROTTLE_ENABLED` (default true). It signals backpressure; it does not discard writes.

---

## 7. Evaluation and search quality

### 7.1 Offline evaluation (`EvalConfig`)

| Variable | Default | Type / constraints | Purpose | Example |
|---|---|---|---|---|
| `EVAL_DATASET_PATH` | `eval/datasets/baseline_v1.jsonl` | path | JSONL query/relevance dataset | `EVAL_DATASET_PATH=eval/datasets/baseline_v1.jsonl` |
| `EVAL_BASELINES_DIR` | `eval/baselines/` | path | Directory for baseline artifacts | `EVAL_BASELINES_DIR=eval/baselines/` |
| `EVAL_RECALL_REGRESSION_THRESHOLD` | `0.02` | float, `>= 0.0` | Allowed Recall@10 regression before a regression is reported | `EVAL_RECALL_REGRESSION_THRESHOLD=0.02` |
| `EVAL_NDCG_REGRESSION_THRESHOLD` | `0.01` | float, `>= 0.0` | Allowed nDCG@10 regression before a regression is reported | `EVAL_NDCG_REGRESSION_THRESHOLD=0.01` |
| `EVAL_CRON` | `0 2 * * *` | cron string | Intended nightly schedule metadata; external scheduler/Compose nightly job runs the job | `EVAL_CRON="0 2 * * *"` |
| `EVAL_BLOCK_RELEASE` | `true` | bool | When true, the eval CLI exits non-zero if a regression is detected | `EVAL_BLOCK_RELEASE=true` |

The eval job evaluates `rrf`, `weighted`, and `weighted+rerank`, records Recall@10, nDCG@10, and MRR, and stores results with the git SHA.

### 7.2 Negative cache (`NegativeCacheConfig`)

| Variable | Default | Type | Purpose | Example |
|---|---|---|---|---|
| `NEGATIVE_CACHE_NULL_TTL_SECONDS` | `60` | int | TTL for negative embedding-cache entries (invalid/unembeddable queries) | `NEGATIVE_CACHE_NULL_TTL_SECONDS=60` |
| `NEGATIVE_CACHE_ENABLED` | `true` | bool | Enable negative cache behavior (also see feature flag `NEGATIVE_CACHE_ENABLED`) | `NEGATIVE_CACHE_ENABLED=true` |

The same variable name `NEGATIVE_CACHE_ENABLED` exists as a feature flag and as the negative-cache settings field. Both resolve from the same environment variable; keep a single consistent value.

### 7.3 Incremental facets (`IncrementalFacetsConfig`)

| Variable | Default | Type | Purpose | Example |
|---|---|---|---|---|
| `INCREMENTAL_FACETS_CACHE_TTL_SECONDS` | `600` | int | Configured TTL for incremental facet caching (feature is currently scaffolded/partially wired) | `INCREMENTAL_FACETS_CACHE_TTL_SECONDS=600` |
| `INCREMENTAL_FACETS_CACHE_KEY_PREFIX` | `facets` | string | Configured Redis key prefix for facet caching (reserved) | `INCREMENTAL_FACETS_CACHE_KEY_PREFIX=facets` |

---

## 8. Personalization, A/B testing, and shadow traffic

### 8.1 Personalization (`PersonalizationConfig`)

| Variable | Default | Type / constraints | Purpose | Example |
|---|---|---|---|---|
| `PERSONALIZATION_EMA_ALPHA_NEW` | `0.5` | float, `0.0..1.0` | EMA learning rate for users below the new-user click threshold | `PERSONALIZATION_EMA_ALPHA_NEW=0.5` |
| `PERSONALIZATION_EMA_ALPHA_ESTABLISHED` | `0.05` | float, `0.0..1.0` | EMA learning rate for established users | `PERSONALIZATION_EMA_ALPHA_ESTABLISHED=0.05` |
| `PERSONALIZATION_NEW_USER_CLICK_THRESHOLD` | `10` | int, `>= 1` | Click count at which a user switches from new to established alpha | `PERSONALIZATION_NEW_USER_CLICK_THRESHOLD=10` |
| `PERSONALIZATION_PROFILE_WEIGHT` | `0.3` | float, `0.0..1.0` | Weight of profile/document cosine similarity in personalized score | `PERSONALIZATION_PROFILE_WEIGHT=0.3` |
| `PERSONALIZATION_FUSED_WEIGHT` | `0.7` | float, `0.0..1.0` | Weight of fused search score in personalized score | `PERSONALIZATION_FUSED_WEIGHT=0.7` |
| `PERSONALIZATION_COLD_START_ENABLED` | `true` | bool | Cold-start policy setting (profile vector absence is also handled directly) | `PERSONALIZATION_COLD_START_ENABLED=true` |
| `PERSONALIZATION_PROFILE_DIMENSION` | `1024` | int | Expected profile vector dimension setting | `PERSONALIZATION_PROFILE_DIMENSION=1024` |
| `PERSONALIZATION_GDPR_DELETE_ENDPOINT_ENABLED` | `true` | bool | GDPR endpoint policy setting; routes are present in `users.py` | `PERSONALIZATION_GDPR_DELETE_ENDPOINT_ENABLED=true` |
| `PERSONALIZATION_SESSION_PROFILE_ALPHA` | `0.5` | float, `0.0..1.0` | EMA alpha for session-scoped context profiles | `PERSONALIZATION_SESSION_PROFILE_ALPHA=0.5` |
| `PERSONALIZATION_CONTEXT_PROFILE_ALPHA` | `0.1` | float, `0.0..1.0` | EMA alpha for time-of-day/device context profiles | `PERSONALIZATION_CONTEXT_PROFILE_ALPHA=0.1` |
| `PERSONALIZATION_SESSION_PROFILE_TTL_HOURS` | `24` | int, `>= 1` | Session profile expiration age | `PERSONALIZATION_SESSION_PROFILE_TTL_HOURS=24` |
| `PERSONALIZATION_CONTEXT_TIMEZONE` | `UTC` | IANA timezone name | Timezone used for contextual profile timestamps/time-of-day handling | `PERSONALIZATION_CONTEXT_TIMEZONE=UTC` |

See the [long-form guide](./README.md#81-personalization) for the current profile-update limitations and scoring flow.

### 8.2 A/B testing (`ABTestingConfig`)

| Variable | Default | Type / constraints | Purpose | Example |
|---|---|---|---|---|
| `AB_TESTING_STICKY_HASH_BUCKETS` | `1000` | int, `> 0` | Number of buckets in the sticky assignment hash | `AB_TESTING_STICKY_HASH_BUCKETS=1000` |
| `AB_TESTING_SEQUENTIAL_TESTING_ENABLED` | `true` | bool | Enables sequential/alpha-spending significance logic | `AB_TESTING_SEQUENTIAL_TESTING_ENABLED=true` |
| `AB_TESTING_SIGNIFICANCE_LEVEL` | `0.05` | float, `> 0` and `< 1` | Significance threshold for experiment comparisons | `AB_TESTING_SIGNIFICANCE_LEVEL=0.05` |
| `AB_TESTING_MIN_SAMPLES_PER_VARIANT` | `100` | int, `>= 1` | Minimum samples per variant before significance decisions | `AB_TESTING_MIN_SAMPLES_PER_VARIANT=100` |
| `AB_TESTING_MAX_PARALLEL_EXPERIMENTS` | `3` | int, `>= 1` | Maximum number of active experiments allowed | `AB_TESTING_MAX_PARALLEL_EXPERIMENTS=3` |

### 8.3 Shadow traffic (`ShadowTrafficConfig`)

| Variable | Default | Type / constraints | Purpose | Example |
|---|---|---|---|---|
| `SHADOW_ENABLED` | `false` | bool | Enables shadow traffic sampling (also requires feature flag `SHADOW_TRAFFIC_ENABLED`) | `SHADOW_ENABLED=true` |
| `SHADOW_STRATEGIES` | `[]` | JSON list of strings | Alternative strategy expressions, e.g. `weighted+rerank` | `SHADOW_STRATEGIES=["weighted+rerank"]` |
| `SHADOW_LOG_VARIANT` | `true` | bool | Configured option for logging shadow variants | `SHADOW_LOG_VARIANT=true` |
| `SHADOW_EXPERIMENT_ID` | `None` | optional string | Experiment identifier used for shadow sampling/logging | `SHADOW_EXPERIMENT_ID=shadow-01` |
| `SHADOW_SAMPLE_RATE` | `1.0` | float, `0.0..1.0` | Fraction of eligible requests sampled for shadow execution | `SHADOW_SAMPLE_RATE=0.1` |

Shadow traffic additionally requires a running shadow experiment and the feature flags `SHADOW_TRAFFIC_ENABLED` and `AB_TESTING_ENABLED` for shadow experiment management routes. See the [long-form guide](./README.md#83-shadow-traffic).

---

## 9. Migration, events, chaos, and adaptive behavior

### 9.1 Embedding migration (`MigrationConfig`)

| Variable | Default | Type | Purpose | Example |
|---|---|---|---|---|
| `MIGRATION_BACKFILL_BATCH_SIZE` | `1000` | int | Configured backfill batch size (CLI also accepts `--batch-size`) | `MIGRATION_BACKFILL_BATCH_SIZE=1000` |
| `MIGRATION_BACKFILL_SPEED_DOC_PER_HOUR` | `50000` | int | Intended backfill rate limit (reserved) | `MIGRATION_BACKFILL_SPEED_DOC_PER_HOUR=50000` |
| `MIGRATION_CANARY_PERCENTAGE` | `0.01` | float | Configured canary sample fraction (CLI also accepts `--percentage`) | `MIGRATION_CANARY_PERCENTAGE=0.01` |
| `MIGRATION_CANARY_MIN_SIMILARITY` | `0.6` | float | Minimum acceptable canary similarity | `MIGRATION_CANARY_MIN_SIMILARITY=0.6` |
| `MIGRATION_CANARY_MAX_SIMILARITY` | `0.95` | float | Maximum acceptable canary similarity | `MIGRATION_CANARY_MAX_SIMILARITY=0.95` |
| `MIGRATION_SNAPSHOT_RETENTION_DAYS` | `30` | int | Snapshot retention policy | `MIGRATION_SNAPSHOT_RETENTION_DAYS=30` |
| `MIGRATION_SNAPSHOT_S3_BUCKET` | `oriahs-qdrant-snapshots` | string | S3 bucket for migration snapshots | `MIGRATION_SNAPSHOT_S3_BUCKET=oriahs-qdrant-snapshots` |
| `MIGRATION_ROLLBACK_TIMEOUT_MINUTES` | `30` | int | Configured rollback timeout budget | `MIGRATION_ROLLBACK_TIMEOUT_MINUTES=30` |
| `MIGRATION_SNAPSHOT_S3_ENDPOINT_URL` | `http://minio:9000` | URL | S3-compatible endpoint for snapshots | `MIGRATION_SNAPSHOT_S3_ENDPOINT_URL=http://minio:9000` |
| `MIGRATION_SNAPSHOT_S3_ACCESS_KEY` | `minioadmin` | string | Snapshot S3 access key | `MIGRATION_SNAPSHOT_S3_ACCESS_KEY=change-me` |
| `MIGRATION_SNAPSHOT_S3_SECRET_KEY` | `minioadmin` | string | Snapshot S3 secret key | `MIGRATION_SNAPSHOT_S3_SECRET_KEY=change-me` |
| `MIGRATION_SEARCH_COLLECTION` | `None` | optional string | Collection override setting for migration search workflows | `MIGRATION_SEARCH_COLLECTION=documents_v2` |
| `MIGRATION_COLLECTION_SUFFIX` | `_v2` | string | Suffix appended to the base collection name for the new migration collection | `MIGRATION_COLLECTION_SUFFIX=_v2` |
| `MIGRATION_MAX_CANARY_DOCS` | `5000` | int | Hard cap on canary sample size | `MIGRATION_MAX_CANARY_DOCS=5000` |
| `MIGRATION_STABLE_DAYS` | `7` | int | Days a promoted migration must remain stable before old-collection cleanup | `MIGRATION_STABLE_DAYS=7` |

Migration operators should also inspect CLI defaults; for example `canary --percentage` and `backfill --batch-size` have their own argument defaults. The feature is gated by `MIGRATION_FRAMEWORK_ENABLED`.

### 9.2 Search events (`SearchEventsConfig`)

| Variable | Default | Type | Purpose | Example |
|---|---|---|---|---|
| `SEARCH_EVENTS_S3_ENDPOINT_URL` | `http://minio:9000` | URL | S3-compatible endpoint for event archives | `SEARCH_EVENTS_S3_ENDPOINT_URL=http://minio:9000` |
| `SEARCH_EVENTS_S3_BUCKET` | `oriahs-search-events-archive` | string | Bucket for Parquet search-event archives | `SEARCH_EVENTS_S3_BUCKET=oriahs-search-events-archive` |
| `SEARCH_EVENTS_S3_ACCESS_KEY` | `minioadmin` | string | S3 access key for archives | `SEARCH_EVENTS_S3_ACCESS_KEY=change-me` |
| `SEARCH_EVENTS_S3_SECRET_KEY` | `minioadmin` | string | S3 secret key for archives | `SEARCH_EVENTS_S3_SECRET_KEY=change-me` |
| `SEARCH_EVENTS_RETENTION_DAYS` | `90` | int | Event retention horizon | `SEARCH_EVENTS_RETENTION_DAYS=90` |
| `SEARCH_EVENTS_PARTITION_AHEAD_DAYS` | `7` | int | Number of future daily partitions to pre-create | `SEARCH_EVENTS_PARTITION_AHEAD_DAYS=7` |
| `SEARCH_EVENTS_MIGRATION_PARTITION_DAYS` | `30` | int | Partition migration window | `SEARCH_EVENTS_MIGRATION_PARTITION_DAYS=30` |
| `SEARCH_EVENTS_HASH_QUERY_TEXT` | `false` | bool | Hash query text in stored search events for privacy | `SEARCH_EVENTS_HASH_QUERY_TEXT=true` |
| `SEARCH_EVENTS_CLICK_STATEMENT_TIMEOUT_MS` | `100` | int | Statement timeout for click-event inserts | `SEARCH_EVENTS_CLICK_STATEMENT_TIMEOUT_MS=100` |

### 9.3 Chaos engineering (`ChaosConfig`)

| Variable | Default | Type | Purpose | Example |
|---|---|---|---|---|
| `CHAOS_SCHEDULE_CRON` | `0 6 * * 0` | cron string | Schedule metadata for weekly chaos runs | `CHAOS_SCHEDULE_CRON="0 6 * * 0"` |
| `CHAOS_ENVIRONMENT` | `staging` | string | Target environment label | `CHAOS_ENVIRONMENT=staging` |
| `CHAOS_QDRANT_KILL_SECONDS` | `60` | int | Duration for Qdrant kill experiment | `CHAOS_QDRANT_KILL_SECONDS=60` |
| `CHAOS_RERANKER_DELAY_MS` | `1000` | int | Artificial reranker delay | `CHAOS_RERANKER_DELAY_MS=1000` |
| `CHAOS_REDIS_FILL_PERCENTAGE` | `0.95` | float | Redis capacity fill target for pressure experiments | `CHAOS_REDIS_FILL_PERCENTAGE=0.95` |

### 9.4 Adaptive K (`AdaptiveKConfig`)

| Variable | Default | Type | Purpose | Example |
|---|---|---|---|---|
| `ADAPTIVE_K_SMALL_TENANT_DOC_THRESHOLD` | `10000` | int | Tenant document count below which the small-tenant base `K` applies | `ADAPTIVE_K_SMALL_TENANT_DOC_THRESHOLD=10000` |
| `ADAPTIVE_K_LARGE_TENANT_DOC_THRESHOLD` | `1000000` | int | Tenant document count above which the large-tenant base `K` applies | `ADAPTIVE_K_LARGE_TENANT_DOC_THRESHOLD=1000000` |
| `ADAPTIVE_K_SHORT_QUERY_LEN_THRESHOLD` | `5` | int | Character-length threshold for “short” queries | `ADAPTIVE_K_SHORT_QUERY_LEN_THRESHOLD=5` |
| `ADAPTIVE_K_LONG_QUERY_LEN_THRESHOLD` | `20` | int | Character-length threshold for “long” queries | `ADAPTIVE_K_LONG_QUERY_LEN_THRESHOLD=20` |
| `ADAPTIVE_K_K_SMALL` | `30` | int | Base `K` for small tenants | `ADAPTIVE_K_K_SMALL=30` |
| `ADAPTIVE_K_K_LARGE` | `100` | int | Base `K` for large tenants | `ADAPTIVE_K_K_LARGE=100` |
| `ADAPTIVE_K_LOAD_TIMEOUT_MS` | `100` | int | Budget for loading tenant stats; timeout falls back to static `K` | `ADAPTIVE_K_LOAD_TIMEOUT_MS=100` |

Adaptive K adjusts both channels from the base `K`: short queries add lexical and reduce vector candidates; long queries do the opposite. Both are clamped to `[10, 200]`.

> **Example-file mismatch:** `.env.example` contains `ADAPTIVE_K_SMALL=30` and `ADAPTIVE_K_LARGE=100`, but `AdaptiveKConfig` reads `ADAPTIVE_K_K_SMALL` and `ADAPTIVE_K_K_LARGE` (field names `k_small` and `k_large` under the `ADAPTIVE_K_` prefix). Use the `ADAPTIVE_K_K_*` names above to configure the library; the two shorter names in `.env.example` are currently ignored.

---

## 10. Language ID and MMR

### 10.1 Language identification (`LangIdConfig`)

| Variable | Default | Type / constraints | Purpose | Example |
|---|---|---|---|---|
| `LANGID_FASTTEXT_CONFIDENCE_THRESHOLD` | `0.7` | float, `0.0..1.0` | Minimum FastText confidence before falling back to tenant/default language | `LANGID_FASTTEXT_CONFIDENCE_THRESHOLD=0.7` |
| `LANGID_MODEL_PATH` | `None` (empty) | optional path | Path to FastText `lid.176.ftz`; if unset, the cache path is used | `LANGID_MODEL_PATH=/models/lid.176.ftz` |
| `LANGID_AUTO_DOWNLOAD` | `true` | bool | Allow automatic download of the FastText model when missing | `LANGID_AUTO_DOWNLOAD=false` |
| `LANGID_FALLBACK_LANGUAGE` | `en` | string | Language used when detection confidence is below threshold or detection fails | `LANGID_FALLBACK_LANGUAGE=en` |

If FastText fails to load or detect, the service tries `langdetect` and then the tenant default / configured fallback.

### 10.2 MMR diversification (`MMRConfig`)

| Variable | Default | Type / constraints | Purpose | Example |
|---|---|---|---|---|
| `MMR_DEFAULT_LAMBDA` | `0.7` | float, `0.0..1.0` | Default relevance weight for MMR (higher means more relevance, less diversity) | `MMR_DEFAULT_LAMBDA=0.7` |
| `MMR_ADAPTIVE_ENABLED` | `true` | bool | Adjust lambda downward when top-K diversity is low | `MMR_ADAPTIVE_ENABLED=true` |
| `MMR_DIVERSITY_THRESHOLD` | `0.3` | float, `0.0..1.0` | Diversity score below which adaptive lambda reduction starts | `MMR_DIVERSITY_THRESHOLD=0.3` |
| `MMR_LAMBDA_STEP` | `0.1` | float, `> 0` and `<= 1` | Amount subtracted from lambda during adaptive adjustment | `MMR_LAMBDA_STEP=0.1` |
| `MMR_MIN_LAMBDA` | `0.5` | float, `0.0..1.0` | Minimum lambda allowed by adaptive adjustment | `MMR_MIN_LAMBDA=0.5` |

A per-request `diversify_lambda` overrides `MMR_DEFAULT_LAMBDA`. MMR is gated by `DIVERSIFY_ENABLED` and requested with `"diversify": true`.

---

## 11. Feature flags

Feature flags are flat environment variables (empty prefix). They are global runtime kill switches read at process startup.

| Variable | Default | Purpose | Example |
|---|---|---|---|
| `VECTOR_SEARCH_ENABLED` | `true` | Disable/enable the vector channel; false yields lexical-only degraded search | `VECTOR_SEARCH_ENABLED=true` |
| `RERANK_ENABLED` | `true` | Disable/enable cross-encoder reranking globally | `RERANK_ENABLED=true` |
| `WEIGHTED_FUSION_ENABLED` | `true` | Enable weighted fusion; false falls back to RRF | `WEIGHTED_FUSION_ENABLED=true` |
| `PUSHDOWN_ENABLED` | `true` | Enable PostgreSQL-to-Qdrant push-down filter optimization | `PUSHDOWN_ENABLED=true` |
| `ADAPTIVE_K_ENABLED` | `true` | Enable tenant/query adaptive K selection | `ADAPTIVE_K_ENABLED=true` |
| `THROTTLE_ENABLED` | `true` | Enable outbox-backlog throttling and `202` responses | `THROTTLE_ENABLED=true` |
| `PERSONALIZATION_ENABLED` | `true` | Enable personalized scoring and click-driven profile updates | `PERSONALIZATION_ENABLED=true` |
| `AB_TESTING_ENABLED` | `true` | Enable A/B experiment routes and variant assignment | `AB_TESTING_ENABLED=true` |
| `DIVERSIFY_ENABLED` | `true` | Enable MMR diversification | `DIVERSIFY_ENABLED=true` |
| `CONTEXT_PERSONALIZATION_ENABLED` | `true` | Enable contextual profile selection and updates | `CONTEXT_PERSONALIZATION_ENABLED=true` |
| `TRACING_ENABLED` | `true` | Enable OpenTelemetry tracing setup | `TRACING_ENABLED=true` |
| `MIGRATION_FRAMEWORK_ENABLED` | `true` in code; `false` in `.env.example` | Migration-framework switch | `MIGRATION_FRAMEWORK_ENABLED=false` |
| `SHADOW_TRAFFIC_ENABLED` | `false` | Enable shadow traffic execution and shadow experiment routes | `SHADOW_TRAFFIC_ENABLED=false` |
| `INCREMENTAL_FACETS_ENABLED` | `true` | Incremental facets flag (feature currently scaffolded) | `INCREMENTAL_FACETS_ENABLED=true` |
| `NEGATIVE_CACHE_ENABLED` | `true` | Enable negative embedding cache | `NEGATIVE_CACHE_ENABLED=true` |
| `ASYMMETRIC_INDEXING_ENABLED` | `true` | Enable chunked document embedding and section weighting | `ASYMMETRIC_INDEXING_ENABLED=true` |
| `MIXED_LANGUAGE_ENABLED` | `true` | Enable mixed Latin/Cyrillic query handling and transliteration | `MIXED_LANGUAGE_ENABLED=true` |

`SHADOW_TRAFFIC_ENABLED` works together with `SHADOW_ENABLED`: both the feature flag and the shadow configuration (`SHADOW_EXPERIMENT_ID`, `SHADOW_STRATEGIES`) must be set for sampling to run.

---

## 12. Configuration recipes

### 12.1 Local development without GPU

```dotenv
ENVIRONMENT=dev
DEBUG=true
LOG_LEVEL=INFO
POSTGRES_PORT=5433
QDRANT_REPLICATION_FACTOR=1
EMBEDDING_DEVICE=cpu
RERANKER_MOCK_MODE=true
RERANKER_WARMUP=false
HF_HOME=.cache/huggingface
```

This recipe avoids requiring CUDA or downloading the reranker for basic development.

### 12.2 Production-like single host

```dotenv
ENVIRONMENT=production
DEBUG=false
LOG_LEVEL=INFO
POSTGRES_USER=oriahs
POSTGRES_PASSWORD=change-me
POSTGRES_DB=orlahs
POSTGRES_PORT=5432
QDRANT_URL=http://qdrant:6333
QDRANT_REPLICATION_FACTOR=1
REDIS_HOST=redis
REDIS_DB=0
EMBEDDING_DEVICE=auto
RERANKER_DEVICE=auto
RERANKER_MOCK_MODE=false
RERANKER_WARMUP=false
TRACING_ENABLED=true
TRACING_OTEL_ENDPOINT=http://otel-collector:4317
```

Redis authentication is not parameterized by the current settings model; deploy Redis on a protected network or extend the client configuration if your environment requires AUTH/TLS.

### 12.3 Lexical-only degraded mode

```dotenv
VECTOR_SEARCH_ENABLED=false
PERSONALIZATION_ENABLED=false
DIVERSIFY_ENABLED=false
```

Search still returns results from PostgreSQL; responses report `degraded: true`. Writes and outbox synchronization continue normally.

### 12.4 Rerank mock / CI mode

```dotenv
RERANK_ENABLED=true
RERANKER_MOCK_MODE=true
RERANKER_WARMUP=false
RERANKER_SPECULATIVE_ENABLED=true
LANGID_AUTO_DOWNLOAD=false
LANGID_MODEL_PATH=/models/lid.176.ftz
```

Use only if language detection can fall back gracefully without a local model; embeddings may still need a locally provisioned model for vector paths.

### 12.5 A/B and shadow traffic

```dotenv
AB_TESTING_ENABLED=true
AB_TESTING_MAX_PARALLEL_EXPERIMENTS=3
SHADOW_TRAFFIC_ENABLED=true
SHADOW_ENABLED=true
SHADOW_EXPERIMENT_ID=shadow-01
SHADOW_STRATEGIES=["weighted+rerank"]
SHADOW_SAMPLE_RATE=0.1
SHADOW_LOG_VARIANT=true
```

Shadow execution also depends on the shadow experiment existing and on a valid strategy list.

### 12.6 Nightly evaluation

```dotenv
EVAL_DATASET_PATH=eval/datasets/baseline_v1.jsonl
EVAL_BASELINES_DIR=eval/baselines/
EVAL_RECALL_REGRESSION_THRESHOLD=0.02
EVAL_NDCG_REGRESSION_THRESHOLD=0.01
EVAL_BLOCK_RELEASE=true
EVAL_CRON="0 2 * * *"
```

### 12.7 Migration tooling

```dotenv
MIGRATION_FRAMEWORK_ENABLED=true
MIGRATION_COLLECTION_SUFFIX=_v2
MIGRATION_MAX_CANARY_DOCS=5000
MIGRATION_CANARY_MIN_SIMILARITY=0.6
MIGRATION_CANARY_MAX_SIMILARITY=0.95
MIGRATION_STABLE_DAYS=7
MIGRATION_SNAPSHOT_S3_ENDPOINT_URL=http://minio:9000
MIGRATION_SNAPSHOT_S3_BUCKET=oriahs-qdrant-snapshots
MIGRATION_SNAPSHOT_S3_ACCESS_KEY=change-me
MIGRATION_SNAPSHOT_S3_SECRET_KEY=change-me
```

### 12.8 Observability

```dotenv
TRACING_ENABLED=true
TRACING_OTEL_ENDPOINT=http://otel-collector:4317
TRACING_SERVICE_NAME=oriahs
TRACING_EXPORT_INTERVAL_MS=5000
TRACING_SAMPLE_RATE=0.2
METRICS_PATH=/metrics
LOG_LEVEL=INFO
```

`TRACING_EXPORT_INTERVAL_MS` is passed as the batch span processor export timeout in the current implementation. For local bare-metal runs, use a reachable collector endpoint instead of the Compose service name.

### 12.9 S3 archival settings

```dotenv
SEARCH_EVENTS_S3_ENDPOINT_URL=http://minio:9000
SEARCH_EVENTS_S3_BUCKET=oriahs-search-events-archive
SEARCH_EVENTS_S3_ACCESS_KEY=change-me
SEARCH_EVENTS_S3_SECRET_KEY=change-me
SEARCH_EVENTS_RETENTION_DAYS=90
SEARCH_EVENTS_PARTITION_AHEAD_DAYS=7
SEARCH_EVENTS_HASH_QUERY_TEXT=false
```

---

## 13. Drift between code and `.env.example`

The following differences are intentional to document because they can surprise operators:

1. **Settings present in `app/config.py` but absent from `.env.example`:**
   - `EMBEDDING_HF_MODEL`
   - `EMBEDDING_EXPECTED_DIMENSION`
   - `EMBEDDING_HF_MODEL_V2`
   - `RECONCILER_PARALLELISM`
   - `OTEL_ENDPOINT` (observability setting; tracing uses `TRACING_OTEL_ENDPOINT`)
   - `EVAL_BLOCK_RELEASE`
   - `MIXED_LANGUAGE_ENABLED`
2. **Different default:**
   - `MIGRATION_FRAMEWORK_ENABLED`: code default is `true`; `.env.example` sets `false`.
3. **Code uses constants where a setting might be expected:**
   - content and query embedding cache TTLs are implemented as module constants (30 days and 1 hour); `EMBEDDING_CACHE_TTL_SECONDS` is present in settings but is not currently consulted by the cache implementation.
   - `SEARCH_K_FINAL`, `SEARCH_DEFAULT_FUSION`, and `SEARCH_WEIGHTED_ALPHA` are present in settings, while the HTTP API defaults are defined on `SearchRequest`.
4. **Example variables not read by the current settings model:**
   - `ADAPTIVE_K_SMALL` and `ADAPTIVE_K_LARGE` appear in `.env.example`, but the model fields are `ADAPTIVE_K_K_SMALL` and `ADAPTIVE_K_K_LARGE`; the shorter names currently have no effect.
5. **Reserved / partially wired settings:**
   - `RERANKER_MAX_LENGTH`, `EMBEDDING_HF_MODEL_V2`, incremental-facets cache settings, and several migration/chaos scheduling settings are configuration surface for current or planned workflows; not every field is read on every runtime path. When tuning behavior, prefer the settings explicitly referenced by the long-form guide and the active code path.
6. **Compose-only variables:**
   - `QDRANT_PORT`, `QDRANT_GRPC_PORT`, `API_WORKERS`, `PROMETHEUS_PORT`, `PROMETHEUS_RETENTION_TIME`, `GRAFANA_PORT`, `GRAFANA_PASSWORD`, `APP_IMAGE`, and `SEED_FILLER_DOCS` are consumed by Compose/scripts, not by `app/config.py`.
7. **Shared names:**
   - `POSTGRES_PORT` and `REDIS_PORT` are used both as host-side mappings in Compose and as application connection ports for local/container processes.
   - `LOG_LEVEL` is read by the root and observability settings.
   - `NEGATIVE_CACHE_ENABLED` exists both as a feature flag and as the negative-cache settings field.

`ENV.md` includes the union of both surfaces so operators can see the complete environment contract in one place.

---

## 14. Troubleshooting configuration

| Symptom | Likely cause | Fix |
|---|---|---|
| App cannot connect to PostgreSQL | `POSTGRES_HOST`/`POSTGRES_PORT` still point at host defaults inside container, or port conflict | Inside Compose, host is `postgres:5432` (injected automatically); locally use `localhost:<host-mapped POSTGRES_PORT>` |
| Qdrant collection missing | `init_qdrant.py` not run, or collection initialization failed | Run `docker compose run --rm init-qdrant`; verify `QDRANT_URL` and `QDRANT_REPLICATION_FACTOR` |
| Model dimension mismatch | `EMBEDDING_HF_MODEL` produces non-1024 vectors or `EMBEDDING_EXPECTED_DIMENSION` is wrong | Use a 1024-dim model or align the collection/migration plan; verify the expected dimension setting |
| First request is slow | embedding/reranker models lazy-load on first use or download | Warm up reranker with `RERANKER_WARMUP=true`; pre-populate `HF_HOME`; provision models in the image/cache |
| Configuration change has no effect | process restarted? settings cached? | Restart API, reconciler, digest, and affected one-shot jobs |
| Vector search disabled unexpectedly | `VECTOR_SEARCH_ENABLED=false` or Qdrant health check failed | Check flag and `/health/ready` Qdrant result; verify `QDRANT_URL` and collection |
| Reranking silently absent | `RERANK_ENABLED=false`, mock mode, breaker open, or model load failure | Inspect startup logs, `explain` debug, breaker metrics; check `RERANKER_*` and `CIRCUIT_BREAKER_*` |
| `SHADOW_STRATEGIES` ignored | value is not valid JSON or empty list | Use JSON array syntax, e.g. `["weighted+rerank"]`; quote correctly in shell/Compose |
| Cron string rejected or split | unquoted spaces in `.env` | Quote the value: `EVAL_CRON="0 2 * * *"` |
| Readiness fails at startup | DB not migrated, Qdrant collection missing, Redis unreachable, or outbox backlog too large | Run migrate/init scripts in order; inspect `/health/ready` details |
| Index requests return `202` | outbox pending count above warning threshold | Expected backpressure; scale reconciler or investigate slow Qdrant/embedding operations; inspect outbox metrics |
| Compose app sees wrong host ports | `.env` is for host clients; Compose injects service DNS names and fixed container ports | Use `.env` host mappings for local tools; use service names inside Compose |

---

## Quick navigation

- [Long-form guide](./README.md)
- [Short README](../README.md)
- [Architecture specification](./ARCHITECT.md)
- [Schema drift contract](../docs/schema_drift.md)
- [Configuration source](../app/config.py)
- [Example environment file](../.env.example)
