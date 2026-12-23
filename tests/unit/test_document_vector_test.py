"""Unit tests for EmbeddingService.embed_document_vector (PS-04).

Verifies that click-time document embedding reuses indexing-time text
preparation, chunk aggregation and the content-hash Redis cache via
``embed_texts``, without requiring a real model download.
"""

from unittest.mock import AsyncMock, patch

import numpy as np
import pytest

from app.config import EmbeddingConfig
from app.embedding.chunking import ChunkingService, WhitespaceTokenizer
from app.embedding.service import EXPECTED_DIMENSION, EmbeddingService


@pytest.fixture
def service() -> EmbeddingService:
    return EmbeddingService(config=EmbeddingConfig())


def _unit_vector(seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    vec = rng.standard_normal(EXPECTED_DIMENSION).astype(np.float32)
    return vec / np.linalg.norm(vec)


@pytest.mark.asyncio
async def test_single_strategy_uses_cached_embed_texts(service: EmbeddingService):
    """Short document: title + content text prepared and L2-normalized."""
    raw = _unit_vector(seed=1) * 3.0
    embed_texts = AsyncMock(return_value=np.array([raw], dtype=np.float32))

    with (
        patch("app.config.settings.feature_flags.asymmetric_indexing_enabled", True),
        patch.object(ChunkingService, "_get_tokenizer", return_value=WhitespaceTokenizer()),
        patch.object(service, "embed_texts", embed_texts),
    ):
        result = await service.embed_document_vector("Title", "short body", {})

    embed_texts.assert_awaited_once_with(["Title\nshort body"])
    assert result.dtype == np.float32
    assert result.shape == (EXPECTED_DIMENSION,)
    np.testing.assert_allclose(result, _unit_vector(seed=1), atol=1e-6)


@pytest.mark.asyncio
async def test_weighted_strategy_matches_indexing_aggregation(service: EmbeddingService):
    """Medium document: weighted average with the same title×3 / body×1 weights."""
    v_title = _unit_vector(seed=2)
    v_body = _unit_vector(seed=3)
    body = " ".join(["word"] * 250)
    embed_texts = AsyncMock(return_value=np.array([v_title, v_body], dtype=np.float32))

    with (
        patch("app.config.settings.feature_flags.asymmetric_indexing_enabled", True),
        patch.object(ChunkingService, "_get_tokenizer", return_value=WhitespaceTokenizer()),
        patch.object(service, "embed_texts", embed_texts),
    ):
        result = await service.embed_document_vector("Title", body, {})

    embed_texts.assert_awaited_once_with(["Title", body])
    expected = ChunkingService.weighted_average(
        {"title": v_title, "body": v_body}, {"title": 3.0, "body": 1.0}
    )
    np.testing.assert_allclose(result, expected, atol=1e-6)


@pytest.mark.asyncio
async def test_multi_chunk_strategy_aggregates_chunks(service: EmbeddingService):
    """Long document: uniform average of chunk embeddings via weighted_average."""
    v1 = _unit_vector(seed=4)
    v2 = _unit_vector(seed=5)
    body = " ".join(["word"] * 600)
    embed_texts = AsyncMock(return_value=np.array([v1, v2], dtype=np.float32))

    with (
        patch("app.config.settings.feature_flags.asymmetric_indexing_enabled", True),
        patch.object(ChunkingService, "_get_tokenizer", return_value=WhitespaceTokenizer()),
        patch.object(service, "embed_texts", embed_texts),
    ):
        result = await service.embed_document_vector("Title", body, {})

    assert embed_texts.await_count == 1
    assert len(embed_texts.call_args.args[0]) == 2
    expected = ChunkingService.weighted_average({"0": v1, "1": v2}, {"0": 1.0, "1": 1.0})
    np.testing.assert_allclose(result, expected, atol=1e-6)


@pytest.mark.asyncio
async def test_legacy_mode_embeds_content_only(service: EmbeddingService):
    """Asymmetric indexing disabled: same content embedding as legacy reconciler."""
    raw = _unit_vector(seed=6) * 2.0
    embed_texts = AsyncMock(return_value=np.array([raw], dtype=np.float32))

    with (
        patch("app.config.settings.feature_flags.asymmetric_indexing_enabled", False),
        patch.object(service, "embed_texts", embed_texts),
    ):
        result = await service.embed_document_vector("Title", "Body", {})

    embed_texts.assert_awaited_once_with(["Body"])
    np.testing.assert_allclose(result, _unit_vector(seed=6), atol=1e-6)


@pytest.mark.asyncio
async def test_zero_vector_rejected(service: EmbeddingService):
    """Zero-norm embedding never becomes a profile vector."""
    embed_texts = AsyncMock(return_value=np.zeros((1, EXPECTED_DIMENSION), dtype=np.float32))

    with (
        patch("app.config.settings.feature_flags.asymmetric_indexing_enabled", False),
        patch.object(service, "embed_texts", embed_texts),
        pytest.raises(ValueError, match="norm"),
    ):
        await service.embed_document_vector("Title", "Body", {})
