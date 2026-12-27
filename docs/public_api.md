# Public API (`oriahs.*`) — PS-13

Starting with PS-13, OriaHS is distributed as the `oriahs` PyPI package with a
stable public facade. The legacy `app` package is shipped alongside it for
backwards compatibility, but **is an internal API** and may change in any
minor release.

## Stability policy

| Namespace | Contract | Guidance |
|---|---|---|
| `oriahs.*` | Public, semver-governed | Safe to import in downstream code; breaking changes require a MAJOR release. |
| `app.*` | Internal implementation | Used by the CLI, Alembic migrations and tests; no stability guarantees. |

The package version has a single source of truth: `__version__` in
`app/__init__.py`, read by hatchling dynamic versioning and re-exported as
`oriahs.__version__`.

## Exported symbols

```python
import oriahs

oriahs.__version__: str
oriahs.create_app          # -> FastAPI application factory
oriahs.get_settings        # -> AppConfig (pydantic-settings, env > .env)
oriahs.AppConfig           # root settings bundle
oriahs.AuthContext         # authenticated principal (PS-01)
oriahs.SearchRequest       # POST /search request schema (extra="forbid")
oriahs.SearchResponse      # POST /search response schema (extra="forbid")
oriahs.IndexRequest        # POST /index request schema (extra="forbid")
oriahs.IndexResponse       # POST /index response schema (extra="forbid")
```

`oriahs` and `app` both ship `py.typed` (PEP 561) and pass strict mypy.

## Console scripts

| Command | Purpose |
|---|---|
| `oriahs`, `oriahs-api` | `version`, `serve [--host --port --reload --workers]` |
| `oriahs-eval` | Nightly offline evaluation job (C-07) |
| `oriahs-migrate` | Embedding model migration CLI (PR-07) |
| `oriahs-init-qdrant` | Idempotent Qdrant collection init from `qdrant_collections.yaml` (P-04) |
| `oriahs-manage-api-keys` | Create/revoke/list API keys (PS-01) |

`python -m oriahs version` works as well. Existing invocations
`uvicorn app.main:app`, `python -m app.eval`, `python -m app.migration` and
`python scripts/*.py` remain supported.

## Installation extras

Base `pip install oriahs` installs only the core API dependencies. Heavy stacks
are opt-in:

| Extra | Dependencies | Needed for |
|---|---|---|
| `embedding` | `sentence-transformers` | bge-m3 query/document vectorization |
| `rerank` | `FlagEmbedding` (pulls `torch`) | bge-reranker-v2-m3 cross-encoder rerank |
| `eval` | `scikit-learn`, `pyarrow`, `boto3` | offline eval / Parquet + S3 archive |
| `langid` | `fasttext-wheel`, `cyrtranslit` | FastText language ID, Cyrillic transliteration |
| `all` | union of the above | full production feature set (used by the Docker image) |

For a full deployment use `pip install "oriahs[all]"` or the GHCR image.
