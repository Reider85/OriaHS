"""Async SQLAlchemy engine/session factory.

Engine is created lazily (on first access) so importing the app does not
open database connections. Only the async engine + asyncpg is supported.
"""

from collections.abc import AsyncIterator

from sqlalchemy import MetaData
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.config import settings

__all__ = [
    "AsyncEngine",
    "AsyncSession",
    "async_session_factory",
    "create_engine",
    "engine",
    "get_session",
]

convention = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

naming_meta = MetaData(naming_convention=convention)


def create_engine() -> AsyncEngine:
    """Build the async engine from settings (call once per process, PS-16).

    All pool sizes and timeouts come from ``PostgresConfig``; ``echo`` is never
    enabled in production to avoid leaking query parameters into logs.
    """
    config = settings.postgres
    return create_async_engine(
        config.dsn,
        echo=settings.debug and settings.environment != "prod",
        pool_size=config.pool_size,
        max_overflow=config.max_overflow,
        pool_timeout=config.pool_timeout_seconds,
        pool_recycle=config.pool_recycle_seconds,
        pool_pre_ping=config.pool_pre_ping,
        connect_args={
            "timeout": config.connect_timeout_seconds,
            "command_timeout": config.command_timeout_seconds,
            "server_settings": {
                "statement_timeout": str(config.statement_timeout_ms),
                "application_name": "oriahs",
            },
        },
    )


engine = create_engine()
async_session_factory = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency yielding a scoped async session."""
    async with async_session_factory() as session:
        yield session
