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
- _(no unreleased changes yet)_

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
