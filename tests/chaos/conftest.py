"""Chaos engineering fixtures (PR-09, PS-08).

Collection-safe: importing this module never opens a connection or loads an ML
model. Infrastructure requirements (non-prod environment, Docker, exposed
ports) are checked at fixture setup by ``chaos_infra_guard``, which skips with
an explicit reason when the local stack is unavailable.
"""

import asyncio
import json
import socket
import subprocess
import time
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

import pytest
import pytest_asyncio
import redis.asyncio as aioredis
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult
from prometheus_client import REGISTRY
from qdrant_client import QdrantClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import AuthContext, get_auth_context
from app.api.deps import (
    get_circuit_breaker,
    get_reranker_service,
    get_speculative_reranker,
)
from app.config import ChaosConfig, get_settings
from app.main import create_app
from app.search.orchestrator import SearchOrchestrator
from app.search.qdrant_client import get_async_qdrant_client
from app.services.ab_testing import ABTestingService
from app.services.personalization import PersonalizationService
from app.services.shadow_traffic import ShadowTrafficService
from tests.ml_stub import patch_deterministic_embeddings

CHAOS_TENANT_ID = UUID("00000000-0000-4000-8000-000000000009")
CHAOS_KEY_PREFIX = "chaos:"


def latest_trace_with_attributes(
    directory: Path, required_attributes: Sequence[str]
) -> dict[str, Any]:
    """Return the newest exported span carrying all required attributes.

    Instrumentation emits many HTTP/DB spans without tenant metadata, so reading
    just the most recent file is not deterministic.
    """
    files = sorted(directory.glob("trace_*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    assert files, "No OpenTelemetry spans were exported"
    for path in files:
        data = json.loads(path.read_text())
        attributes = data.get("attributes") or {}
        if all(attr in attributes for attr in required_attributes):
            return data
    raise AssertionError(
        f"No exported span contains required attributes: {', '.join(required_attributes)}"
    )


def _port_open(host: str, port: int, timeout: float = 2.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _qdrant_ready(host: str, port: int, timeout: float = 2.0) -> bool:
    """Return True once Qdrant answers its readiness endpoint with HTTP 200."""
    from urllib.request import urlopen

    try:
        with urlopen(f"http://{host}:{port}/readyz", timeout=timeout) as response:
            return int(response.status) == 200
    except OSError:
        return False


def _docker_error(containers: list[str]) -> str | None:
    """Return a human-readable reason if required containers are not running."""
    try:
        result = subprocess.run(
            ["docker", "inspect", "--format", "{{.State.Running}}", *containers],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"docker unavailable: {exc}"
    if result.returncode != 0:
        return f"containers not present ({', '.join(containers)}): {result.stderr.strip()}"
    if any(line.strip() != "true" for line in result.stdout.splitlines()):
        return f"containers not running ({', '.join(containers)})"
    return None


class _FileSpanExporter(SpanExporter):
    """Span exporter persisting ended spans as JSON files for postcondition checks."""

    def __init__(self, directory: Path) -> None:
        self._directory = directory
        self._active = True

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        if not self._active:
            return SpanExportResult.SUCCESS
        for span in spans:
            payload = {
                "trace_id": f"{span.context.trace_id:032x}",
                "span_id": f"{span.context.span_id:016x}",
                "name": span.name,
                "kind": span.kind.name if span.kind else None,
                "start_time": span.start_time,
                "end_time": span.end_time,
                "status": span.status.status_code.name if span.status else None,
                "attributes": dict(span.attributes or {}),
                "events": [
                    {
                        "name": event.name,
                        "timestamp": event.timestamp,
                        "attributes": dict(event.attributes or {}),
                    }
                    for event in span.events
                ],
            }
            self._directory.joinpath(f"trace_{payload['span_id']}.json").write_text(
                json.dumps(payload, default=str)
            )
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        self._active = False


@pytest.fixture(scope="session")
def chaos_config() -> ChaosConfig:
    """Chaos test configuration; production is always rejected."""
    config = get_settings().chaos
    config.ensure_non_production()
    return config


@pytest.fixture(scope="session", autouse=True)
def chaos_infra_guard(chaos_config: ChaosConfig) -> None:
    """Verify non-prod environment + local Docker stack before any injection."""
    chaos_config.ensure_non_production()
    docker_reason = _docker_error(
        [chaos_config.qdrant_container_name, chaos_config.redis_container_name]
    )
    if docker_reason:
        pytest.skip(f"Chaos infra unavailable: {docker_reason}")

    parts = urlsplit(chaos_config.api_base_url)
    endpoints = {
        "qdrant": (chaos_config.qdrant_host, chaos_config.qdrant_port),
        "redis": (chaos_config.redis_host, chaos_config.redis_port),
        "api": (parts.hostname or "localhost", parts.port or 80),
    }
    for name, (host, port) in endpoints.items():
        if not _port_open(host, port):
            pytest.skip(f"Chaos infra unavailable: {name} not reachable at {host}:{port}")


@pytest.fixture(scope="session")
def app(admin_auth_context: AuthContext) -> Iterator[FastAPI]:
    """Create the real FastAPI app with admin auth and CPU embedding stub (PS-01, PS-10)."""
    application = create_app()
    application.dependency_overrides[get_auth_context] = lambda: admin_auth_context
    with patch_deterministic_embeddings():
        yield application


@pytest.fixture(scope="session")
def metrics_report_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Session-scoped directory for exported OTel trace files."""
    return tmp_path_factory.mktemp("chaos_metrics")


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def client(
    app: FastAPI,
    metrics_report_dir: Path,
    chaos_infra_guard: None,
) -> AsyncIterator[AsyncClient]:
    """Async HTTP client using ASGITransport and the real application lifespan."""
    exporter = _FileSpanExporter(metrics_report_dir)
    span_processor = SimpleSpanProcessor(exporter)
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider

    async with app.router.lifespan_context(app):
        provider = trace.get_tracer_provider()
        if isinstance(provider, TracerProvider):
            provider.add_span_processor(span_processor)
        try:
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as ac:
                yield ac
        finally:
            span_processor.shutdown()
            exporter.shutdown()


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def redis_client(chaos_config: ChaosConfig) -> AsyncIterator[aioredis.Redis]:
    """Redis client bound to chaos config; cleans up chaos-owned keys."""
    client = aioredis.Redis(
        host=chaos_config.redis_host,
        port=chaos_config.redis_port,
        decode_responses=True,
    )
    yield client
    keys = await client.keys(f"{CHAOS_KEY_PREFIX}*")
    if keys:
        await client.delete(*keys)
    await client.aclose()


@pytest.fixture(scope="session")
def qdrant_client(chaos_config: ChaosConfig) -> QdrantClient:
    """Qdrant client for precondition / recovery checks."""
    return QdrantClient(url=f"http://{chaos_config.qdrant_host}:{chaos_config.qdrant_port}")


@pytest.fixture
async def session() -> AsyncIterator[AsyncSession]:
    """Async database session against the local stack."""
    from app.db.session import async_session_factory

    async with async_session_factory() as db_session:
        yield db_session


@pytest.fixture
def search_orchestrator(session: AsyncSession, chaos_config: ChaosConfig) -> SearchOrchestrator:
    """Real SearchOrchestrator wired with the app's singleton dependencies."""
    from app.embedding.cache import EmbeddingCache
    from app.embedding.service import EmbeddingService

    settings = get_settings()
    return SearchOrchestrator(
        session=session,
        qdrant_client=get_async_qdrant_client(),
        embedding_service=EmbeddingService(config=settings.embedding),
        embedding_cache=EmbeddingCache(
            aioredis.Redis(host=chaos_config.redis_host, port=chaos_config.redis_port)
        ),
        config=settings.search,
        reranker=get_reranker_service(),
        circuit_breaker=get_circuit_breaker(),
        speculative_reranker=get_speculative_reranker(),
        reranker_config=settings.reranker,
        feature_flags=settings.feature_flags,
        personalization_service=PersonalizationService(session, settings.personalization),
        ab_testing_service=ABTestingService(session, settings.ab_testing),
        mmr_config=settings.mmr,
        shadow_traffic_service=ShadowTrafficService(
            config=settings.shadow_traffic,
            feature_flags=settings.feature_flags,
        ),
        adaptive_k_config=settings.adaptive_k,
        incremental_facets_config=settings.incremental_facets,
    )


@pytest.fixture
def mock_query() -> dict[str, Any]:
    """Valid ``POST /search`` payload (SearchRequest has ``extra='forbid'``)."""
    return {
        "query": "chaos engineering",
        "tenant_id": str(CHAOS_TENANT_ID),
        "top_k": 10,
        "rerank": True,
        "explain": True,
        "timeout_ms": 2000,
    }


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def sample_documents(client: AsyncClient) -> list[dict[str, Any]]:
    """Seed two indexed documents via ``POST /index`` and wait for the reconciler."""
    docs = [
        {
            "tenant_id": str(CHAOS_TENANT_ID),
            "external_ref": "chaos-doc-1",
            "title": "Chaos Engineering Overview",
            "content": "Chaos engineering is the discipline of experimenting on systems to build confidence.",
            "tags": ["chaos", "engineering"],
            "attributes": {"category": "engineering"},
        },
        {
            "tenant_id": str(CHAOS_TENANT_ID),
            "external_ref": "chaos-doc-2",
            "title": "Resilience Testing",
            "content": "Building resilient systems through controlled failures and graceful degradation.",
            "tags": ["chaos", "testing"],
            "attributes": {"category": "testing"},
        },
    ]
    tokens: list[str] = []
    for doc in docs:
        response = await client.post("/index", json=doc)
        assert response.status_code in (201, 202), f"Failed to seed chaos document: {response.text}"
        body = response.json()
        if body.get("wait_for_index_token"):
            tokens.append(body["wait_for_index_token"])

    # Drive an in-process reconciler with the deterministic embedding stub:
    # the compose reconciler may be rate-limited by HF Hub (HTTP 429) on CI,
    # which would make seeding flaky even when PG/Qdrant/Redis are healthy.
    from sqlalchemy import text

    from app.db.session import async_session_factory
    from app.embedding.service import EmbeddingService
    from app.reconciler.worker import ReconcilerWorker
    from app.services.qdrant import QdrantService

    worker = ReconcilerWorker(
        session_factory=async_session_factory,
        qdrant_service=QdrantService(),
        embedding_service=EmbeddingService(),
    )
    deadline = time.monotonic() + 60
    for token in tokens:
        while time.monotonic() < deadline:
            async with async_session_factory() as session:
                await session.execute(
                    text(
                        "UPDATE search_outbox SET status = 'pending', next_retry_at = now(), "
                        "attempts = 0 WHERE document_id = :doc_id AND status <> 'done'"
                    ),
                    {"doc_id": UUID(token)},
                )
                await session.commit()
            await worker.run_once()
            status_response = await client.get(f"/index/status/{token}")
            assert status_response.status_code == 200, status_response.text
            if status_response.json()["status"] == "done":
                break
            await asyncio.sleep(0.5)
        else:
            pytest.skip(
                "Chaos infra unavailable: reconciler did not index chaos documents "
                "(is the 'app' compose profile running?)"
            )
    return docs


@pytest.fixture
def metrics_report_dir_for_test(metrics_report_dir: Path) -> Path:
    """Alias for trace-validation tests (session dir populated by ASGI requests)."""
    return metrics_report_dir


@pytest.fixture
def chaos_metrics():
    """Callable in-memory chaos metrics collector with a ``get`` accessor.

    Chaos scenarios call ``chaos_metrics(name, value[, labels])``; keeping a
    ``get`` method on the callable also supports dict-style lookups.
    """
    metrics: dict[str, float] = {}

    class _ChaosMetrics:
        def __call__(self, name: str, value: float, labels: dict[str, str] | None = None) -> None:
            key = f"{name}_{json.dumps(labels or {}, sort_keys=True)}"
            metrics[key] = value

        def get(self, name: str, labels: dict[str, str] | None = None) -> float:
            key = f"{name}_{json.dumps(labels or {}, sort_keys=True)}"
            return metrics.get(key, 0.0)

    return _ChaosMetrics()


@pytest.fixture
def prometheus_sample():
    """Read a real Prometheus sample (partial labels sum across label values)."""

    def _sample(name: str, labels: dict[str, str] | None = None) -> float:
        exact = REGISTRY.get_sample_value(name, labels)
        if exact is not None or labels is None:
            return exact or 0.0
        # Metrics such as circuit_breaker_opened_total have a `reason` label and
        # a Counter `metric.name` without the `_total` suffix; tests filter by
        # `component` only, so aggregate matching samples by sample name.
        total = 0.0
        for metric in REGISTRY.collect():
            for sample in metric.samples:
                if sample.name != name:
                    continue
                if any(sample.labels.get(key) != value for key, value in labels.items()):
                    continue
                total += sample.value
        return total

    return _sample


@pytest.fixture
def search_slo_timer(chaos_config: ChaosConfig):
    """Timer for search SLO validation against ``CHAOS_SEARCH_SLO_MS``."""
    start_time = time.monotonic()

    def check_slo() -> bool:
        elapsed = (time.monotonic() - start_time) * 1000
        return elapsed <= chaos_config.search_slo_ms

    return check_slo, start_time


@pytest.fixture
def docker_run():
    """Run a Docker command in a worker thread without blocking the event loop."""

    async def _run(command: str) -> subprocess.CompletedProcess[str]:
        return await asyncio.to_thread(
            subprocess.run, command, shell=True, capture_output=True, text=True, check=False
        )

    return _run


@pytest.fixture
def qdrant_kill_command(chaos_config: ChaosConfig) -> str:
    """Docker command to stop the Qdrant container (PS-08)."""
    return f"docker stop {chaos_config.qdrant_container_name}"


@pytest.fixture
def qdrant_fault(
    qdrant_kill_command: str,
    qdrant_restore_command: str,
    docker_run: Callable[[str], object],
    chaos_config: ChaosConfig,
):
    """Stop Qdrant for the duration of the block and always restore it in ``finally``."""

    @asynccontextmanager
    async def _fault() -> AsyncIterator[None]:
        stopped = False
        try:
            result = await docker_run(qdrant_kill_command)
            assert result.returncode == 0, f"Failed to stop Qdrant: {result.stderr}"
            stopped = True
            await asyncio.sleep(1.0)
            yield
        finally:
            if stopped:
                result = await docker_run(qdrant_restore_command)
                assert result.returncode == 0, f"Failed to restore Qdrant: {result.stderr}"
                for _ in range(120):
                    if await asyncio.to_thread(
                        _qdrant_ready,
                        chaos_config.qdrant_host,
                        chaos_config.qdrant_port,
                    ):
                        break
                    await asyncio.sleep(0.5)
                else:
                    raise RuntimeError("Qdrant did not become ready after restore")

    return _fault


@pytest.fixture
def redis_fill_fault(
    redis_client: aioredis.Redis,
    chaos_config: ChaosConfig,
):
    """Fill Redis with chaos-owned keys up to the configured saturation and clean up."""

    @asynccontextmanager
    async def _fill(percentage: float | None = None) -> AsyncIterator[dict[str, int]]:
        ratio = chaos_config.redis_fill_percentage if percentage is None else percentage
        target = int(chaos_config.redis_maxmemory_mb * 1024 * 1024 * ratio)
        payload = b"x" * (256 * 1024)
        written = 0
        index = 0
        try:
            while written < target:
                await redis_client.set(f"{CHAOS_KEY_PREFIX}saturation:{index}", payload, ex=300)
                written += len(payload)
                index += 1
            info = await redis_client.info("memory")
            yield {
                "keys_written": index,
                "bytes_written": written,
                "target_bytes": target,
                "used_memory": int(info.get("used_memory", 0)),
            }
        finally:
            keys = await redis_client.keys(f"{CHAOS_KEY_PREFIX}*")
            if keys:
                await redis_client.delete(*keys)

    return _fill


@pytest.fixture
def qdrant_restore_command(chaos_config: ChaosConfig) -> str:
    """Docker command to start the Qdrant container (PS-08)."""
    return f"docker start {chaos_config.qdrant_container_name}"


@pytest.fixture
def redis_fill_command(chaos_config: ChaosConfig) -> str:
    """Docker command to saturate the Redis container (PS-08)."""
    return (
        f"docker exec {chaos_config.redis_container_name} "
        f"redis-cli --eval /tmp/fill_redis.lua 0 {chaos_config.redis_maxmemory_mb}"
    )


@pytest.fixture
def reranker_delay_config(chaos_config: ChaosConfig) -> dict[str, int]:
    """Reranker delay configuration from real settings (no phantom fields)."""
    return {
        "mock_delay_ms": chaos_config.reranker_delay_ms,
        "timeout_ms": get_settings().reranker.timeout_ms,
    }


@pytest.fixture
def trace_validation_config(chaos_config: ChaosConfig) -> dict[str, Any]:
    """Expectations for exported OpenTelemetry spans."""
    return {
        "expected_services": ["search", "qdrant", "reranker"],
        "max_span_duration_ms": chaos_config.search_slo_ms,
        "required_attributes": ["tenant_id", "request_id"],
    }
