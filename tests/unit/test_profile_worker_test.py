"""PS-05: unit tests for the reliable profile-update Redis Streams worker.

No Docker required: ``fakeredis`` backs the stream and a fake session factory
replaces PostgreSQL. Tests verify own-session EMA updates, retry/backoff,
dedupe by ``event_id``, dead-lettering, recovery of missed clicks, durable
fallback when Redis is unavailable, and graceful shutdown.
"""

import inspect
import uuid
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import fakeredis.aioredis
import redis.exceptions

from app.api.routes.search import log_click
from app.config import ProfileWorkerConfig, settings
from app.observability import metrics
from app.services.personalization import PersonalizationService
from app.services.profile_worker import (
    ProfileUpdateEvent,
    ProfileUpdateQueue,
    ProfileWorker,
)


class _Result:
    def __init__(self, rows: list[Any] | None = None, *, rowcount: int = 1) -> None:
        self._rows = rows or []
        self.rowcount = rowcount

    def first(self) -> Any:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[Any]:
        return self._rows


class _FakeSession:
    def __init__(
        self,
        handler: Callable[[str, dict[str, Any], "_FakeSession"], Awaitable[_Result]] | None = None,
    ) -> None:
        self.executed: list[tuple[str, dict[str, Any]]] = []
        self.commits = 0
        self.rollbacks = 0
        self._handler = handler

    async def __aenter__(self) -> "_FakeSession":
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def execute(self, stmt: Any, params: dict[str, Any] | None = None) -> _Result:
        query = stmt.text if hasattr(stmt, "text") else str(stmt)
        values = params or {}
        self.executed.append((query, values))
        if self._handler is not None:
            return await self._handler(query, values, self)
        if "SELECT 1 FROM profile_update_state" in query:
            return _Result([])
        if "FROM search_events" in query:
            return _Result([])
        return _Result(rowcount=1)

    async def commit(self) -> None:
        self.commits += 1

    async def rollback(self) -> None:
        self.rollbacks += 1


def _config(**overrides: Any) -> ProfileWorkerConfig:
    defaults: dict[str, Any] = {
        "stream_key": "profile_updates_test",
        "consumer_group": "profile_workers_test",
        "consumer_name": "test-worker",
        "batch_size": 5,
        "block_ms": 10,
        "max_attempts": 3,
        "base_backoff_seconds": 0.01,
        "max_backoff_seconds": 0.02,
        "claim_min_idle_ms": 1,
        "recovery_interval_seconds": 60,
    }
    defaults.update(overrides)
    return ProfileWorkerConfig(**defaults)


def _event(**overrides: Any) -> ProfileUpdateEvent:
    values: dict[str, Any] = {
        "event_id": 42,
        "user_id": uuid.uuid4(),
        "tenant_id": uuid.uuid4(),
        "clicked_doc_id": uuid.uuid4(),
    }
    values.update(overrides)
    return ProfileUpdateEvent(**values)


def _make_worker(
    config: ProfileWorkerConfig,
    *,
    session: _FakeSession | None = None,
    redis: Any = None,
    embedding: Any = None,
) -> tuple[ProfileWorker, list[_FakeSession]]:
    sessions: list[_FakeSession] = []

    def factory() -> _FakeSession:
        instance = session if session is not None else _FakeSession()
        sessions.append(instance)
        return instance

    worker = ProfileWorker(
        config=config,
        session_factory=factory,  # type: ignore[arg-type]
        redis_client=redis or fakeredis.aioredis.FakeRedis(),
        embedding_service=embedding or AsyncMock(),
    )
    return worker, sessions


async def test_worker_processes_message_with_own_session() -> None:
    cfg = _config()
    redis = fakeredis.aioredis.FakeRedis()
    event = _event()
    await redis.xadd(cfg.stream_key, event.to_stream_fields())

    before = metrics.profile_updates_processed_total._value.get()
    worker, sessions = _make_worker(cfg, redis=redis)
    await worker.ensure_group()

    with patch.object(PersonalizationService, "update_on_click", new_callable=AsyncMock) as update:
        assert await worker.run_once() == 1

    update.assert_awaited_once_with(
        user_id=event.user_id,
        tenant_id=event.tenant_id,
        clicked_doc_id=event.clicked_doc_id,
        embedding_service=worker._embedding,
    )
    assert len(sessions) == 1
    assert sessions[0].commits == 1
    assert any("INSERT INTO profile_update_state" in q for q, _ in sessions[0].executed)
    assert await redis.xlen(cfg.stream_key) == 0
    assert metrics.profile_updates_processed_total._value.get() == before + 1


async def test_worker_retries_transient_database_error() -> None:
    class _DatabaseUnavailable(Exception):
        pass

    cfg = _config(max_attempts=3)
    redis = fakeredis.aioredis.FakeRedis()
    event = _event()
    await redis.xadd(cfg.stream_key, event.to_stream_fields())

    before = metrics.profile_updates_failed_total.labels(error_type="database")._value.get()
    worker, sessions = _make_worker(cfg, redis=redis)
    await worker.ensure_group()

    with patch.object(
        PersonalizationService,
        "update_on_click",
        new_callable=AsyncMock,
        side_effect=[_DatabaseUnavailable("temporary DB failure"), None],
    ) as update:
        assert await worker.run_once() == 1

    assert update.await_count == 2
    assert sessions[-1].commits == 1
    assert await redis.xlen(cfg.stream_key) == 0
    assert metrics.profile_updates_failed_total.labels(error_type="database")._value.get() == (
        before + 1
    )


async def test_worker_dead_letters_after_max_attempts() -> None:
    cfg = _config(max_attempts=2)
    redis = fakeredis.aioredis.FakeRedis()
    event = _event()
    await redis.xadd(cfg.stream_key, event.to_stream_fields())

    before = metrics.profile_updates_dead_letter_total._value.get()
    worker, _ = _make_worker(cfg, redis=redis)
    await worker.ensure_group()

    with patch.object(
        PersonalizationService,
        "update_on_click",
        new_callable=AsyncMock,
        side_effect=ValueError("invalid embedding vector"),
    ) as update:
        assert await worker.run_once() == 1

    assert update.await_count == 2
    assert await redis.xlen(cfg.stream_key) == 0
    dead_entries = await redis.xrange(f"{cfg.stream_key}:dead")
    assert len(dead_entries) == 1
    assert dead_entries[0][1][b"error_type"] == b"embedding"
    assert metrics.profile_updates_dead_letter_total._value.get() == before + 1


async def test_duplicate_delivery_does_not_apply_ema_twice() -> None:
    cfg = _config()
    redis = fakeredis.aioredis.FakeRedis()
    event = _event()
    await redis.xadd(cfg.stream_key, event.to_stream_fields())

    session = _FakeSession(
        handler=lambda q, p, s: _return_marker(q),
    )
    worker, _ = _make_worker(cfg, redis=redis, session=session)
    await worker.ensure_group()

    with patch.object(PersonalizationService, "update_on_click", new_callable=AsyncMock) as update:
        assert await worker.run_once() == 1

    update.assert_not_awaited()
    assert await redis.xlen(cfg.stream_key) == 0


async def _return_marker(query: str) -> _Result:
    if "SELECT 1 FROM profile_update_state" in query:
        return _Result([(1,)])
    return _Result(rowcount=1)


async def test_graceful_stop_completes_inflight_message() -> None:
    cfg = _config()
    redis = fakeredis.aioredis.FakeRedis()
    event = _event()
    await redis.xadd(cfg.stream_key, event.to_stream_fields())
    worker, sessions = _make_worker(cfg, redis=redis)
    await worker.ensure_group()

    async def update_and_stop(**kwargs: Any) -> None:
        worker.request_stop()

    with patch.object(
        PersonalizationService,
        "update_on_click",
        new_callable=AsyncMock,
        side_effect=update_and_stop,
    ) as update:
        await worker.run_forever()

    update.assert_awaited_once()
    assert sum(session.commits for session in sessions) == 1
    assert await redis.xlen(cfg.stream_key) == 0
    assert worker._stop.is_set()


async def test_recovery_enqueues_clicks_missed_during_redis_outage() -> None:
    cfg = _config()
    redis = fakeredis.aioredis.FakeRedis()
    user_id, tenant_id, doc_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()

    async def handler(query: str, params: dict[str, Any], session: _FakeSession) -> _Result:
        if "FROM search_events" in query:
            return _Result(
                [
                    SimpleNamespace(
                        id=77,
                        user_id=str(user_id),
                        tenant_id=str(tenant_id),
                        clicked_doc_id=str(doc_id),
                    )
                ]
            )
        return _Result([])

    worker, _ = _make_worker(cfg, redis=redis, session=_FakeSession(handler))
    await worker.ensure_group()

    before = metrics.profile_updates_recovered_total._value.get()
    assert await worker.recover_pending_events() == 1
    assert metrics.profile_updates_recovered_total._value.get() == before + 1

    entries = await redis.xrange(cfg.stream_key)
    assert len(entries) == 1
    fields = entries[0][1]
    assert fields[b"event_id"] == b"77"
    assert fields[b"clicked_doc_id"] == str(doc_id).encode()


async def test_enqueue_failure_is_non_fatal_durable_fallback() -> None:
    class _BrokenRedis(fakeredis.aioredis.FakeRedis):
        async def xadd(self, *args: Any, **kwargs: Any) -> bytes:
            raise redis.exceptions.ConnectionError("redis down")

    before = metrics.profile_updates_enqueue_errors_total._value.get()
    queue = ProfileUpdateQueue(_config())
    assert await queue.enqueue(_BrokenRedis(), _event()) is False
    assert metrics.profile_updates_enqueue_errors_total._value.get() == before + 1


def test_click_route_has_no_fire_and_forget_task() -> None:
    source = inspect.getsource(log_click)
    assert "create_task" not in source
    assert "personalization_service" not in source
    assert "ProfileUpdateQueue" in source


async def test_context_event_enqueues_context_payload() -> None:
    cfg = _config()
    redis = fakeredis.aioredis.FakeRedis()
    from app.api.schemas import SearchContext

    event = _event(
        context=SearchContext(device="mobile"),
        context_key="device:mobile",
    )
    worker, _ = _make_worker(cfg, redis=redis)
    await worker.ensure_group()

    with (
        patch.object(PersonalizationService, "update_on_click", new_callable=AsyncMock),
        patch.object(
            PersonalizationService, "update_on_click_contextual", new_callable=AsyncMock
        ) as ctx_update,
    ):
        await ProfileUpdateQueue(cfg).enqueue(redis, event)
        assert await worker.run_once() == 1

    ctx_update.assert_awaited_once_with(
        user_id=event.user_id,
        tenant_id=event.tenant_id,
        clicked_doc_id=event.clicked_doc_id,
        embedding_service=worker._embedding,
        context=event.context,
    )
    assert settings.profile_worker.stream_key  # config wired
