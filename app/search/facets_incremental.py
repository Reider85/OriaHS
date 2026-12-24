"""Incremental facet computation with Redis caching (ARCHITECT §8.5, PR-11, PS-07).

Facets are aggregated on the top-N fusion results (C-06). To avoid recomputing
the full SQL aggregation on every load-more request, results are cached in
Redis for ``IncrementalFacetsConfig.cache_ttl_seconds`` (600 s) and extended
incrementally with the delta of newly seen documents.

Cache keys are tenant-scoped and never contain the raw query text:
``{prefix}:{tenant_id}:{sha256(query + params)}:{page}``. The hash covers the
base query (not ``page``), so load-more requests can look up the previous
page's cached ``doc_ids`` and aggregate only the delta. Serialization is
plain JSON — never pickle. Redis failures degrade gracefully to the full
``compute_facets`` path so search never fails because of a cache outage.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from typing import Any
from uuid import UUID

import redis.asyncio as aioredis
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.schemas import FacetBucket, SearchRequest
from app.config import IncrementalFacetsConfig
from app.observability import metrics
from app.search.facets import compute_facets

logger = logging.getLogger(__name__)

# Bound the in-process "recently written" map used to detect early evictions.
_MAX_TRACKED_KEYS = 1024


def compute_facets_query_hash(req: SearchRequest) -> str:
    """Return a stable SHA-256 digest of all inputs that affect facet results.

    ``page`` is intentionally excluded: it is part of the Redis key, while
    the hash identifies the base query so load-more pages can reuse the
    previous page's cached buckets. Includes ``tenant_id`` as part of the
    hashed payload (and the key also carries ``tenant_id`` explicitly,
    ARCHITECT §8.6). Raw query text stays out of Redis keys.
    """
    payload: dict[str, Any] = {
        "query": req.query,
        "tenant_id": str(req.tenant_id),
        "filters": req.filters.model_dump(mode="json"),
        "facet_fields": sorted(req.facets or []),
        "facet_top_n": req.facet_top_n,
        "top_k": req.top_k,
        "fusion": req.fusion,
        "fusion_alpha": req.fusion_alpha,
        "rerank": req.rerank,
        "personalize": req.personalize,
        "diversify": req.diversify,
        "diversify_lambda": req.diversify_lambda,
        "experiment_id": req.experiment_id,
        "context": req.context.model_dump(mode="json") if req.context is not None else None,
        "user_id": str(req.user_id) if req.user_id is not None else None,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _encode(doc_ids: list[UUID], facets: dict[str, list[FacetBucket]]) -> bytes:
    payload = {
        "doc_ids": [str(doc_id) for doc_id in doc_ids],
        "facets": {
            field: [{"value": bucket.value, "count": bucket.count} for bucket in buckets]
            for field, buckets in facets.items()
        },
    }
    return json.dumps(payload, separators=(",", ":")).encode("utf-8")


def _decode(raw: bytes | str) -> tuple[list[str], dict[str, list[FacetBucket]]] | None:
    """Decode and validate a cached entry; ``None`` means corrupt payload."""
    try:
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            return None
        raw_ids = payload.get("doc_ids")
        raw_facets = payload.get("facets")
        if not isinstance(raw_ids, list) or not isinstance(raw_facets, dict):
            return None
        if not all(isinstance(item, str) for item in raw_ids):
            return None
        doc_ids = [str(item) for item in raw_ids]
        facets: dict[str, list[FacetBucket]] = {}
        for field, buckets in raw_facets.items():
            if not isinstance(field, str) or not isinstance(buckets, list):
                return None
            facets[field] = [FacetBucket.model_validate(bucket) for bucket in buckets]
        return doc_ids, facets
    except (ValueError, TypeError, ValidationError):
        return None


def merge_facets(
    cached: dict[str, list[FacetBucket]],
    delta: dict[str, list[FacetBucket]],
    *,
    top_n: int,
) -> dict[str, list[FacetBucket]]:
    """Sum bucket counts from ``cached`` and ``delta``, sort desc and cap at ``top_n``."""
    merged: dict[str, list[FacetBucket]] = {}
    for field in set(cached) | set(delta):
        counts: dict[str, int] = {}
        for bucket in cached.get(field, []) + delta.get(field, []):
            counts[bucket.value] = counts.get(bucket.value, 0) + bucket.count
        buckets = [FacetBucket(value=value, count=count) for value, count in counts.items()]
        buckets.sort(key=lambda bucket: (-bucket.count, bucket.value))
        merged[field] = buckets[:top_n]
    return merged


class IncrementalFacets:
    """Tenant-scoped Redis cache with incremental merge for facet aggregations."""

    def __init__(self, config: IncrementalFacetsConfig | None = None) -> None:
        self._config = config or IncrementalFacetsConfig()
        self._written_expiry: dict[str, float] = {}

    def cache_key(self, *, tenant_id: UUID, query_hash: str, page: int) -> str:
        """Build a tenant-isolated, query-hashed cache key (PR-11, PS-07)."""
        return f"{self._config.cache_key_prefix}:{tenant_id}:{query_hash}:{page}"

    async def get_or_compute(
        self,
        session: AsyncSession,
        redis_client: aioredis.Redis,
        doc_ids: list[UUID],
        facet_fields: list[str],
        query_hash: str,
        page: int,
        top_n: int,
        *,
        tenant_id: UUID,
    ) -> dict[str, list[FacetBucket]]:
        """Return cached facets, incrementally merged facets, or a fresh computation.

        On a cache hit with the same ``doc_ids`` no SQL is issued. On load more
        (``page > 1``) when cached ``doc_ids`` is a prefix of the current set,
        only the new documents are aggregated and their counts are merged into
        the cached buckets. Any Redis failure falls back to ``compute_facets``.
        """
        if not doc_ids or not facet_fields:
            return {}

        key = self.cache_key(tenant_id=tenant_id, query_hash=query_hash, page=page)
        try:
            raw = await redis_client.get(key)
        except Exception as exc:
            self._log_cache_error("get", key, exc)
            return await self._compute_and_store(
                session, redis_client, doc_ids, facet_fields, key, top_n
            )

        requested_ids = [str(doc_id) for doc_id in doc_ids]

        if raw is None:
            self._note_eviction(key)
            # Load more: reuse the closest previous page whose doc_ids are a
            # prefix of the current set, and aggregate only the delta (PR-11).
            if page > 1:
                base = await self._find_merge_base(
                    redis_client,
                    tenant_id=tenant_id,
                    query_hash=query_hash,
                    page=page,
                    requested_ids=requested_ids,
                )
                if base is not None:
                    metrics.incremental_facets_cache_hits_total.inc()
                    metrics.incremental_facets_merge_total.inc()
                    return await self._merge_and_store(
                        session,
                        redis_client,
                        key=key,
                        cached_doc_ids=base[0],
                        cached_facets=base[1],
                        doc_ids=doc_ids,
                        facet_fields=facet_fields,
                        top_n=top_n,
                    )
            metrics.incremental_facets_cache_misses_total.inc()
            return await self._compute_and_store(
                session, redis_client, doc_ids, facet_fields, key, top_n
            )

        decoded = _decode(raw)
        if decoded is None:
            metrics.incremental_facets_cache_errors_total.inc()
            logger.warning("Corrupt cached facets payload, recomputing", extra={"cache_key": key})
            metrics.incremental_facets_cache_misses_total.inc()
            return await self._compute_and_store(
                session, redis_client, doc_ids, facet_fields, key, top_n
            )

        cached_doc_ids, cached_facets = decoded

        if cached_doc_ids == requested_ids:
            metrics.incremental_facets_cache_hits_total.inc()
            return cached_facets

        if page > 1 and cached_doc_ids and cached_doc_ids == requested_ids[: len(cached_doc_ids)]:
            metrics.incremental_facets_cache_hits_total.inc()
            metrics.incremental_facets_merge_total.inc()
            return await self._merge_and_store(
                session,
                redis_client,
                key=key,
                cached_doc_ids=cached_doc_ids,
                cached_facets=cached_facets,
                doc_ids=doc_ids,
                facet_fields=facet_fields,
                top_n=top_n,
            )

        # Different result set for the same key (e.g. re-ranked results):
        # recompute instead of serving stale buckets.
        metrics.incremental_facets_cache_misses_total.inc()
        return await self._compute_and_store(
            session, redis_client, doc_ids, facet_fields, key, top_n
        )

    async def _find_merge_base(
        self,
        redis_client: aioredis.Redis,
        *,
        tenant_id: UUID,
        query_hash: str,
        page: int,
        requested_ids: list[str],
    ) -> tuple[list[str], dict[str, list[FacetBucket]]] | None:
        """Find the closest earlier page suitable for incremental merge."""
        for prev_page in range(page - 1, 0, -1):
            key = self.cache_key(tenant_id=tenant_id, query_hash=query_hash, page=prev_page)
            try:
                raw = await redis_client.get(key)
            except Exception as exc:
                self._log_cache_error("get", key, exc)
                return None
            if raw is None:
                continue
            decoded = _decode(raw)
            if decoded is None:
                metrics.incremental_facets_cache_errors_total.inc()
                continue
            cached_doc_ids, cached_facets = decoded
            if (
                cached_doc_ids
                and len(cached_doc_ids) < len(requested_ids)
                and cached_doc_ids == requested_ids[: len(cached_doc_ids)]
            ):
                return cached_doc_ids, cached_facets
        return None

    async def merge_incremental(
        self,
        cached: dict[str, list[FacetBucket]],
        new_doc_ids: list[UUID],
        session: AsyncSession,
        facet_fields: list[str],
        *,
        top_n: int = 20,
    ) -> dict[str, list[FacetBucket]]:
        """Compute facets for ``new_doc_ids`` only and merge into ``cached`` (PR-11)."""
        if not new_doc_ids or not facet_fields:
            return cached
        delta = await compute_facets(new_doc_ids, session, facet_fields, top_n)
        return merge_facets(cached, delta, top_n=top_n)

    async def _compute_and_store(
        self,
        session: AsyncSession,
        redis_client: aioredis.Redis,
        doc_ids: list[UUID],
        facet_fields: list[str],
        key: str,
        top_n: int,
    ) -> dict[str, list[FacetBucket]]:
        facets = await compute_facets(doc_ids, session, facet_fields, top_n)
        await self._store(redis_client, key, doc_ids, facets)
        return facets

    async def _merge_and_store(
        self,
        session: AsyncSession,
        redis_client: aioredis.Redis,
        *,
        key: str,
        cached_doc_ids: list[str],
        cached_facets: dict[str, list[FacetBucket]],
        doc_ids: list[UUID],
        facet_fields: list[str],
        top_n: int,
    ) -> dict[str, list[FacetBucket]]:
        seen = set(cached_doc_ids)
        delta_ids = [doc_id for doc_id in doc_ids if str(doc_id) not in seen]
        if not delta_ids:
            return cached_facets
        delta_facets = await compute_facets(delta_ids, session, facet_fields, top_n)
        merged = merge_facets(cached_facets, delta_facets, top_n=top_n)
        await self._store(redis_client, key, doc_ids, merged)
        return merged

    async def _store(
        self,
        redis_client: aioredis.Redis,
        key: str,
        doc_ids: list[UUID],
        facets: dict[str, list[FacetBucket]],
    ) -> None:
        try:
            await redis_client.set(key, _encode(doc_ids, facets), ex=self._config.cache_ttl_seconds)
            self._track_write(key)
        except Exception as exc:
            self._log_cache_error("set", key, exc)

    def _track_write(self, key: str) -> None:
        if len(self._written_expiry) >= _MAX_TRACKED_KEYS:
            self._written_expiry.pop(next(iter(self._written_expiry)))
        self._written_expiry[key] = time.monotonic() + self._config.cache_ttl_seconds

    def _note_eviction(self, key: str) -> None:
        """Count a cache miss as an eviction if the key vanished before its TTL."""
        expiry = self._written_expiry.pop(key, None)
        if expiry is not None and time.monotonic() < expiry:
            metrics.incremental_facets_cache_evictions_total.inc()

    @staticmethod
    def _log_cache_error(operation: str, key: str, exc: Exception) -> None:
        logger.warning(
            "Facets cache %s failed, falling back to full computation",
            operation,
            extra={"cache_key": key, "error": str(exc)},
        )
        metrics.incremental_facets_cache_errors_total.inc()


__all__ = ["IncrementalFacets", "compute_facets_query_hash", "merge_facets"]
