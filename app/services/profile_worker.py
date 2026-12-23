"""Reliable background profile-update worker (PS-05, ARCHITECT §10.1).

Replaces the fire-and-forget ``asyncio.create_task`` in ``POST /search/click``
that used a request-scoped ``AsyncSession`` (closed by FastAPI before the task
finished). Click events are committed to ``search_events`` first, then a small
payload is pushed to the ``profile_updates`` Redis Stream. This worker reads the
stream with a consumer group, opens **its own** async session, applies the real
embedding-based EMA update, and commits the update together with an
idempotency marker in ``profile_update_state`` (same transaction).

Durability:
- If Redis is down when enqueueing, the click is still committed in PostgreSQL;
  ``recover_pending_events()`` periodically re-enqueues recent missed clicks.
- Unacked messages from crashed consumers are reclaimed via ``XAUTOCLAIM``.
- Retryable errors (embedding / DB) are retried with exponential backoff; after
  ``max_attempts`` the event is dead-lettered and marked ``dead`` in PG so the
  recovery scanner does not loop on it forever.
- ``SIGTERM`` / ``request_stop()`` completes the in-flight message before exit.

Run standalone: ``python -m app.services.profile_worker``.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
from collections.abc import Callable, Mapping
from contextlib import AbstractAsyncContextManager
from typing import Any, TypeAlias, cast
from uuid import UUID

import redis.asyncio as aioredis
import redis.exceptions
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.schemas import SearchContext
from app.config import PersonalizationConfig, ProfileWorkerConfig, settings
from app.db.redis_client import get_redis_client
from app.db.session import async_session_factory
from app.embedding.cache import EmbeddingCache
from app.embedding.service import EmbeddingService
from app.observability import metrics
from app.observability.logging import get_logger
from app.services.personalization import PersonalizationService

logger = get_logger(__name__)

SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]
# Quoted for runtime: ``memoryview[int]`` is valid in redis type stubs only
# under postponed annotation evaluation (Python 3.12).
RedisStreamFields: TypeAlias = (
    "dict[bytes | bytearray | memoryview[int] | str | int | float, "
    "bytes | bytearray | memoryview[int] | str | int | float]"
)


def _classify_error(exc: Exception) -> str:
    """Map an exception to a bounded ``error_type`` Prometheus label (PS-18)."""
    name = type(exc).__name__.lower()
    if any(token in name for token in ("embedding", "model", "value")):
        return "embedding"
    if any(token in name for token in ("sqlalchemy", "postgres", "asyncpg", "database")):
        return "database"
    if any(token in name for token in ("redis", "connection", "timeout")):
        return "redis"
    if any(token in name for token in ("validation", "pydantic")):
        return "validation"
    return "other"


class ProfileUpdateEvent(BaseModel):
    """Payload of one ``profile_updates`` stream entry (no raw query/content)."""

    model_config = ConfigDict(extra="ignore")

    event_id: int
    user_id: UUID
    tenant_id: UUID
    clicked_doc_id: UUID
    context: SearchContext | None = None
    context_key: str | None = None

    def to_stream_fields(self) -> RedisStreamFields:
        """Serialize to Redis Stream field/value pairs."""
        fields: RedisStreamFields = {
            "event_id": str(self.event_id),
            "user_id": str(self.user_id),
            "tenant_id": str(self.tenant_id),
            "clicked_doc_id": str(self.clicked_doc_id),
        }
        if self.context is not None:
            fields["context"] = self.context.model_dump_json()
        if self.context_key is not None:
            fields["context_key"] = self.context_key
        return fields

    @classmethod
    def from_stream_fields(cls, raw: Mapping[Any, Any]) -> ProfileUpdateEvent:
        """Parse Redis Stream fields (bytes when ``decode_responses=False``)."""
        decoded: dict[str, Any] = {}
        for key, value in raw.items():
            name = key.decode() if isinstance(key, bytes) else str(key)
            text_value = value.decode() if isinstance(value, bytes) else str(value)
            decoded[name] = text_value
        if isinstance(decoded.get("context"), str):
            decoded["context"] = json.loads(decoded["context"])
        return cls.model_validate(decoded)


class ProfileUpdateQueue:
    """Producer side of the ``profile_updates`` Redis Stream (PS-05)."""

    def __init__(self, config: ProfileWorkerConfig | None = None) -> None:
        self._config = config or settings.profile_worker

    async def enqueue(self, redis_client: aioredis.Redis, event: ProfileUpdateEvent) -> bool:
        """Enqueue a click; return False on Redis failure (durable DB fallback)."""
        try:
            await asyncio.wait_for(
                redis_client.xadd(self._config.stream_key, event.to_stream_fields()),
                timeout=self._config.enqueue_timeout_seconds,
            )
        except (redis.exceptions.RedisError, OSError, TimeoutError) as exc:
            metrics.profile_updates_enqueue_errors_total.inc()
            logger.warning(
                "Profile update enqueue failed; click stays durable in search_events",
                extra={"click_event_id": event.event_id, "error_type": _classify_error(exc)},
            )
            return False
        metrics.profile_updates_enqueued_total.inc()
        return True


class ProfileWorker:
    """Consumer of ``profile_updates`` with own session, dedupe and retries."""

    def __init__(
        self,
        config: ProfileWorkerConfig | None = None,
        session_factory: SessionFactory | None = None,
        redis_client: aioredis.Redis | None = None,
        embedding_service: EmbeddingService | None = None,
    ) -> None:
        self._config = config or settings.profile_worker
        self._personalization_config = PersonalizationConfig()
        self._session_factory: SessionFactory = session_factory or async_session_factory
        self._redis = redis_client or get_redis_client()
        self._embedding = embedding_service or self._build_embedding_service()
        self._queue = ProfileUpdateQueue(self._config)
        self._consumer_name = self._config.consumer_name or f"profile-worker-{os.getpid()}"
        self._stop = asyncio.Event()
        self._last_recovery = 0.0

    @staticmethod
    def _build_embedding_service() -> EmbeddingService:
        return EmbeddingService(
            config=settings.embedding,
            cache=EmbeddingCache(redis_client=get_redis_client()),
        )

    def request_stop(self) -> None:
        """Signal graceful shutdown after the in-flight message completes."""
        self._stop.set()

    def _install_signal_handlers(self) -> None:
        loop = asyncio.get_running_loop()
        try:
            for sig in (signal.SIGTERM, signal.SIGINT):
                loop.add_signal_handler(sig, self.request_stop)
        except NotImplementedError:
            # Loop signal handlers are unavailable on Windows; KeyboardInterrupt
            # still cancels the main coroutine cleanly.
            logger.warning("Loop signal handlers unavailable on this platform")

    async def ensure_group(self) -> None:
        """Create the consumer group if absent (idempotent)."""
        try:
            await self._redis.xgroup_create(
                self._config.stream_key,
                self._config.consumer_group,
                id="0-0",
                mkstream=True,
            )
        except redis.exceptions.ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise

    async def run_forever(self) -> None:
        """Run the consume/recover loop until ``request_stop()`` or SIGTERM."""
        logger.info("Profile worker started", extra={"stream": self._config.stream_key})
        self._install_signal_handlers()
        await self.ensure_group()
        try:
            while not self._stop.is_set():
                try:
                    await self.run_once()
                    await self._maybe_recover()
                except Exception:  # noqa: BLE001 — transient outage must not kill the loop
                    logger.exception("Profile worker iteration failed", extra={})
                    await self._sleep_with_stop(1.0)
        finally:
            logger.info("Profile worker stopped", extra={"stream": self._config.stream_key})

    async def run_once(self) -> int:
        """Claim and process up to ``batch_size`` messages; returns count handled."""
        await self._update_queue_depth()
        messages = await self._claim()
        for msg_id, fields in messages:
            await self._process_message(msg_id, fields)
        return len(messages)

    async def _claim(self) -> list[tuple[str, Mapping[Any, Any]]]:
        cfg = self._config
        claimed: list[tuple[str, Mapping[Any, Any]]] = []
        # Reclaim idle pending messages from crashed/stale consumers.
        try:
            claim_response = await self._redis.xautoclaim(
                cfg.stream_key,
                cfg.consumer_group,
                self._consumer_name,
                min_idle_time=cfg.claim_min_idle_ms,
                start_id="0-0",
                count=cfg.batch_size,
            )
            if isinstance(claim_response, (list, tuple)) and len(claim_response) >= 2:
                for msg_id, fields in claim_response[1] or []:
                    claimed.append((_text(msg_id), fields))
        except redis.exceptions.ResponseError:
            await self.ensure_group()
        except (redis.exceptions.RedisError, OSError):
            logger.warning("Profile worker XAUTOCLAIM failed", extra={})

        remaining = cfg.batch_size - len(claimed)
        if remaining > 0:
            try:
                read_response = cast(
                    "list[list[Any]]",
                    await self._redis.xreadgroup(
                        cfg.consumer_group,
                        self._consumer_name,
                        {cfg.stream_key: ">"},
                        count=remaining,
                        block=cfg.block_ms,
                    ),
                )
                for _, batch in read_response or []:
                    for msg_id, fields in batch:
                        claimed.append((_text(msg_id), fields))
            except redis.exceptions.ResponseError:
                await self.ensure_group()
            except (redis.exceptions.RedisError, OSError):
                logger.warning("Profile worker XREADGROUP failed", extra={})
        return claimed[: cfg.batch_size]

    async def _process_message(self, msg_id: str, fields: Mapping[Any, Any]) -> None:
        try:
            event = ProfileUpdateEvent.from_stream_fields(fields)
        except (ValidationError, ValueError, TypeError):
            metrics.profile_updates_failed_total.labels(error_type="validation").inc()
            await self._dead_letter(msg_id, None, "validation", attempts=self._config.max_attempts)
            return

        attempts = 0
        while True:
            attempts += 1
            try:
                await self._apply_event(event, attempts=attempts)
                await self._ack(msg_id)
                metrics.profile_updates_processed_total.inc()
                logger.info(
                    "Profile update processed",
                    extra={
                        "click_event_id": event.event_id,
                        "user_id": str(event.user_id),
                        "tenant_id": str(event.tenant_id),
                    },
                )
                return
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — retry embedding / DB errors
                error_type = _classify_error(exc)
                metrics.profile_updates_failed_total.labels(error_type=error_type).inc()
                if attempts >= self._config.max_attempts:
                    await self._dead_letter(msg_id, event, error_type, attempts=attempts)
                    return
                backoff = min(
                    self._config.base_backoff_seconds * (2 ** (attempts - 1)),
                    self._config.max_backoff_seconds,
                )
                logger.warning(
                    "Profile update failed; retry scheduled",
                    extra={
                        "click_event_id": event.event_id,
                        "attempt": attempts,
                        "backoff_seconds": backoff,
                        "error_type": error_type,
                    },
                )
                # In-flight message: grace period only slows retries, never abandons it.
                await self._sleep_with_stop(backoff)

    async def _apply_event(self, event: ProfileUpdateEvent, *, attempts: int) -> None:
        """Apply EMA + dedupe marker in a single own-session transaction."""
        async with self._session_factory() as session:
            existing = await session.execute(
                text("SELECT 1 FROM profile_update_state WHERE event_id = :event_id"),
                {"event_id": event.event_id},
            )
            if existing.first() is not None:
                return

            service = PersonalizationService(session=session, config=self._personalization_config)
            await service.update_on_click(
                user_id=event.user_id,
                tenant_id=event.tenant_id,
                clicked_doc_id=event.clicked_doc_id,
                embedding_service=self._embedding,
            )
            if event.context is not None and settings.feature_flags.context_personalization_enabled:
                await service.update_on_click_contextual(
                    user_id=event.user_id,
                    tenant_id=event.tenant_id,
                    clicked_doc_id=event.clicked_doc_id,
                    embedding_service=self._embedding,
                    context=event.context,
                )

            inserted = await session.execute(
                text(
                    "INSERT INTO profile_update_state "
                    "(event_id, user_id, tenant_id, status, attempts) "
                    "VALUES (:event_id, :user_id, :tenant_id, 'done', :attempts) "
                    "ON CONFLICT (event_id) DO NOTHING"
                ),
                {
                    "event_id": event.event_id,
                    "user_id": str(event.user_id),
                    "tenant_id": str(event.tenant_id),
                    "attempts": attempts,
                },
            )
            if int(getattr(inserted, "rowcount", 1)) == 0:
                # Another consumer committed this event concurrently.
                await session.rollback()
                return
            await session.commit()

    async def _ack(self, msg_id: str) -> None:
        """Acknowledge and delete the entry so stream depth stays bounded."""
        try:
            await self._redis.xack(self._config.stream_key, self._config.consumer_group, msg_id)
            await self._redis.xdel(self._config.stream_key, msg_id)
        except (redis.exceptions.RedisError, OSError):
            logger.warning("Profile update XACK/XDEL failed", extra={"message_id": msg_id})

    async def _dead_letter(
        self,
        msg_id: str,
        event: ProfileUpdateEvent | None,
        error_type: str,
        *,
        attempts: int,
    ) -> None:
        metrics.profile_updates_dead_letter_total.inc()
        if event is not None:
            payload: RedisStreamFields = {
                **event.to_stream_fields(),
                "error_type": error_type,
                "attempts": str(attempts),
            }
            try:
                await self._redis.xadd(f"{self._config.stream_key}:dead", payload)
            except (redis.exceptions.RedisError, OSError):
                logger.warning(
                    "Profile update dead-letter stream unavailable",
                    extra={"click_event_id": event.event_id},
                )
            try:
                async with self._session_factory() as session:
                    await session.execute(
                        text(
                            "INSERT INTO profile_update_state "
                            "(event_id, user_id, tenant_id, status, attempts) "
                            "VALUES (:event_id, :user_id, :tenant_id, 'dead', :attempts) "
                            "ON CONFLICT (event_id) DO UPDATE SET "
                            "status = 'dead', attempts = EXCLUDED.attempts"
                        ),
                        {
                            "event_id": event.event_id,
                            "user_id": str(event.user_id),
                            "tenant_id": str(event.tenant_id),
                            "attempts": attempts,
                        },
                    )
                    await session.commit()
            except Exception:  # noqa: BLE001 — never lose the message on DB blip
                logger.warning(
                    "Failed to mark dead profile update in DB",
                    extra={"click_event_id": event.event_id},
                )
        await self._ack(msg_id)
        logger.error(
            "Profile update dead-lettered",
            extra={
                "click_event_id": event.event_id if event else None,
                "error_type": error_type,
                "attempts": attempts,
            },
        )

    async def _maybe_recover(self) -> None:
        now = asyncio.get_running_loop().time()
        if now - self._last_recovery >= self._config.recovery_interval_seconds:
            self._last_recovery = now
            try:
                await self.recover_pending_events()
            except Exception:  # noqa: BLE001
                logger.exception("Profile update recovery scan failed", extra={})

    async def recover_pending_events(self) -> int:
        """Re-enqueue recent click events that never reached the Redis Stream."""
        recovered = 0
        async with self._session_factory() as session:
            result = await session.execute(
                text(
                    """
                    SELECT e.id, e.user_id, e.tenant_id, e.clicked_doc_id
                    FROM search_events e
                    LEFT JOIN profile_update_state s ON s.event_id = e.id
                    WHERE e.clicked_doc_id IS NOT NULL
                      AND e.user_id IS NOT NULL
                      AND e.created_at >= now() - (:lookback_hours * INTERVAL '1 hour')
                      AND s.event_id IS NULL
                    ORDER BY e.id
                    LIMIT :limit
                    """
                ),
                {
                    "lookback_hours": self._config.recovery_lookback_hours,
                    "limit": self._config.recovery_batch_size,
                },
            )
            rows = result.fetchall()

        for row in rows:
            try:
                event = ProfileUpdateEvent(
                    event_id=int(row.id),
                    user_id=UUID(str(row.user_id)),
                    tenant_id=UUID(str(row.tenant_id)),
                    clicked_doc_id=UUID(str(row.clicked_doc_id)),
                )
            except (ValueError, TypeError):
                continue
            if await self._queue.enqueue(self._redis, event):
                metrics.profile_updates_recovered_total.inc()
                recovered += 1
        return recovered

    async def _update_queue_depth(self) -> None:
        try:
            info = await self._redis.xinfo_stream(self._config.stream_key)
            metrics.profile_updates_queue_depth.labels(kind="stream").set(int(info["length"]))
            groups = await self._redis.xinfo_groups(self._config.stream_key)
            metrics.profile_updates_queue_depth.labels(kind="pending").set(
                sum(int(group.get("pending", 0)) for group in groups)
            )
        except (redis.exceptions.RedisError, OSError, KeyError):
            return

    async def _sleep_with_stop(self, seconds: float) -> None:
        try:
            await asyncio.wait_for(self._stop.wait(), timeout=seconds)
        except TimeoutError:
            return


def _text(value: Any) -> str:
    return value.decode() if isinstance(value, bytes) else str(value)


async def main() -> None:
    """Entry point for ``python -m app.services.profile_worker``."""
    await ProfileWorker().run_forever()


if __name__ == "__main__":
    asyncio.run(main())
