"""Query helpers for the ``search_outbox`` table (ARCHITECT §3.1, §4.4).

P-02 created the table; P-07/P-08 write rows (upsert/delete) and P-13's
reconciler claims + completes them. All reconciler queries implement the
ARCHITECT §4.4 algorithm: ``FOR UPDATE SKIP LOCKED`` claiming, exponential
backoff and the ``dead`` safety net (TRIZ-gate, ROADMAP §3.3).
"""

from datetime import datetime
from typing import NamedTuple
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import OutboxItem

_PENDING_FILTER = "status IN ('pending','failed') AND next_retry_at <= now()"


class PendingOutboxRow(NamedTuple):
    """One claimed ``search_outbox`` row (subset of columns, ARCHITECT §4.4)."""

    id: int
    document_id: UUID
    op: str
    attempts: int
    content_hash: str | None


async def add_upsert(session: AsyncSession, document_id: UUID, content_hash: str | None) -> None:
    """Enqueue an ``upsert`` outbox row for a document (inside a transaction)."""
    session.add(
        OutboxItem(
            document_id=document_id,
            op="upsert",
            content_hash=content_hash,
        )
    )


async def add_delete(session: AsyncSession, document_id: UUID) -> None:
    """Enqueue a ``delete`` outbox row (P-08, idempotent per document)."""
    session.add(
        OutboxItem(
            document_id=document_id,
            op="delete",
            content_hash=None,
        )
    )


async def has_pending(session: AsyncSession) -> bool:
    """Cheap existence check before the expensive claim (ARCHITECT §4.4 opt.).

    The reconciler calls this each poll; only when it returns True does it
    pay for the ``FOR UPDATE SKIP LOCKED`` scan. Idempotent, no locks.
    """
    result = await session.execute(
        text(f"SELECT EXISTS (SELECT 1 FROM search_outbox WHERE {_PENDING_FILTER})")
    )
    exists = result.scalar_one()
    assert isinstance(exists, bool)
    return exists


async def claim_pending(session: AsyncSession, batch_size: int) -> list[PendingOutboxRow]:
    """Claim at most ``batch_size`` rows for processing (ARCHITECT §4.4).

    ``FOR UPDATE SKIP LOCKED`` safely parallelizes multiple reconciler
    workers: a row locked by another worker is skipped instead of waited on.
    The caller owns the transaction and must commit before processing.
    """
    result = await session.execute(
        text(
            "SELECT id, document_id, op, attempts, content_hash "
            "FROM search_outbox "
            f"WHERE {_PENDING_FILTER} "
            "ORDER BY next_retry_at "
            "LIMIT :batch_size "
            "FOR UPDATE SKIP LOCKED"
        ),
        {"batch_size": batch_size},
    )
    return [
        PendingOutboxRow(
            id=row.id,
            document_id=row.document_id,
            op=row.op,
            attempts=row.attempts,
            content_hash=row.content_hash,
        )
        for row in result.all()
    ]


async def mark_in_progress_many(session: AsyncSession, ids: list[int]) -> None:
    """Bump ``attempts`` and flip status to ``in_progress`` for claimed rows."""
    if not ids:
        return
    await session.execute(
        text(
            "UPDATE search_outbox "
            "SET status = 'in_progress', attempts = attempts + 1, updated_at = now() "
            "WHERE id = ANY(CAST(:ids AS bigint[]))"
        ),
        {"ids": ids},
    )


async def mark_done(session: AsyncSession, outbox_id: int) -> None:
    """Mark one row as successfully synchronized to Qdrant."""
    await session.execute(
        text(
            "UPDATE search_outbox "
            "SET status = 'done', last_error = NULL, updated_at = now() "
            "WHERE id = :id"
        ),
        {"id": outbox_id},
    )


async def mark_failed(
    session: AsyncSession,
    outbox_id: int,
    error: str,
    next_retry_at: datetime,
) -> None:
    """Set ``failed`` with an exponential-backoff retry time (ARCHITECT §4.4)."""
    await session.execute(
        text(
            "UPDATE search_outbox "
            "SET status = 'failed', last_error = :error, "
            "    next_retry_at = :next_retry_at, updated_at = now() "
            "WHERE id = :id"
        ),
        {"id": outbox_id, "error": error[:4096], "next_retry_at": next_retry_at},
    )


async def mark_dead(session: AsyncSession, outbox_id: int, error: str) -> None:
    """Move a permanently failing row to ``dead`` (TRIZ-gate, ROADMAP §3.3).

    ``dead`` rows no longer participate in ``has_pending``/``claim_pending``
    (they are excluded by the status filter), so they cannot clog the queue.
    """
    await session.execute(
        text(
            "UPDATE search_outbox "
            "SET status = 'dead', last_error = :error, updated_at = now() "
            "WHERE id = :id"
        ),
        {"id": outbox_id, "error": error[:4096]},
    )


async def count_pending(session: AsyncSession) -> int:
    """Count pending/failed rows for the ``outbox_pending_count`` gauge (P-16)."""
    result = await session.execute(
        text("SELECT count(*) FROM search_outbox WHERE status IN ('pending','failed')")
    )
    return int(result.scalar_one() or 0)


async def count_all_pending(session: AsyncSession) -> int:
    """Count pending/failed/in_progress rows due within next minute (C-11).

    Matches the prompt SQL: includes 'in_progress' status and filters by
    next_retry_at <= now() + 1 minute. Used for adaptive throttle decisions.
    """
    result = await session.execute(
        text(
            "SELECT count(*) FROM search_outbox "
            "WHERE status IN ('pending', 'failed', 'in_progress') "
            "AND next_retry_at <= now() + interval '1 minute'"
        )
    )
    return int(result.scalar_one() or 0)


async def index_lag_seconds(session: AsyncSession) -> float:
    """Age of the oldest pending/failed row (0 when the outbox is empty).

    Powers the ``index_lag_seconds`` Prometheus gauge (ARCHITECT §11.1).
    """
    result = await session.execute(
        text(
            "SELECT EXTRACT(EPOCH FROM now() - min(created_at)) "
            "FROM search_outbox "
            "WHERE status IN ('pending','failed')"
        )
    )
    lag = result.scalar_one()
    if lag is None:
        return 0.0
    return float(lag)


async def count_dead(session: AsyncSession) -> int:
    """Count ``dead`` rows for the ``dead_letter_count`` gauge (P-15)."""
    result = await session.execute(text("SELECT count(*) FROM search_outbox WHERE status = 'dead'"))
    return int(result.scalar_one() or 0)


async def get_status_by_document_id(
    session: AsyncSession, doc_id: UUID, *, tenant_id: UUID | None = None
) -> str | None:
    """Return the latest outbox status for a document, or None if not found.

    When ``tenant_id`` is supplied (PS-01), the join to ``documents`` ensures a
    caller cannot observe the indexing status of another tenant's document.
    """
    if tenant_id is not None:
        sql = (
            "SELECT o.status FROM search_outbox o "
            "JOIN documents d ON d.id = o.document_id "
            "WHERE o.document_id = :doc_id AND d.tenant_id = :tenant_id "
            "ORDER BY o.updated_at DESC LIMIT 1"
        )
        params: dict[str, object] = {"doc_id": doc_id, "tenant_id": tenant_id}
    else:
        sql = (
            "SELECT status FROM search_outbox "
            "WHERE document_id = :doc_id "
            "ORDER BY updated_at DESC LIMIT 1"
        )
        params = {"doc_id": doc_id}
    result = await session.execute(text(sql), params)
    row = result.scalar_one_or_none()
    return str(row) if row else None


__all__ = [
    "PendingOutboxRow",
    "add_upsert",
    "add_delete",
    "has_pending",
    "claim_pending",
    "count_pending",
    "count_all_pending",
    "mark_in_progress_many",
    "mark_done",
    "mark_failed",
    "mark_dead",
    "index_lag_seconds",
    "count_dead",
    "get_status_by_document_id",
]
