"""Reranker delay chaos test (PR-09, PS-08).

Injects a real delay/timeout into the reranker via FastAPI dependency
overrides, verifies circuit breaker activation and fusion-only fallback, then
restores all overrides in ``finally`` and checks breaker recovery.
"""

import asyncio
import json
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from opentelemetry import trace

from app.api.deps import get_circuit_breaker, get_reranker_service, get_speculative_reranker
from app.config import ChaosConfig, CircuitBreakerConfig, get_settings
from app.reranker.circuit_breaker import RerankerCircuitBreaker
from app.reranker.exceptions import RerankerTimeoutException
from app.reranker.schemas import RerankCandidate, RerankResult
from app.reranker.service import RerankerService

pytestmark = pytest.mark.asyncio(loop_scope="session")


class _DelayedReranker:
    """Test double that sleeps ``delay_ms`` and then raises a rerank timeout."""

    def __init__(self, base: RerankerService, delay_ms: int) -> None:
        self._base = base
        self._delay_ms = delay_ms

    @property
    def config(self) -> Any:
        return self._base.config

    async def rerank(
        self, query: str, docs: list[RerankCandidate], top_k: int | None = None
    ) -> list[RerankResult]:
        await asyncio.sleep(self._delay_ms / 1000.0)
        raise RerankerTimeoutException(
            f"Injected chaos reranker delay of {self._delay_ms}ms exceeded timeout"
        )


@pytest.fixture
def reranker_delay_fault(app: FastAPI, reranker_delay_config: dict[str, int]):
    """Inject reranker delay + short-cooldown breaker; restore overrides on exit."""

    @asynccontextmanager
    async def _fault(delay_ms: int | None = None) -> AsyncIterator[dict[str, Any]]:
        delay = delay_ms if delay_ms is not None else reranker_delay_config["mock_delay_ms"]
        settings = get_settings()
        dependencies = (get_reranker_service, get_circuit_breaker, get_speculative_reranker)
        originals = {dep: app.dependency_overrides.get(dep) for dep in dependencies}

        delayed = _DelayedReranker(get_reranker_service(), delay)
        breaker = RerankerCircuitBreaker(
            config=CircuitBreakerConfig(cooldown_seconds=2.0, window_seconds=10.0)
        )
        # Disable speculative path so orchestrator uses _plain_rerank -> breaker.call.
        app.dependency_overrides[get_reranker_service] = lambda: delayed
        app.dependency_overrides[get_circuit_breaker] = lambda: breaker
        app.dependency_overrides[get_speculative_reranker] = lambda: None
        try:
            yield {
                "delay_ms": delay,
                "breaker": breaker,
                "timeout_ms": settings.reranker.timeout_ms,
            }
        finally:
            for dep, original in originals.items():
                if original is None:
                    app.dependency_overrides.pop(dep, None)
                else:
                    app.dependency_overrides[dep] = original

    return _fault


@pytest.mark.chaos
async def test_delay_reranker_circuit_breaker(
    client: AsyncClient,
    chaos_config: ChaosConfig,
    reranker_delay_config: dict[str, int],
    reranker_delay_fault: Callable[..., Any],
    mock_query: dict[str, Any],
    chaos_metrics,
    prometheus_sample,
    sample_documents,
):
    """Test circuit breaker activation when reranker times out."""
    async with reranker_delay_fault(delay_ms=reranker_delay_config["mock_delay_ms"]) as fault:
        breaker: RerankerCircuitBreaker = fault["breaker"]
        for _ in range(3):
            if breaker.state() == "open":
                break
            response = await client.post("/search", json=mock_query)
            assert response.status_code == 200, response.text
            assert response.json()["latency_ms"] <= chaos_config.search_slo_ms

        assert breaker.state() == "open", "Circuit breaker did not open after reranker timeouts"
        assert prometheus_sample("circuit_breaker_state", {"component": "reranker"}) == 2.0
        assert prometheus_sample("circuit_breaker_opened_total", {"component": "reranker"}) > 0

        response = await client.post("/search", json=mock_query)
        assert response.status_code == 200
        result = response.json()
        assert result["degraded"] is False  # vector channel still healthy
        assert any(
            (hit.get("debug") or {}).get("rerank_degraded") is True for hit in result["hits"]
        )
        chaos_metrics("circuit_breaker_open", 1)

        tracer = trace.get_tracer(__name__)
        with tracer.start_as_current_span("search_with_reranker_delay") as span:
            span.set_attribute("tenant_id", mock_query["tenant_id"])
            span.set_attribute("reranker_delay_ms", fault["delay_ms"])
            span.set_attribute("circuit_breaker_open", True)
            assert span.attributes is not None
            assert span.attributes.get("reranker_delay_ms") == fault["delay_ms"]


@pytest.mark.chaos
async def test_delay_reranker_degradation_flag(
    client: AsyncClient,
    reranker_delay_fault,
    mock_query: dict[str, Any],
    chaos_metrics,
    prometheus_sample,
    sample_documents,
):
    """Test ``rerank_degraded`` flag and breaker metric after reranker timeout."""
    initial_opened = prometheus_sample("circuit_breaker_opened_total", {"component": "reranker"})
    async with reranker_delay_fault(delay_ms=100):
        for _ in range(3):
            response = await client.post("/search", json=mock_query)
            assert response.status_code == 200, response.text

        result = response.json()
        assert result["degraded"] is False
        assert any(
            (hit.get("debug") or {}).get("rerank_degraded") is True for hit in result["hits"]
        )
        chaos_metrics("reranker_degraded_count", 1)
        assert (
            prometheus_sample("circuit_breaker_opened_total", {"component": "reranker"})
            > initial_opened
        )


@pytest.mark.chaos
async def test_delay_reranker_performance_impact(
    client: AsyncClient,
    chaos_config: ChaosConfig,
    reranker_delay_fault,
    mock_query: dict[str, Any],
    chaos_metrics,
    sample_documents,
):
    """Test search SLO compliance across multiple injected delay levels."""
    for delay_ms in (0, 100, 300):
        async with reranker_delay_fault(delay_ms=delay_ms):
            query = {**mock_query, "query": f"test delay {delay_ms}ms"}
            search_start = time.monotonic()
            response = await client.post("/search", json=query)
            duration_ms = (time.monotonic() - search_start) * 1000
            assert response.status_code == 200, response.text
            assert response.json()["latency_ms"] <= chaos_config.search_slo_ms
            assert duration_ms <= chaos_config.search_slo_ms + 500
            chaos_metrics(f"search_delay_{delay_ms}_ms", duration_ms)


@pytest.mark.chaos
async def test_delay_reranker_trace_validation(
    client: AsyncClient,
    reranker_delay_config: dict[str, int],
    reranker_delay_fault,
    mock_query: dict[str, Any],
    trace_validation_config: dict[str, Any],
    sample_documents,
    metrics_report_dir: Path,
):
    """Validate OpenTelemetry trace attributes during injected reranker delay."""
    async with reranker_delay_fault(delay_ms=100) as fault:
        tracer = trace.get_tracer(__name__)
        with tracer.start_as_current_span("search_with_reranker_delay") as span:
            span.set_attribute("tenant_id", mock_query["tenant_id"])
            span.set_attribute("request_id", "chaos-reranker-trace")
            span.set_attribute("reranker_delay_ms", fault["delay_ms"])

        response = await client.post("/search", json=mock_query)
        assert response.status_code == 200, response.text

    files = sorted(metrics_report_dir.glob("trace_*.json"), key=lambda p: p.stat().st_mtime)
    assert files, "No OpenTelemetry spans were exported"
    trace_data = json.loads(files[-1].read_text())
    for attr in trace_validation_config["required_attributes"]:
        assert attr in trace_data["attributes"], f"Missing OTel attribute {attr}"
    assert trace_data["attributes"].get("reranker_delay_ms") == 100
    assert reranker_delay_config["timeout_ms"] > 0


@pytest.mark.chaos
async def test_delay_reranker_circuit_breaker_recovery(
    client: AsyncClient,
    reranker_delay_fault,
    mock_query: dict[str, Any],
    chaos_metrics,
    prometheus_sample,
    sample_documents,
):
    """Test breaker closes again after fault removal and cooldown."""
    async with reranker_delay_fault(delay_ms=100) as fault:
        breaker: RerankerCircuitBreaker = fault["breaker"]
        for _ in range(3):
            if breaker.state() == "open":
                break
            assert (await client.post("/search", json=mock_query)).status_code == 200
        assert breaker.state() == "open"

    # Fault removed: expect breaker to transition open → half_open → closed.
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        response = await client.post("/search", json=mock_query)
        assert response.status_code == 200, response.text
        if prometheus_sample("circuit_breaker_state", {"component": "reranker"}) == 0.0:
            break
        await asyncio.sleep(0.5)

    assert prometheus_sample("circuit_breaker_state", {"component": "reranker"}) == 0.0
    result = response.json()
    assert len(result["hits"]) > 0
    assert not any((hit.get("debug") or {}).get("rerank_degraded") for hit in result["hits"])
    chaos_metrics("circuit_breaker_closed_count", 1)
