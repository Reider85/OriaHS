"""API-key authentication and tenant authorization (PS-01, ARCHITECT §14).

Supports ``X-API-Key`` and ``Authorization: Bearer <key>``. Credentials are
looked up by short random prefix and verified with ``hmac.compare_digest``
against HMAC-SHA256 digests; plaintext keys never reach logs, the database or
``repr``. ``/health/live`` and ``/health/ready`` are intentionally unguarded.
"""

import logging
from dataclasses import dataclass
from typing import Annotated, Literal, cast
from uuid import UUID

from fastapi import Depends, Header, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import AuthConfig, get_settings
from app.db.queries import api_keys
from app.db.session import get_session

logger = logging.getLogger(__name__)

_UNAUTHORIZED_DETAIL = "Invalid or missing API key"
_WWW_AUTHENTICATE = "ApiKey"
_ANONYMOUS_KEY_ID = UUID(int=0)

SessionDep = Annotated[AsyncSession, Depends(get_session)]
BearerDep = Annotated[
    HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))
]
HeaderKeyDep = Annotated[str | None, Header(alias="X-API-Key")]


@dataclass(frozen=True, slots=True)
class AuthContext:
    """Authenticated principal resolved from an API key."""

    tenant_id: UUID | None
    role: Literal["tenant", "admin"]
    key_id: UUID


def get_auth_config() -> AuthConfig:
    """Dependency for auth settings (overridable in tests)."""
    return get_settings().auth


AuthConfigDep = Annotated[AuthConfig, Depends(get_auth_config)]


def _unauthorized() -> HTTPException:
    """Uniform 401 response that does not distinguish missing/invalid/revoked."""
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=_UNAUTHORIZED_DETAIL,
        headers={"WWW-Authenticate": _WWW_AUTHENTICATE},
    )


def _forbidden(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=detail)


async def get_auth_context(
    session: SessionDep,
    config: AuthConfigDep,
    x_api_key: HeaderKeyDep = None,
    authorization: BearerDep = None,
) -> AuthContext:
    """Resolve the ``AuthContext`` from ``X-API-Key`` or ``Authorization``."""
    if not config.enabled:
        if config.allow_anonymous_dev:
            return AuthContext(tenant_id=None, role="admin", key_id=_ANONYMOUS_KEY_ID)
        raise _unauthorized()

    bearer_key = authorization.credentials if authorization is not None else None
    if x_api_key is not None and bearer_key is not None:
        # Ambiguous credentials: never pick one silently.
        raise _unauthorized()

    raw_key = (x_api_key or bearer_key or "").strip()
    if not raw_key:
        raise _unauthorized()

    prefix = api_keys.key_prefix_of(raw_key, config.key_prefix_length)
    record = await api_keys.get_active_by_prefix(
        session, raw_key=raw_key, key_prefix=prefix, pepper=config.key_pepper
    )
    if record is None or record.role not in ("tenant", "admin"):
        raise _unauthorized()
    if record.role == "tenant" and record.tenant_id is None:
        raise _unauthorized()

    try:
        await api_keys.touch_last_used(session, record.id)
        await session.commit()
    except Exception:  # noqa: BLE001 — last_used_at bookkeeping must not break auth
        logger.warning("Failed to update API key last_used_at", extra={"key_id": str(record.id)})

    return AuthContext(
        tenant_id=record.tenant_id,
        role=cast(Literal["tenant", "admin"], record.role),
        key_id=record.id,
    )


AuthContextDep = Annotated[AuthContext, Depends(get_auth_context)]


def require_admin(auth: AuthContextDep) -> AuthContext:
    """Gate admin-only routes (e.g. ``/experiments*``)."""
    if auth.role != "admin":
        raise _forbidden("Admin API key required")
    return auth


def resolve_tenant(auth: AuthContext, body_tenant_id: UUID | None) -> UUID:
    """Resolve the effective tenant from the credential and request body.

    A tenant key may only ever act on its own ``tenant_id``: a mismatching
    body value is rejected with 403, a missing one inherits the credential's
    tenant. Admin keys must state the target ``tenant_id`` explicitly for
    tenant-scoped operations.
    """
    if auth.role == "admin":
        if body_tenant_id is None:
            raise _forbidden("tenant_id is required for admin keys")
        return body_tenant_id

    if auth.tenant_id is None:
        raise _forbidden("Tenant API key has no tenant_id")
    if body_tenant_id is not None and body_tenant_id != auth.tenant_id:
        raise _forbidden("tenant_id does not match API key scope")
    return auth.tenant_id


def assert_tenant_access(auth: AuthContext, resource_tenant_id: UUID) -> None:
    """Verify a tenant-scoped resource belongs to the caller (404 on mismatch)."""
    if auth.role == "tenant" and auth.tenant_id != resource_tenant_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")


__all__ = [
    "AuthConfigDep",
    "AuthContext",
    "AuthContextDep",
    "get_auth_config",
    "get_auth_context",
    "require_admin",
    "resolve_tenant",
    "assert_tenant_access",
]
