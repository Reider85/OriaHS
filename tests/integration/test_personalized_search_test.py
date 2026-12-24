"""Integration tests for personalized search (PR-01).

Tests GDPR endpoints and personalized search with mocked embedding service.
Uses testcontainers for PostgreSQL and wired_app for FastAPI integration.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import numpy as np
import pytest

from app.api.schemas import SearchRequest


async def _index_document(client, tenant_id) -> None:
    await client.post(
        "/index",
        json={
            "tenant_id": str(tenant_id),
            "external_ref": "personalized-ref",
            "title": "Personalized document",
            "content": "test query personalized content",
        },
    )


async def _seed_user(engine, user_id, tenant_id, *, vector=None, click_count=0, version=0):
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app.utils.pgvector import pgvector_literal

    factory = async_sessionmaker(bind=engine, expire_on_commit=False)
    async with factory() as session:
        await session.execute(
            text(
                "INSERT INTO users (id, tenant_id, profile_vector, profile_version, click_count) "
                "VALUES (:id, :tenant_id, CAST(:vector AS vector), :version, :click_count)"
            ),
            {
                "id": user_id,
                "tenant_id": tenant_id,
                "vector": pgvector_literal(vector) if vector is not None else None,
                "version": version,
                "click_count": click_count,
            },
        )
        await session.commit()


@pytest.mark.integration
async def test_gdpr_delete_endpoint(wired_app, async_redis, engine):
    """PS-06: GDPR delete uses the user's real tenant_id (admin key)."""
    app, client = wired_app
    user_id, tenant_id = uuid4(), uuid4()
    await _seed_user(engine, user_id, tenant_id)

    with patch("app.services.personalization.PersonalizationService") as mock_service_class:
        mock_service = AsyncMock()
        mock_service.gdpr_delete = AsyncMock()
        mock_service_class.return_value = mock_service

        response = await client.delete(f"/users/{user_id}")

        assert response.status_code == 200
        assert response.json() == {"deleted": True}
        mock_service.gdpr_delete.assert_awaited_once_with(user_id, tenant_id)


@pytest.mark.integration
async def test_gdpr_delete_endpoint_not_found(wired_app, async_redis):
    """PS-06: unknown user under admin key is an idempotent 200 no-op."""
    app, client = wired_app

    with patch("app.services.personalization.PersonalizationService") as mock_service_class:
        mock_service = AsyncMock()
        mock_service.gdpr_delete = AsyncMock()
        mock_service_class.return_value = mock_service

        response = await client.delete(f"/users/{uuid4()}")

        assert response.status_code == 200
        assert response.json() == {"deleted": True}
        mock_service.gdpr_delete.assert_not_awaited()


@pytest.mark.integration
async def test_get_user_profile_endpoint(wired_app, async_redis, engine):
    """PS-06: profile export returns real values for an existing user."""
    app, client = wired_app
    user_id, tenant_id = uuid4(), uuid4()
    vector = [0.1] * 1024
    await _seed_user(engine, user_id, tenant_id, vector=vector, click_count=3, version=2)

    response = await client.get(f"/users/{user_id}/profile")

    assert response.status_code == 200
    data = response.json()
    assert data["user_id"] == str(user_id)
    assert data["tenant_id"] == str(tenant_id)
    assert data["click_count"] == 3
    assert data["profile_version"] == 2
    assert len(data["profile_vector"]) == 1024
    np.testing.assert_allclose(data["profile_vector"], vector, atol=1e-6)


@pytest.mark.integration
async def test_personalized_search_with_mocked_embeddings(wired_app, async_redis):
    """Test personalized search with mocked embedding service."""
    app, client = wired_app

    user_id = uuid4()
    tenant_id = uuid4()

    # Mock personalization service
    with patch("app.services.personalization.PersonalizationService") as mock_service_class:
        mock_service = AsyncMock()

        # Mock profile vector for established user
        profile_vector = [0.1] * 1024
        mock_service.get_profile_info = AsyncMock(
            return_value=SimpleNamespace(vector=profile_vector, profile_version=1, context_key=None)
        )
        mock_service.personalize_scores = AsyncMock(
            side_effect=lambda fused, *_args, **_kwargs: fused
        )

        mock_service_class.return_value = mock_service

        # Mock embedding service to return deterministic vectors
        with patch("app.api.routes.search._get_embedding_service") as mock_get_emb:
            mock_emb_service = AsyncMock()
            mock_emb_service.embed_query = AsyncMock(
                return_value=np.full(1024, 0.2, dtype=np.float32)
            )
            mock_emb_service.embed_texts = AsyncMock(
                side_effect=lambda texts: [[0.2] * 1024 for _ in texts]
            )
            mock_get_emb.return_value = mock_emb_service

            await _index_document(client, tenant_id)

            search_request = SearchRequest(
                query="test query",
                tenant_id=tenant_id,
                user_id=user_id,
                personalize=True,
                explain=True,
            )

            response = await client.post("/search", json=search_request.model_dump(mode="json"))

            assert response.status_code == 200
            data = response.json()
            assert data["hits"]
            assert data["personalization"]["applied"] is True
            assert data["personalization"]["cold_start"] is False

            for hit in data["hits"]:
                assert hit["debug"]["personalized"] is True


@pytest.mark.integration
async def test_personalized_search_cold_start(wired_app, async_redis):
    """Test personalized search with cold-start user (no personalization applied)."""
    app, client = wired_app

    user_id = uuid4()
    tenant_id = uuid4()

    # Mock personalization service returning no profile (cold-start)
    with patch("app.services.personalization.PersonalizationService") as mock_service_class:
        mock_service = AsyncMock()
        mock_service.get_profile_info = AsyncMock(
            return_value=SimpleNamespace(vector=None, profile_version=0, context_key=None)
        )
        mock_service.personalize_scores = AsyncMock(
            side_effect=lambda fused, *_args, **_kwargs: fused
        )
        mock_service_class.return_value = mock_service

        with patch("app.api.routes.search._get_embedding_service") as mock_get_emb:
            mock_emb_service = AsyncMock()
            mock_emb_service.embed_query = AsyncMock(
                return_value=np.full(1024, 0.2, dtype=np.float32)
            )
            mock_emb_service.embed_texts = AsyncMock(
                side_effect=lambda texts: [[0.2] * 1024 for _ in texts]
            )
            mock_get_emb.return_value = mock_emb_service

            await _index_document(client, tenant_id)

            search_request = SearchRequest(
                query="test query",
                tenant_id=tenant_id,
                user_id=user_id,
                personalize=True,
                explain=True,
            )

            response = await client.post("/search", json=search_request.model_dump(mode="json"))

        assert response.status_code == 200
        data = response.json()
        assert data["hits"]
        assert data["personalization"]["cold_start"] is True


@pytest.mark.integration
async def test_search_without_personalization(wired_app, async_redis):
    """Test search without personalization (baseline behavior unchanged)."""
    app, client = wired_app

    user_id = uuid4()
    tenant_id = uuid4()

    # Mock personalization service but don't use it
    with patch("app.services.personalization.PersonalizationService") as mock_service_class:
        mock_service = AsyncMock()
        mock_service_class.return_value = mock_service

        # Call search without personalization
        search_request = SearchRequest(
            query="test query",
            tenant_id=tenant_id,
            user_id=user_id,
            personalize=False,  # No personalization
            explain=False,
        )

        response = await client.post("/search", json=search_request.model_dump(mode="json"))

        # Verify response (no personalization debug info)
        assert response.status_code == 200
        data = response.json()
        assert data.get("personalization") is None

        # Verify service was not called
        mock_service.get_profile_vector.assert_not_called()


@pytest.mark.integration
async def test_personalization_disabled_by_feature_flag(wired_app, async_redis):
    """Test search with personalization disabled by feature flag."""
    app, client = wired_app

    user_id = uuid4()
    tenant_id = uuid4()

    from app.config import settings

    with (
        patch("app.services.personalization.PersonalizationService") as mock_service_class,
        patch.object(settings.feature_flags, "personalization_enabled", False),
    ):
        mock_service = AsyncMock()
        mock_service_class.return_value = mock_service

        # Call search with personalization but flag disabled
        search_request = SearchRequest(
            query="test query", tenant_id=tenant_id, user_id=user_id, personalize=True, explain=True
        )

        response = await client.post("/search", json=search_request.model_dump(mode="json"))

        # Verify response (no personalization applied)
        assert response.status_code == 200
        data = response.json()
        personalization = data.get("personalization")
        assert personalization is None or personalization["applied"] is False

        # Verify service was not called due to flag
        mock_service.get_profile_vector.assert_not_called()


@pytest.mark.integration
async def test_click_updates_profile_with_tenant_scoped_document_embedding(engine):
    """PS-04: real DB round-trip for click → tenant-scoped document embedding → EMA profile."""
    from unittest.mock import AsyncMock

    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app.config import PersonalizationConfig
    from app.db.models import Document
    from app.db.queries import documents as document_queries
    from app.db.queries.users import get_by_id
    from app.services.personalization import PersonalizationService

    user_id = uuid4()
    tenant_id = uuid4()
    other_tenant = uuid4()
    doc_id = uuid4()
    expected_vector = np.zeros(1024, dtype=np.float32)
    expected_vector[0] = 0.6
    expected_vector[1] = 0.8

    emb_service = AsyncMock()
    emb_service.embed_document_vector = AsyncMock(return_value=expected_vector)

    factory = async_sessionmaker(bind=engine, expire_on_commit=False)
    async with factory() as session:
        session.add(
            Document(
                id=doc_id,
                tenant_id=tenant_id,
                external_ref="ps04-click-ref",
                title="Clicked document",
                content="Content that produces a real embedding",
                language="en",
                tags=["ps04"],
                attributes={},
                embedding_model="bge-m3-v1",
                embedding_rev=1,
                content_hash="ps04-hash",
            )
        )
        await session.commit()

        service = PersonalizationService(session, PersonalizationConfig())

        # Cross-tenant click: document is invisible, no user/profile is created.
        await service.update_on_click(user_id, other_tenant, doc_id, emb_service)
        assert await get_by_id(session, user_id) is None
        emb_service.embed_document_vector.assert_not_awaited()

        # Valid click: profile becomes the normalized document embedding.
        await service.update_on_click(user_id, tenant_id, doc_id, emb_service)
        user = await get_by_id(session, user_id)
        assert user is not None
        assert user.click_count == 1
        assert user.profile_version == 1
        np.testing.assert_allclose(
            np.asarray(user.profile_vector, dtype=np.float32), expected_vector, atol=1e-6
        )
        emb_service.embed_document_vector.assert_awaited_once_with(
            title="Clicked document",
            content="Content that produces a real embedding",
            attributes={},
        )

        # Soft-deleted document: profile and counters stay unchanged.
        await document_queries.soft_delete(session, doc_id, tenant_id=tenant_id)
        await session.commit()
        await service.update_on_click(user_id, tenant_id, doc_id, emb_service)
        user_after_delete = await get_by_id(session, user_id)
        assert user_after_delete is not None
        assert user_after_delete.click_count == 1
        assert user_after_delete.profile_version == 1
