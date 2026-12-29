"""Critical Definition of Done (DoD) End-to-End Tests (C-14).

Validates cross-encoder rerank wiring, circuit breaker, degraded mode,
wait_for_index polling, and the complete Critical phase workflow against
disposable PG / Qdrant / Redis testcontainers.
"""

import asyncio

import pytest
from fastapi import FastAPI
from qdrant_client import AsyncQdrantClient

from app.api.deps import get_circuit_breaker, get_reranker_service, get_speculative_reranker
from app.config import CircuitBreakerConfig
from app.reranker.circuit_breaker import RerankerCircuitBreaker
from app.reranker.exceptions import RerankerTimeoutException
from app.reranker.schemas import RerankCandidate, RerankResult
from tests.e2e.conftest import (
    E2ETestClientCritical,
    app_from_client,
    drain_outbox,
    mark_outbox_status,
    patch_qdrant_client,
    poll_until,
)

pytestmark = pytest.mark.e2e

_SEARCH_DEFAULTS = {"top_k": 10, "timeout_ms": 2000, "explain": True}


def _cb_state(metrics_text: str) -> float | None:
    """Read the ``circuit_breaker_state`` gauge for the reranker component."""
    for line in metrics_text.split("\n"):
        if line.startswith('circuit_breaker_state{component="reranker"} '):
            try:
                return float(line.split(" ")[1])
            except (ValueError, IndexError):
                continue
    return None


@pytest.mark.slow
@pytest.mark.skip(
    reason="requires a real GPU cross-encoder for nDCG evaluation; covered by offline eval (C-07)"
)
async def test_critical_dod_1_ndcg_improvement(wired_app, sample_critical_index_data):
    """DoD #1: Cross-encoder raises nDCG@10 by 5-10% over RRF baseline."""
    raise AssertionError("skipped test body should never execute")


@pytest.mark.slow
async def test_critical_dod_2_circuit_breaker_auto_disable(
    wired_app_with_qdrant, sample_index_data
):
    """DoD #2: Circuit breaker opens on reranker failures and disables rerank."""
    engine, client, worker, _ = wired_app_with_qdrant
    wrapper: FastAPI = app_from_client(client)
    e2e_client = E2ETestClientCritical(client)

    await e2e_client.index_document(sample_index_data)
    await drain_outbox(worker)

    class _FailingReranker:
        async def rerank(
            self, query: str, docs: list[RerankCandidate], top_k: int | None = None
        ) -> list[RerankResult]:
            raise RerankerTimeoutException("Injected reranker timeout for DoD #2")

    breaker = RerankerCircuitBreaker(
        config=CircuitBreakerConfig(cooldown_seconds=0.5, window_seconds=0.3)
    )
    dependencies = (get_reranker_service, get_circuit_breaker, get_speculative_reranker)
    originals = {dep: wrapper.dependency_overrides.get(dep) for dep in dependencies}
    wrapper.dependency_overrides[get_reranker_service] = lambda: _FailingReranker()
    wrapper.dependency_overrides[get_circuit_breaker] = lambda: breaker
    wrapper.dependency_overrides[get_speculative_reranker] = lambda: None

    query = {
        "query": "Test Document",
        "tenant_id": sample_index_data["tenant_id"],
        "top_k": 10,
        "rerank": True,
        **_SEARCH_DEFAULTS,
    }
    try:
        for _ in range(5):
            if breaker.state() == "open":
                break
            await e2e_client.search_documents(query)

        assert breaker.state() == "open", "Circuit breaker should open on reranker timeouts"
        metrics_text = await e2e_client.get_metrics()
        assert _cb_state(metrics_text) == 2.0

        degraded_response = await e2e_client.search_documents(query)
        assert degraded_response["degraded"] is False
        assert degraded_response["hits"]
        assert any(
            (hit.get("debug") or {}).get("rerank_degraded") is True
            for hit in degraded_response["hits"]
        )
        # Remove the failing reranker; after cooldown the breaker probes and closes.
        wrapper.dependency_overrides.pop(get_reranker_service, None)
        await asyncio.sleep(0.6)
        await breaker.call(lambda: None)  # open -> half_open -> closed probe
        recovered = await e2e_client.search_documents(query)
        assert recovered["hits"]
        assert _cb_state(await e2e_client.get_metrics()) == 0.0
    finally:
        for dep, original in originals.items():
            if original is None:
                wrapper.dependency_overrides.pop(dep, None)
            else:
                wrapper.dependency_overrides[dep] = original


@pytest.mark.slow
@pytest.mark.skip(
    reason="NightlyEvalJob uses compose PG/Qdrant; the offline regression check runs in the nightly-eval job (C-07)"
)
async def test_critical_dod_3_nightly_eval_regression(wired_app):
    """DoD #3: Nightly eval catches regressions and blocks release."""
    raise AssertionError("skipped test body should never execute")


@pytest.mark.slow
async def test_critical_dod_4_qdrant_down_degraded(wired_app_with_qdrant, sample_index_data):
    """DoD #4: API degrades gracefully to lexical-only when Qdrant is unavailable."""
    engine, client, worker, _ = wired_app_with_qdrant
    e2e_client = E2ETestClientCritical(client)

    await e2e_client.index_document(sample_index_data)
    await drain_outbox(worker)

    normal_request = {
        "query": "Test Document",
        "tenant_id": sample_index_data["tenant_id"],
        **_SEARCH_DEFAULTS,
    }
    normal_response = await e2e_client.search_documents(normal_request)
    assert normal_response["degraded"] is False
    assert normal_response["total_vector"] > 0
    assert normal_response["hits"]

    broken_client = AsyncQdrantClient(host="127.0.0.1", port=1, timeout=1)
    try:
        with patch_qdrant_client(broken_client):
            degraded_response = await e2e_client.search_documents(normal_request)
        assert degraded_response["degraded"] is True
        assert degraded_response["total_vector"] == 0
        assert degraded_response["total_lexical"] > 0
        assert degraded_response["hits"]
        for hit in degraded_response["hits"]:
            assert "title" in hit
            assert "snippet" in hit
    finally:
        await broken_client.close()


@pytest.mark.slow
async def test_critical_dod_5_wait_for_index_polling(wired_app_with_qdrant, sample_index_data):
    """DoD #5: Polling `/index/status/{token}` correctly reports `pending -> done`."""
    engine, client, worker, _ = wired_app_with_qdrant
    e2e_client = E2ETestClientCritical(client)

    index_response = await e2e_client.index_document(sample_index_data)
    token = index_response["wait_for_index_token"]

    async def check_status_done() -> bool:
        response = await e2e_client.client.get(f"/index/status/{token}")
        response.raise_for_status()
        return response.json()["status"] == "done"

    await mark_outbox_status(engine, token, "done")
    await poll_until(check_status_done, timeout=10, interval=0.5)

    dead_data = {**sample_index_data, "external_ref": "polling-dead"}
    dead_response = await e2e_client.index_document(dead_data)
    dead_token = dead_response["wait_for_index_token"]

    async def check_status_dead() -> bool:
        response = await e2e_client.client.get(f"/index/status/{dead_token}")
        response.raise_for_status()
        return response.json()["status"] == "dead"

    await mark_outbox_status(engine, dead_token, "dead")
    await poll_until(check_status_dead, timeout=10, interval=0.5)


@pytest.mark.slow
@pytest.mark.skip(
    reason="DoD #6 requires 100k documents - not feasible in CI environment. Run manually with large dataset."
)
async def test_critical_dod_6_pushdown_latency(wired_app):
    """DoD #6: Push-down filters work on selective queries."""
    raise AssertionError("skipped test body should never execute")


@pytest.mark.slow
async def test_critical_end_to_end_workflow(wired_app_with_qdrant, sample_index_data):
    """Complete end-to-end workflow covering Critical phase DoD criteria."""
    engine, client, worker, _ = wired_app_with_qdrant
    e2e_client = E2ETestClientCritical(client)

    doc_data = {
        **sample_index_data,
        "external_ref": "e2e-critical",
        "title": "End-to-End Critical Document",
        "content": "This document tests the complete Critical phase workflow.",
    }
    index_response = await e2e_client.index_document(doc_data)
    token = index_response["wait_for_index_token"]
    await drain_outbox(worker)

    async def check_status_done() -> bool:
        response = await e2e_client.client.get(f"/index/status/{token}")
        response.raise_for_status()
        return response.json()["status"] == "done"

    await poll_until(check_status_done, timeout=10, interval=0.5)

    search_request = {
        "query": "Critical Document",
        "tenant_id": doc_data["tenant_id"],
        **_SEARCH_DEFAULTS,
    }
    rrf_response = await e2e_client.search_with_fusion(search_request, fusion="rrf")
    assert rrf_response["hits"]

    weighted_response = await e2e_client.search_with_fusion(
        search_request, fusion="weighted", alpha=0.7
    )
    assert weighted_response["hits"]

    rerank_response = await e2e_client.search_with_rerank(search_request, rerank=True)
    assert rerank_response["hits"]
    assert any(
        (hit.get("debug") or {}).get("rerank_applied") is True
        or (hit.get("debug") or {}).get("rerank_degraded") is True
        for hit in rerank_response["hits"]
    )

    broken_client = AsyncQdrantClient(host="127.0.0.1", port=1, timeout=1)
    try:
        with patch_qdrant_client(broken_client):
            degraded_response = await e2e_client.search_documents(search_request)
        assert degraded_response["degraded"] is True
        assert degraded_response["hits"]
    finally:
        await broken_client.close()

    facets_response = await e2e_client.search_with_facets(search_request, facets=["tags"])
    assert isinstance(facets_response["facets"], dict)
