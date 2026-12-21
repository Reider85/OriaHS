#!/usr/bin/env python3
"""Демонстрация 50 сценариев гибридного поиска через HTTP API.

Скрипт сам качает/проверяет cross-encoder ``BAAI/bge-reranker-v2-m3``,
проверяет, что запущенный API реально использует его (не mock-режим, не
открытый circuit breaker), сидирует демо-корпус через ``POST /index`` и
прогоняет 50 запросов ``POST /search`` с ``rerank=true``.

Результат: по строке на сценарий в консоли + JSON-отчёт.

Usage:
    uv run python scripts/demo_hybrid_search.py
    uv run python scripts/demo_hybrid_search.py --model-scope docker
    uv run python scripts/demo_hybrid_search.py --check-model-only
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import RerankerConfig  # noqa: E402

TENANT_ID = "550e8400-e29b-41d4-a716-446655440000"
OTHER_TENANT_ID = "550e8400-e29b-41d4-a716-446655442222"
DEMO_USER_ID = "550e8400-e29b-41d4-a716-446655441001"
EXPERIMENT_ID = "demo-ab-hybrid-rerank"
CREATED_AFTER = (datetime.now(UTC) - timedelta(days=30)).isoformat()

MODEL_FILE_PATTERNS = [
    "config.json",
    "tokenizer.json",
    "tokenizer_config.json",
    "special_tokens_map.json",
    "vocab.txt",
    "sentencepiece.bpe.model",
    "model.safetensors",
    "pytorch_model.bin",
    "flax_model.msgpack",
]
WEIGHT_FILES = ("model.safetensors", "pytorch_model.bin", "flax_model.msgpack")

DOCKER_CHECK_CODE = (
    "import glob, os, sys; "
    "root = os.path.join(os.environ.get('HF_HOME', os.path.expanduser('~/.cache/huggingface')), "
    "'hub', 'models--' + sys.argv[1].replace('/', '--')); "
    "weights = ('model.safetensors', 'pytorch_model.bin', 'flax_model.msgpack'); "
    "ok = [p for p in glob.glob(os.path.join(root, 'snapshots', '*')) "
    "if os.path.isfile(os.path.join(p, 'config.json')) and any("
    "os.path.isfile(os.path.join(p, w)) and os.path.getsize(os.path.join(p, w)) > 0 "
    "for w in weights)]; "
    "print(ok[0] if ok else ''); sys.exit(0 if ok else 3)"
)
DOCKER_DOWNLOAD_CODE = (
    "import sys; from huggingface_hub import snapshot_download; "
    "print(snapshot_download(sys.argv[1], allow_patterns=sys.argv[2].split(',')))"
)


class DemoError(RuntimeError):
    """Фатальная проблема: без реранк-модели демо бессмысленно."""


# ---------------------------------------------------------------------------
# Демо-корпус
# ---------------------------------------------------------------------------

DOCS: list[dict[str, Any]] = [
    {
        "title": "Настройка гибридного поиска",
        "content": "Гибридный поиск объединяет лексический канал PostgreSQL и векторный канал Qdrant.",
        "language": "ru",
        "tags": ["guide", "hybrid", "news"],
        "attributes": {"category": "AI", "source": "demo"},
    },
    {
        "title": "Hybrid search architecture",
        "content": "Hybrid search fuses lexical BM25 with dense vector similarity using RRF.",
        "language": "en",
        "tags": ["guide", "hybrid", "tech"],
        "attributes": {"category": "AI", "source": "demo"},
    },
    {
        "title": "Qdrant configuration best practices",
        "content": "Qdrant collection documents uses HNSW, cosine distance and payload indexes.",
        "language": "en",
        "tags": ["infra", "qdrant", "tech"],
        "attributes": {"category": "Infra", "source": "demo"},
    },
    {
        "title": "Embedding models comparison",
        "content": "bge-m3 produces 1024-dim multilingual embeddings for the vector channel.",
        "language": "en",
        "tags": ["ml", "embeddings", "tech"],
        "attributes": {"category": "ML", "source": "demo"},
    },
    {
        "title": "FastAPI async patterns",
        "content": "FastAPI routes are async end-to-end with SQLAlchemy async sessions.",
        "language": "en",
        "tags": ["guide", "api", "tech"],
        "attributes": {"category": "Docs", "source": "demo"},
    },
    {
        "title": "PostgreSQL vector extension",
        "content": "PostgreSQL 16 with pgvector extension stores source documents and tsvector.",
        "language": "en",
        "tags": ["infra", "postgres", "tech"],
        "attributes": {"category": "Infra", "source": "demo"},
    },
    {
        "title": "Redis cache strategies",
        "content": "Redis caches query embeddings, content hashes and facet aggregations.",
        "language": "en",
        "tags": ["infra", "redis", "tech"],
        "attributes": {"category": "Infra", "source": "demo"},
    },
    {
        "title": "Alembic migration patterns",
        "content": "Alembic migrations are idempotent and always provide a downgrade path.",
        "language": "en",
        "tags": ["guide", "db", "tech"],
        "attributes": {"category": "Docs", "source": "demo"},
    },
    {
        "title": "Pydantic settings validation",
        "content": "Pydantic settings load configuration from environment and .env files.",
        "language": "en",
        "tags": ["guide", "api", "tech"],
        "attributes": {"category": "Docs", "source": "demo"},
    },
    {
        "title": "Sentence transformers usage",
        "content": "Sentence transformers encode documents for semantic similarity search.",
        "language": "en",
        "tags": ["ml", "embeddings", "tech"],
        "attributes": {"category": "ML", "source": "demo"},
    },
    {
        "title": "Cross-encoder reranker",
        "content": "bge-reranker-v2-m3 reranks the top candidates after fusion.",
        "language": "en",
        "tags": ["ml", "rerank", "tech"],
        "attributes": {"category": "ML", "source": "demo"},
    },
    {
        "title": "Weighted fusion algorithm",
        "content": "Weighted fusion combines alpha times BM25 with cosine similarity.",
        "language": "en",
        "tags": ["guide", "fusion", "tech"],
        "attributes": {"category": "AI", "source": "demo"},
    },
    {
        "title": "Circuit breaker pattern",
        "content": "Circuit breaker opens on reranker errors and latency spikes.",
        "language": "en",
        "tags": ["guide", "reliability", "tech"],
        "attributes": {"category": "Infra", "source": "demo"},
    },
    {
        "title": "Speculative rerank optimization",
        "content": "Speculative rerank overlaps cross-encoder inference with the vector query.",
        "language": "en",
        "tags": ["ml", "rerank", "tech"],
        "attributes": {"category": "ML", "source": "demo"},
    },
    {
        "title": "Offline evaluation metrics",
        "content": "Nightly eval measures Recall@10, nDCG@10 and MRR with a regression gate.",
        "language": "en",
        "tags": ["ml", "eval", "tech"],
        "attributes": {"category": "ML", "source": "demo"},
    },
    {
        "title": "Pushdown filters performance",
        "content": "Selective filters are pushed down to PostgreSQL before the Qdrant query.",
        "language": "en",
        "tags": ["infra", "qdrant", "tech"],
        "attributes": {"category": "Infra", "source": "demo"},
    },
    {
        "title": "Adaptive throttling",
        "content": "Adaptive throttle returns 202 when the outbox pending count is high.",
        "language": "en",
        "tags": ["guide", "reliability", "tech"],
        "attributes": {"category": "Infra", "source": "demo"},
    },
    {
        "title": "Degraded mode fallback",
        "content": "Degraded mode serves lexical results when Qdrant is unavailable.",
        "language": "en",
        "tags": ["guide", "reliability", "tech"],
        "attributes": {"category": "Infra", "source": "demo"},
    },
    {
        "title": "Observability metrics dashboard",
        "content": "Prometheus metrics and Grafana dashboards expose search and rerank health.",
        "language": "en",
        "tags": ["infra", "metrics", "news"],
        "attributes": {"category": "Infra", "source": "demo"},
    },
    {
        "title": "Grafana dashboard configuration",
        "content": "Grafana dashboards are provisioned from JSON with Prometheus datasource.",
        "language": "en",
        "tags": ["infra", "metrics", "tech"],
        "attributes": {"category": "Infra", "source": "demo"},
    },
    {
        "title": "TRIZ principles in software",
        "content": "TRIZ gates are embedded into the architecture from day one.",
        "language": "en",
        "tags": ["guide", "planning", "news"],
        "attributes": {"category": "Docs", "source": "demo"},
    },
    {
        "title": "Roadmap planning methodology",
        "content": "The roadmap defines maturity phases and trigger-based improvements.",
        "language": "en",
        "tags": ["guide", "planning", "tech"],
        "attributes": {"category": "Docs", "source": "demo"},
    },
    {
        "title": "MVP and Critical phase differences",
        "content": "Critical phase adds reranker, circuit breaker and offline evaluation.",
        "language": "en",
        "tags": ["guide", "planning", "tech"],
        "attributes": {"category": "Docs", "source": "demo"},
    },
    {
        "title": "Production ready features",
        "content": "Production ready phase adds personalization, A/B testing and MMR diversification.",
        "language": "en",
        "tags": ["guide", "planning", "tech"],
        "attributes": {"category": "Docs", "source": "demo"},
    },
    {
        "title": "Error handling patterns",
        "content": "Rerank failures degrade the response instead of returning HTTP 500.",
        "language": "en",
        "tags": ["guide", "reliability", "tech"],
        "attributes": {"category": "Docs", "source": "demo"},
    },
    {
        "title": "Logging best practices",
        "content": "Structured JSON logs carry request_id, tenant_id and trace_id.",
        "language": "en",
        "tags": ["guide", "metrics", "tech"],
        "attributes": {"category": "Docs", "source": "demo"},
    },
    {
        "title": "Testing strategies",
        "content": "Unit, integration, e2e and contract tests cover the hybrid search pipeline.",
        "language": "en",
        "tags": ["guide", "tech", "news"],
        "attributes": {"category": "Docs", "source": "demo"},
    },
    {
        "title": "Performance optimization",
        "content": "Cache hits and pushdown filters reduce p99 latency of search requests.",
        "language": "en",
        "tags": ["guide", "metrics", "tech"],
        "attributes": {"category": "Infra", "source": "demo"},
    },
]


# ---------------------------------------------------------------------------
# 50 сценариев (все с rerank=true)
# ---------------------------------------------------------------------------


def search_request(query: str, **overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "query": query,
        "tenant_id": TENANT_ID,
        "rerank": True,
        "top_k": 20,
        "timeout_ms": 2000,
        "explain": True,
    }
    body.update(overrides)
    return body


SCENARIOS: list[dict[str, Any]] = [
    {
        "id": 1,
        "group": "basic",
        "title": "RU точный термин",
        "request": search_request("гибридный поиск", explain=True),
    },
    {
        "id": 2,
        "group": "basic",
        "title": "EN точный термин",
        "request": search_request("qdrant configuration best practices", explain=True),
    },
    {
        "id": 3,
        "group": "basic",
        "title": "смешанный RU/EN",
        "request": search_request("гибридный hybrid search postgres"),
    },
    {
        "id": 4,
        "group": "basic",
        "title": "семантический парафраз",
        "request": search_request("как объединить текстовый и векторный поиск"),
    },
    {
        "id": 5,
        "group": "basic",
        "title": "опечатка (pg_trgm)",
        "request": search_request("qdrant configuraton best practices"),
    },
    {
        "id": 6,
        "group": "basic",
        "title": "одно слово",
        "request": search_request("qdrant"),
    },
    {
        "id": 7,
        "group": "basic",
        "title": "длинный запрос (adaptive K)",
        "request": search_request(
            "опиши подробно как настроить гибридный поиск в постгресе и квантре "
            "с перекрёстным реранжированием и проверкой качества на офлайн датасете"
        ),
    },
    {
        "id": 8,
        "group": "basic",
        "title": "цифры и версия",
        "request": search_request("PostgreSQL 16 vector extension"),
    },
    {
        "id": 9,
        "group": "basic",
        "title": "кириллица + латиница",
        "request": search_request("cross-encoder reranker для релевантности"),
    },
    {
        "id": 10,
        "group": "basic",
        "title": "запрос без результатов",
        "request": search_request("zzzzqxxx несуществующий документ 999999", explain=True),
    },
    {
        "id": 11,
        "group": "fusion",
        "title": "RRF по умолчанию",
        "request": search_request("hybrid search architecture", fusion="rrf", explain=True),
    },
    {
        "id": 12,
        "group": "fusion",
        "title": "weighted alpha=0.0",
        "request": search_request(
            "hybrid search", fusion="weighted", fusion_alpha=0.0, explain=True
        ),
    },
    {
        "id": 13,
        "group": "fusion",
        "title": "weighted alpha=0.3",
        "request": search_request(
            "hybrid search", fusion="weighted", fusion_alpha=0.3, explain=True
        ),
    },
    {
        "id": 14,
        "group": "fusion",
        "title": "weighted alpha=0.5",
        "request": search_request(
            "hybrid search", fusion="weighted", fusion_alpha=0.5, explain=True
        ),
    },
    {
        "id": 15,
        "group": "fusion",
        "title": "weighted alpha=1.0",
        "request": search_request(
            "hybrid search", fusion="weighted", fusion_alpha=1.0, explain=True
        ),
    },
    {
        "id": 16,
        "group": "fusion",
        "title": "top_k=1",
        "request": search_request("reranker model", top_k=1, explain=True),
    },
    {
        "id": 17,
        "group": "fusion",
        "title": "top_k=5",
        "request": search_request("reranker model", top_k=5, explain=True),
    },
    {
        "id": 18,
        "group": "fusion",
        "title": "top_k=50",
        "request": search_request("reranker model", top_k=50),
    },
    {
        "id": 19,
        "group": "filters",
        "title": "language=ru",
        "request": search_request("поиск", filters={"language": ["ru"]}, explain=True),
    },
    {
        "id": 20,
        "group": "filters",
        "title": "language=en",
        "request": search_request("search", filters={"language": ["en"]}, explain=True),
    },
    {
        "id": 21,
        "group": "filters",
        "title": "tags_any=[guide]",
        "request": search_request("fusion", filters={"tags_any": ["guide"]}),
    },
    {
        "id": 22,
        "group": "filters",
        "title": "tags_any=[news, tech]",
        "request": search_request("observability", filters={"tags_any": ["news", "tech"]}),
    },
    {
        "id": 23,
        "group": "filters",
        "title": "attributes.category=AI",
        "request": search_request(
            "fusion", filters={"attributes": {"category": "AI"}}, explain=True
        ),
    },
    {
        "id": 24,
        "group": "filters",
        "title": "created_after",
        "request": search_request("pipeline", filters={"created_after": CREATED_AFTER}),
    },
    {
        "id": 25,
        "group": "filters",
        "title": "комбинированный фильтр",
        "request": search_request(
            "reranker",
            filters={
                "language": ["en"],
                "tags_any": ["ml", "tech"],
                "attributes": {"category": "ML"},
            },
            explain=True,
        ),
    },
    {
        "id": 26,
        "group": "filters",
        "title": "фильтр без совпадений",
        "request": search_request(
            "search", filters={"attributes": {"category": "NoSuchCategory"}}, explain=True
        ),
    },
    {
        "id": 27,
        "group": "rerank",
        "title": "rerank + explain",
        "request": search_request("cross-encoder reranker", explain=True),
    },
    {
        "id": 28,
        "group": "rerank",
        "title": "rerank + weighted + explain",
        "request": search_request(
            "weighted fusion", fusion="weighted", fusion_alpha=0.7, explain=True
        ),
    },
    {
        "id": 29,
        "group": "rerank",
        "title": "rerank + top_k=5 + explain",
        "request": search_request("embedding models", top_k=5, explain=True),
    },
    {
        "id": 30,
        "group": "rerank",
        "title": "rerank + timeout_ms=50",
        "request": search_request("hybrid search", timeout_ms=50, explain=True),
    },
    {
        "id": 31,
        "group": "rerank",
        "title": "rerank + timeout_ms=2000",
        "request": search_request("hybrid search", timeout_ms=2000, explain=True),
    },
    {
        "id": 32,
        "group": "rerank",
        "title": "rerank + weighted alpha=0.8",
        "request": search_request(
            "pushdown filters", fusion="weighted", fusion_alpha=0.8, explain=True
        ),
    },
    {
        "id": 33,
        "group": "rerank",
        "title": "rerank + user_id (A/B)",
        "request": search_request("observability metrics", user_id=DEMO_USER_ID, explain=True),
    },
    {
        "id": 34,
        "group": "facets",
        "title": "facets=[tags]",
        "request": search_request("guide", facets=["tags"], facet_top_n=5),
    },
    {
        "id": 35,
        "group": "facets",
        "title": "facets=[attributes.category]",
        "request": search_request("tech", facets=["attributes.category"]),
    },
    {
        "id": 36,
        "group": "facets",
        "title": "facets=[tags, attributes.category]",
        "request": search_request("infra", facets=["tags", "attributes.category"]),
    },
    {
        "id": 37,
        "group": "facets",
        "title": "facet_top_n=3",
        "request": search_request("docs", facets=["tags"], facet_top_n=3),
    },
    {
        "id": 38,
        "group": "facets",
        "title": "facets + фильтр",
        "request": search_request(
            "search",
            filters={"language": ["en"]},
            facets=["attributes.category"],
            explain=True,
        ),
    },
    {
        "id": 39,
        "group": "personalization",
        "title": "personalize, холодный старт",
        "request": search_request(
            "hybrid search",
            user_id="550e8400-e29b-41d4-a716-446655449999",
            personalize=True,
            explain=True,
        ),
    },
    {
        "id": 40,
        "group": "personalization",
        "title": "personalize, после кликов",
        "request": search_request(
            "hybrid search", user_id=DEMO_USER_ID, personalize=True, explain=True
        ),
    },
    {
        "id": 41,
        "group": "personalization",
        "title": "context.device=mobile",
        "request": search_request(
            "search", user_id=DEMO_USER_ID, personalize=True, context={"device": "mobile"}
        ),
    },
    {
        "id": 42,
        "group": "personalization",
        "title": "context.time_of_day=evening",
        "request": search_request(
            "search", user_id=DEMO_USER_ID, personalize=True, context={"time_of_day": "evening"}
        ),
    },
    {
        "id": 43,
        "group": "personalization",
        "title": "context.session_id",
        "request": search_request(
            "search",
            user_id=DEMO_USER_ID,
            personalize=True,
            context={"device": "desktop", "session_id": "demo-session-1"},
        ),
    },
    {
        "id": 44,
        "group": "personalization",
        "title": "personalize + context + diversify",
        "request": search_request(
            "hybrid search",
            user_id=DEMO_USER_ID,
            personalize=True,
            diversify=True,
            context={"device": "tablet", "time_of_day": "morning"},
            explain=True,
        ),
    },
    {
        "id": 45,
        "group": "diversify",
        "title": "diversify lambda по умолчанию",
        "request": search_request("search", diversify=True, explain=True),
    },
    {
        "id": 46,
        "group": "diversify",
        "title": "diversify lambda=0.2",
        "request": search_request("search", diversify=True, diversify_lambda=0.2, explain=True),
    },
    {
        "id": 47,
        "group": "diversify",
        "title": "diversify lambda=0.9",
        "request": search_request("search", diversify=True, diversify_lambda=0.9, explain=True),
    },
    {
        "id": 48,
        "group": "diversify",
        "title": "diversify + rerank + explain",
        "request": search_request(
            "hybrid",
            fusion="weighted",
            fusion_alpha=0.6,
            diversify=True,
            explain=True,
        ),
    },
    {
        "id": 49,
        "group": "ab",
        "title": "experiment_id A/B",
        "request": search_request(
            "hybrid search", user_id=DEMO_USER_ID, experiment_id=EXPERIMENT_ID, explain=True
        ),
    },
    {
        "id": 50,
        "group": "combo",
        "title": "всё сразу",
        "request": search_request(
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
        ),
    },
]


# ---------------------------------------------------------------------------
# Rerank model gate
# ---------------------------------------------------------------------------


def dotenv_value(key: str, default: str | None = None) -> str | None:
    if key in os.environ:
        return os.environ[key]
    env_path = ROOT / ".env"
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            name, sep, value = line.strip().partition("=")
            if sep and name == key:
                return value.strip().strip('"').strip("'")
    return default


def cache_path(scope: str) -> Path:
    if scope == "docker":
        return Path("/cache/huggingface")
    raw = dotenv_value("HF_HOME", ".cache/huggingface") or ".cache/huggingface"
    path = Path(raw)
    return path if path.is_absolute() else (ROOT / path).resolve()


def host_snapshot_path(model_name: str, path: Path) -> str | None:
    repo_dir = path / "hub" / f"models--{model_name.replace('/', '--')}"
    snapshots = repo_dir / "snapshots"
    if not snapshots.is_dir():
        return None
    for snap in sorted(snapshots.iterdir(), reverse=True):
        config_ok = (snap / "config.json").is_file()
        weights_ok = any(
            (snap / name).is_file() and (snap / name).stat().st_size > 0 for name in WEIGHT_FILES
        )
        if config_ok and weights_ok:
            return str(snap)
    return None


def host_download(model_name: str, path: Path) -> None:
    os.environ["HF_HOME"] = str(path)
    os.environ.pop("HF_HUB_OFFLINE", None)
    os.environ.pop("TRANSFORMERS_OFFLINE", None)
    from huggingface_hub import snapshot_download

    try:
        snapshot_download(model_name, allow_patterns=MODEL_FILE_PATTERNS)
    except Exception as exc:
        raise DemoError(f"не удалось скачать модель {model_name}: {exc}") from exc


def docker_snapshot(model_name: str, local_only: bool) -> str | None:
    if local_only:
        code = DOCKER_CHECK_CODE
        extra: list[str] = []
    else:
        code = DOCKER_DOWNLOAD_CODE
        extra = [",".join(MODEL_FILE_PATTERNS)]
    result = subprocess.run(
        ["docker", "compose", "run", "--rm", "api", "python", "-c", code, model_name, *extra],
        cwd=ROOT,
        check=False,
        text=True,
    )
    if result.returncode != 0:
        if local_only:
            return None
        raise DemoError(
            "не удалось скачать модель внутри контейнера: "
            + (result.stderr or result.stdout or "")[-500:]
        )
    lines = [line for line in (result.stdout or "").splitlines() if line.strip()]
    return lines[-1] if lines else None


def ensure_rerank_model(scope: str, model_name: str) -> dict[str, Any]:
    path = cache_path(scope)
    started = time.monotonic()
    snapshot = (
        docker_snapshot(model_name, True)
        if scope == "docker"
        else host_snapshot_path(model_name, path)
    )
    was_downloaded = False
    if snapshot is None:
        print(f"Модель {model_name} не найдена в кэше ({path}), скачиваю...", flush=True)
        if scope == "docker":
            docker_snapshot(model_name, False)
            snapshot = docker_snapshot(model_name, True)
        else:
            host_download(model_name, path)
            snapshot = host_snapshot_path(model_name, path)
        was_downloaded = True
        if snapshot is None:
            raise DemoError(f"модель {model_name} отсутствует в кэше даже после скачивания")
        print(f"Модель скачана: {snapshot}", flush=True)
    else:
        print(f"Модель уже выкачана: {snapshot}", flush=True)
    return {
        "model": model_name,
        "scope": scope,
        "cache_path": str(path),
        "snapshot_path": snapshot,
        "was_downloaded": was_downloaded,
        "seconds": round(time.monotonic() - started, 2),
    }


# ---------------------------------------------------------------------------
# API: preflight, seed, проверка реранка, 50 сценариев
# ---------------------------------------------------------------------------


def preflight(client: httpx.Client) -> None:
    try:
        live = client.get("/health/live", timeout=10.0)
    except httpx.HTTPError as exc:
        raise DemoError(f"API недоступен по адресу {client.base_url}: {exc}") from exc
    if live.status_code != 200:
        raise DemoError(f"/health/live вернул {live.status_code}")
    ready = client.get("/health/ready", timeout=15.0)
    if ready.status_code != 200:
        raise DemoError(f"/health/ready вернул {ready.status_code}: {ready.text[:300]}")
    print("API готов (health/live + health/ready)", flush=True)


def seed(client: httpx.Client, wait_timeout: float) -> dict[str, Any]:
    tokens: list[str] = []
    doc_ids: list[str] = []
    statuses: dict[str, int] = {}
    errors: list[str] = []

    for index, spec in enumerate(DOCS, start=1):
        body = {
            "tenant_id": TENANT_ID,
            "external_ref": f"demo-doc-{index:02d}",
            "title": spec["title"],
            "content": spec["content"],
            "language": spec["language"],
            "tags": spec["tags"],
            "attributes": spec["attributes"],
        }
        try:
            response = client.post("/index", json=body, timeout=30.0)
        except httpx.HTTPError as exc:
            errors.append(f"doc {index}: {exc}")
            continue
        if response.status_code not in (201, 202):
            errors.append(f"doc {index}: HTTP {response.status_code} {response.text[:200]}")
            continue
        data = response.json()
        statuses[str(data.get("status"))] = statuses.get(str(data.get("status")), 0) + 1
        tokens.append(str(data["wait_for_index_token"]))
        doc_ids.append(str(data["doc_id"]))

    if errors:
        raise DemoError("ошибки сидирования: " + "; ".join(errors[:5]))

    pending = set(tokens)
    deadline = time.monotonic() + wait_timeout
    while pending and time.monotonic() < deadline:
        for token in list(pending):
            try:
                response = client.get(f"/index/status/{token}", timeout=10.0)
            except httpx.HTTPError:
                continue
            if response.status_code != 200:
                continue
            status = response.json().get("status")
            if status in ("done", "dead"):
                pending.discard(token)
        if pending:
            time.sleep(1.0)

    if pending:
        raise DemoError(
            f"{len(pending)} документов не синхронизировались в Qdrant за {wait_timeout:.0f}s"
        )

    print(f"Синхронизировано {len(tokens)} демо-документов: {statuses}", flush=True)
    return {"count": len(tokens), "statuses": statuses, "doc_ids": doc_ids}


def setup_interactions(client: httpx.Client, doc_ids: list[str]) -> dict[str, Any]:
    clicked = 0
    for position, doc_id in enumerate(doc_ids[:3], start=1):
        body = {
            "user_id": DEMO_USER_ID,
            "tenant_id": TENANT_ID,
            "query": "гибридный поиск",
            "clicked_doc_id": doc_id,
            "position": position,
        }
        try:
            response = client.post("/search/click", json=body, timeout=15.0)
        except httpx.HTTPError:
            continue
        if response.status_code == 200:
            clicked += 1

    experiment = "skipped"
    body = {
        "experiment_id": EXPERIMENT_ID,
        "description": "demo rrf vs weighted with rerank",
        "variants": {
            "rrf": {"fusion": "rrf", "rerank": True},
            "weighted": {"fusion": "weighted", "fusion_alpha": 0.7, "rerank": True},
        },
        "weights": [0.5, 0.5],
        "start_date": date.today().isoformat(),
    }
    try:
        response = client.post("/experiments", json=body, timeout=15.0)
        experiment = "created" if response.status_code == 201 else f"HTTP {response.status_code}"
    except httpx.HTTPError as exc:
        experiment = f"error: {exc}"

    return {"clicks_logged": clicked, "experiment": experiment}


def probe_rerank(client: httpx.Client) -> dict[str, Any]:
    response = client.post(
        "/search",
        json=search_request("qdrant", top_k=5, timeout_ms=2000, explain=True),
        timeout=60.0,
    )
    if response.status_code != 200:
        raise DemoError(f"пробный /search вернул {response.status_code}: {response.text[:300]}")
    data = response.json()
    hits = data.get("hits") or []
    debug = (hits[0].get("debug") or {}) if hits else {}
    if not hits:
        raise DemoError("пробный /search вернул 0 hit — реранк проверить нельзя")
    if debug.get("rerank_degraded"):
        raise DemoError("пробный /search: rerank_degraded=true (circuit breaker или таймаут)")
    if not debug.get("rerank_applied"):
        raise DemoError(
            "пробный /search: rerank_applied=false "
            "(RERANK_ENABLED=false, RERANKER_MOCK_MODE или отсутствует реранкер)"
        )

    metrics_response = client.get("/metrics", timeout=15.0)
    if metrics_response.status_code != 200:
        raise DemoError(f"/metrics вернул {metrics_response.status_code}")
    text = metrics_response.text
    real_lines = [
        line
        for line in text.splitlines()
        if line.startswith("reranker_latency_ms") and 'mock="false"' in line.lower()
    ]
    mock_lines = [
        line
        for line in text.splitlines()
        if line.startswith("reranker_latency_ms") and 'mock="true"' in line.lower()
    ]
    if not real_lines:
        if mock_lines:
            raise DemoError(
                "API использует RERANKER_MOCK_MODE=true — "
                "перезапустите API с RERANKER_MOCK_MODE=false"
            )
        raise DemoError('метрика reranker_latency_ms{mock="false"} отсутствует')

    breaker_state = None
    for line in text.splitlines():
        if line.startswith('circuit_breaker_state{component="reranker"}'):
            try:
                breaker_state = int(float(line.rsplit(" ", 1)[-1]))
            except ValueError:
                pass
    if breaker_state == 2:
        raise DemoError("circuit breaker реранкера открыт (state=2)")

    print(
        "Проверка реранка пройдена: rerank_applied=true, mock=false, "
        f"circuit_breaker_state={breaker_state}",
        flush=True,
    )
    return {
        "rerank_applied": True,
        "rerank_degraded": False,
        "mock": False,
        "circuit_breaker_state": breaker_state,
        "probe_latency_ms": data.get("latency_ms"),
        "top_title": hits[0].get("title"),
    }


def run_scenarios(client: httpx.Client, delay: float) -> list[dict[str, Any]]:
    if not all(item["request"].get("rerank") is True for item in SCENARIOS):
        raise DemoError("внутренняя ошибка: не все сценарии используют rerank=true")

    results: list[dict[str, Any]] = []
    total = len(SCENARIOS)
    for item in SCENARIOS:
        started = time.monotonic()
        try:
            response = client.post("/search", json=item["request"], timeout=30.0)
            elapsed = int((time.monotonic() - started) * 1000)
            if response.status_code == 200:
                data = response.json()
                hits = data.get("hits") or []
                top = hits[0] if hits else {}
                debug = top.get("debug") or {}
                result: dict[str, Any] = {
                    "status_code": 200,
                    "hits": len(hits),
                    "client_latency_ms": elapsed,
                    "reported_latency_ms": data.get("latency_ms"),
                    "top_title": top.get("title"),
                    "top_score": top.get("score"),
                    "total_lexical": data.get("total_lexical"),
                    "total_vector": data.get("total_vector"),
                    "degraded": data.get("degraded"),
                    "partial": data.get("partial"),
                    "variant": data.get("variant"),
                    "facets": data.get("facets"),
                    "rerank_applied": debug.get("rerank_applied"),
                    "rerank_degraded": debug.get("rerank_degraded"),
                }
            else:
                result = {
                    "status_code": response.status_code,
                    "client_latency_ms": elapsed,
                    "error": response.text[:300],
                }
        except httpx.HTTPError as exc:
            result = {
                "status_code": None,
                "client_latency_ms": int((time.monotonic() - started) * 1000),
                "error": str(exc),
            }

        status = result.get("status_code")
        hits = result.get("hits", "-")
        latency = result.get("client_latency_ms", 0)
        top = str(result.get("top_title") or "-")[:42]
        print(
            f"[{item['id']:02d}/{total}] {item['group']:<14} | {item['title']:<32} | "
            f"HTTP {str(status):<4} | hits={str(hits):<3} | {latency:>5}ms | top={top}",
            flush=True,
        )
        results.append(
            {
                "id": item["id"],
                "group": item["group"],
                "title": item["title"],
                "request": item["request"],
                "result": result,
            }
        )
        if delay:
            time.sleep(delay)
    return results


def summarize(results: list[dict[str, Any]]) -> dict[str, Any]:
    latencies = [
        int(item["result"].get("client_latency_ms") or 0)
        for item in results
        if item["result"].get("status_code") == 200
    ]
    latencies.sort()
    avg = round(sum(latencies) / len(latencies), 1) if latencies else 0.0
    p95 = latencies[min(len(latencies) - 1, int(len(latencies) * 0.95))] if latencies else 0
    groups: dict[str, int] = {}
    for item in results:
        groups[item["group"]] = groups.get(item["group"], 0) + 1
    return {
        "scenarios": len(results),
        "groups": groups,
        "http_200": sum(1 for item in results if item["result"].get("status_code") == 200),
        "errors": sum(1 for item in results if item["result"].get("status_code") != 200),
        "degraded": sum(1 for item in results if item["result"].get("degraded")),
        "partial": sum(1 for item in results if item["result"].get("partial")),
        "rerank_requested": sum(1 for item in results if item["request"].get("rerank") is True),
        "rerank_applied": sum(1 for item in results if item["result"].get("rerank_applied")),
        "avg_client_latency_ms": avg,
        "p95_client_latency_ms": p95,
    }


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://localhost:8000")
    parser.add_argument("--model-scope", choices=("host", "docker"), default="host")
    parser.add_argument("--report", default="reports/demo_hybrid_search.json")
    parser.add_argument("--check-model-only", action="store_true")
    parser.add_argument("--skip-seed", action="store_true")
    parser.add_argument("--wait-timeout", type=float, default=120.0)
    parser.add_argument("--delay", type=float, default=0.0)
    args = parser.parse_args()

    model_name = RerankerConfig().model_name
    report_path = ROOT / args.report if not Path(args.report).is_absolute() else Path(args.report)
    report: dict[str, Any] = {
        "generated_at": datetime.now(UTC).isoformat(),
        "base_url": args.base_url.rstrip("/"),
    }

    try:
        with httpx.Client(base_url=args.base_url.rstrip("/"), timeout=30.0) as client:
            print("== 1/4 preflight ==", flush=True)
            preflight(client)

            print("== 2/4 rerank model ==", flush=True)
            model_info = ensure_rerank_model(args.model_scope, model_name)
            report["rerank_model"] = model_info

            if args.check_model_only:
                print("Модель готова. Для проверки API и 50 сценариев уберите --check-model-only.")
                return 0

            doc_ids: list[str] = []
            if args.skip_seed:
                print("== 3/4 seed пропущен (--skip-seed) ==", flush=True)
                report["seed"] = {"skipped": True}
            else:
                print("== 3/4 seed ==", flush=True)
                seed_info = seed(client, args.wait_timeout)
                doc_ids = seed_info.pop("doc_ids")
                report["seed"] = seed_info
                report["interactions"] = setup_interactions(client, doc_ids)

            print("== 4/4 probe + 50 сценариев ==", flush=True)
            report["probe"] = probe_rerank(client)
            results = run_scenarios(client, args.delay)
            report["summary"] = summarize(results)
            report["scenarios"] = results
    except DemoError as exc:
        print(f"ОШИБКА: {exc}", file=sys.stderr, flush=True)
        report["error"] = str(exc)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        return 1

    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    summary = report["summary"]
    print(
        f"\nИтого: {summary['scenarios']} сценариев, HTTP 200: {summary['http_200']}, "
        f"ошибок: {summary['errors']}, degraded: {summary['degraded']}, "
        f"partial: {summary['partial']}, rerank=true: "
        f"{summary['rerank_requested']}/{summary['scenarios']}, "
        f"rerank_applied(hits): {summary['rerank_applied']}, "
        f"avg={summary['avg_client_latency_ms']}ms, p95={summary['p95_client_latency_ms']}ms",
        flush=True,
    )
    print(f"Отчёт: {report_path}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
