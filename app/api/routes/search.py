"""``POST /search`` read-path route (P-11, C-05, ARCHITECT §14.1).

Orchestrates parallel lexical + vector channels, fuses them (RRF or
weighted), and optionally reranks with the cross-encoder through the
circuit breaker. Always answers ``200`` — a degraded pipeline is reported
via the ``degraded`` / ``partial`` flags, never via a 5xx.
"""

import logging
from functools import lru_cache
from typing import Annotated

import redis.asyncio as aioredis
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import AuthContextDep, resolve_tenant
from app.api.deps import (
    get_ab_testing_service,
    get_circuit_breaker,
    get_personalization_service,
    get_reranker_service,
    get_shadow_traffic_service,
    get_speculative_reranker,
)
from app.api.middleware.security import enforce_rate_limit
from app.api.schemas import ClickRequest, SearchRequest, SearchResponse
from app.config import settings
from app.db.redis_client import get_redis_client
from app.db.session import get_session
from app.embedding.cache import EmbeddingCache
from app.embedding.service import EmbeddingService
from app.reranker.circuit_breaker import RerankerCircuitBreaker
from app.reranker.service import RerankerService
from app.search.orchestrator import SearchOrchestrator
from app.search.qdrant_client import get_async_qdrant_client
from app.search.speculative import SpeculativeReranker
from app.services.ab_testing import ABTestingService
from app.services.personalization import PersonalizationService
from app.services.profile_worker import ProfileUpdateEvent, ProfileUpdateQueue
from app.services.shadow_traffic import ShadowTrafficService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/search", tags=["search"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
RedisDep = Annotated[aioredis.Redis, Depends(get_redis_client)]
RerankerDep = Annotated[RerankerService, Depends(get_reranker_service)]
CircuitBreakerDep = Annotated[RerankerCircuitBreaker, Depends(get_circuit_breaker)]
SpeculativeDep = Annotated[SpeculativeReranker, Depends(get_speculative_reranker)]
PersonalizationDep = Annotated["PersonalizationService", Depends(get_personalization_service)]
ABTestingDep = Annotated[ABTestingService, Depends(get_ab_testing_service)]
ShadowTrafficDep = Annotated["ShadowTrafficService", Depends(get_shadow_traffic_service)]


@lru_cache
def _get_embedding_service() -> EmbeddingService:
    """Lazy singleton for the embedding service."""
    return EmbeddingService(config=settings.embedding, cache=_get_embedding_cache())


@lru_cache
def _get_embedding_cache() -> EmbeddingCache:
    """Lazy singleton for the embedding cache."""
    from app.db.redis_client import get_redis_client

    return EmbeddingCache(redis_client=get_redis_client())


@router.post("", response_model=SearchResponse, dependencies=[Depends(enforce_rate_limit)])
async def search(
    req: SearchRequest,
    session: SessionDep,
    reranker_service: RerankerDep,
    circuit_breaker: CircuitBreakerDep,
    speculative_reranker: SpeculativeDep,
    personalization_service: PersonalizationDep,
    ab_testing_service: ABTestingDep,
    shadow_traffic_service: ShadowTrafficDep,
    auth: AuthContextDep,
) -> SearchResponse:
    """Run hybrid search: lexical + vector channels, fusion, optional rerank."""
    req.tenant_id = resolve_tenant(
        auth, req.tenant_id if "tenant_id" in req.model_fields_set else None
    )
    qdrant_client = get_async_qdrant_client()
    embedding_service = _get_embedding_service()
    embedding_cache = _get_embedding_cache()

    orchestrator = SearchOrchestrator(
        session=session,
        qdrant_client=qdrant_client,
        embedding_service=embedding_service,
        embedding_cache=embedding_cache,
        config=settings.search,
        reranker=reranker_service,
        circuit_breaker=circuit_breaker,
        speculative_reranker=speculative_reranker,
        reranker_config=settings.reranker,
        feature_flags=settings.feature_flags,
        personalization_service=personalization_service,
        ab_testing_service=ab_testing_service,
        mmr_config=settings.mmr,
        shadow_traffic_service=shadow_traffic_service,
        adaptive_k_config=settings.adaptive_k,
        incremental_facets_config=settings.incremental_facets,
    )

    try:
        return await orchestrator.search(req)
    except TimeoutError as exc:
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail="Search timeout",
        ) from exc


@router.post("/click", status_code=status.HTTP_200_OK, dependencies=[Depends(enforce_rate_limit)])
async def log_click(
    req: ClickRequest,
    session: SessionDep,
    redis_client: RedisDep,
    ab_testing_service: ABTestingDep,
    auth: AuthContextDep,
) -> dict[str, bool]:
    """Log user click interaction for analytics and personalization."""
    req.tenant_id = resolve_tenant(
        auth, req.tenant_id if "tenant_id" in req.model_fields_set else None
    )
    from app.db.queries.search_events import search_event_queries

    try:
        # Recompute the A/B variant server-side (sticky hash, stateless) so
        # the click is attributed to the same arm as the originating search.
        # Assignment metrics are not incremented here — only searches count.
        variant = None
        if (
            req.experiment_id
            and req.user_id is not None
            and settings.feature_flags.ab_testing_enabled
        ):
            experiment = await ab_testing_service.get_experiment(req.experiment_id)
            if experiment is not None:
                variant = ab_testing_service.assign_variant(
                    req.user_id,
                    req.experiment_id,
                    list(experiment.variants.keys()),
                    experiment.weights,
                )

        # Log the click event (durable: committed before enqueueing)
        event_id = await search_event_queries.insert_click_event(
            session=session,
            user_id=str(req.user_id) if req.user_id else None,
            tenant_id=str(req.tenant_id),
            query_text=req.query,
            clicked_doc_id=str(req.clicked_doc_id),
            position=req.position,
            experiment_id=req.experiment_id,
            variant=variant,
        )
        await session.commit()

        # PS-05: enqueue a lightweight task instead of spawning a background
        # task on the request-scoped session (closed by FastAPI on response).
        # If Redis is unavailable the click is still safe in search_events and
        # ProfileWorker.recover_pending_events() will re-enqueue it.
        if settings.feature_flags.personalization_enabled and req.user_id is not None:
            profile_event = ProfileUpdateEvent(
                event_id=event_id,
                user_id=req.user_id,
                tenant_id=req.tenant_id,
                clicked_doc_id=req.clicked_doc_id,
                context=req.context,
                context_key=PersonalizationService.resolve_context_key(req.context),
            )
            await ProfileUpdateQueue().enqueue(redis_client, profile_event)

        return {"logged": True}

    except Exception as exc:
        logger.exception("Click logging failed")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc
