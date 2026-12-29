"""PostgreSQL advisory lock helper for distributed maintenance jobs (PS-17).

A session-level ``pg_try_advisory_lock(namespace, key)`` is held on a dedicated
connection for the whole job. The lock is explicitly released in ``finally``
before the connection returns to the pool; if releasing fails the connection
is invalidated so another task can never inherit a stuck lock.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

logger = logging.getLogger(__name__)

__all__ = ["advisory_lock"]


@asynccontextmanager
async def advisory_lock(
    engine: AsyncEngine,
    namespace: int,
    key: int,
) -> AsyncIterator[bool]:
    """Yield ``True`` when the lock was acquired, ``False`` if another worker holds it."""
    params = {"ns": namespace, "key": key}
    async with engine.connect() as conn:
        async with conn.begin():
            result = await conn.execute(text("SELECT pg_try_advisory_lock(:ns, :key)"), params)
            acquired = bool(result.scalar_one())
        if not acquired:
            yield False
            return
        try:
            yield True
        finally:
            try:
                async with conn.begin():
                    unlock = await conn.execute(
                        text("SELECT pg_advisory_unlock(:ns, :key)"), params
                    )
                    released = bool(unlock.scalar_one())
                if not released:
                    logger.warning(
                        "Advisory lock was not held at release time",
                        extra={"lock_namespace": namespace, "lock_key": key},
                    )
                    await conn.invalidate()
            except Exception:
                await conn.invalidate()
                logger.exception(
                    "Failed to release advisory lock",
                    extra={"lock_namespace": namespace, "lock_key": key},
                )
