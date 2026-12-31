# 🔍 OriaHS

### Next-generation hybrid search — PostgreSQL + Qdrant

**Lexical + vector channels, transactional outbox, cross-encoder rerank, OTel tracing, A/B framework, and nightly offline eval — Production Stage hardening in progress (see [PS-19 / PS-20](./analitics/PROD-STAGE-PROMPTS.md)).**

[![CI](https://github.com/Reider85/OriaHS/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Reider85/OriaHS/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/Reider85/OriaHS?label=release)](https://github.com/Reider85/OriaHS/releases)
[![License: Apache 2.0](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](./LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11+-3776AB.svg?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-async-009688.svg?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![PostgreSQL 16](https://img.shields.io/badge/PostgreSQL-16-336791.svg?logo=postgresql&logoColor=white)](https://www.postgresql.org/)
[![Qdrant 1.x](https://img.shields.io/badge/Qdrant-1.x-DC382D.svg?logo=qdrant&logoColor=white)](https://qdrant.tech/)
[![Redis 7](https://img.shields.io/badge/Redis-7-DC382D.svg?logo=redis&logoColor=white)](https://redis.io/)
[![uv](https://img.shields.io/badge/uv-package%20manager-DE5FE9.svg?logo=uv&logoColor=white)](https://docs.astral.sh/uv/)
[![OpenTelemetry](https://img.shields.io/badge/OpenTelemetry-distributed%20tracing-000000.svg?logo=opentelemetry&logoColor=white)](https://opentelemetry.io/)
[![Status: Production Stage hardening in progress](https://img.shields.io/badge/status-production%20stage%20hardening%20in%20progress-orange.svg)](#-development-phases)

[Features](#-features) · [Architecture](#-architecture) · [Quick Start](#-quick-start) · [Installers](#6-one-file-installers-ps-15) · [GHCR](#5-run-from-ghcr-ps-14) · [Phases](#-development-phases) · [API](#-api-contracts) · [Observability](#-observability) · [Security](./SECURITY.md) · [Testing](#-testing-and-quality) · [Changelog](./CHANGELOG.md) · [Contributing](./CONTRIBUTING.md)

> **Full guide:** [analitics/README.md](./analitics/README.md)

![OriaHS demo](./assets/demo.gif)

---

## 📖 About

**OriaHS** is a hybrid search backend that combines two orthogonal ranking channels:

- 🔤 **Lexical channel** — PostgreSQL 16 + `pg_trgm` + `tsvector` (BM25-style + trigrams, exact matches, rare terms).
- 🧠 **Vector channel** — Qdrant 1.x + `bge-m3` (1024-dim, multilingual, kNN over dense vectors, semantic similarity).
- 🔀 **Fusion layer** — RRF, weighted fusion, cross-encoder rerank (`bge-reranker-v2-m3`), MMR diversification.
- 🛡 **Safety nets** — transactional outbox + reconciler, circuit breaker, degraded mode, adaptive throttle, chaos scenarios (staging/non-prod only; see caveats below).
- 📊 **Data-driven quality** — nightly offline eval with regression gate, A/B framework with sticky distribution, shadow traffic.
- 🔭 **Full observability** — Prometheus + Grafana (8 dashboards) + OpenTelemetry → Tempo + Loki (trace↔log correlation).

Channels are synchronized through **dual-write with outbox reconciliation**: Postgres is the source of truth, Qdrant is populated by a background reconciler worker with exponential backoff and a `dead` state for unrecoverable errors. SLO lag — ≤ 5 seconds.

> 📐 The architecture is built on **TRIZ principles** (Altshuller's 40 inventive principles): 38 TRIZ-gates are distributed across 4 maturity phases and embedded into the code from day one, not "later". See [`analitics/ARCHITECT.md`](./analitics/ARCHITECT.md) and [`analitics/ROADMAP.md`](./analitics/ROADMAP.md) for details.

---

## ✨ Features

### 🔤 Lexical channel (PostgreSQL 16)
- `tsvector` GENERATED column with GIN index for full-text search.
- `pg_trgm` trigrams for fuzzy matching and typo tolerance.
- Partial index `WHERE deleted_at IS NULL` — saves space and speeds up scans.
- JSONB indexes on `attributes` (`jsonb_path_ops`) and `tags` (GIN array).

### 🧠 Vector channel (Qdrant 1.x)
- Collection `documents`: 1024-dim Cosine, `shard_number=4`, `replication_factor=2`, `write_consistency=majority`.
- HNSW: `m=16`, `ef_construct=200`, `full_scan_threshold=10000`.
- Scalar int8 quantization, `quantile=0.99`, `always_ram=true`.
- Payload indexes on `tenant_id`, `language`, `tags`, `attributes.category`, `attributes.price`, `model_name`+`model_rev`, `created_at`.

### 🔀 Fusion & Rerank
- **RRF** (Reciprocal Rank Fusion, k=60) — default.
- **Weighted fusion** — `α·BM25 + (1-α)·cosine`, min-max normalization, α=0.5.
- **Cross-encoder rerank** — `bge-reranker-v2-m3` on top-50, p99 ≤ 350 ms.
- **Speculative rerank** — cross-encoder runs in parallel with the Qdrant query on lex top-10, saving ~80 ms on p99.
- **MMR diversification** — anti-bubble, λ=0.7, adaptive λ on `diversity_score` drop.

### 🛡 Safety nets
- **Transactional outbox** + 30-second reconciler with `SKIP LOCKED`, exponential backoff, `dead` state.
- **Digest worker** — hourly aggregation of `dead` records by `(tenant_id, model_name, error_type)`.
- **Circuit breaker** for reranker (rolling window 60s, half-open reopen).
- **Degraded mode** — automatic fallback to lex-only on Qdrant failure + `partial_result()` on `DeadlineExceeded`.
- **Adaptive throttle** — `202 Accepted` when `pending_count > 50k`, full reindex when `> 100k`.
- **Push-down filters** — highly selective filters go to Postgres, Qdrant receives a pre-filtered candidate list (3–5× speedup).

### 📊 Data-driven quality
- **Nightly offline eval** — Recall@10, nDCG@10, MRR; regression gate (Recall ↓2%, nDCG ↓1%).
- **A/B framework** — sticky by `user_id` (consistent hashing), sequential testing.
- **Shadow traffic** — parallel computation of new strategy with logging into `search_events.variant`.
- **Personalization** — `profile_vector` (EMA on click using real document embeddings, PS-04/PS-05), contextual profiles (device/time/session); background profile-update worker is code-complete, Docker E2E is verified in nightly CI (PS-20 gate pending).
- **Adaptive K** — `K_lexical`/`K_vector` adapt to `tenant_search_stats` (`doc_count`, `avg_query_len`).

### 🔭 Observability
- Prometheus metrics (`/metrics`): latency, throughput, lag, cache hit rate, circuit breaker state, eval metrics, throttle.
- Grafana: 4 MVP dashboards + 4 Critical dashboards (8 total).
- OpenTelemetry SDK → Tempo; trace↔log correlation by `trace_id`.
- Structured JSON logs with `request_id`, `tenant_id`, `trace_id`.

### 🧪 Engineering quality
- **async SQLAlchemy 2.x** (asyncpg), no sync engine.
- **Alembic** migrations (idempotent, with `downgrade`).
- **Schema drift contract tests** — `QdrantPayload` ↔ `documents` Postgres, CI gate.
- **Chaos engineering weekly** — kill Qdrant / delay reranker / fill Redis, postcondition checks in nightly CI (non-prod only, PS-08; requires Docker, not validated locally).
- **Migration framework** — blue-green collections, 1% canary reindex, snapshot-on-reindex, rollback.

---

## 🏗 Architecture

```mermaid
flowchart LR
    Client([Client])
    subgraph API[API Layer - FastAPI]
        Search[Search Orchestrator]
        Index[Index API]
    end
    subgraph Stores[Storage]
        PG[(PostgreSQL 16<br/>pg_trgm + pgvector)]
        QD[(Qdrant 1.x<br/>bge-m3 1024-dim)]
        Redis[(Redis 7<br/>embeddings + facets cache)]
    end
    subgraph Workers[Background]
        Emb[Embedding Worker]
        RR[Reranker Service<br/>bge-reranker-v2-m3]
        Rec[Reconciler<br/>outbox → Qdrant]
        Dig[Digest Worker<br/>dead-letter aggregator]
    end
    subgraph Obs[Observability]
        OTel[OTel Collector]
        Prom[Prometheus]
        Graf[Grafana 8 dashboards]
        Tempo[Tempo traces]
        Loki[Loki logs]
    end

    Client -->|/search| Search
    Client -->|/index| Index
    Search -->|BM25 + filters| PG
    Search -->|kNN + payload filter| QD
    Search -->|query embedding cache| Redis
    Search -->|rerank top-K| RR
    Search -.->|metrics/traces| OTel
    Index -->|1. INSERT doc + outbox| PG
    Index -->|2. enqueue| Emb
    Emb -->|3. upsert vector + payload| QD
    Emb -->|4. mark outbox done| PG
    Rec -->|scan failed outbox| PG
    Rec -->|retry upsert| QD
    Dig -->|hourly aggregate dead| PG
    PG -.->|metrics| OTel
    QD -.->|metrics| OTel
    OTel --> Prom --> Graf
    OTel --> Tempo
    OTel --> Loki
```

### 📦 Stack

| Layer | Technology | Version |
|---|---|---|
| API | FastAPI + Uvicorn (gunicorn workers) | async |
| ORM | SQLAlchemy 2.x (async) + asyncpg | — |
| Settings | pydantic-settings | env > `.env` |
| Lexical store | PostgreSQL + `pg_trgm` + `pgvector` | 16 |
| Vector store | Qdrant (HNSW + payload filters) | 1.x |
| Cache / queue | Redis Streams | 7 |
| Embeddings | `BAAI/bge-m3` (1024-dim multilingual) | — |
| Rerank | `BAAI/bge-reranker-v2-m3` (cross-encoder) | — |
| Metrics | Prometheus + Grafana | 2 / latest |
| Tracing | OpenTelemetry SDK → Tempo | — |
| Logs | Structured JSON → Loki | — |
| Migrations | Alembic (async engine) | — |
| Package manager | **uv** | latest |
| Python | CPython | 3.11+ |

---

## 🚀 Quick Start

### 1. Bring up the infrastructure

```bash
# bash / Git Bash / WSL
./scripts/infra_up.sh

# PowerShell
.\scripts\infra_up.ps1
```

The script is idempotent and runs the full path from zero to a working stack:

1. Creates `.env` from `.env.example` (if it doesn't exist).
2. Builds the application image and brings up the containers.
3. Waits for healthchecks.
4. Creates PG extensions (`vector` — it's not in any migration).
5. Applies migrations `alembic upgrade head`.
6. Creates the `documents` collection via `scripts/init_qdrant.py`.
7. Verifies `GET /health/ready` and prints a summary of URLs.

<details>
<summary><b>🔧 Common flags</b></summary>

```bash
./scripts/infra_up.sh --no-app            # only postgres, qdrant, redis, prometheus, grafana
./scripts/infra_up.sh --rebuild           # rebuild image without cache
./scripts/infra_up.sh --seed-eval         # load eval corpus and wait for Qdrant sync
./scripts/infra_up.sh --seed-eval --nightly  # + run the nightly offline eval
```
</details>

<details>
<summary><b>📋 Manual variant (without the script)</b></summary>

```bash
cp .env.example .env
docker compose --profile app up -d
docker compose run --rm migrate          # alembic upgrade head
docker compose run --rm init-qdrant      # scripts/init_qdrant.py
docker compose exec postgres psql -U postgres -d orlahs -c "CREATE EXTENSION IF NOT EXISTS vector;"
```
</details>

### 2. Tear down the infrastructure

```bash
./scripts/infra_down.sh              # rollback schema + stop, volumes preserved
./scripts/infra_down.sh -v            # same, but volumes are deleted (data is lost)
./scripts/infra_down.sh -v --purge    # + remove image and build cache
```

> ⚠️ `alembic downgrade base` runs **before** stopping the containers — otherwise the DB is unavailable and rollback is impossible. PostgreSQL extensions are preserved on rollback (by design in `001_documents.downgrade()`).

### 3. Local development (hot-reload)

```bash
uv sync                 # creates .venv and installs dependencies (+ all extras for dev)
uv run uvicorn app.main:app --reload --port 8000
# or via the public CLI:
uv run oriahs-api serve --reload
```

Verify: `curl http://localhost:8000/health/live` → `{"status":"alive"}` ✅

### 3.1 Security prerequisites (PS-01..PS-03)

Before exposing the API, review [`SECURITY.md`](./SECURITY.md) and the [production config checklist](#production-config-checklist-ps-16):

- **Authentication (PS-01):** enable `AUTH_ENABLED=true`, disable `AUTH_ALLOW_ANONYMOUS_DEV`, set a unique `AUTH_KEY_PEPPER` (≥ 32 chars), and issue tenant-scoped keys with `oriahs-manage-api-keys` / `scripts/manage_api_keys.py`.
- **API hardening (PS-02):** explicit `CORS_ORIGINS` allowlist, `MAX_REQUEST_BODY_BYTES`, Redis token-bucket rate limiting (`RATE_LIMIT_*`; fail-open by default), and `METRICS_TOKEN` for `/metrics`.
- **PII / retention (PS-03):** `SEARCH_EVENTS_HASH_QUERY_TEXT=true` + unique `PII_HASH_KEY`, log redaction, and `SEARCH_EVENTS_RETENTION_DAYS` / S3 archive; see [`docs/observability.md`](./docs/observability.md) for the metric label policy.

The one-file installers generate the required random secrets automatically; see [`docs/installer.md`](./docs/installer.md).

### 4. Install from PyPI (PS-13)

```bash
pip install oriahs                  # core API only (no torch / ML stack)
pip install "oriahs[all]"           # full production feature set
oriahs-api version                  # installed package version
oriahs-api serve --host 0.0.0.0 --port 8000
```

| Extra | Adds | When to use |
|---|---|---|
| *(base)* | FastAPI, asyncpg, SQLAlchemy, Qdrant, Redis, OTel, Prometheus | API / client schemas only |
| `embedding` | `sentence-transformers` | bge-m3 query & document vectorization |
| `rerank` | `FlagEmbedding` (pulls `torch`) | `bge-reranker-v2-m3` cross-encoder rerank |
| `eval` | `scikit-learn`, `pyarrow`, `boto3` | nightly offline eval, Parquet/S3 archive |
| `langid` | `fasttext-wheel`, `cyrtranslit` | FastText language ID + transliteration |
| `all` | all of the above | full deployment (default in Docker image) |

Public API: `oriahs.*` is the stable, semver-governed contract
(`create_app`, `get_settings`, `AppConfig`, `SearchRequest`, `SearchResponse`,
`IndexRequest`, `IndexResponse`, `AuthContext`, `__version__`); `app.*` is internal.
See [`docs/public_api.md`](./docs/public_api.md) for details and the full list of
`oriahs-*` console scripts.

### 5. Run from GHCR (PS-14)

Container images are published to `ghcr.io/reider85/oriahs` on release tags and
`main` (`linux/amd64` + `linux/arm64`). Images carry OCI labels, SLSA build
provenance, a CycloneDX SBOM attestation and a keyless cosign signature.

| Tag | Meaning |
|---|---|
| `0.1.0`, `0.1`, `0` | Stable semver release (`latest` is set **only** on stable tags) |
| `sha-<short>` | Commit SHA of any published push (tag or `main`) |
| `edge` | Latest push to `main` |
| `latest` | Latest stable release tag |

The image path is lowercase (`ghcr.io/reider85/oriahs`) because Docker
rejects uppercase repository names, even though the GitHub owner is `Reider85`.

The GHCR package may be private by default. Make it **Public** in
GitHub → Packages → `oriahs` → *Package settings*, or authenticate first:

```bash
echo "$GITHUB_TOKEN" | docker login ghcr.io -u "$GITHUB_USER" --password-stdin
```

Run the published image without building locally (`.env` with your own secrets is
still required; copy `.env.example` and set the mandatory auth/PII secrets):

```bash
export APP_IMAGE=ghcr.io/reider85/oriahs:0.1.0
export APP_PULL_POLICY=always
docker compose --profile app up -d
docker compose run --rm migrate
docker compose run --rm init-qdrant
```

The default `APP_IMAGE=oriahs:dev` + `APP_PULL_POLICY=build` keeps local
`docker compose` / `scripts/infra_up.*` working with **no** GHCR login.

Verify the signed image and its attestations:

```bash
docker pull ghcr.io/reider85/oriahs:0.1.0
gh attestation verify oci://ghcr.io/reider85/oriahs:0.1.0 --repo Reider85/OriaHS
cosign verify ghcr.io/reider85/oriahs:0.1.0 \
  --certificate-identity-regexp 'https://github.com/Reider85/OriaHS/\.github/workflows/publish-ghcr\.yml@.*' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
```

Every stable GitHub Release also attaches `wheel`, `sdist`, `SHA256SUMS`,
`sbom.cdx.json`, and the self-contained installer bundle (`docker-compose.yml`,
`qdrant_collections.yaml`, `env.example`); verify downloads with
`sha256sum -c SHA256SUMS`.
Python distributions are published to PyPI (see section 4), not to GitHub Packages.

### 6. One-file installers (PS-15)

No clone needed — download a single installer and run it:

```bash
./install.sh --dry-run      # Linux/macOS
python install.py           # Python 3.11+, stdlib only
.\install.ps1 -DryRun       # Windows PowerShell 5.1+/7
```

The installer resolves the latest stable release (or `--version X.Y.Z`),
verifies SHA-256 checksums of the release artifacts, generates random secrets
in `~/.oriahs/.env`, pulls `ghcr.io/<owner>/oriahs:<version>`, boots the stack,
runs migrations/init-qdrant, waits for `/health/ready` and prints the bootstrap
admin API key once. Flags are identical across all three files (`--version`,
`--dir`, `--api-port`, `--non-interactive`, `--dry-run`, `--no-start`,
`--image`, `--upgrade`, `--repo`). See [`docs/installer.md`](./docs/installer.md)
for upgrade, uninstall and security details.

---

## 🌐 Ports and services

| Service | Port (`.env`) | Purpose |
|---|---|---|
| `api` | `API_PORT=8000` | REST API, `/metrics`, `/health/*` |
| `postgres` | `POSTGRES_PORT=5433` | documents, outbox, eval datasets, `search_events` |
| `qdrant` | `QDRANT_PORT=6333` | vector index (gRPC `QDRANT_GRPC_PORT=6334`) |
| `redis` | `REDIS_PORT=6379` | embeddings cache, Streams queue, facets cache |
| `prometheus` | `PROMETHEUS_PORT=9090` | data source for Grafana dashboards |
| `grafana` | `GRAFANA_PORT=3000` | 4 MVP + 4 Critical dashboards |
| `tempo` | — | distributed traces (OTel export) |
| `loki` | — | structured logs (trace_id correlation) |

> ℹ️ `POSTGRES_PORT` in `.env.example` is 5433 because 5432 is often taken by a local PostgreSQL. Inside the compose network it's always `postgres:5432`.

### 📦 Compose profiles

| Profile | Services | When to use |
|---|---|---|
| — (default) | `postgres`, `qdrant`, `redis`, `prometheus`, `grafana`, `migrate`, `init-qdrant` | infrastructure and one-shot jobs |
| `app` | `api`, `reconciler`, `digest`, `profile-worker`, `scheduler` | full stack (default in `infra_up.sh`) |
| `tools` | `seed-eval` | loading the eval corpus for C-07 |
| `nightly` | `nightly-eval` | nightly offline eval (C-07), one-shot job |

`reconciler`, `digest`, `profile-worker` and `scheduler` are separate processes (`python -m app.reconciler.worker`, `python -m app.reconciler.digest`, `python -m app.services.profile_worker`, `python -m app.workers.scheduler`): Qdrant is populated by the outbox reconciler, not by the API.

### ⏰ Maintenance scheduler (PS-17)

Сервис `scheduler` (профиль `app`, `restart: unless-stopped`) работает внутри того же образа, что и API, и запускает плановые задачи по UTC-расписанию из `SchedulerConfig` (`SCHEDULER_*` в `.env`). Перед каждой задачей берётся сессионный `pg_try_advisory_lock` с фиксированным ключом задачи — при репликах и рестартах параллельное выполнение исключено; все задачи идемпотентны. Ошибки логируются и метрикуются, но не останавливают процесс; `SIGTERM` дожидается завершения активной задачи.

| Задача | Расписание (UTC) | Env | Что делает |
|---|---|---|---|
| `partition_management` | `0 1 * * *` (01:00) | `SCHEDULER_PARTITION_MANAGEMENT_CRON` | создаёт daily-партиции на `SEARCH_EVENTS_PARTITION_AHEAD_DAYS` вперёд; архивирует старые в S3 Parquet и дропает **только после успешной архивации** |
| `expire_session_profiles` | `0 * * * *` (ежечасно) | `SCHEDULER_EXPIRE_SESSION_PROFILES_CRON` | удаляет session-профили старше 24 ч |
| `update_tenant_stats` | `30 1 * * *` (01:30) | `SCHEDULER_UPDATE_TENANT_STATS_CRON` | пересчитывает `doc_count` в `tenant_search_stats` (Adaptive K) |
| `nightly_eval` | `0 2 * * *` (02:00) | `EVAL_CRON` / `SCHEDULER_NIGHTLY_EVAL_CRON` | `python -m app.eval` (оффлайн-оценка качества) |

`partition_management`, `expire_session_profiles` и `update_tenant_stats` additionally run once on startup (идемпотентно); `nightly_eval` — только по расписанию. **Миграции, `init-qdrant` и `seed-eval_corpus` в планировщик не входят** (выполняются вручную / при развёртывании).

Метрики планировщика: `scheduler_job_runs_total{job,status}` (`success`/`error`/`skipped`), `scheduler_job_duration_seconds{job}`, `scheduler_job_last_success_timestamp{job}`. Экспонируются на `SCHEDULER_METRICS_PORT` (по умолчанию `8004`, внутри сети compose, защищён `METRICS_TOKEN`) и скрейпятся Prometheus задачей `oriahs-scheduler`.

Ручной запуск задач (без ожидания расписания):
```bash
docker compose exec scheduler python scripts/run_partition_management.py
docker compose exec scheduler python scripts/expire_session_profiles.py
docker compose exec scheduler python scripts/update_tenant_stats.py
docker compose --profile nightly run --rm nightly-eval
```
Пример манифестов для k8s CronJob (с тем же advisory lock): `docs/maintenance_scheduler.md`.

---

## 🎯 Development phases

The project follows a **4-category maturity methodology**: each phase is a self-contained deliverable, after which the system remains in an operationally correct state.

> **Status honesty (PS-19):** MVP is complete; the code for Critical and Production-Ready is implemented and covered by unit/contract/CI checks, but formal phase DoD, NFR measurements and the Stage gate are tracked in [PS-19 / PS-20](./analitics/PROD-STAGE-PROMPTS.md). Status details and evidence live in [`analitics/BACKLOG.md`](./analitics/BACKLOG.md).

### ✅ MVP — minimal working loop

> **Goal:** end-to-end hybrid search: lex+vec, RRF, dual-write+outbox.
> **NFR:** p99 `/search` ≤ 200 ms, ≥ 500 doc/min indexing, ≥ 100 RPS, lag ≤ 30s, SLA 99%.

| ID | Component | Artifact |
|---|---|---|
| **P-00** | Project bootstrap | `docker-compose.yml`, `pyproject.toml`, `app/` skeleton, `alembic init` |
| **P-01** | PG `documents` (source of truth) | `alembic/versions/001_documents.py`, `app/db/models/document.py` |
| **P-02** | PG `search_outbox` (with `dead` state) | `alembic/versions/002_outbox.py`, `app/db/models/outbox.py` |
| **P-03** | PG `embedding_models` (with `is_active`) | `alembic/versions/003_embedding_models.py`, seed `bge-m3-v1` |
| **P-04** | Qdrant collection `documents` | `qdrant_collections.yaml`, `scripts/init_qdrant.py`, `app/search/qdrant_payload.py` |
| **P-05** | Embedding service `bge-m3` (batching 32) | `app/embedding/service.py` |
| **P-06** | Embedding cache Redis (content-hash + query + fast-path) | `app/embedding/cache.py` |
| **P-07** | `POST /index` (dual-write + outbox + Redis Streams) | `app/api/routes/index.py` |
| **P-08** | `DELETE /index/{doc_id}` (soft-delete + outbox `op='delete'`) | `app/api/routes/index.py` |
| **P-09** | Lexical search (`ts_rank` + `pg_trgm` + filters, K=50) | `app/search/lexical.py` |
| **P-10** | Vector search (Qdrant kNN + payload filter, K=50) | `app/search/vector.py` |
| **P-11** | `POST /search` orchestrator + RRF (k=60) | `app/api/routes/search.py`, `app/search/fusion.py` |
| **P-12** | `GET /health/*` + `/metrics` | `app/api/routes/health.py` |
| **P-13** | Reconciler worker (30s poll, retry, dead) | `app/reconciler/worker.py` |
| **P-14** | Digest worker (hourly dead-letter aggregation) | `app/reconciler/digest.py`, migration `004_dead_digest` |
| **P-15** | Observability baseline (Prometheus + structured JSON logs) | `app/observability/metrics.py` |
| **P-16** | Grafana dashboards (4 MVP) | `grafana/provisioning/*.json` |
| **P-17** | E2E + DoD check | `tests/e2e/test_mvp_dod.py`, `scripts/run_dod_check.sh` |

<details>
<summary><b>📐 TRIZ-gates MVP (6/6 embedded)</b></summary>

| TRIZ principle | Gate | Task |
|---|---|---|
| §11 Cushion in advance | `dead` state in `search_outbox` | P-02 |
| §22 Turn harm into benefit | Dead-digest hourly aggregator | P-14 |
| §16 Partial / excess action | Fast-path by `content_hash` | P-06, P-07 |
| §25 Self-service | Reconciler finds its own work | P-13 |
| §19 Periodic action | Reconciler runs on a 30s schedule | P-13 |
| §35 Parameter change | `content_hash` in `documents` schema | P-01 |
</details>

---

### ✅ Critical — production-safe baseline (код реализован; формальный DoD — PS-20)

> **Goal:** add reranker, safety nets, and offline eval — production rollout without unacceptable risks.
> **NFR (таргеты, подтверждение в PS-20):** p99 `/search` ≤ 150 ms (no rerank) / ≤ 350 ms (with rerank), ≥ 1000 doc/min, ≥ 200 RPS, lag ≤ 10s, SLA 99.5%.

| ID | Component | Artifact |
|---|---|---|
| **C-00** | Phase bootstrap — extend `app/config.py` (6 sections) + eval dataset | `app/config.py`, `eval/` |
| **C-01** | Cross-encoder reranker `bge-reranker-v2-m3` (batching) | `app/reranker/service.py` |
| **C-02** | Weighted fusion (`α·BM25 + (1-α)·cosine`, min-max norm, α=0.5) | `app/search/fusion.py::weighted_fuse` |
| **C-03** | Circuit breaker for reranker (rolling window 60s, half-open) | `app/reranker/circuit_breaker.py` |
| **C-04** | Speculative rerank (parallel rerank on lex top-10) | `app/search/speculative.py` |
| **C-05** | Search API integration (updated orchestrator) | `app/api/routes/search.py`, `SearchOrchestrator` |
| **C-06** | Facets in PostgreSQL (top-N after fusion) | `app/search/facets.py`, `SearchResponse.facets` |
| **C-07** | Nightly offline eval (Recall@10, nDCG@10, MRR + regression gate) | `app/eval/nightly.py`, migration `005_eval_datasets`, CI gate |
| **C-08** | `wait_for_index` endpoint (polling `pending → done`) | `app/api/routes/index.py::index_status` |
| **C-09** | Degraded mode (lex-only fallback + `partial_result()`) | feature-flag `vector_search_enabled` |
| **C-10** | Push-down filters (selectivity via `reltuples`, 3–5× speedup) | `app/search/pushdown.py` |
| **C-11** | Adaptive throttle (`202 Accepted` when `pending_count > 50k`) | `app/api/routes/index.py` |
| **C-12** | Observability additions (+15 metrics) | `app/observability/metrics.py` |
| **C-13** | Grafana Critical dashboards (4) | `grafana/provisioning/dashboards/critical-*.json` |
| **C-14** | E2E + DoD Critical | `tests/e2e/test_critical_dod.py`, `scripts/run_dod_check_critical.sh` |

<details>
<summary><b>📐 TRIZ-gates Critical (9/9 embedded)</b></summary>

| TRIZ principle | Gate | Task |
|---|---|---|
| §9 Preliminary anti-action | Circuit breaker for reranker | C-03 |
| §19 Periodic action | Circuit breaker with 60s window | C-03 |
| §21 Skip through | Speculative rerank | C-04 |
| §27 Cheap short-lived | `wait_for_index_token` | C-08 |
| §16 Partial / excess action | `partial_result()` on `DeadlineExceeded` | C-09 |
| §9 Preliminary anti-action | `degraded` flag + `vector_search_enabled` | C-09 |
| §23 Feedback | Nightly eval → regression → release block | C-07 |
| §21 Skip through | `202 Accepted` when `pending_count > threshold` | C-11 |
| §17 Another dimension | Push-down filters | C-10 |
</details>

---

### ⏳ Production-Ready — full-scale operation (код реализован; hardening и DoD — PS-19/PS-20)

> **Goal:** data-driven quality management, distributed tracing, zero-downtime embedding-model migrations, chaos engineering.
> **NFR (таргеты, подтверждение в PS-20):** p99 `/search` ≤ 120 ms (no rerank), ≥ 2000 doc/min, ≥ 500 RPS, lag ≤ 5s, SLA 99.9%, cache hit ≥ 60%.

| ID | Component | Artifact |
|---|---|---|
| **PR-00** | Phase bootstrap — configuration for all PR sections | extend `app/config.py`, module stubs |
| **PR-01** | Personalization — `users` + `profile_vector` (EMA on click) | migration `006_users`, `app/services/personalization.py` |
| **PR-02** | `search_events` — daily partitioning + S3 archive (Parquet, 90 days) | migration, daily partition cron, S3 archival |
| **PR-03** | A/B framework (sticky by `user_id`, sequential testing) | `app/services/ab_testing.py`, `experiment_id` in `SearchRequest` |
| **PR-04** | MMR anti-bubble diversification (λ=0.7, adaptive λ) | `app/search/diversify.py`, `diversify=true` in API |
| **PR-05** | Contextual personalization (device / time_of_day / session) | `SearchContext`, multiple profile vectors |
| **PR-06** | Distributed tracing OpenTelemetry → Tempo (trace↔log correlation) | `app/observability/tracing.py`, OTel SDK |
| **PR-07** | Embedding-model migration framework (blue-green + 1% canary + snapshot + rollback) | `app/services/migration.py`, CLI `python -m app.migration` |
| **PR-08** | Shadow traffic (parallel computation of new strategy) | `app/services/shadow_traffic.py`, `search_events.variant` |
| **PR-09** | Chaos engineering weekly (kill Qdrant / delay reranker / fill Redis) | `tests/chaos/*.py`, weekly cron, postcondition checks |
| **PR-10** | Adaptive K by `tenant_search_stats` | migration `tenant_search_stats`, `app/search/adaptive_k.py` |
| **PR-11** | Incremental facets (Redis cache `facets:{query_hash}:{page}`, TTL 10 min) | `app/search/facets_incremental.py` |
| **PR-12** | Enhanced multilingual (`fasttext-langid`, mixed token-level, `cyrtranslit`, NFC) | `app/search/langid_fasttext.py` |
| **PR-13** | Asymmetric indexing (chunking 512/50, weighted avg of sections title × 3) | `app/embedding/chunking.py`, `max(score)` aggregation by `doc_id` |
| **PR-14** | Schema drift contract tests (`QdrantPayload` ↔ `documents` Postgres, CI gate) | `tests/contract/test_schema_drift.py` |
| **PR-15** | Negative cache for embeddings (Redis null cache TTL 60s) | extend `app/embedding/cache.py` |

<details>
<summary><b>📐 TRIZ-gates Production-Ready (15/15 embedded)</b></summary>

| TRIZ principle | Gate | Task |
|---|---|---|
| §13 Do it in reverse | MMR anti-bubble | PR-04 |
| §17 Another dimension | Contextual personalization | PR-05 |
| §15 Dynamism | Adaptive `α` in EMA | PR-01 |
| §22 Turn harm into benefit | Shadow traffic | PR-08 |
| §9 Preliminary anti-action | Chaos engineering weekly | PR-09 |
| §10 Preliminary action | Canary reindex (1%) | PR-07 |
| §11 Cushion in advance | Snapshot-on-reindex | PR-07 |
| §26 Copying | Blue-green collections | PR-07 |
| §17 Another dimension | Distributed tracing (metrics ↔ logs ↔ traces) | PR-06 |
| §23 Feedback | Adaptive K by `tenant_search_stats` | PR-10 |
| §3 Local quality | Incremental facets | PR-11 |
| §1 Segmentation | Mixed queries (token-level) | PR-12 |
| §3 Local quality | Asymmetric indexing | PR-13 |
| §35 Parameter change | NFC normalization | PR-12 |
| §16 Partial / excess action | Negative cache | PR-15 |
</details>

---

### ⏳ Improvements — scaling (trigger-based)

The phase is triggered by signals (`> 10M` documents, `> 10k` RPS, `> 4 weeks of click data`, etc.). It is not a "mandatory finale".

| ID | Trigger | Component |
|---|---|---|
| IM-01 | ≥ 4 weeks of click data | Learned ranking LambdaMART (LightGBM/XGBoost pairwise, ONNX export) |
| IM-02 | Cross-encoder stable for 1 week | Cascade fusion selection (`RRF → conditional rerank → optional learned`) |
| IM-03 | ≥ 1 enterprise tenant | Tenant tiering A/B/C (per-tier SLO/rate-limit) |
| IM-04 | IM-03 activated | Cost-of-durability per tier (`write_consistency=1` for Tier C) |
| IM-05 | `> 1M documents` or `> 500 RPS` | PostgreSQL scaling (1 primary + 2 replicas, PgBouncer) |
| IM-06 | `> 10M vectors` | Qdrant scaling (`shard_number=8`, optional PQ quantization) |
| IM-07 | Any scaling trigger | API Layer autoscaling (HPA CPU 70%, rate-limiting) |
| IM-08 | `XLEN > 10000` sustained | Embedding Worker autoscaling (4–8 workers per GPU) |
| IM-09 | `> 10 GB` cache / HA | Redis Cluster (3 master + 3 replica) |
| IM-10 | p99 on replica > 1.5× average | Connection-aware routing (`pg_stat_activity`, hysteresis 30s) |
| IM-11 | `> 100M documents` / `> 10k write RPS` | CDC migration Debezium → Kafka |
| IM-12 | Optional | Adaptive `k` in RRF (`k = 30 + 10·log(doc_count)`) |
| IM-13 | Optional | Outbox → CDC evolution |

> 📋 Full list of tasks and statuses — see [`analitics/BACKLOG.md`](./analitics/BACKLOG.md).

---

## 🔌 API contracts

| Endpoint | Method | Purpose |
|---|---|---|
| `/search` | `POST` | Hybrid search: lex+vec, RRF/weighted, optional rerank/personalize/diversify |
| `/index` | `POST` | Index document (dual-write + outbox + Redis Streams) → `{doc_id, status, indexed_at}` |
| `/index/{doc_id}` | `DELETE` | Soft-delete + outbox `op='delete'` |
| `/index/status/{token}` | `GET` | Read-your-writes polling (`pending → done → dead`) |
| `/health/live` | `GET` | Process alive → `{"status":"alive"}` |
| `/health/ready` | `GET` | Postgres + Qdrant + outbox lag < threshold |
| `/metrics` | `GET` | Prometheus exposition |

<details>
<summary><b>📝 Example: POST /search</b></summary>

```jsonc
// Request
{
  "query": "hybrid search postgres",
  "tenant_id": "uuid",
  "user_id": "uuid",         // optional, for personalization and A/B
  "filters": {
    "language": "en",
    "tags": ["news", "tech"],
    "attributes": { "category": "AI" }
  },
  "top_k": 20,
  "fusion": "rrf",           // rrf | weighted
  "rerank": true,             // cross-encoder on top-50
  "diversify": true,          // MMR anti-bubble
  "personalize": true,        // profile-based rerank
  "explain": false,
  "timeout_ms": 350,
  "experiment_id": "ab-2026-11-rrf-vs-weighted"
}

// Response
{
  "results": [
    { "doc_id": "...", "score": 0.92, "payload": {...}, "debug": {...} }
  ],
  "facets": { "category": [{"value": "AI", "count": 42}] },
  "degraded": false,
  "variant": "rrf",
  "latency_ms": 187
}
```
</details>

---

## 📈 Observability

### Metrics (Prometheus → `/metrics`)

**MVP:**
`search_latency_ms`, `index_lag_seconds`, `qdrant_upsert_errors_total`, `embedding_cache_hit_rate`, `dead_letter_count`.

**Critical:**
`reranker_latency_ms`, `circuit_breaker_state`, `circuit_breaker_opened_total`, `eval_recall_at_10`, `eval_ndcg_at_10`, `search_degraded_total`, `qdrant_pushdown_rate_total`, `outbox_throttled_total`.

Source: `app/observability/metrics.py`.

**Label-политика и алерты (PS-18):** метрики используют только ограниченные allowlist-метки (`fusion`, `cold_start`, `reason`, `status`, `job`, `dependency`, `context_type` и т.п.); `tenant_id`, `user_id`, `request_id`, `query`, `experiment_id`, `migration_id` в labels запрещены — пер-тенантная аналитика доступна через `tenant_search_stats`, `search_outbox_dead_digest` и JSON-логи. Входящий `X-Request-ID` принимается только при `[A-Za-z0-9._-]{1,64}`. Правила алертов `monitoring/prometheus/alerts.yml` (readiness/outbox/circuit breaker/eval/cache/scheduler/5xx/p99) подключены к Prometheus и проверяются `promtool check rules` в CI. Полный список метрик, label-политика и таблица алертов: [`docs/observability.md`](./docs/observability.md).

### API hardening (PS-02)

- **CORS**: только явный allowlist `CORS_ORIGINS` (JSON-массив); `"*"` запрещён в `prod`, `CORS_ALLOW_CREDENTIALS=true` работает только с явным списком origin.
- **Security headers**: `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Permissions-Policy`, `Cache-Control: no-store` для API-ответов, `Strict-Transport-Security` при `TLS_ENABLED=true`.
- **Лимит тела**: `MAX_REQUEST_BODY_BYTES=1048576` (проверка `Content-Length` + потоковый лимит) → `413`.
- **Rate limiting**: общий Redis token bucket (`RATE_LIMIT_RPS`, `RATE_LIMIT_BURST`, `RATE_LIMIT_FAIL_OPEN`) для `/search`, `/search/click`, `/index`; ключ — `(route, tenant_id/key_id)` после аутентификации. Ответ `429` содержит `Retry-After` и `X-RateLimit-*`. `/health/live`, `/health/ready`, `/metrics` не ограничены. При недоступном Redis по умолчанию запросы пропускаются (`fail-open`) с метрикой `rate_limiter_failures_total`; `RATE_LIMIT_FAIL_OPEN=false` возвращает `503`.
- **Ошибки**: единый формат `{"detail": "...", "request_id": "..."}`; текст исключений и traceback клиенту не отдаются.
- **`/metrics`**: опционально защищён `METRICS_TOKEN` (`Authorization: Bearer <token>` или `X-Metrics-Token`); в `prod` токен обязателен, Prometheus передаёт его через `${METRICS_TOKEN}`. Дополнительно рекомендуется ограничить доступ к `/metrics` на уровне сети (внутренняя сеть / firewall / ingress).
- **Документация**: `/docs`, `/redoc`, `/openapi.json` отключаются флагом `API_DOCS_ENABLED=false`.

### Production config checklist (PS-16)

При `ENVIRONMENT=prod` `AppConfig` проходит fail-fast валидацию **при создании настроек** (до открытия соединений и загрузки ML-моделей). Ошибка перечисляет все проблемные поля по именам, **не печатая значения секретов**, и приложение не стартует.

Обязательные отличия от `.env.example` (все значения — уникальные случайные секреты, не published-дефолты):

| Поле | Требование в `prod` |
|---|---|
| `DEBUG` | `false` (SQL `echo` в prod отключён всегда) |
| `POSTGRES_PASSWORD` | не пустой и не `postgres` / `admin` / `password` |
| `REDIS_PASSWORD` | не пустой и не `redis` / `admin` / `password` (в compose Redis поднимается с `--requirepass`) |
| `MIGRATION_SNAPSHOT_S3_ACCESS_KEY`, `MIGRATION_SNAPSHOT_S3_SECRET_KEY`, `SEARCH_EVENTS_S3_ACCESS_KEY`, `SEARCH_EVENTS_S3_SECRET_KEY` | не пустые и не `minioadmin` |
| `AUTH_ENABLED`, `AUTH_ALLOW_ANONYMOUS_DEV`, `AUTH_KEY_PEPPER` | `true`, `false`, уникальный ключ ≥32 символов (PS-01) |
| `SEARCH_EVENTS_HASH_QUERY_TEXT`, `PII_HASH_KEY` | `true`, уникальный ключ ≥32 символов (PS-03) |
| `QDRANT_API_KEY` | обязателен при не-loopback `QDRANT_URL` (в т.ч. `http://qdrant:6333`) |
| `CORS_ORIGINS`, `CORS_ALLOW_CREDENTIALS` | явный список без `"*"` (PS-02) |
| `METRICS_TOKEN` | не пустой и не published-дефолт (PS-02) |
| `GRAFANA_PASSWORD` | не пустой и не `admin` |

Пул и таймауты задаются в `.env` через `POSTGRES_POOL_SIZE` (10), `POSTGRES_MAX_OVERFLOW` (20), `POSTGRES_POOL_TIMEOUT_SECONDS` (30), `POSTGRES_POOL_RECYCLE_SECONDS` (1800), `POSTGRES_POOL_PRE_PING` (true), `POSTGRES_CONNECT_TIMEOUT_SECONDS` (5), `POSTGRES_COMMAND_TIMEOUT_SECONDS` (30), `POSTGRES_STATEMENT_TIMEOUT_MS` (30000), `QDRANT_TIMEOUT_SECONDS` (10), `QDRANT_SEARCH_TIMEOUT_SECONDS` (1.5), `REDIS_SOCKET_TIMEOUT_SECONDS` (5), `REDIS_SOCKET_CONNECT_TIMEOUT_SECONDS` (2), `REDIS_HEALTH_CHECK_INTERVAL_SECONDS` (30), `REDIS_RETRY_ON_TIMEOUT` (true). Они применяются в `app/db/session.py`, `app/db/redis_client.py`, `app/search/qdrant_client.py`.

Однострайниковые инсталляторы (`install.py` / `install.sh` / `install.ps1`, PS-15) генерируют все секреты CSPRNG автоматически; для ручного деплоя задавайте их через env или mounted secrets, не коммитя `.env`.

### Grafana dashboards (8)

- 4 MVP: throughput, latency, error rate, outbox lag.
- 4 Critical: reranker health, circuit breaker, eval regression, pushdown effectiveness.

### Distributed tracing (OpenTelemetry)

- Span `search.request` with attributes `query_lang`, `fusion`, `experiment_id`, `user_id_hashed`.
- Child spans: `pg.lexical`, `qdrant.vector`, `redis.cache_lookup`, `rerank`, `personalize`, `pg.facets`.
- Export to Tempo via OTel Collector.
- Logs in Loki are correlated with traces by `trace_id` — three observability dimensions (metrics ↔ logs ↔ traces).

---

## 🧪 Testing and quality

```bash
uv run ruff check app/ tests/ scripts/      # lint
uv run mypy app/                            # type checking
uv run pytest                               # unit + integration + e2e
python scripts/check_markdown_links.py      # relative markdown links (PS-19)
./scripts/run_dod_check.sh                  # MVP DoD (P-17)
./scripts/run_dod_check_critical.sh         # Critical DoD (C-14) + NFR
./scripts/run_dod_check_stage.sh            # Stage DoD gate, fast (PS-20; Windows: .ps1)
./scripts/run_dod_check_stage.sh --full     # Stage DoD gate, full (needs non-prod stack)
```

See [docs/stage_dod.md](./docs/stage_dod.md) for stages, flags, `--full` prerequisites and the Stage Exit Criteria checklist. CI (`.github/workflows/ci.yml`) runs lint, strict mypy, unit + contract + integration (fast) tests with a coverage gate, Python 3.11/3.12 matrix, `promtool check rules`, wheel smoke, supply-chain checks (`.github/workflows/security.yml`) and the relative-link check; full stack, e2e, chaos and nightly eval run in `.github/workflows/nightly.yml`, and the unified fast/nightly-full Stage gate runs in `.github/workflows/stage-dod.yml`.

| Test type | Location | What it covers |
|---|---|---|
| Unit | `tests/unit/` | module business logic |
| Integration | `tests/integration/` | PG + Qdrant + Redis |
| E2E | `tests/e2e/` | full DoD scenarios |
| Contract | `tests/contract/test_schema_drift.py` | `QdrantPayload` ↔ `documents` drift |
| Chaos | `tests/chaos/*.py` | kill Qdrant, delay reranker, fill Redis |

---

## 📁 Project structure

```
.
├── app/
│   ├── main.py                  # FastAPI app factory create_app()
│   ├── config.py                # pydantic-settings (env > .env)
│   ├── api/routes/              # index, search, health
│   ├── search/                  # orchestrator, lexical, vector, fusion,
│   │                            # rerank, facets, pushdown, diversify,
│   │                            # speculative, adaptive_k, langid_fasttext
│   ├── reranker/                # cross-encoder + circuit breaker (C-01, C-03)
│   ├── embedding/               # service, cache, chunking (PR-13)
│   ├── services/                # personalization, ab_testing, migration,
│   │                            # shadow_traffic
│   ├── eval/                    # nightly-eval (C-07)
│   ├── workers/                 # maintenance scheduler + advisory locks (PS-17)
│   ├── reconciler/              # outbox worker + dead-letter digest
│   ├── observability/           # metrics, tracing (OTel)
│   └── db/                      # session, models
├── alembic/versions/            # SQL migrations (async engine)
├── monitoring/prometheus/       # prometheus.yml + alerts.yml (PS-18)
├── grafana/provisioning/        # datasources + 11 dashboards
├── eval/                        # eval datasets and scripts
├── docs/                        # observability.md, schema_drift.md and others
├── analitics/                   # ARCHITECT, ROADMAP, BACKLOG, *-PROMPTS
├── scripts/                     # infra_up/down, init_qdrant, seed_eval, dod_check
├── tests/                       # unit / integration / e2e / contract / chaos
├── .github/workflows/           # CI, nightly, security, release, PyPI/GHCR, installers
├── install.py/.sh/.ps1          # one-file installers (PS-15)
├── SECURITY.md                  # vulnerability disclosure and supply-chain policy (PS-19)
├── CHANGELOG.md                 # release history (PS-12)
├── docker-compose.yml           # postgres + qdrant + redis + prometheus + grafana + app
├── Dockerfile                   # shared image for api/workers/jobs
├── qdrant_collections.yaml      # documents collection config (ARCHITECT §17.1)
├── pyproject.toml               # dependencies (uv)
├── .env.example                 # all env variables with examples
└── alembic.ini
```

---

## 🤝 Conventions

- ✅ Async SQLAlchemy only (asyncpg), no sync engine.
- ✅ All ports/hosts go through `pydantic-settings`, no hardcodes.
- ✅ Migrations only through Alembic (idempotent, with `downgrade`).
- ✅ Each phase is a self-contained deliverable; the system remains operationally correct after each phase.
- ✅ TRIZ-gates are embedded from day one, not "later".
- ✅ Commits follow conventional commits (`feat:`, `fix:`, `chore:`, `docs:`).

---

## 📚 Documentation

| File | Description |
|---|---|
| [`analitics/ARCHITECT.md`](./analitics/ARCHITECT.md) | Architecture spec v2.0 (TRIZ-applied) |
| [`analitics/ROADMAP.md`](./analitics/ROADMAP.md) | Roadmap across 4 maturity phases |
| [`analitics/BACKLOG.md`](./analitics/BACKLOG.md) | Consolidated backlog of all tasks and statuses |
| [`analitics/MVP-PROMPTS.md`](./analitics/MVP-PROMPTS.md) | Prompts P-00..P-17 |
| [`analitics/CRITICAL-PROMPTS.md`](./analitics/CRITICAL-PROMPTS.md) | Prompts C-00..C-14 |
| [`analitics/PROD-PROMPTS.md`](./analitics/PROD-PROMPTS.md) | Prompts PR-00..PR-15 |
| [`analitics/PROD-STAGE-PROMPTS.md`](./analitics/PROD-STAGE-PROMPTS.md) | Production Stage hardening prompts PS-01..PS-20 (security, CI, PyPI/GHCR, installers) |
| [`analitics/BUGFIXES-PROMPTS.md`](./analitics/BUGFIXES-PROMPTS.md) | Bugfix prompts |
| [`docs/schema_drift.md`](./docs/schema_drift.md) | Schema drift contract (PR-14) |
| [`C03_IMPLEMENTATION_REPORT.md`](./C03_IMPLEMENTATION_REPORT.md) | Circuit breaker report (C-03) |
| [`AGENTS.md`](./AGENTS.md) | Guideline for AI agents |
| [`SECURITY.md`](./SECURITY.md) | Supported versions, private vulnerability disclosure, SLA, supply-chain controls |
| [`CHANGELOG.md`](./CHANGELOG.md) | Release history and SemVer rules |
| [`CONTRIBUTING.md`](./CONTRIBUTING.md) | Contributor guide |

---

## 🤝 Contributing

We welcome contributions! Please read [`CONTRIBUTING.md`](./CONTRIBUTING.md) before creating an issue or pull request.

Key principles:
- 🔒 Follow phase-based development (don't mix tasks from different phases in a single PR).
- 🧪 Every PR must pass `ruff`, `mypy`, `pytest` + the DoD check of the corresponding phase.
- 📝 Use conventional commits (`feat: PR-XX ...`, `fix: C-XX ...`).
- 🏗 When adding a new feature, document it in the corresponding `*-PROMPTS.md` and update `BACKLOG.md`.

---

## 📄 License

Distributed under the **Apache License 2.0**. See [`LICENSE`](./LICENSE).

```
Copyright 2026 OriaHS Contributors

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and
limitations under the License.
```

---

**Made with ❤️ for hybrid search**

[📈 Report Bug](https://github.com/Reider85/OriaHS/issues) · [💡 Request Feature](https://github.com/Reider85/OriaHS/issues) · [🔒 Security](./SECURITY.md) · [📚 Read the Docs](./analitics/ARCHITECT.md)

