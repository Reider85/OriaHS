"""User management endpoints (ARCHITECT §10.4, PR-01, PS-01, PS-06).

GDPR compliance: user profile export and deletion endpoints. A tenant API key
can only access users belonging to its own tenant; cross-tenant access yields
404 so the existence of another tenant's users is never disclosed. Admin keys
may operate across tenants, using the user's real tenant_id for profile lookups
and audit logging — ``user_id`` is never used as a ``tenant_id``.
"""

import logging
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import AuthContext, AuthContextDep, assert_tenant_access
from app.api.deps import get_personalization_service, get_session
from app.api.schemas import GdprDeleteResponse, UserProfileResponse
from app.db.queries import users as user_queries
from app.services.personalization import PersonalizationService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/users", tags=["users"])


SessionDep = Annotated[AsyncSession, Depends(get_session)]
PersonalizationDep = Annotated[PersonalizationService, Depends(get_personalization_service)]


async def _resolve_user_scope(
    session: AsyncSession, user_id: UUID, auth: AuthContext
) -> UUID | None:
    """Return the user's tenant for authorized callers, or None if admin and missing.

    Tenant keys get 404 both when the user is missing and when it belongs to
    another tenant; admin keys may operate on any tenant's user and get the
    real ``tenant_id`` from the ``users`` row.
    """
    user = await user_queries.get_by_id(session, user_id)
    if auth.role == "tenant":
        if user is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
        assert_tenant_access(auth, user.tenant_id)
        return user.tenant_id
    return user.tenant_id if user is not None else None


@router.delete("/{user_id}", response_model=GdprDeleteResponse, status_code=status.HTTP_200_OK)
async def delete_user(
    user_id: UUID,
    session: SessionDep,
    personalization_service: PersonalizationDep,
    auth: AuthContextDep,
) -> GdprDeleteResponse:
    """Delete user profile for GDPR compliance (PR-01, PS-01, PS-06).

    Resets profile_vector to NULL, click_count to 0, profile_version to 0 and
    removes all contextual profiles. Preserves the user record for audit
    purposes (ARCHITECT §10.4). Returns ``{"deleted": true}`` for authorized
    callers, including repeated calls and unknown users under an admin key.
    """
    tenant_id = await _resolve_user_scope(session, user_id, auth)
    if tenant_id is None:
        # Admin key, user not found: idempotent no-op without inventing a tenant.
        logger.info(
            "GDPR delete no-op (user not found)",
            extra={"user_id": str(user_id), "role": auth.role},
        )
        return GdprDeleteResponse(deleted=True)

    await personalization_service.gdpr_delete(user_id, tenant_id)
    await session.commit()
    # Audit log without PII: identifiers only, never the vector or click history.
    logger.info(
        "GDPR user profile deleted",
        extra={"user_id": str(user_id), "tenant_id": str(tenant_id), "role": auth.role},
    )
    return GdprDeleteResponse(deleted=True)


@router.get("/{user_id}/profile", response_model=UserProfileResponse)
async def get_user_profile(
    user_id: UUID,
    session: SessionDep,
    personalization_service: PersonalizationDep,
    auth: AuthContextDep,
) -> UserProfileResponse:
    """Export the default user profile for GDPR right to access (PR-01, PS-06).

    Tenant keys may only export profiles of users in their own tenant (404
    otherwise). Admin keys may export any existing user's profile. Unknown
    users yield 404 for all roles.
    """
    tenant_id = await _resolve_user_scope(session, user_id, auth)
    if tenant_id is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    info = await personalization_service.get_profile_info(user_id, tenant_id, None)
    return UserProfileResponse(
        user_id=user_id,
        tenant_id=tenant_id,
        click_count=info.click_count,
        profile_version=info.profile_version,
        profile_vector=info.vector.tolist() if info.vector is not None else None,
    )
