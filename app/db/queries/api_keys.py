"""Query helpers for the ``api_keys`` table (PS-01).

Key material is generated with ``secrets`` and stored only as an HMAC-SHA256
digest salted with the server-side ``AUTH_KEY_PEPPER``. Authentication looks
up candidates by the short random ``key_prefix`` and compares digests with
``hmac.compare_digest`` (constant time). Plaintext keys are returned only once
from :func:`create_api_key` and are never logged.
"""

import hashlib
import hmac
import secrets
from typing import Any, cast
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ApiKey

KEY_NAMESPACE = "oriahs"


def hash_api_key(raw_key: str, pepper: str) -> str:
    """Return the HMAC-SHA256 digest of ``raw_key`` under ``pepper``."""
    return hmac.new(pepper.encode("utf-8"), raw_key.encode("utf-8"), hashlib.sha256).hexdigest()


def key_prefix_of(raw_key: str, prefix_length: int = 8) -> str:
    """Extract the short random prefix used for candidate lookup."""
    token = raw_key
    if token.startswith(f"{KEY_NAMESPACE}_"):
        token = token[len(KEY_NAMESPACE) + 1 :]
    return token[:prefix_length]


def generate_api_key(*, pepper: str, prefix_length: int = 8) -> tuple[str, str, str]:
    """Generate ``(raw_key, key_prefix, key_hash)``; raw_key is shown once."""
    token = secrets.token_urlsafe(32)
    raw_key = f"{KEY_NAMESPACE}_{token}"
    return raw_key, token[:prefix_length], hash_api_key(raw_key, pepper)


async def create_api_key(
    session: AsyncSession,
    *,
    name: str,
    role: str,
    tenant_id: UUID | None,
    pepper: str,
    prefix_length: int = 8,
) -> tuple[ApiKey, str]:
    """Insert a new credential and return ``(record, plaintext_key)``."""
    if role == "admin" and tenant_id is not None:
        raise ValueError("Admin keys must have tenant_id=NULL")
    if role == "tenant" and tenant_id is None:
        raise ValueError("Tenant keys must have a tenant_id")
    if role not in ("admin", "tenant"):
        raise ValueError("role must be 'tenant' or 'admin'")

    raw_key, key_prefix, key_hash = generate_api_key(pepper=pepper, prefix_length=prefix_length)
    record = ApiKey(
        name=name,
        role=role,
        tenant_id=tenant_id,
        key_prefix=key_prefix,
        key_hash=key_hash,
    )
    session.add(record)
    await session.flush()
    return record, raw_key


async def get_active_by_prefix(
    session: AsyncSession,
    *,
    raw_key: str,
    key_prefix: str,
    pepper: str,
) -> ApiKey | None:
    """Find an active key whose digest matches ``raw_key`` in constant time."""
    result = await session.execute(
        select(ApiKey).where(
            ApiKey.key_prefix == key_prefix,
            ApiKey.is_active.is_(True),
            ApiKey.revoked_at.is_(None),
        )
    )
    expected_hash = hash_api_key(raw_key, pepper)
    for candidate in result.scalars():
        if hmac.compare_digest(candidate.key_hash, expected_hash):
            return candidate
    return None


async def touch_last_used(session: AsyncSession, key_id: UUID) -> None:
    """Best-effort update of ``last_used_at`` (does not commit the transaction)."""
    await session.execute(
        update(ApiKey).where(ApiKey.id == key_id).values(last_used_at=func.now())
    )


async def revoke_api_key(session: AsyncSession, key_id: UUID) -> bool:
    """Revoke a key by ID; returns False if not found or already revoked."""
    statement = (
        update(ApiKey)
        .where(ApiKey.id == key_id, ApiKey.is_active.is_(True))
        .values(is_active=False, revoked_at=func.now())
        .execution_options(synchronize_session=False)
    )
    result = cast(CursorResult[Any], await session.execute(statement))
    return (result.rowcount or 0) > 0


async def list_api_keys(
    session: AsyncSession, *, tenant_id: UUID | None = None
) -> list[ApiKey]:
    """Return key metadata (never key material), newest first."""
    statement = select(ApiKey).order_by(ApiKey.created_at.desc())
    if tenant_id is not None:
        statement = statement.where(ApiKey.tenant_id == tenant_id)
    result = await session.execute(statement)
    return list(result.scalars().all())
