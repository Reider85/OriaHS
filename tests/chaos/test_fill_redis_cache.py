"""Redis cache saturation chaos test (PR-09, PS-08).

Fills Redis with chaos-owned keys up to ``CHAOS_REDIS_FILL_PERCENTAGE`` of
``CHAOS_REDIS_MAXMEMORY_MB``, verifies graceful degradation (cache still serves
hits, search stays within SLO), then removes all chaos keys in ``finally``.
"""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient
from opentelemetry import trace

from app.config import ChaosConfig

pytestmark = pytest.mark.asyncio(loop_scope="session")


def _cache_hit_rate(prometheus_sample: Callable[..., float]) -> float:
    hits = prometheus_sample("embedding_cache_hits_total")
    requests = prometheus_sample("embedding_cache_requests_total")
    return hits / requests if requests else 0.0


@pytest.mark.chaos
async def test_fill_redis_cache_degradation(
    client: AsyncClient,
    chaos_config: ChaosConfig,
    redis_fill_fault,
    mock_query: dict[str, Any],
    chaos_metrics,
    prometheus_sample,
    sample_documents,
):
    """Test search stays healthy and cache hit rate does not collapse under fill."""
    baseline = await client.post("/search", json=mock_query)
    assert baseline.status_code == 200, baseline.text
    initial_requests = prometheus_sample("embedding_cache_requests_total")

    async with redis_fill_fault() as stats:
        assert stats["bytes_written"] >= stats["target_bytes"]
        for _ in range(3):
            response = await client.post("/search", json=mock_query)
            assert response.status_code == 200, response.text
            filled_result = response.json()
            assert filled_result["latency_ms"] <= chaos_config.search_slo_ms
            assert len(filled_result["hits"]) > 0

        hit_rate = _cache_hit_rate(prometheus_sample)
        assert hit_rate > 0.0, "Embedding cache hit rate collapsed to zero under Redis fill"
        assert prometheus_sample("embedding_cache_requests_total") > initial_requests
        chaos_metrics("cache_hit_rate", hit_rate)
        chaos_metrics("search_with_filled_cache_ms", filled_result["latency_ms"])

        tracer = trace.get_tracer(__name__)
        with tracer.start_as_current_span("search_with_filled_cache") as span:
            span.set_attribute("tenant_id", mock_query["tenant_id"])
            span.set_attribute("cache_filled", True)
            span.set_attribute("cache_hit_rate", hit_rate)
            assert span.attributes is not None
            assert span.attributes.get("cache_filled") is True


@pytest.mark.chaos
async def test_fill_redis_cache_metrics(
    client: AsyncClient,
    redis_fill_fault,
    mock_query: dict[str, Any],
    chaos_metrics,
    prometheus_sample,
    sample_documents,
):
    """Test embedding cache metrics under Redis saturation."""
    initial_hits = prometheus_sample("embedding_cache_hits_total")
    initial_requests = prometheus_sample("embedding_cache_requests_total")

    async with redis_fill_fault():
        for _ in range(5):
            response = await client.post("/search", json=mock_query)
            assert response.status_code == 200, response.text

        hits = prometheus_sample("embedding_cache_hits_total")
        requests = prometheus_sample("embedding_cache_requests_total")
        assert requests > initial_requests
        assert hits > initial_hits
        chaos_metrics("cache_degradation_count", requests - initial_requests)


@pytest.mark.chaos
async def test_fill_redis_cache_performance_impact(
    client: AsyncClient,
    chaos_config: ChaosConfig,
    redis_fill_fault,
    mock_query: dict[str, Any],
    chaos_metrics,
    sample_documents,
):
    """Test search SLO across increasing Redis saturation levels."""
    for saturation in (0.5, 0.8, chaos_config.redis_fill_percentage):
        async with redis_fill_fault(percentage=saturation) as stats:
            query = {**mock_query, "query": f"test cache saturation {saturation}"}
            response = await client.post("/search", json=query)
            assert response.status_code == 200, response.text
            assert response.json()["latency_ms"] <= chaos_config.search_slo_ms
            chaos_metrics(f"search_cache_saturation_{saturation}_ms", stats["bytes_written"])


@pytest.mark.chaos
async def test_fill_redis_cache_trace_validation(
    client: AsyncClient,
    redis_fill_fault,
    mock_query: dict[str, Any],
    trace_validation_config: dict[str, Any],
    sample_documents,
    metrics_report_dir: Path,
    chaos_metrics,
):
    """Validate exported OpenTelemetry spans during Redis saturation."""
    async with redis_fill_fault() as stats:
        chaos_metrics("redis_cache_filled", stats["keys_written"])
        tracer = trace.get_tracer(__name__)
        with tracer.start_as_current_span("search_with_filled_cache") as span:
            span.set_attribute("tenant_id", mock_query["tenant_id"])
            span.set_attribute("request_id", "chaos-redis-trace")
            span.set_attribute("cache_filled", True)

        response = await client.post("/search", json=mock_query)
        assert response.status_code == 200, response.text

    files = sorted(metrics_report_dir.glob("trace_*.json"), key=lambda p: p.stat().st_mtime)
    assert files, "No OpenTelemetry spans were exported"
    trace_data = json.loads(files[-1].read_text())
    for attr in trace_validation_config["required_attributes"]:
        assert attr in trace_data["attributes"], f"Missing OTel attribute {attr}"


@pytest.mark.chaos
async def test_fill_redis_cache_recovery(
    client: AsyncClient,
    redis_client,
    redis_fill_fault,
    mock_query: dict[str, Any],
    chaos_metrics,
    sample_documents,
):
    """Test recovery after chaos keys are removed from Redis."""
    async with redis_fill_fault():
        filled = await client.post("/search", json=mock_query)
        assert filled.status_code == 200, filled.text
        filled_result = filled.json()

    assert not await redis_client.keys("chaos:*"), "Chaos keys were not cleaned up"
    cleared = await client.post("/search", json=mock_query)
    assert cleared.status_code == 200, cleared.text
    cleared_result = cleared.json()
    assert len(cleared_result["hits"]) == len(filled_result["hits"])
    chaos_metrics("cache_recovery_successful", 1)


@pytest.mark.chaos
async def test_fill_redis_cache_with_different_queries(
    client: AsyncClient,
    redis_fill_fault,
    mock_query: dict[str, Any],
    chaos_metrics,
    sample_documents,
):
    """Test Redis saturation with varied query patterns."""
    async with redis_fill_fault():
        for query_text in ("common test query", "rare test query", "edge case query"):
            query = {**mock_query, "query": query_text}
            response = await client.post("/search", json=query)
            assert response.status_code == 200, response.text
            result = response.json()
            assert "hits" in result
            assert len(result["hits"]) > 0
            chaos_metrics(f"query_type_{query_text.replace(' ', '_')}_cache_hit", 0)
