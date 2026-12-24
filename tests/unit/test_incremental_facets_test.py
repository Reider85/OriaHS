"""PR-11 / PS-07: Incremental facets unit tests (ARCHITECT §8.5).

Tests the tenant-scoped Redis cache, TTL, incremental load-more merge,
graceful degradation on Redis failures, metrics, and orchestrator integration.
Uses fakeredis — no Docker required.
"""

from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from fakeredis.aioredis import FakeRedis
from prometheus_client import generate_latest

from app.api.schemas import FacetBucket, SearchRequest
from app.config import FeatureFlags, IncrementalFacetsConfig, SearchConfig
from app.observability import metrics
from app.search.facets_incremental import (
    IncrementalFacets,
    compute_facets_query_hash,
    merge_facets,
)
from app.search.filters import SearchFilters


def _req(**overrides) -> SearchRequest:
    defaults = {
        "query": "python guide",
        "tenant_id": uuid4(),
        "facets": ["tags"],
        "top_k": 2,
    }
    defaults.update(overrides)
    return SearchRequest(**defaults)


def _metric_value(metric) -> float:
    return metric._value.get()


class TestCacheKeys:
    def test_key_contains_tenant_and_hash_but_not_raw_query(self):
        cache = IncrementalFacets()
        req = _req(query="super-secret-query-text")
        digest = compute_facets_query_hash(req)
        key = cache.cache_key(tenant_id=req.tenant_id, query_hash=digest, page=1)

        assert key.startswith("facets:")
        assert str(req.tenant_id) in key
        assert digest in key
        assert key.endswith(":1")
        assert "super-secret-query-text" not in key
        assert len(digest) == 64  # sha256 hexdigest

    def test_hash_varies_with_query_tenant_filters_fields_but_not_page(self):
        base = _req()
        h = compute_facets_query_hash(base)
        assert compute_facets_query_hash(base) == h  # page lives in the key, not the hash
        assert compute_facets_query_hash(base.model_copy(update={"tenant_id": uuid4()})) != h
        assert compute_facets_query_hash(base.model_copy(update={"query": "other query"})) != h
        assert (
            compute_facets_query_hash(
                base.model_copy(update={"facets": ["tags", "attributes.category"]})
            )
            != h
        )
        assert (
            compute_facets_query_hash(
                base.model_copy(update={"filters": SearchFilters(language=["en"])})
            )
            != h
        )


class TestIncrementalFacets:
    @pytest.mark.asyncio
    async def test_miss_then_hit_no_sql_on_hit(self):
        redis = FakeRedis()
        cache = IncrementalFacets(IncrementalFacetsConfig(cache_ttl_seconds=600))
        session = AsyncMock()
        doc_ids = [uuid4(), uuid4()]
        req = _req()
        digest = compute_facets_query_hash(req)
        expected = {"tags": [FacetBucket(value="python", count=3)]}
        hits_before = _metric_value(metrics.incremental_facets_cache_hits_total)
        misses_before = _metric_value(metrics.incremental_facets_cache_misses_total)

        with patch(
            "app.search.facets_incremental.compute_facets", new_callable=AsyncMock
        ) as mock_compute:
            mock_compute.return_value = expected
            first = await cache.get_or_compute(
                session, redis, doc_ids, ["tags"], digest, 1, 20, tenant_id=req.tenant_id
            )
            second = await cache.get_or_compute(
                session, redis, doc_ids, ["tags"], digest, 1, 20, tenant_id=req.tenant_id
            )

        assert first == second == expected
        assert mock_compute.await_count == 1
        assert session.execute.await_count == 0
        assert _metric_value(metrics.incremental_facets_cache_misses_total) == misses_before + 1
        assert _metric_value(metrics.incremental_facets_cache_hits_total) == hits_before + 1

    @pytest.mark.asyncio
    async def test_ttl_from_config_and_expiry(self):
        redis = FakeRedis()
        cache = IncrementalFacets(IncrementalFacetsConfig(cache_ttl_seconds=600))
        session = AsyncMock()
        doc_ids = [uuid4()]
        req = _req()
        digest = compute_facets_query_hash(req)
        key = cache.cache_key(tenant_id=req.tenant_id, query_hash=digest, page=1)

        with patch(
            "app.search.facets_incremental.compute_facets", new_callable=AsyncMock
        ) as mock_compute:
            mock_compute.return_value = {"tags": [FacetBucket(value="python", count=1)]}
            await cache.get_or_compute(
                session, redis, doc_ids, ["tags"], digest, 1, 20, tenant_id=req.tenant_id
            )
            assert 0 < await redis.ttl(key) <= 600

            # Simulate TTL expiration
            await redis.delete(key)
            await cache.get_or_compute(
                session, redis, doc_ids, ["tags"], digest, 1, 20, tenant_id=req.tenant_id
            )
        assert mock_compute.await_count == 2

    @pytest.mark.asyncio
    async def test_incremental_merge_page2(self):
        redis = FakeRedis()
        cache = IncrementalFacets()
        session = AsyncMock()
        a, b, c, d = uuid4(), uuid4(), uuid4(), uuid4()
        req = _req(top_k=2)
        digest = compute_facets_query_hash(req)
        merges_before = _metric_value(metrics.incremental_facets_merge_total)

        async def fake_compute(doc_ids, sess, facet_fields, top_n):
            if set(doc_ids) == {a, b}:
                return {"tags": [FacetBucket(value="python", count=3)]}
            if set(doc_ids) == {c, d}:
                return {
                    "tags": [
                        FacetBucket(value="python", count=1),
                        FacetBucket(value="sql", count=2),
                    ]
                }
            raise AssertionError(f"unexpected doc_ids: {doc_ids}")

        with patch("app.search.facets_incremental.compute_facets", side_effect=fake_compute):
            page1 = await cache.get_or_compute(
                session, redis, [a, b], ["tags"], digest, 1, 20, tenant_id=req.tenant_id
            )
            page2 = await cache.get_or_compute(
                session, redis, [a, b, c, d], ["tags"], digest, 2, 20, tenant_id=req.tenant_id
            )

        assert page1 == {"tags": [FacetBucket(value="python", count=3)]}
        assert page2 == {
            "tags": [
                FacetBucket(value="python", count=4),
                FacetBucket(value="sql", count=2),
            ]
        }
        assert _metric_value(metrics.incremental_facets_merge_total) == merges_before + 1

    @pytest.mark.asyncio
    async def test_tenant_isolation(self):
        redis = FakeRedis()
        cache = IncrementalFacets()
        session = AsyncMock()
        doc_ids = [uuid4()]
        tenant_a, tenant_b = uuid4(), uuid4()
        payload_a = {"tags": [FacetBucket(value="alpha", count=1)]}
        payload_b = {"tags": [FacetBucket(value="beta", count=2)]}
        digest = compute_facets_query_hash(_req(tenant_id=tenant_a))
        key_a = cache.cache_key(tenant_id=tenant_a, query_hash=digest, page=1)
        key_b = cache.cache_key(tenant_id=tenant_b, query_hash=digest, page=1)
        assert key_a != key_b

        with patch("app.search.facets_incremental.compute_facets", new_callable=AsyncMock) as spy:
            spy.side_effect = [payload_a, payload_b]
            res_a = await cache.get_or_compute(
                session, redis, doc_ids, ["tags"], digest, 1, 20, tenant_id=tenant_a
            )
            res_b = await cache.get_or_compute(
                session, redis, doc_ids, ["tags"], digest, 1, 20, tenant_id=tenant_b
            )
            assert res_a == payload_a
            assert res_b == payload_b
            assert spy.await_count == 2

        assert await redis.get(key_a) is not None
        assert await redis.get(key_b) is not None
        assert len(await redis.keys("facets:*")) == 2

    @pytest.mark.asyncio
    async def test_empty_facets_or_doc_ids_not_cached(self):
        redis = FakeRedis()
        cache = IncrementalFacets()
        session = AsyncMock()
        req = _req()
        digest = compute_facets_query_hash(req)

        with patch("app.search.facets_incremental.compute_facets", new_callable=AsyncMock) as spy:
            assert (
                await cache.get_or_compute(
                    session, redis, [], ["tags"], digest, 1, 20, tenant_id=req.tenant_id
                )
                == {}
            )
            assert (
                await cache.get_or_compute(
                    session, redis, [uuid4()], [], digest, 1, 20, tenant_id=req.tenant_id
                )
                == {}
            )
        spy.assert_not_called()
        assert await redis.keys("facets:*") == []

    @pytest.mark.asyncio
    async def test_redis_unavailable_falls_back_to_full_compute(self):
        redis = AsyncMock()
        redis.get.side_effect = ConnectionError("redis down")
        redis.set.side_effect = ConnectionError("redis down")
        cache = IncrementalFacets()
        session = AsyncMock()
        doc_ids = [uuid4()]
        req = _req()
        digest = compute_facets_query_hash(req)
        expected = {"tags": [FacetBucket(value="fallback", count=1)]}
        errors_before = _metric_value(metrics.incremental_facets_cache_errors_total)

        with patch("app.search.facets_incremental.compute_facets", new_callable=AsyncMock) as spy:
            spy.return_value = expected
            result = await cache.get_or_compute(
                session, redis, doc_ids, ["tags"], digest, 1, 20, tenant_id=req.tenant_id
            )

        assert result == expected
        assert spy.await_count == 1
        assert _metric_value(metrics.incremental_facets_cache_errors_total) >= errors_before + 1

    @pytest.mark.asyncio
    async def test_corrupt_cached_payload_recomputes(self):
        redis = FakeRedis()
        cache = IncrementalFacets()
        session = AsyncMock()
        doc_ids = [uuid4()]
        req = _req()
        digest = compute_facets_query_hash(req)
        key = cache.cache_key(tenant_id=req.tenant_id, query_hash=digest, page=1)
        await redis.set(key, b"not-valid-json")
        errors_before = _metric_value(metrics.incremental_facets_cache_errors_total)

        with patch("app.search.facets_incremental.compute_facets", new_callable=AsyncMock) as spy:
            spy.return_value = {"tags": [FacetBucket(value="recomputed", count=1)]}
            result = await cache.get_or_compute(
                session, redis, doc_ids, ["tags"], digest, 1, 20, tenant_id=req.tenant_id
            )

        assert result == {"tags": [FacetBucket(value="recomputed", count=1)]}
        assert spy.await_count == 1
        assert _metric_value(metrics.incremental_facets_cache_errors_total) == errors_before + 1

    @pytest.mark.asyncio
    async def test_eviction_before_ttl_is_counted(self):
        redis = FakeRedis()
        cache = IncrementalFacets()
        session = AsyncMock()
        doc_ids = [uuid4()]
        req = _req()
        digest = compute_facets_query_hash(req)
        key = cache.cache_key(tenant_id=req.tenant_id, query_hash=digest, page=1)
        evictions_before = _metric_value(metrics.incremental_facets_cache_evictions_total)

        with patch("app.search.facets_incremental.compute_facets", new_callable=AsyncMock) as spy:
            spy.return_value = {"tags": [FacetBucket(value="python", count=1)]}
            await cache.get_or_compute(
                session, redis, doc_ids, ["tags"], digest, 1, 20, tenant_id=req.tenant_id
            )
            await redis.delete(key)
            await cache.get_or_compute(
                session, redis, doc_ids, ["tags"], digest, 1, 20, tenant_id=req.tenant_id
            )

        assert (
            _metric_value(metrics.incremental_facets_cache_evictions_total) == evictions_before + 1
        )

    @pytest.mark.asyncio
    async def test_different_doc_set_for_same_key_recomputes(self):
        redis = FakeRedis()
        cache = IncrementalFacets()
        session = AsyncMock()
        req = _req()
        digest = compute_facets_query_hash(req)

        with patch("app.search.facets_incremental.compute_facets", new_callable=AsyncMock) as spy:
            spy.side_effect = [
                {"tags": [FacetBucket(value="first", count=1)]},
                {"tags": [FacetBucket(value="second", count=2)]},
            ]
            first = await cache.get_or_compute(
                session, redis, [uuid4()], ["tags"], digest, 1, 20, tenant_id=req.tenant_id
            )
            second = await cache.get_or_compute(
                session, redis, [uuid4()], ["tags"], digest, 1, 20, tenant_id=req.tenant_id
            )

        assert first == {"tags": [FacetBucket(value="first", count=1)]}
        assert second == {"tags": [FacetBucket(value="second", count=2)]}
        assert spy.await_count == 2

    @pytest.mark.asyncio
    async def test_merge_incremental_public_method(self):
        cache = IncrementalFacets()
        session = AsyncMock()
        cached = {"tags": [FacetBucket(value="python", count=2)]}
        new_doc_ids = [uuid4()]

        with patch("app.search.facets_incremental.compute_facets", new_callable=AsyncMock) as spy:
            spy.return_value = {"tags": [FacetBucket(value="python", count=1)]}
            result = await cache.merge_incremental(cached, new_doc_ids, session, ["tags"])

        spy.assert_awaited_once_with(new_doc_ids, session, ["tags"], 20)
        assert result == {"tags": [FacetBucket(value="python", count=3)]}


class TestMergeFacets:
    def test_sums_sorts_and_limits(self):
        cached = {
            "tags": [FacetBucket(value="a", count=3), FacetBucket(value="b", count=2)],
            "attributes.category": [FacetBucket(value="tech", count=1)],
        }
        delta = {
            "tags": [FacetBucket(value="b", count=4), FacetBucket(value="c", count=5)],
        }
        result = merge_facets(cached, delta, top_n=2)
        assert result["tags"] == [
            FacetBucket(value="b", count=6),
            FacetBucket(value="c", count=5),
        ]
        assert result["attributes.category"] == [FacetBucket(value="tech", count=1)]


class TestOrchestratorIntegration:
    @pytest.mark.asyncio
    @patch("app.search.orchestrator.get_redis_client")
    @patch("app.search.orchestrator.vector_search", new_callable=AsyncMock)
    @patch("app.search.orchestrator.lexical_search", new_callable=AsyncMock)
    async def test_flag_off_uses_legacy_compute_facets(self, mock_lex, mock_vec, mock_get_redis):
        from app.search.lexical import LexicalHit
        from app.search.orchestrator import SearchOrchestrator

        doc_id = uuid4()
        mock_lex.return_value = [
            LexicalHit(doc_id=doc_id, score=1.0, title="t", content_snippet="s")
        ]
        mock_vec.return_value = []
        mock_get_redis.return_value = FakeRedis()
        orchestrator = SearchOrchestrator(
            session=AsyncMock(),
            qdrant_client=AsyncMock(),
            embedding_service=AsyncMock(),
            embedding_cache=AsyncMock(),
            config=SearchConfig(),
            feature_flags=FeatureFlags(
                incremental_facets_enabled=False,
                adaptive_k_enabled=False,
                vector_search_enabled=False,
            ),
        )
        req = _req(facets=["tags"])

        with (
            patch("app.search.orchestrator.compute_facets", new_callable=AsyncMock) as spy,
            patch.object(IncrementalFacets, "get_or_compute", new_callable=AsyncMock) as inc,
        ):
            spy.return_value = {"tags": [FacetBucket(value="python", count=1)]}
            resp = await orchestrator.search(req)

        assert resp.facets == {"tags": [FacetBucket(value="python", count=1)]}
        spy.assert_awaited_once()
        inc.assert_not_called()

    @pytest.mark.asyncio
    @patch("app.search.orchestrator.get_redis_client")
    @patch("app.search.orchestrator.vector_search", new_callable=AsyncMock)
    @patch("app.search.orchestrator.lexical_search", new_callable=AsyncMock)
    async def test_flag_on_caches_facets_and_load_more_merges(
        self, mock_lex, mock_vec, mock_get_redis
    ):
        from app.search.lexical import LexicalHit
        from app.search.orchestrator import SearchOrchestrator

        doc_ids = [uuid4(), uuid4(), uuid4(), uuid4()]
        mock_lex.return_value = [
            LexicalHit(doc_id=doc_id, score=1.0 - i * 0.1, title="t", content_snippet="s")
            for i, doc_id in enumerate(doc_ids)
        ]
        mock_vec.return_value = []
        redis = FakeRedis()
        mock_get_redis.return_value = redis
        orchestrator = SearchOrchestrator(
            session=AsyncMock(),
            qdrant_client=AsyncMock(),
            embedding_service=AsyncMock(),
            embedding_cache=AsyncMock(),
            config=SearchConfig(),
            feature_flags=FeatureFlags(
                incremental_facets_enabled=True,
                adaptive_k_enabled=False,
                vector_search_enabled=False,
            ),
        )

        async def fake_compute(ids, session, facet_fields, top_n):
            return {"tags": [FacetBucket(value="python", count=len(ids))]}

        req = _req(facets=["tags"], top_k=2)
        with patch("app.search.facets_incremental.compute_facets", side_effect=fake_compute) as spy:
            resp1 = await orchestrator.search(req)
            resp2 = await orchestrator.search(req)
            resp3 = await orchestrator.search(req.model_copy(update={"page": 2}))

        assert len(resp1.hits) == len(resp2.hits) == len(resp3.hits) == 2
        assert resp1.facets == {"tags": [FacetBucket(value="python", count=2)]}
        assert resp2.facets == resp1.facets
        assert resp3.facets == {"tags": [FacetBucket(value="python", count=4)]}
        assert spy.await_count == 2  # page 1 miss + page 2 delta merge


class TestMetricsExposed:
    def test_incremental_facets_metrics_in_prometheus_output(self):
        text = generate_latest().decode()
        for name in (
            "incremental_facets_cache_hits_total",
            "incremental_facets_cache_misses_total",
            "incremental_facets_cache_errors_total",
            "incremental_facets_cache_evictions_total",
            "incremental_facets_merge_total",
        ):
            assert name in text
