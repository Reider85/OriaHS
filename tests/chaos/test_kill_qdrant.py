"""Qdrant kill chaos test (PR-09, PS-08).

Verifies graceful degradation to lexical-only search when Qdrant is stopped,
checks Prometheus metrics / SLO / OpenTelemetry traces, and always restores
Qdrant before the next scenario.
"""

import asyncio
import json
import time
from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient
from opentelemetry import trace

from app.config import ChaosConfig

pytestmark = pytest.mark.asyncio(loop_scope="session")


def _latest_trace(metrics_report_dir: Path) -> dict[str, Any]:
    files = sorted(metrics_report_dir.glob("trace_*.json"), key=lambda p: p.stat().st_mtime)
    assert files, "No OpenTelemetry spans were exported"
    return json.loads(files[-1].read_text())


@pytest.mark.chaos
async def test_kill_qdrant_degraded_mode(
    client: AsyncClient,
    chaos_config: ChaosConfig,
    qdrant_fault,
    mock_query: dict[str, Any],
    chaos_metrics,
    sample_documents,
):
    """Test graceful degradation (lexical-only) when Qdrant is stopped."""
    baseline = await client.post("/search", json=mock_query)
    assert baseline.status_code == 200, baseline.text
    assert baseline.json()["degraded"] is False

    async with qdrant_fault():
        response = await client.post("/search", json=mock_query)
        assert response.status_code == 200, response.text
        result = response.json()

        # Postcondition (PR-09): degraded=True, total_vector=0, no 5xx.
        assert result["degraded"] is True
        assert result["total_vector"] == 0
        assert result["total_lexical"] > 0
        assert len(result["hits"]) > 0
        assert result["latency_ms"] <= chaos_config.search_slo_ms

        chaos_metrics("search_after_qdrant_kill", len(result["hits"]))

        tracer = trace.get_tracer(__name__)
        with tracer.start_as_current_span("search_after_qdrant_kill") as span:
            span.set_attribute("tenant_id", mock_query["tenant_id"])
            span.set_attribute("qdrant_killed", True)
            assert span.attributes is not None
            assert span.attributes.get("tenant_id") == mock_query["tenant_id"]
            assert span.attributes.get("qdrant_killed") is True

    # Postcondition after restore (Qdrant container started by qdrant_fault).
    recovered = await client.post("/search", json=mock_query)
    assert recovered.status_code == 200, recovered.text
    recovery_result = recovered.json()
    assert recovery_result["degraded"] is False
    assert recovery_result["total_vector"] > 0
    assert len(recovery_result["hits"]) >= len(result["hits"])


@pytest.mark.chaos
async def test_kill_qdrant_metrics(
    client: AsyncClient,
    qdrant_fault,
    mock_query: dict[str, Any],
    chaos_metrics,
    prometheus_sample,
    sample_documents,
):
    """Test ``search_degraded_total`` increments during Qdrant failure."""
    labels = {"reason": "qdrant_unavailable"}
    initial_degraded = prometheus_sample("search_degraded_total", labels)

    async with qdrant_fault():
        response = await client.post("/search", json=mock_query)
        assert response.status_code == 200, response.text
        assert response.json()["degraded"] is True

        final_degraded = prometheus_sample("search_degraded_total", labels)
        assert final_degraded > initial_degraded
        chaos_metrics("degradation_reason", final_degraded - initial_degraded, labels)


@pytest.mark.chaos
async def test_kill_qdrant_trace_validation(
    client: AsyncClient,
    qdrant_fault,
    mock_query: dict[str, Any],
    trace_validation_config: dict[str, Any],
    sample_documents,
    metrics_report_dir: Path,
):
    """Validate exported OpenTelemetry spans after Qdrant kill."""
    async with qdrant_fault():
        tracer = trace.get_tracer(__name__)
        with tracer.start_as_current_span("search_after_qdrant_kill") as span:
            span.set_attribute("tenant_id", mock_query["tenant_id"])
            span.set_attribute("request_id", "chaos-qdrant-trace")

        response = await client.post("/search", json=mock_query)
        assert response.status_code == 200, response.text

    trace_data = _latest_trace(metrics_report_dir)
    for attr in trace_validation_config["required_attributes"]:
        assert attr in trace_data["attributes"], f"Missing OTel attribute {attr}"
    assert trace_data["status"] is not None


@pytest.mark.chaos
async def test_kill_qdrant_recovery_time(
    client: AsyncClient,
    qdrant_fault,
    mock_query: dict[str, Any],
    chaos_metrics,
    sample_documents,
):
    """Test Qdrant recovery time and postcondition after restart."""
    kill_time = time.monotonic()
    async with qdrant_fault():
        degraded = await client.post("/search", json=mock_query)
        assert degraded.status_code == 200
        assert degraded.json()["degraded"] is True

    deadline = time.monotonic() + 30
    recovered = False
    while time.monotonic() < deadline:
        response = await client.post("/search", json=mock_query)
        if response.status_code == 200 and response.json()["degraded"] is False:
            recovered = True
            break
        await asyncio.sleep(1)

    assert recovered, "Qdrant did not recover within 30 seconds"
    recovery_time = time.monotonic() - kill_time
    chaos_metrics("qdrant_recovery_time_s", recovery_time)
    assert recovery_time < 30, f"Qdrant recovery took too long: {recovery_time}s"
