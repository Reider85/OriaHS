# 🤝 Contributing to OriaHS

Thank you for your interest in **OriaHS**! This document describes how to participate in development — from local setup to merging a pull request.

> 📐 The project follows a **phase-based methodology** (MVP → Critical → Production-Ready → Improvements) built on a TRIZ-driven architecture. Before contributing, please review [`analitics/ROADMAP.md`](./analitics/ROADMAP.md) and [`analitics/ARCHITECT.md`](./analitics/ARCHITECT.md).

---

## 📑 Table of contents

- [Code of conduct](#-code-of-conduct)
- [How to report a bug](#-how-to-report-a-bug)
- [How to propose a feature](#-how-to-propose-a-feature)
- [Development environment](#-development-environment)
- [Code standards](#-code-standards)
- [Phase-based development](#-phase-based-development)
- [Testing and Definition of Done](#-testing-and-definition-of-done)
- [Commit convention](#-commit-convention)
- [Pull Request process](#-pull-request-process)
- [Releases and versioning](#-releases-and-versioning)
- [Adding new TRIZ-gates](#-adding-new-triz-gates)
- [Documentation structure](#-documentation-structure)

---

## 🧭 Code of conduct

Participation in the project is governed by principles of respect and constructive criticism. All contributors are expected to:

- 🤝 **Respect** different levels of expertise and approaches.
- 🎯 **Be constructive** in reviews and discussions — criticize the code, not the person.
- 📚 **Be open** to learning and knowledge sharing.
- 🔍 **Take responsibility** for your code — bugs are fixed by the author who introduced them, or in coordination with them.

Unacceptable: toxic behavior, insults, discrimination, spam in issues/PRs.

---

## 🐛 How to report a bug

Before creating an issue:

1. **Search existing issues** — the bug may already be reported.
2. **Reproduce on a fresh `main`** — the bug may already be fixed.
3. **Run the DoD check** of the corresponding phase:
   ```bash
   ./scripts/run_dod_check.sh              # MVP
   ./scripts/run_dod_check_critical.sh     # Critical
   ```

Create an issue using the template:

```markdown
**Bug description**
A clear description of what is going wrong.

**Reproduction**
1. Brought up the stack via `./scripts/infra_up.sh`
2. Called `POST /search` with body {...}
3. Got a 500 / wrong result / etc.

**Expected behavior**
What should have happened.

**Environment**
- OS: [Ubuntu 22.04 / macOS 14 / WSL2]
- Python: [3.11.x]
- Docker: [24.x]
- Phase: [MVP / Critical / Production-Ready]
- Branch / commit: [main @ abc123]

**Logs / metrics**
- Structured JSON logs with `trace_id`
- Grafana dashboard screenshot (if relevant)
```

---

## 💡 How to propose a feature

Before writing code:

1. **Check `analitics/ROADMAP.md`** — the feature may already be planned in one of the phases (MVP/Critical/Production-Ready/Improvements).
2. **Check `analitics/BACKLOG.md`** — the task may have status `pending` / `blocked` / `optional` (trigger-based).
3. **Open a discussion-issue** with `[DISCUSSION]` in the title — discuss the design before writing code.

If the feature belongs to Improvements (IM-XX), check the trigger — the time may not have come yet.

---

## 🛠 Development environment

### Requirements

- **Python 3.11+** (3.12 recommended)
- **uv** (package manager) — [installation](https://docs.astral.sh/uv/getting-started/installation/)
- **Docker** + **Docker Compose** v2
- **Git** (with `user.name` and `user.email` configured)
- Optional: GPU (CUDA 12+) for `bge-m3` inference (without GPU — dev mode with CPU embeddings).

### Setup

```bash
# 1. Clone the repository
git clone https://github.com/reider85/OriaHS.git
cd OriaHS

# 2. Install dependencies
uv sync

# 3. Copy .env
cp .env.example .env
#   Edit ports if needed

# 4. Bring up the infrastructure
./scripts/infra_up.sh

# 5. Run the API locally (hot-reload)
uv run uvicorn app.main:app --reload --port 8000
```

Verify:
```bash
curl http://localhost:8000/health/live
# Expected response: {"status":"alive"}
```

### Alternative setup (fully in Docker)

```bash
./scripts/infra_up.sh --rebuild
# API will be available on API_PORT (default 8000)
```

---

## 🎨 Code standards

### Python

- **Version:** 3.11+ (uses `X | None`, `list[T]`, `dict[K, V]` typing).
- **Async-first:** async SQLAlchemy only (asyncpg). No sync engine.
- **Typing:** strict mypy, no `Any` without a good reason.
- **Style:** `ruff` (config in `pyproject.toml`).
- **Imports:** `isort`-compatible (via `ruff`).

```bash
uv run ruff check app/ tests/ scripts/
uv run ruff format app/ tests/ scripts/
uv run mypy app/
```

### Module structure

- `app/api/routes/` — FastAPI routes, thin, delegate to services.
- `app/services/` — business logic, not HTTP-dependent.
- `app/db/models/` — SQLAlchemy models, synced with `alembic/versions/`.
- `app/observability/` — metrics, tracing, logging.
- `tests/` — `unit/`, `integration/`, `e2e/`, `contract/`, `chaos/`.

### Configuration

- ✅ All parameters go through `pydantic-settings` (`app/config.py`).
- ✅ No hardcoded ports/hosts/URLs.
- ✅ `.env.example` — canonical list of all env variables.
- ❌ Do not commit `.env`.

### DB migrations

- ✅ Only through Alembic (`alembic/versions/`).
- ✅ Idempotent (repeated `upgrade head` does not fail).
- ✅ With `downgrade()` (rollback must work down to `base`).
- ✅ Async engine (`asyncpg`), no sync operations.

```bash
# Create a new migration
uv run alembic revision --autogenerate -m "007_my_feature"

# Apply
uv run alembic upgrade head

# Roll back
uv run alembic downgrade -1
```

---

## 🏗 Phase-based development

OriaHS follows a strict phase model. This means:

### Principles

1. **Each phase is a self-contained deliverable.** After completing a phase, the system remains operationally correct.
2. **The next phase does not modify the contract of the previous one.** For example, learned ranking (Improvements) uses `search_events` from Production-Ready but does not change the table schema.
3. **TRIZ-gates are embedded from day one**, not "later".
4. **Do not mix tasks from different phases in a single PR.**

### Task identifiers

| Prefix | Phase | Example |
|---|---|---|
| `P-XX` | MVP | P-00, P-01, ..., P-17 |
| `C-XX` | Critical | C-00, C-01, ..., C-14 |
| `PR-XX` | Production-Ready | PR-00, PR-01, ..., PR-15 |
| `IM-XX` | Improvements (trigger-based) | IM-01, ..., IM-13 |
| `PS-XX` | Production Stage hardening | PS-01, ..., PS-20 ([`analitics/PROD-STAGE-PROMPTS.md`](./analitics/PROD-STAGE-PROMPTS.md)) |

### What to do when you take a task

1. **Find the task in [`analitics/BACKLOG.md`](./analitics/BACKLOG.md)** — check its dependencies (`Depends on`).
2. **Check the corresponding `*-PROMPTS.md`** — the detailed spec is there.
3. **Make sure dependencies are completed** — otherwise the task is `blocked`.
4. **Create a branch** `feat/P-XX-description` / `feat/C-XX-description` / `feat/PR-XX-description`.
5. **Implement, verify DoD**, open a PR with the Task ID in the title.

---

## 🧪 Testing and Definition of Done

### What to run before a PR

```bash
# Linters
uv run ruff check app/ tests/ scripts/
uv run ruff format --check app/ tests/ scripts/

# Type checking
uv run mypy app/

# Tests (unit + integration + e2e)
uv run pytest

# Documentation links (PS-19)
python scripts/check_markdown_links.py

# DoD checks of the corresponding phase
./scripts/run_dod_check.sh              # MVP DoD (P-17)
./scripts/run_dod_check_critical.sh     # Critical DoD (C-14) + NFR
./scripts/run_dod_check_stage.sh        # Stage DoD gate, fast (PS-20; Windows: .ps1)
./scripts/run_dod_check_stage.sh --full # Stage DoD gate, full (non-prod stack required)
```

See [`docs/stage_dod.md`](./docs/stage_dod.md) for the unified PS-20 gate flags, reports and Stage Exit Criteria. CI additionally runs `promtool check rules` (`.github/workflows/ci.yml`), supply-chain checks
(`pip-audit`, `gitleaks`, `Trivy`, Syft SBOM in `.github/workflows/security.yml`), installer smoke
tests, and full stack / e2e / chaos / nightly-eval suites in `.github/workflows/nightly.yml`.
Security fixes follow [`SECURITY.md`](./SECURITY.md) — **never** open a public issue for a
vulnerability. Every user-facing change needs an entry in [`CHANGELOG.md`](./CHANGELOG.md), and
task statuses in [`analitics/BACKLOG.md`](./analitics/BACKLOG.md) must reflect test/CI evidence
(never mark `done` without green tests/CI; see PS-19).

### Test structure

| Directory | What it covers | When to write |
|---|---|---|
| `tests/unit/` | Module business logic in isolation | always for new functions |
| `tests/integration/` | Interaction with PG / Qdrant / Redis | for a new API endpoint |
| `tests/e2e/` | Full DoD scenarios | for tasks from `*-PROMPTS.md` |
| `tests/contract/` | Schema drift (`QdrantPayload` ↔ `documents`) | when changing payload or schema |
| `tests/chaos/` | Resilience to fault injection | for PR-09 and extensions |

### Definition of Done (DoD)

Each phase has its own DoD check (see `ROADMAP.md`):

- **MVP DoD** — `POST /index` creates a document in PG and (≤ 30 sec) in Qdrant; `POST /search` returns RRF-fused results; the reconciler restores sync on Qdrant failure; Prometheus metrics are published; dead records appear in the digest; the fast-path fires.
- **Critical DoD** — Cross-encoder lifts nDCG@10 by 5–10%; the circuit breaker automatically disables rerank on degradation; nightly eval catches regressions; the API stays available when Qdrant goes down; `wait_for_index` correctly reports `pending → done`; push-down filters give a 3–5× speedup.
- **Production-Ready DoD** — `profile_vector` updates on click; A/B sticky by `user_id`; OTel traces in Tempo with trace↔log correlation; `search_events` is partitioned and archived; embedding-model changes are zero-downtime; shadow traffic is logged in `search_events.variant`; chaos weekly is green; adaptive K changes at runtime.

**A PR will not be merged if the DoD check of the corresponding phase is not green.**

### NFR targets

| Parameter | MVP | Critical | Production-Ready |
|---|---|---|---|
| Latency p99 `/search` (no rerank) | ≤ 200 ms | ≤ 150 ms | ≤ 120 ms |
| Latency p99 `/search` (with rerank) | — | ≤ 350 ms | ≤ 350 ms |
| Indexing throughput | ≥ 500 doc/min | ≥ 1000 doc/min | ≥ 2000 doc/min |
| Search throughput | ≥ 100 RPS | ≥ 200 RPS | ≥ 500 RPS |
| SLA | 99% | 99.5% | 99.9% |
| Lag PG↔Qdrant | ≤ 30 s | ≤ 10 s | ≤ 5 s |
| `embedding_cache_hit_rate` | ≥ 40% | ≥ 50% | ≥ 60% |

---

## 📝 Commit convention

We use [Conventional Commits](https://www.conventionalcommits.org/) with a Task ID:

```
<type>(<scope>): <subject>

<body>

<footer>
```

### Types

| Type | When to use |
|---|---|
| `feat` | New feature (P-XX, C-XX, PR-XX, IM-XX) |
| `fix` | Bugfix |
| `docs` | Documentation (ARCHITECT, ROADMAP, README, CONTRIBUTING) |
| `chore` | Routine tasks (dependencies, CI, scripts) |
| `refactor` | Refactoring without behavior change |
| `test` | New tests or fixes to existing ones |
| `perf` | Performance optimization |
| `ci` | Changes to `.github/workflows/` |

### Examples

```bash
feat: implement PR-15 negative cache for embeddings (Redis null cache TTL 60s)

- Extend app/embedding/cache.py with null-cache for broken inputs
- TTL 60s, key prefix `nhash:{sha256}:{model_name}`
- Unit tests in tests/unit/test_embedding_cache.py
- Refs: ROADMAP §5.2.15, ARCHITECT §5.3 (TRIZ §16)

Closes #42
```

```bash
fix: C-03 circuit breaker half-open state not reopening after timeout

- Fix rolling window computation (60s boundary)
- Add regression test tests/unit/test_circuit_breaker.py::test_reopen_after_60s
- Refs: ARCHITECT §6.6
```

```bash
docs: optimize AGENTS.md for agent efficiency (20/80)

- Compress verbose sections, keep actionable instructions
- Update phase status table
```

### Rules

- ✅ **Subject ≤ 72 characters**, in the imperative mood (`add` not `added`), lowercase, no trailing period.
- ✅ **Body** — what and why, not how (the diff shows how).
- ✅ **Footer** — references to `ROADMAP §`, `ARCHITECT §`, `Closes #issue`.
- ❌ Do not commit `print()` debugging, `.env`, secrets, `node_modules/`, `__pycache__/`.

---

## 🔄 Pull Request process

### Before creating a PR

1. ✅ Create a branch from a fresh `main`:
   ```bash
   git checkout main && git pull
   git checkout -b feat/PR-XX-my-feature
   ```
2. ✅ Run the linters and tests (see above).
3. ✅ Run the DoD check of the corresponding phase.
4. ✅ If you change the API/schema — update `.env.example`, `app/config.py`, the migrations.
5. ✅ If you add a metric — update the Grafana dashboard and observe the label policy in [`docs/observability.md`](./docs/observability.md).
6. ✅ If you change `QdrantPayload` — update the schema drift contract tests.
7. ✅ If you touch docs or add links — `python scripts/check_markdown_links.py` must pass.
8. ✅ If you change user-facing behavior or statuses — update [`CHANGELOG.md`](./CHANGELOG.md) and [`analitics/BACKLOG.md`](./analitics/BACKLOG.md) with evidence; for security issues follow [`SECURITY.md`](./SECURITY.md).

### PR template

```markdown
## 📋 Description

Implements [Task ID] from phase [MVP / Critical / Production-Ready / Production Stage (PS-XX)].
Refs: `analitics/ROADMAP.md` §X.X, `analitics/ARCHITECT.md` §X.X.

## 🔧 What changed

- [x] New module `app/...`
- [x] Migration `00X_name`
- [x] Tests `tests/...`
- [x] Updated `.env.example`
- [x] Updated Grafana dashboard

## ✅ DoD check

- [x] `uv run ruff check app/ tests/ scripts/` — green
- [x] `uv run mypy app/` — green
- [x] `uv run pytest` — green
- [x] `python scripts/check_markdown_links.py` — green (for doc/link changes)
- [x] `./scripts/run_dod_check_critical.sh` — green (for the Critical phase)
- [x] `./scripts/run_dod_check_stage.sh` — green (PS-20 stage gate; `--full` for release acceptance)
- [x] NFR target verified manually (latency p99 on dataset X = Y ms)

## 📸 Screenshots / metrics

(Optional: Grafana dashboard, trace in Tempo, eval job output)

## 📝 Notes for reviewers

(Any nuances the reviewer should know)
```

### Review process

1. **At least 1 approval** from a maintainer.
2. **CI green** — all checks must pass.
3. **Squash-and-merge** — one commit on `main` with the PR title.
4. After merging — **update the task status in `analitics/BACKLOG.md`** (if the status changed).

### Branch naming

| Pattern | Example |
|---|---|
| `feat/P-XX-description` | `feat/P-13-alembic-init` |
| `feat/C-XX-description` | `feat/C-03-circuit-breaker` |
| `feat/PR-XX-description` | `feat/PR-15-negative-cache` |
| `feat/IM-XX-description` | `feat/IM-02-cascade-fusion` |
| `fix/...` | `fix/circuit-breaker-reopen` |
| `docs/...` | `docs/update-readme` |
| `chore/...` | `chore/update-deps` |

---

## 🚀 Releases and versioning

OriaHS follows [Semantic Versioning 2.0.0](https://semver.org/spec/v2.0.0.html) and
[Keep a Changelog](./CHANGELOG.md):

- `__version__` in `app/__init__.py` is the single source of truth; `pyproject.toml`
  derives the package version from it via hatchling dynamic versioning.
- Add a `[Unreleased]` entry under the matching category in [`CHANGELOG.md`](./CHANGELOG.md)
  for every user-facing change in a PR.
- Releases are created only by pushing a `vX.Y.Z` tag from `main`. The workflow checks
  that the tag equals `v{__version__}` before creating a stable GitHub Release;
  ordinary pushes and PRs never publish a release.

---

## 🧩 Adding new TRIZ-gates

The project actively uses TRIZ principles (Altshuller's 40 inventive principles). If your PR implements a new TRIZ-gate:

1. **Identify the principle** — which of the 40 principles applies.
2. **Document it in `analitics/ARCHITECT.md`** — add an entry to the TRIZ analysis of the corresponding section.
3. **Update `analitics/ROADMAP.md` §10** — TRIZ-gates by phase.
4. **Update `analitics/BACKLOG.md`** — in the TRIZ-gates table.
5. **Mention it in the PR** — `"Refs: TRIZ §<N> (<principle_name>)"`.

Example entry in the TRIZ analysis:

```markdown
**Applied principles:**
- **Principle 11 (Cushion in advance):** the `dead` state + digest aggregator —
  a "shock absorber" for unrecoverable errors that prevents them from clogging the queue.
```

---

## 📚 Documentation structure

When changing the architecture or adding a component — update the corresponding file:

| File | What it describes | When to update |
|---|---|---|
| [`analitics/ARCHITECT.md`](./analitics/ARCHITECT.md) | Architecture spec | when changing the data schema, contracts, flow |
| [`analitics/ROADMAP.md`](./analitics/ROADMAP.md) | Roadmap across 4 phases | when adding/changing a phase, exit criteria |
| [`analitics/BACKLOG.md`](./analitics/BACKLOG.md) | Consolidated task backlog | when changing a task's status |
| [`analitics/MVP-PROMPTS.md`](./analitics/MVP-PROMPTS.md) | Prompts P-00..P-17 | when adding a new MVP task (rare) |
| [`analitics/CRITICAL-PROMPTS.md`](./analitics/CRITICAL-PROMPTS.md) | Prompts C-00..C-14 | when adding a new Critical task |
| [`analitics/PROD-PROMPTS.md`](./analitics/PROD-PROMPTS.md) | Prompts PR-00..PR-15 | when adding a new Production-Ready task |
| [`analitics/PROD-STAGE-PROMPTS.md`](./analitics/PROD-STAGE-PROMPTS.md) | Production Stage hardening prompts PS-01..PS-20 | when closing production-readiness gaps or release/distribution tasks |
| [`analitics/BUGFIXES-PROMPTS.md`](./analitics/BUGFIXES-PROMPTS.md) | Bugfix prompts | for non-standard bugfixes |
| [`README.md`](./README.md) | External overview | when changing features, stack, quick start |
| [`AGENTS.md`](./AGENTS.md) | Guide for AI agents | when changing agent processes |
| [`SECURITY.md`](./SECURITY.md) | Supported versions, private disclosure, SLA, supply-chain | when changing security policy or dependencies |
| [`CHANGELOG.md`](./CHANGELOG.md) | Release history and SemVer rules | for every user-facing change |

---

## ❓ Questions

- 💬 **Discussion issue** — open an issue with `[DISCUSSION]` for architectural questions.
- 🐛 **Bug issue** — for bugs.
- ✨ **Feature issue** — for feature proposals (after checking `BACKLOG.md`).
- 🔒 **Security** — for vulnerability reports, follow [`SECURITY.md`](./SECURITY.md) (private disclosure, do not open a public issue for a security bug).

---

## 🙏 Acknowledgements

Thanks to all contributors who make OriaHS better! Your work is valued.

Maintainer: **[Reider85 / Vasiliy Zhila](https://github.com/Reider85)**

---

<div align="center">

**Made with ❤️ for hybrid search**

[← Back to README](./README.md) · [Apache 2.0 License](./LICENSE)

</div>
