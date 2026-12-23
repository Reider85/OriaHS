"""Unit tests for PersonalizationService (PR-01, PS-04).

Tests real document-embedding-based EMA aggregation, adaptive alpha, cold-start
handling, personalized scoring, GDPR compliance, and failure fallbacks.
All database and embedding operations are mocked with AsyncMock.
"""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import numpy as np
import pytest

from app.config import PersonalizationConfig
from app.services.personalization import PersonalizationService


@pytest.fixture
def mock_session():
    """Mock async session for database operations."""
    return AsyncMock()


@pytest.fixture
def mock_config():
    """Personalization config with test values."""
    return PersonalizationConfig(
        ema_alpha_new=0.5,
        ema_alpha_established=0.05,
        new_user_click_threshold=10,
        profile_weight=0.3,
        fused_weight=0.7,
        cold_start_enabled=True,
        profile_dimension=1024,
        gdpr_delete_endpoint_enabled=True,
    )


@pytest.fixture
def personalization_service(mock_session, mock_config):
    """Personalization service with mocked session and config."""
    return PersonalizationService(mock_session, mock_config)


def _unit_vector(dim: int = 1024, *, seed: int = 1) -> np.ndarray:
    """Deterministic L2-normalized float32 vector for tests."""
    rng = np.random.default_rng(seed)
    vec = rng.standard_normal(dim).astype(np.float32)
    return vec / np.linalg.norm(vec)


def _mock_document(tenant_id, *, title="Clicked title", content="Clicked content"):
    return SimpleNamespace(
        id=uuid4(),
        tenant_id=tenant_id,
        title=title,
        content=content,
        attributes={},
    )


def _mock_embedding_service(vector: np.ndarray) -> AsyncMock:
    service = AsyncMock()
    service.embed_document_vector = AsyncMock(return_value=vector)
    return service


class TestPersonalizationService:
    """Test suite for PersonalizationService methods."""

    @pytest.mark.asyncio
    async def test_get_profile_vector_cold_start(self, personalization_service):
        """Test get_profile_vector returns None for cold-start users."""
        with patch("app.services.personalization.get_by_id", return_value=None):
            profile = await personalization_service.get_profile_vector(uuid4(), uuid4())
            assert profile is None

    @pytest.mark.asyncio
    async def test_get_profile_vector_null_vector(self, personalization_service):
        """Test get_profile_vector returns None when profile_vector is NULL."""
        mock_user = MagicMock()
        mock_user.profile_vector = None
        mock_user.click_count = 5

        with patch("app.services.personalization.get_by_id", return_value=mock_user):
            profile = await personalization_service.get_profile_vector(uuid4(), uuid4())
            assert profile is None

    @pytest.mark.asyncio
    async def test_get_profile_vector_no_clicks(self, personalization_service):
        """Test get_profile_vector returns None when click_count is 0."""
        mock_user = MagicMock()
        mock_user.profile_vector = [0.1] * 1024
        mock_user.click_count = 0

        with patch("app.services.personalization.get_by_id", return_value=mock_user):
            profile = await personalization_service.get_profile_vector(uuid4(), uuid4())
            assert profile is None

    @pytest.mark.asyncio
    async def test_get_profile_vector_success(self, personalization_service):
        """Test get_profile_vector returns valid profile vector."""
        mock_user = MagicMock()
        mock_user.profile_vector = [0.1] * 1024
        mock_user.click_count = 5

        with patch("app.services.personalization.get_by_id", return_value=mock_user):
            profile = await personalization_service.get_profile_vector(uuid4(), uuid4())
            assert profile is not None
            assert len(profile) == 1024
            assert isinstance(profile, np.ndarray)

    @pytest.mark.asyncio
    async def test_update_on_click_first_click_uses_document_embedding(
        self, personalization_service
    ):
        """First click sets profile to the normalized embedding of the clicked document."""
        user_id = uuid4()
        tenant_id = uuid4()
        clicked_doc_id = uuid4()
        doc_vector = _unit_vector(seed=7)
        doc = _mock_document(tenant_id)
        emb_service = _mock_embedding_service(doc_vector)

        mock_user = MagicMock()
        mock_user.tenant_id = tenant_id
        mock_user.click_count = 0
        mock_user.profile_version = 0

        with (
            patch("app.services.personalization.get_live_by_id", return_value=doc) as mock_get_doc,
            patch("app.services.personalization.get_or_create", return_value=mock_user),
            patch("app.services.personalization.update_profile_vector") as mock_update,
            patch("app.services.personalization.increment_click_count") as mock_increment,
            patch("app.services.personalization.get_by_id", return_value=None),
        ):
            await personalization_service.update_on_click(
                user_id, tenant_id, clicked_doc_id, emb_service
            )

            mock_get_doc.assert_awaited_once_with(
                personalization_service._session, clicked_doc_id, tenant_id
            )
            emb_service.embed_document_vector.assert_awaited_once_with(
                title=doc.title, content=doc.content, attributes={}
            )
            mock_update.assert_called_once()
            stored_vector = np.asarray(mock_update.call_args.args[2], dtype=np.float32)
            np.testing.assert_allclose(stored_vector, doc_vector, atol=1e-6)
            assert np.isclose(np.linalg.norm(stored_vector), 1.0, atol=1e-6)
            assert mock_update.call_args.kwargs["bump_version"] is True
            mock_increment.assert_called_once_with(personalization_service._session, user_id)

    @pytest.mark.asyncio
    async def test_update_on_click_new_user_ema(self, personalization_service):
        """EMA with α=0.5 below new_user_click_threshold."""
        user_id = uuid4()
        tenant_id = uuid4()
        clicked_doc_id = uuid4()
        old_profile = _unit_vector(seed=11)
        clicked_vector = _unit_vector(seed=12)
        doc = _mock_document(tenant_id)
        emb_service = _mock_embedding_service(clicked_vector)

        mock_user = MagicMock()
        mock_user.tenant_id = tenant_id
        mock_user.click_count = 9
        mock_user.profile_version = 3
        mock_user.profile_vector = old_profile.tolist()

        with (
            patch("app.services.personalization.get_live_by_id", return_value=doc),
            patch("app.services.personalization.get_or_create", return_value=mock_user),
            patch("app.services.personalization.update_profile_vector") as mock_update,
            patch("app.services.personalization.increment_click_count") as mock_increment,
            patch("app.services.personalization.get_by_id", return_value=mock_user),
            patch("app.services.personalization.metrics.profile_vector_update_errors_total"),
        ):
            await personalization_service.update_on_click(
                user_id, tenant_id, clicked_doc_id, emb_service
            )

            expected = 0.5 * clicked_vector + 0.5 * old_profile
            expected = expected / np.linalg.norm(expected)
            stored_vector = np.asarray(mock_update.call_args.args[2], dtype=np.float32)
            np.testing.assert_allclose(stored_vector, expected, atol=1e-6)
            assert mock_update.call_args.kwargs["bump_version"] is True
            mock_increment.assert_called_once_with(personalization_service._session, user_id)

    @pytest.mark.asyncio
    async def test_update_on_click_established_user_ema(self, personalization_service):
        """EMA with α=0.05 at or above new_user_click_threshold."""
        user_id = uuid4()
        tenant_id = uuid4()
        clicked_doc_id = uuid4()
        old_profile = _unit_vector(seed=21)
        clicked_vector = _unit_vector(seed=22)
        doc = _mock_document(tenant_id)
        emb_service = _mock_embedding_service(clicked_vector)

        mock_user = MagicMock()
        mock_user.tenant_id = tenant_id
        mock_user.click_count = 15
        mock_user.profile_version = 3
        mock_user.profile_vector = old_profile.tolist()

        with (
            patch("app.services.personalization.get_live_by_id", return_value=doc),
            patch("app.services.personalization.get_or_create", return_value=mock_user),
            patch("app.services.personalization.update_profile_vector") as mock_update,
            patch("app.services.personalization.increment_click_count"),
            patch("app.services.personalization.get_by_id", return_value=mock_user),
            patch("app.services.personalization.metrics.profile_vector_update_errors_total"),
        ):
            await personalization_service.update_on_click(
                user_id, tenant_id, clicked_doc_id, emb_service
            )

            expected = 0.05 * clicked_vector + 0.95 * old_profile
            expected = expected / np.linalg.norm(expected)
            stored_vector = np.asarray(mock_update.call_args.args[2], dtype=np.float32)
            np.testing.assert_allclose(stored_vector, expected, atol=1e-6)
            assert mock_update.call_args.kwargs["bump_version"] is True

    @pytest.mark.asyncio
    async def test_update_on_click_missing_document_skips_update(
        self, personalization_service, caplog
    ):
        """Missing/deleted/foreign document: profile and counters unchanged, error observable."""
        user_id = uuid4()
        tenant_id = uuid4()
        clicked_doc_id = uuid4()
        emb_service = _mock_embedding_service(_unit_vector())

        with (
            patch("app.services.personalization.get_live_by_id", return_value=None),
            patch("app.services.personalization.get_or_create") as mock_get_or_create,
            patch("app.services.personalization.update_profile_vector") as mock_update,
            patch("app.services.personalization.increment_click_count") as mock_increment,
            patch("app.services.personalization.metrics.profile_vector_update_errors_total") as err,
            caplog.at_level("WARNING"),
        ):
            await personalization_service.update_on_click(
                user_id, tenant_id, clicked_doc_id, emb_service
            )

            mock_get_or_create.assert_not_awaited()
            mock_update.assert_not_awaited()
            mock_increment.assert_not_awaited()
            emb_service.embed_document_vector.assert_not_awaited()
            err.labels.assert_called_once_with(reason="document_not_found")
            err.labels.return_value.inc.assert_called_once()
            assert len(caplog.records) == 1
            assert caplog.records[0].doc_id == str(clicked_doc_id)
            assert caplog.records[0].reason == "document_not_found"

    @pytest.mark.asyncio
    async def test_update_on_click_empty_document_skips_update(self, personalization_service):
        """Empty title and content: profile and counters unchanged."""
        user_id = uuid4()
        tenant_id = uuid4()
        doc = _mock_document(tenant_id, title="  ", content="")
        emb_service = _mock_embedding_service(_unit_vector())

        with (
            patch("app.services.personalization.get_live_by_id", return_value=doc),
            patch("app.services.personalization.update_profile_vector") as mock_update,
            patch("app.services.personalization.increment_click_count") as mock_increment,
            patch("app.services.personalization.metrics.profile_vector_update_errors_total") as err,
        ):
            await personalization_service.update_on_click(user_id, uuid4(), uuid4(), emb_service)

            mock_update.assert_not_awaited()
            mock_increment.assert_not_awaited()
            err.labels.assert_called_once_with(reason="empty_text")
            err.labels.return_value.inc.assert_called_once()

    @pytest.mark.asyncio
    async def test_update_on_click_tenant_mismatch_skips_update(self, personalization_service):
        """Cross-tenant user/document pair never trains a profile."""
        user_id = uuid4()
        tenant_id = uuid4()
        own_tenant = uuid4()
        doc = _mock_document(tenant_id)
        emb_service = _mock_embedding_service(_unit_vector())
        mock_user = MagicMock()
        mock_user.tenant_id = own_tenant

        with (
            patch("app.services.personalization.get_live_by_id", return_value=doc),
            patch("app.services.personalization.get_or_create", return_value=mock_user),
            patch("app.services.personalization.update_profile_vector") as mock_update,
            patch("app.services.personalization.increment_click_count") as mock_increment,
            patch("app.services.personalization.metrics.profile_vector_update_errors_total") as err,
        ):
            await personalization_service.update_on_click(user_id, tenant_id, uuid4(), emb_service)

            mock_update.assert_not_awaited()
            mock_increment.assert_not_awaited()
            err.labels.assert_called_once_with(reason="tenant_mismatch")

    @pytest.mark.asyncio
    async def test_update_on_click_embedding_failure_propagates(self, personalization_service):
        """EmbeddingService errors are re-raised (PS-05 retry), never replaced by random vectors."""
        user_id = uuid4()
        tenant_id = uuid4()
        clicked_doc_id = uuid4()
        doc = _mock_document(tenant_id)
        emb_service = _mock_embedding_service(_unit_vector())
        emb_service.embed_document_vector.side_effect = RuntimeError("model unavailable")

        with (
            patch("app.services.personalization.get_live_by_id", return_value=doc),
            patch("app.services.personalization.get_or_create") as mock_get_or_create,
            patch("app.services.personalization.update_profile_vector") as mock_update,
            patch("app.services.personalization.increment_click_count") as mock_increment,
            patch("app.services.personalization.metrics.profile_vector_update_errors_total") as err,
            pytest.raises(RuntimeError, match="model unavailable"),
        ):
            await personalization_service.update_on_click(
                user_id, tenant_id, clicked_doc_id, emb_service
            )

            mock_get_or_create.assert_not_awaited()
            mock_update.assert_not_awaited()
            mock_increment.assert_not_awaited()
            err.labels.assert_called_once_with(reason="embedding_failed")
            err.labels.return_value.inc.assert_called_once()

    @pytest.mark.asyncio
    async def test_personalize_scores_cold_start(self, personalization_service):
        """Test personalize_scores returns fused hits unchanged for cold-start."""
        fused_hits = [(uuid4(), 0.8), (uuid4(), 0.6)]
        doc_vectors = {uuid4(): _unit_vector()}

        with patch.object(personalization_service, "get_profile_vector", return_value=None):
            result = await personalization_service.personalize_scores(
                fused_hits, uuid4(), uuid4(), doc_vectors
            )
            assert result == fused_hits  # Unchanged for cold-start

    @pytest.mark.asyncio
    async def test_personalize_scores_applied(self, personalization_service):
        """Test personalize_scores applies personalized scoring correctly."""
        user_id = uuid4()
        tenant_id = uuid4()
        doc_id1 = uuid4()
        doc_id2 = uuid4()

        profile = _unit_vector(seed=31)
        vec1 = _unit_vector(seed=32)
        vec2 = _unit_vector(seed=33)
        doc_vectors = {doc_id1: vec1, doc_id2: vec2}

        with patch.object(personalization_service, "get_profile_vector", return_value=profile):
            fused_hits = [(doc_id1, 0.8), (doc_id2, 0.6)]
            result = await personalization_service.personalize_scores(
                fused_hits, user_id, tenant_id, doc_vectors
            )

            assert len(result) == 2
            for doc_id, final_score in result:
                original_score = next(score for d, score in fused_hits if d == doc_id)
                cosine_sim = np.dot(profile, doc_vectors[doc_id])
                expected_score = 0.7 * original_score + 0.3 * cosine_sim
                assert abs(final_score - expected_score) < 1e-6

    @pytest.mark.asyncio
    async def test_personalize_scores_uses_explicit_profile(self, personalization_service):
        """Orchestrator-supplied profile (including contextual) wins over DB default."""
        doc_id = uuid4()
        explicit = _unit_vector(seed=41)
        doc_vector = _unit_vector(seed=42)
        fused_hits = [(doc_id, 0.8)]

        with patch.object(personalization_service, "get_profile_vector") as mock_get:
            result = await personalization_service.personalize_scores(
                fused_hits,
                uuid4(),
                uuid4(),
                {doc_id: doc_vector},
                profile_vector=explicit,
            )
            mock_get.assert_not_awaited()
            assert abs(result[0][1] - (0.7 * 0.8 + 0.3 * np.dot(explicit, doc_vector))) < 1e-6

            # Explicit None = cold-start, even if DB would return a profile.
            mock_get.return_value = _unit_vector(seed=43)
            cold = await personalization_service.personalize_scores(
                fused_hits, uuid4(), uuid4(), {doc_id: doc_vector}, profile_vector=None
            )
            assert cold == fused_hits

    @pytest.mark.asyncio
    async def test_gdpr_delete(self, personalization_service):
        """Test GDPR delete resets user profile."""
        user_id = uuid4()
        tenant_id = uuid4()

        with patch("app.services.personalization.reset_profile") as mock_reset:
            await personalization_service.gdpr_delete(user_id, tenant_id)
            mock_reset.assert_called_once_with(
                personalization_service._session, user_id, tenant_id=tenant_id
            )

    def test_ema_formula_new_user(self, personalization_service):
        """Test EMA formula with new user (alpha=0.5)."""
        old_profile = np.array([0.1, 0.2, 0.3])
        clicked_vector = np.array([0.4, 0.5, 0.6])

        expected = 0.5 * clicked_vector + 0.5 * old_profile
        result = (
            personalization_service._config.ema_alpha_new * clicked_vector
            + (1 - personalization_service._config.ema_alpha_new) * old_profile
        )
        np.testing.assert_array_almost_equal(result, expected)

    def test_ema_formula_established_user(self, personalization_service):
        """Test EMA formula with established user (alpha=0.05)."""
        old_profile = np.array([0.1, 0.2, 0.3])
        clicked_vector = np.array([0.4, 0.5, 0.6])

        expected = 0.05 * clicked_vector + 0.95 * old_profile
        result = (
            personalization_service._config.ema_alpha_established * clicked_vector
            + (1 - personalization_service._config.ema_alpha_established) * old_profile
        )
        np.testing.assert_array_almost_equal(result, expected)

    def test_no_placeholder_vectors_in_service(self):
        """PS-04 AC: no random/TODO placeholder vectors remain in personalization.py."""
        source = Path("app/services/personalization.py").read_text(encoding="utf-8")
        assert "np.random" not in source
        assert "randn" not in source
        assert "TODO" not in source
