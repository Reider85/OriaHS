"""PR-02: POST /search/click integration tests.

Tests the click logging endpoint with PG testcontainer and validates that
click events are properly inserted into the search_events table.
"""

import asyncio
import uuid
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.config import settings
from app.utils.pii import hash_query


@pytest.fixture
def session_factory(engine):
    """Session factory bound to the same testcontainer engine as the app."""
    return async_sessionmaker(bind=engine, expire_on_commit=False)


@pytest.mark.slow
async def test_log_click_event(wired_app, session_factory) -> None:
    """POST /search/click with click data → event logged in database."""
    wrapper, client = wired_app
    tenant_id = str(uuid.uuid4())
    user_id = str(uuid.uuid4())
    clicked_doc_id = str(uuid.uuid4())

    # Index a document first
    index_body = {
        "tenant_id": tenant_id,
        "external_ref": "ref-click-1",
        "title": "Test document",
        "content": "This is a test document for click logging",
        "tags": ["test"],
        "attributes": {"category": "test"},
    }
    index_resp = await client.post("/index", json=index_body)
    assert index_resp.status_code == 201

    # Log a click event
    click_body = {
        "user_id": user_id,
        "tenant_id": tenant_id,
        "query": "test query",
        "clicked_doc_id": clicked_doc_id,
        "position": 1,
        "experiment_id": "test-experiment",
    }
    with patch.object(settings.feature_flags, "personalization_enabled", False):
        resp = await client.post("/search/click", json=click_body)
    assert resp.status_code == 200
    assert resp.json() == {"logged": True}

    # Verify the click event was inserted into the database
    async with session_factory() as session:
        result = await session.execute(
            text(
                "SELECT * FROM search_events "
                "WHERE user_id = :user_id AND clicked_doc_id = :clicked_doc_id"
            ),
            {"user_id": user_id, "clicked_doc_id": clicked_doc_id},
        )
        row = result.fetchone()
        assert row is not None
        assert row.query_text == hash_query("test query", settings.search_events.pii_hash_key)
        assert row.position == 1
        assert row.experiment_id == "test-experiment"


@pytest.mark.slow
async def test_log_click_event_no_user(wired_app, session_factory) -> None:
    """POST /search/click without user_id → event logged without personalization."""
    wrapper, client = wired_app
    tenant_id = str(uuid.uuid4())
    clicked_doc_id = str(uuid.uuid4())

    # Index a document first
    index_body = {
        "tenant_id": tenant_id,
        "external_ref": "ref-click-2",
        "title": "Test document 2",
        "content": "Another test document",
        "tags": ["test"],
    }
    index_resp = await client.post("/index", json=index_body)
    assert index_resp.status_code == 201

    # Log a click event without user_id
    click_body = {
        "tenant_id": tenant_id,
        "query": "test query 2",
        "clicked_doc_id": clicked_doc_id,
        "position": 2,
    }
    resp = await client.post("/search/click", json=click_body)
    assert resp.status_code == 200
    assert resp.json() == {"logged": True}

    # Verify the click event was inserted
    async with session_factory() as session:
        result = await session.execute(
            text("SELECT * FROM search_events WHERE clicked_doc_id = :clicked_doc_id"),
            {"clicked_doc_id": clicked_doc_id},
        )
        row = result.fetchone()
        assert row is not None
        assert row.user_id is None
        assert row.query_text == hash_query("test query 2", settings.search_events.pii_hash_key)
        assert row.position == 2


@pytest.mark.slow
async def test_log_click_with_personalization(wired_app) -> None:
    """POST /search/click with user_id triggers a personalization update."""
    from unittest.mock import ANY

    from app.api.deps import get_personalization_service

    wrapper, client = wired_app
    tenant_id = str(uuid.uuid4())
    user_id = str(uuid.uuid4())
    clicked_doc_id = str(uuid.uuid4())

    mock_update = AsyncMock()
    mock_service = AsyncMock()
    mock_service.update_on_click = mock_update
    wrapper.dependency_overrides[get_personalization_service] = lambda: mock_service

    try:
        index_resp = await client.post(
            "/index",
            json={
                "tenant_id": tenant_id,
                "external_ref": "ref-click-3",
                "title": "Test document 3",
                "content": "Personalization test document",
                "tags": ["test"],
            },
        )
        assert index_resp.status_code == 201

        resp = await client.post(
            "/search/click",
            json={
                "user_id": user_id,
                "tenant_id": tenant_id,
                "query": "personalized query",
                "clicked_doc_id": clicked_doc_id,
                "position": 1,
            },
        )
        assert resp.status_code == 200
        assert resp.json() == {"logged": True}

        await asyncio.sleep(0.1)
        mock_update.assert_awaited_once_with(
            user_id=uuid.UUID(user_id),
            tenant_id=uuid.UUID(tenant_id),
            clicked_doc_id=uuid.UUID(clicked_doc_id),
            embedding_service=ANY,
        )
    finally:
        wrapper.dependency_overrides.pop(get_personalization_service, None)


@pytest.mark.slow
async def test_log_click_error_handling(wired_app) -> None:
    """POST /search/click with invalid data → 403/422 validation error (PS-01)."""
    wrapper, client = wired_app

    # tenant_id is optional for tenant keys (inherited from AuthContext); an
    # admin key must name the target tenant explicitly → 403.
    click_body = {
        "user_id": str(uuid.uuid4()),
        "query": "test query",
        "clicked_doc_id": str(uuid.uuid4()),
    }
    resp = await client.post("/search/click", json=click_body)
    assert resp.status_code == 403

    # Test missing clicked_doc_id
    click_body = {
        "user_id": str(uuid.uuid4()),
        "tenant_id": str(uuid.uuid4()),
        "query": "test query",
    }
    resp = await client.post("/search/click", json=click_body)
    assert resp.status_code == 422

    # Test invalid UUID format
    click_body = {
        "user_id": "invalid-uuid",
        "tenant_id": str(uuid.uuid4()),
        "query": "test query",
        "clicked_doc_id": str(uuid.uuid4()),
    }
    resp = await client.post("/search/click", json=click_body)
    assert resp.status_code == 422


@pytest.mark.slow
async def test_search_event_logging_integration(wired_app, session_factory) -> None:
    """Integration test for search event logging after search requests."""
    wrapper, client = wired_app
    tenant_id = str(uuid.uuid4())

    # Index a document
    index_body = {
        "tenant_id": tenant_id,
        "external_ref": "ref-search-1",
        "title": "Search test document",
        "content": "This document will be found by search",
        "tags": ["search"],
    }
    index_resp = await client.post("/index", json=index_body)
    assert index_resp.status_code == 201

    # Perform a search
    search_body = {
        "query": "search test",
        "tenant_id": tenant_id,
        "top_k": 5,
    }
    with patch(
        "app.search.orchestrator.vector_search",
        new_callable=AsyncMock,
        return_value=[],
    ):
        search_resp = await client.post("/search", json=search_body)
    assert search_resp.status_code == 200
    # Background logging runs language detection before inserting; poll for it.
    row = None
    for _ in range(50):
        async with session_factory() as session:
            result = await session.execute(
                text(
                    "SELECT * FROM search_events WHERE tenant_id = :tenant_id "
                    "ORDER BY created_at DESC LIMIT 1"
                ),
                {"tenant_id": tenant_id},
            )
            row = result.fetchone()
        if row is not None:
            break
        await asyncio.sleep(0.2)

    assert row is not None
    assert row.query_text == hash_query("search test", settings.search_events.pii_hash_key)
    assert row.tenant_id == uuid.UUID(tenant_id)
    assert row.top_doc_ids is not None
    assert len(row.top_doc_ids) > 0
    assert row.fusion_strategy is not None
    assert row.latency_ms is not None
    assert row.latency_ms > 0


@pytest.mark.slow
async def test_partition_management_integration(session_factory) -> None:
    """Verify the search_events table exists in the test schema.

    Real daily partitions are created by Alembic, which is not used by the
    testcontainers fixture (it builds the schema from ORM metadata).
    """
    async with session_factory() as session:
        result = await session.execute(text("SELECT to_regclass('search_events')"))
        assert result.scalar() == "search_events"
