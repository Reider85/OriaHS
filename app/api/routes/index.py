"""``POST /index`` + ``DELETE /index/{doc_id}`` write-path routes.

:201 Created (POST): fresh/updated index; the fast-path no-op (identical
content re-indexed) also returns 201 but with ``IndexResponse.status ==
"no_change"`` so clients can distinguish it.

:204 No Content (DELETE): soft-delete dual-write to ``documents`` +
``search_outbox`` (ARCHITECT §14.4, P-08). Repeating the DELETE of an
already-deleted document is idempotent and stays 204; a never-existing
document is 404; an unparseable UUID is 422.
"""

from typing import Annotated
from uuid import UUID

import redis.asyncio as aioredis
from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import AuthContext, AuthContextDep, assert_tenant_access, resolve_tenant
from app.api.middleware.security import enforce_rate_limit
from app.api.schemas import IndexRequest, IndexResponse, IndexStatusResponse
from app.db.queries import documents, outbox
from app.db.redis_client import get_redis_client
from app.db.session import async_session_factory, get_session
from app.services.indexing import IndexingService
from app.services.throttle import OutboxThrottle


def get_throttle_service(
    redis_client: Annotated[aioredis.Redis, Depends(get_redis_client)],
) -> OutboxThrottle:
    """Factory dependency for OutboxThrottle (C-11)."""
    from app.config import settings

    return OutboxThrottle(
        session_factory=async_session_factory,
        redis_client=redis_client,
        config=settings.throttle,
    )


router = APIRouter(prefix="/index", tags=["index"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
RedisDep = Annotated[aioredis.Redis, Depends(get_redis_client)]
ThrottleDep = Annotated[OutboxThrottle, Depends(get_throttle_service)]


@router.post("", response_model=IndexResponse, dependencies=[Depends(enforce_rate_limit)])
async def index_document(
    req: IndexRequest,
    session: SessionDep,
    redis_client: RedisDep,
    throttle: ThrottleDep,
    auth: AuthContextDep,
) -> Response:
    """Index a document: dual-write to ``documents`` + ``search_outbox`` with adaptive throttle."""
    req.tenant_id = resolve_tenant(
        auth, req.tenant_id if "tenant_id" in req.model_fields_set else None
    )
    service = IndexingService(redis_client=redis_client, throttle=throttle)
    response = await service.create(session, req)

    # Return 202 Accepted if throttled, 201 Created otherwise
    status_code = status.HTTP_202_ACCEPTED if response.throttled else status.HTTP_201_CREATED
    return Response(content=response.model_dump_json(), status_code=status_code)


async def _ensure_document_access(
    session: AsyncSession, doc_id: UUID, auth: AuthContext, *, detail: str
) -> None:
    """Reject cross-tenant document access with 404 (PS-01)."""
    if auth.role != "tenant":
        return
    doc = await documents.get_by_id(session, doc_id)
    if doc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=detail)
    assert_tenant_access(auth, doc.tenant_id)


@router.delete(
    "/{doc_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(enforce_rate_limit)]
)
async def delete_document(
    doc_id: UUID,
    session: SessionDep,
    redis_client: RedisDep,
    auth: AuthContextDep,
) -> None:
    """Soft-delete a document: dual-write to ``documents`` + ``outbox(delete)``."""
    await _ensure_document_access(session, doc_id, auth, detail="Document not found")
    service = IndexingService(redis_client=redis_client)
    await service.soft_delete(session, doc_id, tenant_id=auth.tenant_id)


@router.get("/status/{token}", response_model=IndexStatusResponse)
async def index_status(
    token: str,
    session: SessionDep,
    response: Response,
    auth: AuthContextDep,
) -> IndexStatusResponse:
    """Polling for read-your-writes: client checks if a document is searchable."""
    # Validate UUID format (FastAPI won't auto-validate str path param)
    try:
        doc_id = UUID(token)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Invalid token format"
        ) from exc

    await _ensure_document_access(session, doc_id, auth, detail="Token not found")
    status_val = await outbox.get_status_by_document_id(session, doc_id, tenant_id=auth.tenant_id)
    if status_val is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Token not found")

    # Normalize: in_progress and pending are both "pending" for the client
    if status_val in ("pending", "in_progress", "failed"):
        normalized = "pending"
    elif status_val == "done":
        normalized = "done"
    elif status_val == "dead":
        normalized = "dead"
    else:
        normalized = "pending"

    # Polling responses must never be cached by intermediaries.
    response.headers["Cache-Control"] = "no-store"
    return IndexStatusResponse(token=token, status=normalized)
