# syntax=docker/dockerfile:1
#
# Образ приложения OriaHS — общий для всех процессов стека:
#   api, reconciler, digest, profile-worker, scheduler (только `command` в compose)
#   migrate, init-qdrant, seed-eval, nightly-eval (one-shot jobs)
#
# Путь /app в builder и runtime совпадает намеренно: `uv sync` ставит проект
# в editable-режиме, и .pth-ссылка должна указывать на реальный каталог.

ARG PYTHON_VERSION=3.12
# Версия uv обязана поддерживать revision из uv.lock (сейчас revision = 5):
# старые uv его не читают и падают на --frozen.

# ---------- builder: зависимости ----------
FROM python:${PYTHON_VERSION}-slim AS builder

ARG UV_VERSION=0.14.0

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PATH="/app/.venv/bin:$PATH"

RUN pip install --no-cache-dir "uv==${UV_VERSION}"

WORKDIR /app

# Сначала только манифесты — слой с зависимостями переиспользуется, пока
# не меняются pyproject.toml / uv.lock.
COPY pyproject.toml uv.lock README.md ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --extra all --no-install-project

COPY alembic.ini ./
COPY alembic ./alembic
COPY app ./app
COPY oriahs ./oriahs
COPY scripts ./scripts
COPY eval ./eval
COPY qdrant_collections.yaml ./

RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --extra all

# ---------- runtime: только venv + исходники ----------
FROM python:${PYTHON_VERSION}-slim AS runtime

# libgomp1 — runtime-зависимость torch (BLAS/OpenMP), без неё падает импорт.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 ca-certificates \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin app

# PS-14: base OCI metadata for local builds; publish-ghcr.yml overrides
# version/revision/created/source via docker/metadata-action labels.
ARG ORIAHS_VERSION=dev
LABEL org.opencontainers.image.title="OriaHS" \
      org.opencontainers.image.description="Dual-channel hybrid search backend (PostgreSQL lexical + Qdrant vector)" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.source="https://github.com/Reider85/OriaHS" \
      org.opencontainers.image.version="${ORIAHS_VERSION}"

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HF_HOME=/cache/huggingface \
    UV_COMPILE_BYTECODE=1

WORKDIR /app

COPY --from=builder --chown=app:app /app /app

# HF_HOME вне /app: кэш моделей (BAAI/bge-m3, bge-reranker-v2-m3) монтируется
# именованным томом и переживает пересборку образа.
RUN mkdir -p /cache/huggingface && chown -R app:app /cache

USER app

EXPOSE 8000

# HEALTHCHECK намеренно не задан в образе: он же используется reconciler,
# digest и one-shot jobs, где HTTP-сервера нет. Проба живёт в
# docker-compose.yml (сервис `api`, /health/live).
CMD ["uvicorn", "app.main:app", "--host=0.0.0.0", "--port=8000"]
