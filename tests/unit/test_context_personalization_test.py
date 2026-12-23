"""Unit tests for contextual personalization (PR-05, PS-04)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import numpy as np
import pytest

from app.api.schemas import SearchContext
from app.config import PersonalizationConfig
from app.services.personalization import PersonalizationService


def _unit_vector(seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    vec = rng.standard_normal(1024).astype(np.float32)
    return vec / np.linalg.norm(vec)


def test_resolve_context_key_none():
    """Test resolve_context_key with None context."""
    result = PersonalizationService.resolve_context_key(None)
    assert result is None


def test_resolve_context_key_session():
    """Test resolve_context_key with session context."""
    context = SearchContext(session_id="test-session", device=None, time_of_day=None)
    result = PersonalizationService.resolve_context_key(context)
    assert result == "session:test-session"


def test_resolve_context_key_time_of_day():
    """Test resolve_context_key with time_of_day context (no session)."""
    context = SearchContext(session_id=None, device=None, time_of_day="morning")
    result = PersonalizationService.resolve_context_key(context)
    assert result == "time-of-day:morning"


def test_resolve_context_key_device():
    """Test resolve_context_key with device context."""
    context = SearchContext(session_id=None, device="mobile", time_of_day=None)
    result = PersonalizationService.resolve_context_key(context)
    assert result == "device:mobile"


def test_resolve_context_key_priority():
    """Test context key priority: session > time_of_day > device."""
    context = SearchContext(session_id="test-session", device="mobile", time_of_day="morning")
    assert PersonalizationService.resolve_context_key(context) == "session:test-session"

    context = SearchContext(session_id=None, device="mobile", time_of_day="morning")
    assert PersonalizationService.resolve_context_key(context) == "time-of-day:morning"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("context", "expected_key", "expected_alpha"),
    [
        (SearchContext(session_id="sess-1", device=None, time_of_day=None), "session:sess-1", 0.5),
        (
            SearchContext(session_id=None, device=None, time_of_day="morning"),
            "time-of-day:morning",
            0.1,
        ),
        (SearchContext(session_id=None, device="mobile", time_of_day=None), "device:mobile", 0.1),
    ],
)
async def test_contextual_update_uses_document_embedding_and_context_alpha(
    context, expected_key, expected_alpha
):
    """Contextual EMA uses the real clicked-document vector and context-specific α."""
    config = PersonalizationConfig()
    service = PersonalizationService(AsyncMock(), config)
    user_id = uuid4()
    tenant_id = uuid4()
    clicked_doc_id = uuid4()

    old_profile = _unit_vector(seed=51)
    clicked_vector = _unit_vector(seed=52)
    doc = SimpleNamespace(
        id=clicked_doc_id, tenant_id=tenant_id, title="Title", content="Body", attributes={}
    )
    emb_service = AsyncMock()
    emb_service.embed_document_vector = AsyncMock(return_value=clicked_vector)
    context_profile = MagicMock()
    context_profile.profile_vector = old_profile.tolist()
    context_profile.profile_version = 3

    with (
        patch("app.services.personalization.get_live_by_id", return_value=doc),
        patch("app.services.personalization.get_by_id", return_value=None),
        patch("app.services.personalization.get_profile", return_value=context_profile),
        patch("app.services.personalization.upsert_profile") as mock_upsert,
        patch("app.services.personalization.metrics.profile_vector_update_errors_total"),
    ):
        key = await service.update_on_click_contextual(
            user_id, tenant_id, clicked_doc_id, emb_service, context
        )

        assert key == expected_key
        emb_service.embed_document_vector.assert_awaited_once_with(
            title="Title", content="Body", attributes={}
        )
        expected = expected_alpha * clicked_vector + (1 - expected_alpha) * old_profile
        expected = expected / np.linalg.norm(expected)
        stored = np.asarray(mock_upsert.call_args.args[3], dtype=np.float32)
        np.testing.assert_allclose(stored, expected, atol=1e-6)


@pytest.mark.asyncio
async def test_contextual_update_missing_document_does_not_upsert():
    """Missing document: contextual profile is untouched and error is counted."""
    service = PersonalizationService(AsyncMock(), PersonalizationConfig())
    context = SearchContext(session_id="sess-1", device=None, time_of_day=None)

    with (
        patch("app.services.personalization.get_live_by_id", return_value=None),
        patch("app.services.personalization.upsert_profile") as mock_upsert,
        patch("app.services.personalization.metrics.profile_vector_update_errors_total") as err,
    ):
        key = await service.update_on_click_contextual(
            uuid4(), uuid4(), uuid4(), AsyncMock(), context
        )

        assert key == "session:sess-1"
        mock_upsert.assert_not_awaited()
        err.labels.assert_called_once_with(reason="document_not_found")
