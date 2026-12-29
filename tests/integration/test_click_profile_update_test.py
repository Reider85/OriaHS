"""PS-05: click → Redis Streams → profile worker integration tests.

Requires Docker (testcontainers PG + Redis + Qdrant). Verifies that a click
committed by ``POST /search/click`` updates the user profile via the worker's
own session (never the closed request-scoped session), is idempotent under
redelivery, and is recovered from ``search_events`` when Redis is down.
"""

import uuid
from typing import Any
from unittest.mock import AsyncMock, patch

import numpy as np
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.config import ProfileWorkerConfig, settings
from app.embedding.service import EXPECTED_DIMENSION, EmbeddingService
from app.services.profile_worker import ProfileUpdateQueue, ProfileWorker

STREAM_KEY = "profile_updates_it"


@pytest.fixture(autouse=True)
def _isolated_profile_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    """Point the /search/click producer at the worker's test-only Redis Stream."""
    monkeypatch.setattr(settings.profile_worker, "stream_key", STREAM_KEY)


def _config() -> ProfileWorkerConfig:
    return ProfileWorkerConfig(
        stream_key=STREAM_KEY,
        consumer_group="profile_workers_it",
        consumer_name="test-worker",
        batch_size=10,
        block_ms=10,
        max_attempts=2,
        base_backoff_seconds=0.01,
        max_backoff_seconds=0.02,
        claim_min_idle_ms=1,
    )


def _fake_embedding() -> AsyncMock:
    emb = AsyncMock(spec=EmbeddingService)
    vector = np.zeros(EXPECTED_DIMENSION, dtype=np.float32)
    vector[0] = 1.0

    async def _embed(**kwargs: Any) -> np.ndarray:
        return vector.copy()

    emb.embed_document_vector = AsyncMock(side_effect=_embed)  # type: ignore[method-assign]
    return emb


async def _index_doc(client: Any, tenant_id: str, external_ref: str) -> uuid.UUID:
    resp = await client.post(
        "/index",
        json={
            "tenant_id": tenant_id,
            "external_ref": external_ref,
            "title": "Personalization document",
            "content": "Real document content for EMA profile vector",
            "tags": ["test"],
            "attributes": {"category": "test"},
        },
    )
    assert resp.status_code == 201
    return uuid.UUID(resp.json()["wait_for_index_token"])


async def _click(client: Any, tenant_id: str, user_id: str, doc_id: uuid.UUID) -> None:
    resp = await client.post(
        "/search/click",
        json={
            "user_id": user_id,
            "tenant_id": tenant_id,
            "query": "profile update test",
            "clicked_doc_id": str(doc_id),
            "position": 1,
        },
    )
    assert resp.status_code == 200
    assert resp.json() == {"logged": True}


@pytest.mark.slow
async def test_click_updates_profile_via_worker_after_session_closed(
    wired_app, engine, async_redis
) -> None:
    """Click committed in HTTP request → worker applies EMA with own session."""
    _, client = wired_app
    cfg = _config()
    factory = async_sessionmaker(bind=engine, expire_on_commit=False)
    tenant_id, user_id = str(uuid.uuid4()), str(uuid.uuid4())

    doc_id = await _index_doc(client, tenant_id, "ref-ps05-1")
    await _click(client, tenant_id, user_id, doc_id)

    entries = await async_redis.xrange(cfg.stream_key)
    assert len(entries) == 1
    event_id = int(entries[0][1][b"event_id"])
    worker = ProfileWorker(
        config=cfg,
        session_factory=factory,
        redis_client=async_redis,
        embedding_service=_fake_embedding(),
    )
    await worker.ensure_group()
    assert await worker.run_once() == 1

    async with factory() as session:
        row = (
            await session.execute(
                text(
                    "SELECT profile_vector, profile_version, click_count FROM users WHERE id = :id"
                ),
                {"id": user_id},
            )
        ).one()
        assert row.profile_vector is not None
        assert row.profile_version == 1
        assert row.click_count == 1
        state = (
            await session.execute(
                text("SELECT status, attempts FROM profile_update_state WHERE event_id = :eid"),
                {"eid": event_id},
            )
        ).one()
        assert state.status == "done"
        assert state.attempts >= 1

    groups = await async_redis.xinfo_groups(cfg.stream_key)
    assert groups[0]["pending"] == 0


@pytest.mark.slow
async def test_redelivery_does_not_apply_ema_twice(wired_app, engine, async_redis) -> None:
    """Re-delivering the same event_id must not bump click_count twice."""
    _, client = wired_app
    cfg = _config()
    factory = async_sessionmaker(bind=engine, expire_on_commit=False)
    tenant_id, user_id = str(uuid.uuid4()), str(uuid.uuid4())

    doc_id = await _index_doc(client, tenant_id, "ref-ps05-2")
    await _click(client, tenant_id, user_id, doc_id)

    entries = await async_redis.xrange(cfg.stream_key)
    assert len(entries) == 1
    event_id = int(entries[0][1][b"event_id"])

    worker = ProfileWorker(
        config=cfg,
        session_factory=factory,
        redis_client=async_redis,
        embedding_service=_fake_embedding(),
    )
    await worker.ensure_group()
    await worker.run_once()
    assert await async_redis.xlen(cfg.stream_key) == 0

    # Re-push the same payload to simulate duplicate delivery after XACK loss.
    with patch.object(EmbeddingService, "embed_document_vector", new_callable=AsyncMock) as embed:
        await async_redis.xadd(
            cfg.stream_key,
            {
                "event_id": str(event_id),
                "user_id": user_id,
                "tenant_id": tenant_id,
                "clicked_doc_id": str(doc_id),
            },
        )
        assert await worker.run_once() == 1
        embed.assert_not_awaited()

    async with factory() as session:
        click_count = (
            await session.execute(
                text("SELECT click_count FROM users WHERE id = :id"), {"id": user_id}
            )
        ).scalar_one()
        assert click_count == 1


@pytest.mark.slow
async def test_redis_outage_click_recovered_from_search_events(
    wired_app, engine, async_redis
) -> None:
    """Redis down on enqueue → click still 200 and recovery scanner replays it."""
    _, client = wired_app
    cfg = _config()
    factory = async_sessionmaker(bind=engine, expire_on_commit=False)
    tenant_id, user_id = str(uuid.uuid4()), str(uuid.uuid4())

    doc_id = await _index_doc(client, tenant_id, "ref-ps05-3")
    with patch.object(ProfileUpdateQueue, "enqueue", new_callable=AsyncMock, return_value=False):
        await _click(client, tenant_id, user_id, doc_id)

    assert await async_redis.xlen(cfg.stream_key) == 0
    worker = ProfileWorker(
        config=cfg,
        session_factory=factory,
        redis_client=async_redis,
        embedding_service=_fake_embedding(),
    )
    await worker.ensure_group()
    assert await worker.recover_pending_events() == 1
    assert await worker.run_once() == 1

    async with factory() as session:
        click_count = (
            await session.execute(
                text("SELECT click_count FROM users WHERE id = :id"), {"id": user_id}
            )
        ).scalar_one()
        assert click_count == 1


@pytest.mark.slow
async def test_graceful_shutdown_does_not_raise_session_closed(
    wired_app, engine, async_redis
) -> None:
    """Stop requested mid-message: in-flight EMA commits cleanly, no exception."""
    _, client = wired_app
    cfg = _config()
    factory = async_sessionmaker(bind=engine, expire_on_commit=False)
    tenant_id, user_id = str(uuid.uuid4()), str(uuid.uuid4())

    doc_id = await _index_doc(client, tenant_id, "ref-ps05-4")
    await _click(client, tenant_id, user_id, doc_id)

    worker = ProfileWorker(
        config=cfg,
        session_factory=factory,
        redis_client=async_redis,
        embedding_service=_fake_embedding(),
    )
    await worker.ensure_group()
    real_apply = worker._apply_event

    async def stop_after_apply(event: Any, *, attempts: int) -> None:
        await real_apply(event, attempts=attempts)
        worker.request_stop()

    worker._apply_event = stop_after_apply  # type: ignore[method-assign]
    await worker.run_forever()

    async with factory() as session:
        click_count = (
            await session.execute(
                text("SELECT click_count FROM users WHERE id = :id"), {"id": user_id}
            )
        ).scalar_one()
        assert click_count == 1
    assert await async_redis.xlen(cfg.stream_key) == 0
