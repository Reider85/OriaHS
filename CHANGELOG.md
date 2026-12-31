# Changelog

All notable changes to **OriaHS** are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning 2.0.0](https://semver.org/spec/v2.0.0.html).

## Versioning and release rules

- The single source of truth for the version is `__version__` in `app/__init__.py`.
  `pyproject.toml` reads it via `[tool.hatch.version]`, `app.main:create_app()`
  exposes it in the OpenAPI schema, and release workflows verify that the git tag
  `vX.Y.Z` matches it exactly (`python scripts/check_release_version.py --tag vX.Y.Z`).
- Releases are created **only** by pushing an annotated/lightweight tag `vX.Y.Z` to
  `main` (`.github/workflows/release.yml`). Pushes to `main` and pull requests never
  publish a release; `release-drafter` maintains a draft only.
- Every user-facing change lands in `[Unreleased]` under `Added`, `Changed`,
  `Deprecated`, `Removed`, `Fixed`, or `Security` before the release tag is cut.
- SemVer: **MAJOR** for incompatible API/schema/contract changes, **MINOR** for
  backwards-compatible functionality, **PATCH** for backwards-compatible fixes.
  Pre-releases use `vX.Y.ZrcN` / `vX.Y.ZaN` / `vX.Y.ZbN` and are published manually.
- License: [Apache-2.0](./LICENSE), consistent across `LICENSE`, README and package metadata.

## [Unreleased]

### Added
- PyPI distribution facade `oriahs` (`PS-13`): stable public API re-exports,
  `py.typed` (PEP 561), `oriahs` / `oriahs-api` / `oriahs-eval` /
  `oriahs-migrate` / `oriahs-init-qdrant` / `oriahs-manage-api-keys` console
  scripts, and `docs/public_api.md`. The internal `app` package is preserved.
- Optional dependency extras (`embedding`, `rerank`, `eval`, `langid`, `all`):
  base installs no longer pull `torch`, `FlagEmbedding`, `sentence-transformers`,
  `pyarrow`, `boto3`, `scikit-learn`, `fasttext-wheel` or `cyrtranslit`.
- Tag-based PyPI Trusted Publishing workflow and PR wheel-build/smoke gate.
- GHCR container publishing (`PS-14`): multi-arch (`linux/amd64`, `linux/arm64`)
  image `ghcr.io/reider85/oriahs` with semver/`sha-`/`edge`/`latest` tags, OCI
  labels, SBOM + build provenance attestations, keyless cosign signature, and a
  PR build check without push.
- Stable GitHub Releases now attach wheel, sdist, `SHA256SUMS`, CycloneDX
  `sbom.cdx.json`, and a self-contained installer compose bundle
  (`docker-compose.yml`, `qdrant_collections.yaml`, `env.example`), with release
  notes extracted from `CHANGELOG.md`; compose accepts `APP_IMAGE`/
  `APP_PULL_POLICY` overrides for running from GHCR.
- One-file installers (`PS-15`): `install.py` (stdlib only), `install.sh` and
  `install.ps1` with identical flags, SHA-256 artifact verification, random
  `.env` secrets, idempotent re-runs, `--dry-run`, `--upgrade`, bootstrap admin
  API key printed once, plus `docs/installer.md` and an `installer-smoke` CI job.
- Optional `REDIS_PASSWORD` support in `RedisConfig.dsn` for authenticated Redis
  containers deployed by the installers (dev default unchanged).
- Unified Stage Definition of Done gate (`PS-20`): `scripts/run_dod_check_stage.sh`,
  `scripts/run_dod_check_stage.ps1` (both delegating to `scripts/stage_dod_gate.py`),
  `.github/workflows/stage-dod.yml` (fast PR gate + nightly/manual `--full` gate +
  Windows parity), `docs/stage_dod.md` with the Stage Exit Criteria checklist, and
  `tests/unit/test_stage_dod_gate_test.py`.

### Changed
- Moved `pytest-mock` out of runtime dependencies into the `dev` group.
- Heavy ML imports are now lazy so a base install can import the facade.
- Documentation and phase statuses synchronized with code (`PS-19`): README status badge is now
  «Production Stage hardening in progress» until the PS-20 DoD gate, `analitics/BACKLOG.md`
  reflects implemented Critical/Production-Ready components and TRIZ gates (formal DoD/NFR in PS-20),
  `SECURITY.md` and `CHANGELOG.md` are linked from README/CONTRIBUTING, and a relative
  markdown-link check (`scripts/check_markdown_links.py`) runs in CI.

### Fixed
- CI `Coverage gate` no longer fails on unit tests: `RERANKER_MOCK_MODE=true` is
  now scoped to the integration step only, `RerankerConfig` default tests clear
  ambient `RERANKER_*` env vars, and A/B distribution tests use deterministic
  UUIDs instead of random `uuid4()` samples. `_greedy_select` also precomputes
  pairwise cosine similarity so the MMR performance smoke stays within budget
  under coverage instrumentation.
- Nightly CI stack startup and slow profile-worker tests: quoted the `status`
  server default in migration `010_model_migrations` (`'init'`), shortened
  revisions `011_search_events_variant_default` → `011_search_events_variant`
  and `015_normalize_search_events_partitions` → `015_normalize_partitions`
  (Alembic's `alembic_version.version_num` is `VARCHAR(32)`), scoped
  `RERANKER_MOCK_MODE` to stack jobs in `nightly.yml`, and aligned the
  `/search/click` producer with a shared test-only Redis Stream fixture.
  Added regression guards for Alembic `server_default` expressions, revision ID
  length and the nightly job env isolation (`tests/unit/test_ci_guards_test.py`).
- Partition management: `SearchEventQueries.list_partitions` now reads
  `relpartbound` from child partitions instead of the parent (whose bound is
  `NULL`), and accepts timestamped literal bounds.
- E2E/chaos test fixtures: e2e PostgreSQL testcontainer uses
  `pgvector/pgvector:pg16` with the `vector` extension; chaos tests share a
  session event loop with their session-scoped async fixtures. Nightly E2E DoD
  and weekly chaos now stub `EmbeddingService._encode` with deterministic CPU
  vectors (`tests/ml_stub.py`) and disable FastText auto-download in CI, so
  HF Hub 429 / FastText 403 no longer turn `POST /search` into 504; e2e
  `TRUNCATE` uses `text()`, `wired_app*` fixtures match test unpacking, the
  testcontainer Qdrant client is wired into `/search`, and `chaos_metrics` is a
  callable collector. Regression guards added to `test_ci_guards_test.py`.

## [0.1.0] - 2026-12-27

### Added
- Dual-channel hybrid search: PostgreSQL 16 lexical (`tsvector` + `pg_trgm`) and
  Qdrant 1.x vector (`bge-m3`, 1024-dim) channels with RRF / weighted fusion,
  cross-encoder rerank, speculative rerank and MMR diversification.
- Transactional outbox with reconciler worker, circuit breaker, degraded mode,
  adaptive throttle and dead-letter digest.
- API key authentication and tenant isolation (`PS-01`), API hardening
  (CORS, security headers, rate limiting, sanitized errors; `PS-02`).
- Privacy/PII controls: keyed-HMAC query hashing, log redaction and retention
  checks (`PS-03`), real document-embedding personalization (`PS-04`) and
  GDPR endpoints (`PS-06`), incremental facets (`PS-07`).
- OpenTelemetry tracing, Prometheus metrics, 8 Grafana dashboards, A/B framework,
  shadow traffic and nightly offline eval with a regression gate.
- PR/nightly CI and supply-chain security checks (`PS-09`, `PS-10`, `PS-11`):
  lint, strict mypy, unit/integration/contract/e2e/chaos suites, coverage gate,
  Python 3.11/3.12 matrix, pip-audit, gitleaks, Trivy and CycloneDX SBOM.
- Unified package version, Apache-2.0 license metadata and tag-based release
  workflow (`PS-12`).

### Changed
- Aligned `pyproject.toml` license with `LICENSE` and README (Apache-2.0);
  replaced per-push prereleases with tag-based stable releases.

[Unreleased]: https://github.com/Reider85/OriaHS/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/Reider85/OriaHS/releases/tag/v0.1.0
