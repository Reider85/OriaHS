"""Integration tests for maintenance scheduler locking and tasks (PS-17)."""

from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from app.config import settings
from app.db.queries.search_events import SearchEventQueries
from app.workers.advisory_lock import advisory_lock

pytestmark = pytest.mark.integration


@pytest.fixture
async def partitioned_engine(engine: AsyncEngine) -> AsyncIterator[AsyncEngine]:
    """Replace the plain testcontainer `search_events` with a partitioned one."""
    async with engine.begin() as conn:
        await conn.execute(text("DROP TABLE IF EXISTS search_events CASCADE"))
        await conn.execute(
            text(
                """
                CREATE TABLE search_events (
                    id BIGSERIAL,
                    user_id UUID,
                    tenant_id UUID NOT NULL,
                    query_text TEXT NOT NULL,
                    query_lang TEXT,
                    top_doc_ids UUID[] NOT NULL DEFAULT '{}',
                    clicked_doc_id UUID,
                    position INTEGER,
                    fusion_strategy TEXT,
                    experiment_id TEXT,
                    variant TEXT DEFAULT 'control',
                    latency_ms INTEGER,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    PRIMARY KEY (id, created_at)
                ) PARTITION BY RANGE (created_at)
                """
            )
        )
        await conn.execute(
            text("CREATE TABLE search_events_default PARTITION OF search_events DEFAULT")
        )
    yield engine


async def test_advisory_lock_prevents_concurrent_execution(engine: AsyncEngine) -> None:
    async with advisory_lock(engine, 0x4F5249, 1) as first:
        assert first is True
        async with advisory_lock(engine, 0x4F5249, 1) as duplicate:
            assert duplicate is False
        async with advisory_lock(engine, 0x4F5249, 2) as other_job:
            assert other_job is True
    # Lock is released before the connection returns to the pool.
    async with advisory_lock(engine, 0x4F5249, 1) as again:
        assert again is True


async def test_partition_and_tenant_stats_tasks_are_idempotent(
    partitioned_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    import scripts.run_partition_management as partition_module
    import scripts.update_tenant_stats as stats_module

    factory = async_sessionmaker(bind=partitioned_engine, expire_on_commit=False)
    monkeypatch.setattr(partition_module, "async_session_factory", factory)
    monkeypatch.setattr(stats_module, "async_session_factory", factory)
    monkeypatch.setattr(settings.search_events, "partition_ahead_days", 3)

    tenant_id = uuid4()
    async with factory() as session:
        await session.execute(
            text(
                """
                INSERT INTO documents
                    (tenant_id, external_ref, title, content, language,
                     embedding_model, content_hash)
                VALUES (:tenant_id, 'ref-1', 'Title', 'Content', 'en', 'bge-m3-v1', 'hash')
                """
            ),
            {"tenant_id": tenant_id},
        )
        await session.commit()

    assert await partition_module.run_partition_management() == (0, 0, 0)
    assert await partition_module.run_partition_management() == (0, 0, 0)

    queries = SearchEventQueries(settings.search_events)
    async with factory() as session:
        partitions = await queries.list_partitions(session)
    assert len(partitions) == 3
    assert all(name.startswith("search_events_") and len(name) == 22 for name, _ in partitions)

    assert await stats_module.main() == 0
    assert await stats_module.main() == 0
    async with factory() as session:
        count = await session.scalar(
            text("SELECT doc_count FROM tenant_search_stats WHERE tenant_id = :tenant_id"),
            {"tenant_id": tenant_id},
        )
    assert count == 1


async def test_expired_partition_is_not_dropped_when_archive_fails(
    partitioned_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    import scripts.run_partition_management as partition_module

    factory = async_sessionmaker(bind=partitioned_engine, expire_on_commit=False)
    monkeypatch.setattr(partition_module, "async_session_factory", factory)
    monkeypatch.setattr(settings.search_events, "partition_ahead_days", 1)
    monkeypatch.setattr(settings.search_events, "retention_days", 90)

    old_day = datetime.now() - timedelta(days=120)
    old_partition = f"search_events_{old_day.strftime('%Y%m%d')}"
    async with factory() as session:
        await session.execute(
            text(
                f"CREATE TABLE {old_partition} PARTITION OF search_events "
                f"FOR VALUES FROM ('{old_day.strftime('%Y-%m-%d')}') "
                f"TO ('{(old_day + timedelta(days=1)).strftime('%Y-%m-%d')}')"
            )
        )
        await session.commit()

    with patch.object(
        SearchEventQueries,
        "archive_partition_to_s3",
        side_effect=RuntimeError("S3 unavailable"),
    ):
        archived, dropped, failed = await partition_module.run_partition_management()

    assert (archived, dropped, failed) == (0, 0, 1)
    async with factory() as session:
        still_there = await session.scalar(
            text("SELECT to_regclass(:name)"), {"name": old_partition}
        )
    assert still_there is not None
