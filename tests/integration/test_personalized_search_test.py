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


@pytest.mark.integration
async def test_gdpr_delete_endpoint(wired_app, async_redis):
    """Test GDPR delete endpoint resets user profile."""
    app, client = wired_app

    # Create a user (simulate user creation)
    user_id = uuid4()

    # Mock personalization service to track calls
    with patch("app.services.personalization.PersonalizationService") as mock_service_class:
        mock_service = AsyncMock()
        mock_service.gdpr_delete = AsyncMock()
        mock_service_class.return_value = mock_service

        # Call GDPR delete endpoint
        response = await client.delete(f"/users/{user_id}")

        # Verify response
        assert response.status_code == 200
        assert response.json() == {"deleted": True}

        # Verify service was called
        mock_service.gdpr_delete.assert_called_once_with(user_id, user_id)


@pytest.mark.integration
async def test_gdpr_delete_endpoint_not_found(wired_app, async_redis):
    """Test GDPR delete endpoint returns 200 even for non-existent users (idempotent)."""
    app, client = wired_app

    user_id = uuid4()

    with patch("app.services.personalization.PersonalizationService") as mock_service_class:
        mock_service = AsyncMock()
        mock_service.gdpr_delete = AsyncMock()
        mock_service_class.return_value = mock_service

        # Call GDPR delete endpoint for non-existent user
        response = await client.delete(f"/users/{user_id}")

        # Verify response (idempotent 200)
        assert response.status_code == 200
        assert response.json() == {"deleted": True}

        # Service still called (implementation handles non-existent users gracefully)
        mock_service.gdpr_delete.assert_called_once_with(user_id, user_id)


@pytest.mark.integration
async def test_get_user_profile_endpoint(wired_app, async_redis):
    """Test user profile export endpoint."""
    app, client = wired_app

    user_id = uuid4()

    with patch("app.services.personalization.PersonalizationService") as mock_service_class:
        mock_service = AsyncMock()
        mock_service.get_profile_vector = AsyncMock(return_value=None)
        mock_service_class.return_value = mock_service

        # Call profile export endpoint
        response = await client.get(f"/users/{user_id}/profile")

        # Verify response structure
        assert response.status_code == 200
        data = response.json()
        assert "user_id" in data
        assert "click_count" in data
        assert "profile_version" in data
        assert "profile_vector" in data
        assert data["user_id"] == str(user_id)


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
            return_value=SimpleNamespace(
                vector=profile_vector, profile_version=1, context_key=None
            )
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
            return_value=SimpleNamespace(
                vector=None, profile_version=0, context_key=None
            )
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

            response = await client.post(
                "/search", json=search_request.model_dump(mode="json")
            )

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

    with patch("app.services.personalization.PersonalizationService") as mock_service_class, \
         patch.object(settings.feature_flags, "personalization_enabled", False):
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
