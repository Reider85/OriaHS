"""User management endpoints (ARCHITECT §10.4, PR-01, PS-01).

GDPR compliance: user profile export and deletion endpoints. A tenant API key
can only access users belonging to its own tenant; cross-tenant access yields
404 so the existence of another tenant's users is never disclosed. Admin keys
retain the legacy idempotent behaviour.
"""

import logging
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import AuthContext, AuthContextDep, assert_tenant_access
from app.api.deps import get_personalization_service, get_session
from app.db.queries import users as user_queries
from app.services.personalization import PersonalizationService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/users", tags=["users"])


SessionDep = Annotated[AsyncSession, Depends(get_session)]
PersonalizationDep = Annotated[PersonalizationService, Depends(get_personalization_service)]


async def _resolve_user_scope(
    session: AsyncSession, user_id: UUID, auth: AuthContext
) -> UUID | None:
    """Return the user's tenant for tenant keys, or None for admin keys.

    Tenant keys get 404 both when the user is missing and when it belongs to
    another tenant; admin keys may operate on any tenant.
    """
    if auth.role != "tenant":
        return None
    user = await user_queries.get_by_id(session, user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    assert_tenant_access(auth, user.tenant_id)
    return user.tenant_id


@router.delete("/{user_id}", status_code=status.HTTP_200_OK)
async def delete_user(
    user_id: UUID,
    session: SessionDep,
    personalization_service: PersonalizationDep,
    auth: AuthContextDep,
) -> dict[str, bool]:
    """Delete user profile for GDPR compliance (PR-01, PS-01).

    Resets profile_vector to NULL, click_count to 0, profile_version to 0.
    Preserves user record for audit purposes.

    Returns:
        {"deleted": true} (always true for authorized callers; idempotent)
    """
    tenant_id = await _resolve_user_scope(session, user_id, auth)
    if tenant_id is None:
        # Admin: preserve idempotent behaviour for non-existent users.
        user = await user_queries.get_by_id(session, user_id)
        tenant_id = user.tenant_id if user is not None else user_id

    await personalization_service.gdpr_delete(user_id, tenant_id)
    await session.commit()
    return {"deleted": True}


@router.get("/{user_id}/profile")
async def get_user_profile(
    user_id: UUID,
    session: SessionDep,
    personalization_service: PersonalizationDep,
    auth: AuthContextDep,
) -> dict[str, Any]:
    """Export user profile for GDPR right to access (PR-01, PS-01).

    Tenant keys may only export profiles of users in their own tenant (404
    otherwise); admin keys retain the placeholder export shape.
    """
    tenant_id = await _resolve_user_scope(session, user_id, auth)
    if tenant_id is not None:
        info = await personalization_service.get_profile_info(user_id, tenant_id, None)
        return {
            "user_id": str(user_id),
            "tenant_id": str(tenant_id),
            "click_count": info.click_count,
            "profile_version": info.profile_version,
            "profile_vector": info.vector.tolist() if info.vector is not None else None,
        }

    return {
        "user_id": str(user_id),
        "click_count": 0,  # TODO: PS-06 admin profile export
        "profile_version": 0,  # TODO: PS-06 admin profile export
        "profile_vector": None,  # TODO: PS-06 admin profile export
    }
