"""Shared fixtures for integration tests (testcontainers PG + Redis).

Schema is created with ``Base.metadata.create_all`` (the ORM models mirror
the Alembic migrations validated in the unit suite) and the single MVP
embedding model ``bge-m3-v1`` is seeded so ``POST /index`` can resolve the
active default (ARCHITECT §5.4).
"""

import asyncio
from collections.abc import AsyncIterator, Iterator
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
import redis.asyncio as aioredis
from httpx import ASGITransport, AsyncClient
from qdrant_client import QdrantClient
from qdrant_client.http import models as qmodels
from sqlalchemy import insert, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from testcontainers.community.postgres import PostgresContainer
from testcontainers.community.qdrant import QdrantContainer
from testcontainers.community.redis import RedisContainer

from app.config import settings
from app.db.models import Base, EmbeddingModel
from app.db.queries.embedding_models import clear_default_model_cache
from app.db.redis_client import get_redis_client
from app.db.session import get_session
from app.search import qdrant_client as qdrant_client_module


def _to_asyncpg_url(url: str) -> str:
    parts = urlsplit(url)
    host = f"{parts.hostname}:{parts.port}" if parts.port else parts.hostname
    return f"postgresql+asyncpg://{parts.username}:{parts.password}@{host}{parts.path}"


@pytest.fixture(scope="session")
def pg_dsn() -> Iterator[str]:
    """Disposable PostgreSQL 16 + pgvector (same image as docker-compose)."""
    with PostgresContainer("pgvector/pgvector:pg16") as pg:
        yield _to_asyncpg_url(pg.get_connection_url())


@pytest.fixture(scope="session")
def redis_address() -> Iterator[tuple[str, int]]:
    """Disposable Redis 7 (same major version as docker-compose)."""
    with RedisContainer("redis:7-alpine") as redis_c:
        host = redis_c.get_container_host_ip()
        yield host, int(redis_c.get_exposed_port(6379))


@pytest.fixture(scope="session")
def qdrant_url() -> Iterator[str]:
    """Disposable Qdrant with the ``documents`` collection pre-created."""
    with QdrantContainer() as qdrant_c:
        host = qdrant_c.get_container_host_ip()
        port = int(qdrant_c.get_exposed_port(6333))
        url = f"http://{host}:{port}"
        client = QdrantClient(url=url)
        client.create_collection(
            "documents",
            vectors_config=qmodels.VectorParams(size=1024, distance=qmodels.Distance.COSINE),
        )
        client.close()
        settings.qdrant.url = url
        qdrant_client_module.get_async_qdrant_client.cache_clear()
        yield url
        qdrant_client_module.get_async_qdrant_client.cache_clear()


async def _seed_embedding_model(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            insert(EmbeddingModel).values(
                name="bge-m3-v1",
                dimension=1024,
                description="BAAI/bge-m3 multilingual dense embeddings",
                is_default=True,
                is_active=True,
            )
        )
    clear_default_model_cache()


async def _schema_op(engine: AsyncEngine, *, create: bool) -> None:
    """Run DDL with a bounded retry on transient Postgres deadlocks.

    FastAPI background tasks (search-event logging, shadow traffic) may still
    hold row locks when a test finishes, so ``DROP TABLE`` can race with an
    ``INSERT`` and be chosen as the deadlock victim. Retrying after the loser
    transaction is rolled back makes teardown deterministic.
    """
    for attempt in range(4):
        try:
            async with engine.begin() as conn:
                await conn.execute(text("SELECT 1"))
                await conn.run_sync(Base.metadata.drop_all)
                if create:
                    await conn.run_sync(Base.metadata.create_all)
            return
        except DBAPIError as exc:
            if attempt == 3 or "deadlock" not in str(exc).lower():
                raise
            await asyncio.sleep(0.25)


@pytest.fixture
async def engine(pg_dsn: str) -> AsyncIterator[AsyncEngine]:
    """Function-scoped async engine with a fresh schema per test."""
    engine = create_async_engine(pg_dsn)
    async with engine.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    # Start from a clean schema even if a previous test was interrupted.
    await _schema_op(engine, create=True)
    await _seed_embedding_model(engine)
    yield engine
    await _schema_op(engine, create=False)
    clear_default_model_cache()
    await engine.dispose()


@pytest.fixture
async def async_redis(redis_address: tuple[str, int]) -> AsyncIterator[aioredis.Redis]:
    """Async Redis client bound to the disposable container."""
    host, port = redis_address
    client = aioredis.Redis(host=host, port=port, decode_responses=False)
    await client.flushdb()
    yield client
    await client.aclose()


@pytest.fixture(autouse=True)
def _isolated_profile_stream(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """Point the /search/click producer at the test-only Redis Stream (PS-05).

    The producer uses ``settings.profile_worker.stream_key`` by default, so
    every integration test shares one isolated stream with the profile worker
    instead of racing with the real ``profile_updates`` stream.
    """
    key = "profile_updates_it"
    monkeypatch.setattr(settings.profile_worker, "stream_key", key)
    yield key


@pytest.fixture
async def user_with_profile():
    """Fixture for a user with existing profile (for personalization tests)."""
    user_id = uuid4()
    tenant_id = uuid4()
    return {"user_id": user_id, "tenant_id": tenant_id}


@pytest.fixture
async def cold_start_user():
    """Fixture for a cold-start user (no profile, no clicks)."""
    user_id = uuid4()
    tenant_id = uuid4()
    return {"user_id": user_id, "tenant_id": tenant_id}


@pytest.fixture
async def wired_app(
    engine: AsyncEngine,
    async_redis: aioredis.Redis,
    qdrant_url: str,
    admin_auth_context,
):
    """FastAPI app wired to the test PG + Redis via dependency overrides.

    Returns ``(app, client)`` so individual tests can re-override
    ``get_redis_client`` (e.g. to simulate an unavailable Redis).
    """
    import app.db.session as db_session_module
    from app.main import create_app

    wrapper = create_app()
    factory = async_sessionmaker(bind=engine, expire_on_commit=False)
    # Background tasks (search-event logging, shadow traffic) import the
    # module-level factory directly, bypassing FastAPI dependency overrides.
    original_session_factory = db_session_module.async_session_factory
    db_session_module.async_session_factory = factory

    async def _get_session() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    from app.api.auth import get_auth_context

    wrapper.dependency_overrides[get_session] = _get_session
    wrapper.dependency_overrides[get_redis_client] = lambda: async_redis
    wrapper.dependency_overrides[get_auth_context] = lambda: admin_auth_context

    # Override session-bound services whose factories import get_session
    # indirectly, so they always use the testcontainer database.
    from app.api.deps import get_ab_testing_service
    from app.services.ab_testing import ABTestingService

    async def _get_test_ab_service():
        async with factory() as session:
            yield ABTestingService(session, settings.ab_testing)

    wrapper.dependency_overrides[get_ab_testing_service] = _get_test_ab_service

    # Override get_throttle_service to use test infrastructure
    from app.api.routes import index as index_routes
    from app.config import settings
    from app.services.throttle import OutboxThrottle

    def _get_test_throttle() -> OutboxThrottle:
        return OutboxThrottle(
            session_factory=factory,
            redis_client=async_redis,
            config=settings.throttle,
        )

    wrapper.dependency_overrides[index_routes.get_throttle_service] = _get_test_throttle

    transport = ASGITransport(app=wrapper)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield wrapper, client
    wrapper.dependency_overrides.clear()
    db_session_module.async_session_factory = original_session_factory
