# Plan: make CI genuinely green + verify releases/tags

Status: in progress (build mode execution)

## Baseline (from `gh` API + local ruff/mypy)
- `main` = ad1e259, clean, synced with origin.
- Remote tags: v0.1.1+sha.2dbf5f0, v0.1.2+sha.ad1e259. Releases: 2 prerelease + draft v0.1.0.
- Workflow-level green but masked by `continue-on-error`:
  - ruff: 297 errors (app 174, tests 54, scripts 69).
  - mypy strict: 162 errors / 32 files.
  - integration: 1 error (deadlock on `DROP TABLE search_events`), 110 passed.
- Local ruff panic on `scripts/` was a stale `.ruff_cache` Windows bug; fixed by deleting cache.

## Phases
1. Lint: `ruff check --fix` + `ruff format` (auto), then manual fixes (F821 real bugs first).
2. Typecheck: pyproject `ignore_missing_imports` overrides for untyped libs; fix real mypy errors.
3. Integration: register `integration` marker; fix conftest teardown deadlock (drain background tasks).
4. Remove `continue-on-error: true` + `(advisory)` from ci.yml and critical-dod.yml.
5. Verify releases/tags unchanged; add CI badge to README.
6. Verify: lint -> typecheck -> unit; push; check each job conclusion via `gh api .../jobs`.
