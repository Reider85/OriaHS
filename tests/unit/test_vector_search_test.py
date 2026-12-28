"""P-10: vector search channel — Qdrant kNN + payload filter (ARCHITECT §6.1).

Unit tests with a mocked async Qdrant client: asserts filter construction
(§8.3), tenant isolation, query-embedding cache behaviour, result mapping,
score normalization and timeout propagation.
"""

import uuid
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pytest
from qdrant_client.http import models as qmodels

from app.embedding.cache import EmbeddingCache
from app.embedding.service import EmbeddingService
from app.search.exceptions import QdrantTimeoutError, QdrantUnavailableError
from app.search.filters import SearchFilters
from app.search.vector import (
    SNIPPET_LENGTH,
    VectorHit,
    build_qdrant_filter,
    vector_search,
)

# Default model name (matches EmbeddingConfig.model_name default)
DEFAULT_MODEL_NAME = "bge-m3-v1"


def _scored_point(doc_id: str, score: float, tenant_id: str) -> qmodels.ScoredPoint:
    return qmodels.ScoredPoint(
        id=doc_id,
        version=1,
        score=score,
        payload={
            "doc_id": doc_id,
            "tenant_id": tenant_id,
            "model_name": DEFAULT_MODEL_NAME,
        },
    )


def _fake_session(title_map: dict[str, dict]) -> AsyncMock:
    """Session mock whose ``execute`` returns title/snippet rows for doc_ids."""
    rows = []
    for doc_id, values in title_map.items():
        row = MagicMock()
        row.id = uuid.UUID(doc_id)
        row.title = values["title"]
        row.content_snippet = values["snippet"]
        rows.append(row)
    result = MagicMock()
    result.all.return_value = rows

    session = AsyncMock()
    session.execute = AsyncMock(return_value=result)
    return session


async def _hit_vector() -> np.ndarray:
    return np.full(1024, 0.01, dtype=np.float32)


def test_build_qdrant_filter_tenant_isolation() -> None:
    tenant = uuid.uuid4()
    qfilter = build_qdrant_filter(tenant, SearchFilters(), DEFAULT_MODEL_NAME)

    assert isinstance(qfilter.must, list)
    keys = {c.key for c in qfilter.must if isinstance(c, qmodels.FieldCondition)}
    assert "tenant_id" in keys
    assert "model_name" in keys
    tenant_cond = next(
        c for c in qfilter.must if isinstance(c, qmodels.FieldCondition) and c.key == "tenant_id"
    )
    assert tenant_cond.match == qmodels.MatchValue(value=str(tenant))


def test_build_qdrant_filter_language() -> None:
    tenant = uuid.uuid4()
    qfilter = build_qdrant_filter(tenant, SearchFilters(language=["ru"]), DEFAULT_MODEL_NAME)
    cond = next(
        c for c in qfilter.must if isinstance(c, qmodels.FieldCondition) and c.key == "language"
    )
    assert cond.match == qmodels.MatchAny(any=["ru"])


def test_build_qdrant_filter_tags() -> None:
    tenant = uuid.uuid4()
    qfilter = build_qdrant_filter(tenant, SearchFilters(tags_any=["news"]), DEFAULT_MODEL_NAME)
    cond = next(
        c for c in qfilter.must if isinstance(c, qmodels.FieldCondition) and c.key == "tags"
    )
    assert cond.match == qmodels.MatchAny(any=["news"])


def test_build_qdrant_filter_attributes() -> None:
    tenant = uuid.uuid4()
    qfilter = build_qdrant_filter(
        tenant,
        SearchFilters(attributes={"category": "AI", "price": {"gte": 100, "lte": 5000}}),
        DEFAULT_MODEL_NAME,
    )
    conds = [c for c in qfilter.must if isinstance(c, qmodels.FieldCondition)]
    category = next(c for c in conds if c.key == "attributes.category")
    assert category.match == qmodels.MatchValue(value="AI")

    price = next(c for c in conds if c.key == "attributes.price")
    assert price.range == qmodels.Range(gte=100, lte=5000)


def test_build_qdrant_filter_created_after() -> None:
    tenant = uuid.uuid4()
    since = datetime.now(UTC)
    qfilter = build_qdrant_filter(tenant, SearchFilters(created_after=since), DEFAULT_MODEL_NAME)
    cond = next(
        c for c in qfilter.must if isinstance(c, qmodels.FieldCondition) and c.key == "created_at"
    )
    assert cond.range == qmodels.DatetimeRange(gte=since)


def test_build_qdrant_filter_no_optional_conditions() -> None:
    tenant = uuid.uuid4()
    qfilter = build_qdrant_filter(tenant, SearchFilters(), DEFAULT_MODEL_NAME)
    assert len(qfilter.must) == 2  # only tenant_id + model_name


async def test_returns_vector_hits_with_titles() -> None:
    tenant = uuid.uuid4()
    doc_id = str(uuid.uuid4())
    client = MagicMock()
    client.search = AsyncMock(return_value=[_scored_point(doc_id, 0.9, str(tenant))])

    cache = MagicMock(spec=EmbeddingCache)
    cache.get_query_embedding = AsyncMock(return_value=await _hit_vector())

    service = MagicMock(spec=EmbeddingService)
    session = _fake_session({doc_id: {"title": "Matched", "snippet": "leading content..."}})

    hits = await vector_search(
        session=session,
        qdrant_client=client,
        embedding_service=service,
        embedding_cache=cache,
        query="test query",
        tenant_id=tenant,
        filters=SearchFilters(),
        collection_name="test_collection",
        model_name="bge-m3",
        k=50,
    )

    assert len(hits) == 1
    hit = hits[0]
    assert isinstance(hit, VectorHit)
    assert hit.source == "vector"
    assert hit.doc_id == uuid.UUID(doc_id)
    assert hit.title == "Matched"
    assert hit.content_snippet == "leading content..."
    assert 0 <= hit.score <= 1
    service.embed_query.assert_not_called()
    cache.set_query_embedding.assert_not_awaited()


async def test_results_sorted_by_score_desc_and_k_forwarded() -> None:
    tenant = uuid.uuid4()
    doc_a, doc_b = str(uuid.uuid4()), str(uuid.uuid4())
    client = MagicMock()
    client.search = AsyncMock(
        return_value=[
            _scored_point(doc_a, 0.9, str(tenant)),
            _scored_point(doc_b, 0.7, str(tenant)),
        ]
    )
    cache = MagicMock(spec=EmbeddingCache)
    cache.get_query_embedding = AsyncMock(return_value=await _hit_vector())
    service = MagicMock(spec=EmbeddingService)

    hits = await vector_search(
        session=_fake_session({}),
        qdrant_client=client,
        embedding_service=service,
        embedding_cache=cache,
        query="q",
        tenant_id=tenant,
        filters=SearchFilters(),
        collection_name="test_collection",
        model_name="bge-m3",
        k=5,
    )

    assert hits == sorted(hits, key=lambda h: -h.score)
    call = client.search.await_args
    # With asymmetric indexing enabled (default), limit should be 15 (k*3, capped at 200)
    from unittest.mock import patch

    with patch("app.search.vector.settings") as mock_settings:
        mock_settings.qdrant.search_timeout_seconds = 1.5
        mock_settings.feature_flags.asymmetric_indexing_enabled = True
        hits = await vector_search(
            session=_fake_session({}),
            qdrant_client=client,
            embedding_service=service,
            embedding_cache=cache,
            query="q",
            tenant_id=tenant,
            filters=SearchFilters(),
            collection_name="test_collection",
            model_name="bge-m3",
            k=5,
        )
        call = client.search.await_args
        assert call.kwargs["limit"] == 15  # k*3 = 15

        # Test flag off
        mock_settings.feature_flags.asymmetric_indexing_enabled = False
        # Create new service instance with updated settings
        service = MagicMock(spec=EmbeddingService)
        hits = await vector_search(
            session=_fake_session({}),
            qdrant_client=client,
            embedding_service=service,
            embedding_cache=cache,
            query="q",
            tenant_id=tenant,
            filters=SearchFilters(),
            collection_name="test_collection",
            model_name="bge-m3",
            k=5,
        )
        call = client.search.await_args
        assert call.kwargs["limit"] == 5  # k when flag off


async def test_vector_search_aggregates_duplicate_doc_ids() -> None:
    """Test that vector search aggregates max(score) for duplicate doc_ids."""
    tenant = uuid.uuid4()
    doc_id = str(uuid.uuid4())

    # Return 3 points for the same doc_id with different scores
    client = MagicMock()
    client.search = AsyncMock(
        return_value=[
            _scored_point(doc_id, 0.9, str(tenant)),  # highest score
            _scored_point(doc_id, 0.7, str(tenant)),  # middle score
            _scored_point(doc_id, 0.5, str(tenant)),  # lowest score
        ]
    )
    cache = MagicMock(spec=EmbeddingCache)
    cache.get_query_embedding = AsyncMock(return_value=await _hit_vector())
    service = MagicMock(spec=EmbeddingService)

    # Mock session to return title for the doc_id
    session = _fake_session({doc_id: {"title": "Test Doc", "snippet": "Test snippet"}})

    hits = await vector_search(
        session=session,
        qdrant_client=client,
        embedding_service=service,
        embedding_cache=cache,
        query="q",
        tenant_id=tenant,
        filters=SearchFilters(),
        collection_name="test_collection",
        model_name="bge-m3",
        k=5,
    )

    # Should have only 1 hit (aggregated to max score)
    assert len(hits) == 1
    assert hits[0].doc_id == uuid.UUID(doc_id)
    assert hits[0].score == (0.9 + 1) / 2  # max score normalized
    assert hits[0].title == "Test Doc"


async def test_vector_search_no_aggregation_for_unique_docs() -> None:
    """Test that vector search doesn't aggregate when all doc_ids are unique."""
    tenant = uuid.uuid4()
    doc_a, doc_b, doc_c = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())

    client = MagicMock()
    client.search = AsyncMock(
        return_value=[
            _scored_point(doc_a, 0.9, str(tenant)),
            _scored_point(doc_b, 0.7, str(tenant)),
            _scored_point(doc_c, 0.5, str(tenant)),
        ]
    )
    cache = MagicMock(spec=EmbeddingCache)
    cache.get_query_embedding = AsyncMock(return_value=await _hit_vector())
    service = MagicMock(spec=EmbeddingService)

    # Mock session to return titles
    session = _fake_session(
        {
            doc_a: {"title": "Doc A", "snippet": "Snippet A"},
            doc_b: {"title": "Doc B", "snippet": "Snippet B"},
            doc_c: {"title": "Doc C", "snippet": "Snippet C"},
        }
    )

    hits = await vector_search(
        session=session,
        qdrant_client=client,
        embedding_service=service,
        embedding_cache=cache,
        query="q",
        tenant_id=tenant,
        filters=SearchFilters(),
        collection_name="test_collection",
        model_name="bge-m3",
        k=5,
    )

    # Should have 3 hits (no aggregation needed)
    assert len(hits) == 3
    assert {hit.doc_id for hit in hits} == {uuid.UUID(doc_a), uuid.UUID(doc_b), uuid.UUID(doc_c)}


async def test_vector_search_truncates_to_k_after_aggregation() -> None:
    """Test that search returns at most k hits after aggregation."""
    tenant = uuid.uuid4()
    doc_a, doc_b, doc_c = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())

    # Return 4 points: 2 for doc_a, 1 for doc_b, 1 for doc_c (should aggregate to 3)
    client = MagicMock()
    client.search = AsyncMock(
        return_value=[
            _scored_point(doc_a, 0.9, str(tenant)),  # doc_a - high score
            _scored_point(doc_b, 0.8, str(tenant)),  # doc_b
            _scored_point(doc_a, 0.7, str(tenant)),  # doc_a - low score (will be aggregated)
            _scored_point(doc_c, 0.6, str(tenant)),  # doc_c
        ]
    )
    cache = MagicMock(spec=EmbeddingCache)
    cache.get_query_embedding = AsyncMock(return_value=await _hit_vector())
    service = MagicMock(spec=EmbeddingService)

    # Mock session to return titles
    session = _fake_session(
        {
            doc_a: {"title": "Doc A", "snippet": "Snippet A"},
            doc_b: {"title": "Doc B", "snippet": "Snippet B"},
            doc_c: {"title": "Doc C", "snippet": "Snippet C"},
        }
    )

    hits = await vector_search(
        session=session,
        qdrant_client=client,
        embedding_service=service,
        embedding_cache=cache,
        query="q",
        tenant_id=tenant,
        filters=SearchFilters(),
        collection_name="test_collection",
        model_name="bge-m3",
        k=2,  # Request top 2
    )

    # Should have 2 hits (aggregated then truncated to k)
    assert len(hits) == 2
    # Should be doc_a (with max score) and doc_b
    hit_doc_ids = {hit.doc_id for hit in hits}
    assert uuid.UUID(doc_a) in hit_doc_ids
    assert uuid.UUID(doc_b) in hit_doc_ids


async def test_query_embedding_cache_miss_calls_embed_and_stores() -> None:
    tenant = uuid.uuid4()
    doc_id = str(uuid.uuid4())
    client = MagicMock()
    client.search = AsyncMock(return_value=[_scored_point(doc_id, 0.8, str(tenant))])

    cache = MagicMock(spec=EmbeddingCache)
    cache.get_query_embedding = AsyncMock(return_value=None)
    cache.set_query_embedding = AsyncMock()

    service = MagicMock(spec=EmbeddingService)
    service.embed_query = AsyncMock(return_value=await _hit_vector())

    await vector_search(
        session=_fake_session({}),
        qdrant_client=client,
        embedding_service=service,
        embedding_cache=cache,
        query="unknown query",
        tenant_id=tenant,
        filters=SearchFilters(),
        collection_name="test_collection",
        model_name="bge-m3",
    )

    service.embed_query.assert_awaited_once_with("unknown query")
    cache.set_query_embedding.assert_awaited_once_with(
        "unknown query", "bge-m3", service.embed_query.return_value
    )


async def test_qdrant_timeout_raises_qdrant_timeout() -> None:
    tenant = uuid.uuid4()
    client = MagicMock()
    client.search = AsyncMock(side_effect=TimeoutError())
    cache = MagicMock(spec=EmbeddingCache)
    cache.get_query_embedding = AsyncMock(return_value=await _hit_vector())
    service = MagicMock(spec=EmbeddingService)

    with pytest.raises(QdrantTimeoutError):
        await vector_search(
            session=_fake_session({}),
            qdrant_client=client,
            embedding_service=service,
            embedding_cache=cache,
            query="q",
            tenant_id=tenant,
            filters=SearchFilters(),
            collection_name="test_collection",
            model_name="bge-m3",
        )


async def test_qdrant_api_exception_raises_unavailable() -> None:
    from qdrant_client.http.exceptions import ApiException

    tenant = uuid.uuid4()
    client = MagicMock()
    client.search = AsyncMock(side_effect=ApiException("connection refused"))
    cache = MagicMock(spec=EmbeddingCache)
    cache.get_query_embedding = AsyncMock(return_value=await _hit_vector())
    service = MagicMock(spec=EmbeddingService)

    with pytest.raises(QdrantUnavailableError):
        await vector_search(
            session=_fake_session({}),
            qdrant_client=client,
            embedding_service=service,
            embedding_cache=cache,
            query="q",
            tenant_id=tenant,
            filters=SearchFilters(),
            collection_name="test_collection",
            model_name="bge-m3",
        )


async def test_empty_result_returns_empty_list() -> None:
    tenant = uuid.uuid4()
    client = MagicMock()
    client.search = AsyncMock(return_value=[])
    cache = MagicMock(spec=EmbeddingCache)
    cache.get_query_embedding = AsyncMock(return_value=await _hit_vector())
    service = MagicMock(spec=EmbeddingService)

    hits = await vector_search(
        session=_fake_session({}),
        qdrant_client=client,
        embedding_service=service,
        embedding_cache=cache,
        query="no match",
        tenant_id=tenant,
        filters=SearchFilters(),
        collection_name="test_collection",
        model_name="bge-m3",
    )
    assert hits == []


def test_snippet_length_constant() -> None:
    assert SNIPPET_LENGTH == 200


@pytest.mark.asyncio
async def test_embed_query_none_returns_empty() -> None:
    """Test that embed_query returning None (negative cache) returns empty results."""
    # Mock embedding service that returns None (negative cache hit)
    mock_service = MagicMock(spec=EmbeddingService)
    mock_service.embed_query = AsyncMock(return_value=None)

    # Mock embedding cache
    mock_cache = MagicMock(spec=EmbeddingCache)
    mock_cache.get_query_embedding = AsyncMock(return_value=None)

    # Mock Qdrant client
    mock_client = AsyncMock()
    mock_client.search = AsyncMock(return_value=[])

    # Call vector search
    hits = await vector_search(
        session=AsyncMock(),
        qdrant_client=mock_client,
        embedding_service=mock_service,
        embedding_cache=mock_cache,
        query="negative cache hit",
        tenant_id=uuid.uuid4(),
        filters=SearchFilters(),
        collection_name="test_collection",
        model_name="bge-m3",
    )

    # Should return empty results
    assert hits == []


@pytest.mark.asyncio
async def test_negative_cache_skip():
    """Vector search returns [] when embed_query returns None (negative cache hit)."""
    from app.config import settings

    # Mock session
    mock_session = AsyncMock()

    # Enable negative cache
    with patch.object(settings.feature_flags, "vector_search_enabled", True):
        # Mock embedding service that returns None (negative cache hit)
        mock_service = MagicMock(spec=EmbeddingService)
        mock_service.embed_query = AsyncMock(return_value=None)

        # Mock embedding cache
        mock_cache = MagicMock(spec=EmbeddingCache)
        mock_cache.get_query_embedding = AsyncMock(return_value=None)

        # Mock Qdrant client
        mock_client = AsyncMock()
        mock_client.search = AsyncMock(return_value=[])

        # Call vector search
        hits = await vector_search(
            session=mock_session,
            qdrant_client=mock_client,
            embedding_service=mock_service,
            embedding_cache=mock_cache,
            query="negative cache hit",
            tenant_id=uuid.uuid4(),
            filters=SearchFilters(),
            collection_name="test_collection",
            model_name="bge-m3",
        )

        # Should return empty results
        assert hits == []

    # Should not have called Qdrant search
    mock_client.search.assert_not_called()
