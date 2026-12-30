"""MVP Definition of Done (DoD) End-to-End Tests (P-17).

Implements all 6 DoD criteria from ROADMAP §3.4 to validate the complete MVP
workflow from indexing to search with reconciler recovery, metrics, and
fast-path behavior against disposable PG / Qdrant / Redis testcontainers.
"""

from uuid import UUID, uuid4

import pytest
from qdrant_client import AsyncQdrantClient
from sqlalchemy import text

from app.config import settings
from app.services.qdrant import QdrantService
from tests.e2e.conftest import (
    E2ETestClient,
    drain_outbox,
    validate_dod_criteria_1,
    validate_dod_criteria_2,
    validate_dod_criteria_4,
    validate_dod_criteria_6,
)

pytestmark = [pytest.mark.e2e, pytest.mark.asyncio(loop_scope="session")]

_SEARCH_DEFAULTS = {"top_k": 10, "timeout_ms": 2000, "explain": True}


@pytest.mark.slow
async def test_dod_1_index_search_workflow(
    wired_app_with_qdrant, sample_index_data, sample_search_query
):
    """DoD #1: POST /index creates document and within 30 sec available via POST /search."""
    engine, client, worker, _ = wired_app_with_qdrant
    e2e_client = E2ETestClient(client)

    index_response = await e2e_client.index_document(sample_index_data)
    validate_dod_criteria_1(index_response, index_response["indexed_at"])
    doc_id = index_response["doc_id"]

    await drain_outbox(worker)

    search_query = {
        **sample_search_query,
        "tenant_id": sample_index_data["tenant_id"],
        **_SEARCH_DEFAULTS,
    }
    search_response = await e2e_client.search_documents(search_query)
    validate_dod_criteria_2(search_response, doc_id)

    async with engine.begin() as conn:
        result = await conn.execute(
            text("SELECT COUNT(*) FROM documents WHERE id = :doc_id AND deleted_at IS NULL"),
            {"doc_id": doc_id},
        )
        assert result.scalar_one() == 1, "Document not found in database"


@pytest.mark.slow
async def test_dod_2_rrf_fusion_deduplication(
    wired_app_with_qdrant, sample_index_data, sample_search_query
):
    """DoD #2: POST /search returns RRF-fused results with proper deduplication."""
    engine, client, worker, _ = wired_app_with_qdrant
    e2e_client = E2ETestClient(client)

    tenant_id = str(uuid4())
    data1 = {
        **sample_index_data,
        "tenant_id": tenant_id,
        "external_ref": "doc1",
        "content": "Machine learning is a subset of artificial intelligence.",
    }
    data2 = {
        **sample_index_data,
        "tenant_id": tenant_id,
        "external_ref": "doc2",
        "content": "Artificial intelligence includes machine learning.",
    }
    resp1 = await e2e_client.index_document(data1)
    resp2 = await e2e_client.index_document(data2)
    await drain_outbox(worker)

    search_query = {
        **sample_search_query,
        "tenant_id": tenant_id,
        "query": "artificial intelligence machine learning",
        **_SEARCH_DEFAULTS,
    }
    search_response = await e2e_client.search_documents(search_query)
    validate_dod_criteria_2(search_response, resp1["doc_id"])
    validate_dod_criteria_2(search_response, resp2["doc_id"])

    doc_ids = [hit["doc_id"] for hit in search_response["hits"]]
    assert len(doc_ids) == len(set(doc_ids)), "Duplicate document in fused results"
    scores = [hit["score"] for hit in search_response["hits"]]
    assert scores == sorted(scores, reverse=True), "Results should be sorted by score"


@pytest.mark.slow
async def test_dod_3_reconciler_recovery(wired_app_with_qdrant, sample_index_data):
    """DoD #3: Reconciler recovers when Qdrant is unavailable."""
    engine, client, worker, _ = wired_app_with_qdrant
    e2e_client = E2ETestClient(client)

    index_response = await e2e_client.index_document(sample_index_data)
    doc_id = index_response["doc_id"]

    async with engine.begin() as conn:
        result = await conn.execute(
            text("SELECT COUNT(*) FROM search_outbox WHERE document_id = :doc_id"),
            {"doc_id": doc_id},
        )
        assert result.scalar_one() == 1, "Document not found in outbox"

    # Simulate an unreachable Qdrant via a failing service (no container stop,
    # which would disturb other tests sharing the session-scoped container).
    original_qdrant = worker._qdrant
    broken_client = AsyncQdrantClient(host="127.0.0.1", port=1, timeout=1)
    worker._qdrant = QdrantService(client=broken_client, collection_name="documents")
    try:
        processed = await worker.run_once()
        assert processed == 1, "Reconciler should process one row"
        async with engine.begin() as conn:
            row = (
                await conn.execute(
                    text("SELECT status, attempts FROM search_outbox WHERE document_id = :doc_id"),
                    {"doc_id": doc_id},
                )
            ).fetchone()
        assert row is not None
        status, attempts = row
        assert status == "failed", f"Expected status 'failed', got '{status}'"
        assert attempts >= 1
    finally:
        worker._qdrant = original_qdrant
        await broken_client.close()

    async with engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE search_outbox SET next_retry_at = now(), status = 'pending' "
                "WHERE document_id = :doc_id"
            ),
            {"doc_id": doc_id},
        )

    processed = await worker.run_once()
    assert processed == 1, "Reconciler should process one row on recovery"
    async with engine.begin() as conn:
        status = (
            await conn.execute(
                text("SELECT status FROM search_outbox WHERE document_id = :doc_id"),
                {"doc_id": doc_id},
            )
        ).scalar_one()
    assert status == "done", f"Expected status 'done', got '{status}'"


@pytest.mark.slow
async def test_dod_4_metrics_dashboards(
    wired_app_with_qdrant, sample_index_data, sample_search_query
):
    """DoD #4: Prometheus metrics published and Grafana dashboards display correctly."""
    engine, client, worker, _ = wired_app_with_qdrant
    e2e_client = E2ETestClient(client)

    await e2e_client.index_document(sample_index_data)
    await drain_outbox(worker)

    search_query = {
        **sample_search_query,
        "tenant_id": sample_index_data["tenant_id"],
        **_SEARCH_DEFAULTS,
    }
    await e2e_client.search_documents(search_query)
    await e2e_client.get_health()
    metrics_text = await e2e_client.get_metrics()

    validate_dod_criteria_4(metrics_text)
    assert "search_latency_ms" in metrics_text
    assert "http_requests_total" in metrics_text
    assert "index_lag_seconds" in metrics_text

    for line in metrics_text.strip().split("\n"):
        if line.startswith("#") or not line.strip():
            continue
        assert len(line.split(" ")) >= 2, f"Invalid metric format: {line}"


@pytest.mark.slow
async def test_dod_5_dead_letter_digest(wired_app_with_qdrant):
    """DoD #5: Dead-letter records appear in digest table after max failures."""
    engine, client, worker, digest_worker = wired_app_with_qdrant
    e2e_client = E2ETestClient(client)

    tenant_id = str(uuid4())
    valid_data = {
        "tenant_id": tenant_id,
        "external_ref": "test-doc",
        "title": "Test Document",
        "content": "This is a test document for dead letter validation.",
        "tags": ["test"],
        "attributes": {},
    }
    index_response = await e2e_client.index_document(valid_data)
    doc_uuid = UUID(index_response["doc_id"])

    async with engine.begin() as conn:
        await conn.execute(
            text("UPDATE documents SET embedding_model = 'nonexistent-model' WHERE id = :doc_id"),
            {"doc_id": doc_uuid},
        )
        await conn.execute(
            text(
                "UPDATE search_outbox SET attempts = :attempts, status = 'failed', "
                "next_retry_at = now() WHERE document_id = :doc_id"
            ),
            {"attempts": settings.reconciler.max_attempts - 1, "doc_id": doc_uuid},
        )

    processed = await worker.run_once()
    assert processed == 1, "Reconciler should process one row"

    async with engine.begin() as conn:
        row = (
            await conn.execute(
                text("SELECT status, last_error FROM search_outbox WHERE document_id = :doc_id"),
                {"doc_id": doc_uuid},
            )
        ).fetchone()
    assert row is not None
    status, last_error = row
    assert status == "dead", f"Expected status 'dead', got '{status}'"
    assert last_error and ("model" in last_error.lower() or "embedding" in last_error.lower())

    groups = await digest_worker.run_once()
    assert groups >= 1, f"Digest should aggregate at least 1 group, got {groups}"

    async with engine.begin() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT count, sample_doc_ids FROM search_outbox_dead_digest "
                    "WHERE tenant_id = :tenant_id AND model_name = :model_name "
                    "AND error_type = :error_type"
                ),
                {
                    "tenant_id": tenant_id,
                    "model_name": "nonexistent-model",
                    "error_type": "embedding_failed",
                },
            )
        ).fetchone()
    assert row is not None, "Dead-letter digest row should exist"
    assert row[0] >= 1
    assert doc_uuid in row[1]


@pytest.mark.slow
async def test_dod_6_fast_path_duplicate_content(wired_app_with_qdrant, sample_index_data):
    """DoD #6: Fast-path behavior for duplicate indexing with same content."""
    engine, client, worker, _ = wired_app_with_qdrant
    e2e_client = E2ETestClient(client)

    first_response = await e2e_client.index_document(sample_index_data)
    second_response = await e2e_client.index_document(sample_index_data)
    validate_dod_criteria_6(first_response, second_response)
    assert second_response["doc_id"] == first_response["doc_id"]
    assert second_response["status"] == "no_change"

    async with engine.begin() as conn:
        outbox_count = (
            await conn.execute(
                text("SELECT COUNT(*) FROM search_outbox WHERE document_id = :doc_id"),
                {"doc_id": first_response["doc_id"]},
            )
        ).scalar_one()
    assert outbox_count == 1, "Fast-path should not create new outbox entry"


@pytest.mark.slow
async def test_dod_end_to_end_workflow(
    wired_app_with_qdrant, sample_index_data, sample_search_query
):
    """Complete end-to-end workflow test covering all MVP DoD criteria."""
    engine, client, worker, _ = wired_app_with_qdrant
    e2e_client = E2ETestClient(client)

    index_response = await e2e_client.index_document(sample_index_data)
    validate_dod_criteria_1(index_response, index_response["indexed_at"])
    doc_id = index_response["doc_id"]
    await drain_outbox(worker)

    search_query = {
        **sample_search_query,
        "tenant_id": sample_index_data["tenant_id"],
        **_SEARCH_DEFAULTS,
    }
    validate_dod_criteria_2(await e2e_client.search_documents(search_query), doc_id)
    validate_dod_criteria_4(await e2e_client.get_metrics())
    validate_dod_criteria_6(index_response, await e2e_client.index_document(sample_index_data))

    async with engine.begin() as conn:
        count = (
            await conn.execute(
                text("SELECT COUNT(*) FROM documents WHERE id = :doc_id AND deleted_at IS NULL"),
                {"doc_id": doc_id},
            )
        ).scalar_one()
        outbox_count = (
            await conn.execute(
                text("SELECT COUNT(*) FROM search_outbox WHERE document_id = :doc_id"),
                {"doc_id": doc_id},
            )
        ).scalar_one()
    assert count == 1
    assert outbox_count == 1
