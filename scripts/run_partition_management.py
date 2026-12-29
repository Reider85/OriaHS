"""Daily partition management for search_events (PR-02, PS-03 retention).

Creates daily partitions ahead of time, archives expired partitions to S3
Parquet and drops each partition only after a successful archive. S3 credentials
and raw search queries are never logged. Designed for daily cron execution.

Usage:
    python scripts/run_partition_management.py

Exit codes:
    0 - Success
    1 - Partition management failed
    2 - S3 archive/drop failed for at least one partition
"""

import asyncio
import logging
import sys
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.queries.search_events import SearchEventQueries, select_expired_partitions
from app.db.session import async_session_factory
from app.observability.logging import setup_logging

logger = logging.getLogger(__name__)


async def archive_and_drop_expired(
    queries: SearchEventQueries,
    session: AsyncSession,
    *,
    s3_bucket: str,
    retention_days: int,
    today: datetime | None = None,
) -> tuple[int, int, int]:
    """Archive partitions older than *retention_days* and drop only after success.

    Returns ``(archived_count, dropped_count, failed_count)``.
    """
    today = (today or datetime.now()).replace(hour=0, minute=0, second=0, microsecond=0)
    cutoff_date = today - timedelta(days=retention_days)
    partitions = await queries.list_partitions(session)
    expired = select_expired_partitions(partitions, retention_days, now=today)
    archived_count = 0
    dropped_count = 0
    failed_count = 0

    for partition_name in expired:
        logger.info("Archiving partition %s (cutoff: %s)", partition_name, cutoff_date.date())
        try:
            s3_key = await queries.archive_partition_to_s3(session, partition_name, s3_bucket)
            await session.commit()
            archived_count += 1
            logger.info("Archived %s to s3://%s/%s", partition_name, s3_bucket, s3_key)

            await queries.drop_partition(session, partition_name)
            await session.commit()
            dropped_count += 1
            logger.info("Dropped partition %s", partition_name)
        except Exception:
            await session.rollback()
            failed_count += 1
            # Continue with next partition instead of failing the whole process;
            # never drop a partition whose archive failed.
            logger.exception("Failed to archive/drop partition %s", partition_name)

    return archived_count, dropped_count, failed_count


async def run_partition_management(*, today: datetime | None = None) -> tuple[int, int, int]:
    """Create future partitions, archive expired ones, then drop archived ones.

    Returns ``(archived_count, dropped_count, failed_count)``. Safe to call
    from the in-process scheduler (PS-17) as well as from the CLI — no
    ``sys.exit`` here so a failure never kills the scheduler process.
    """
    logger.info("Starting partition management")
    config = settings.search_events
    queries = SearchEventQueries(config)
    today = (today or datetime.now()).replace(hour=0, minute=0, second=0, microsecond=0)

    async with async_session_factory() as session:
        # Step 1: Ensure partitions exist for the next N days
        logger.info("Ensuring partitions for next %d days", config.partition_ahead_days)
        for i in range(config.partition_ahead_days):
            partition_date = today + timedelta(days=i)
            partition_name = await queries.create_daily_partition(session, partition_date)
            logger.debug("Ensured partition %s", partition_name)
        await session.commit()

        # Step 2: Archive and drop partitions older than retention_days
        logger.info("Archiving partitions older than %d days", config.retention_days)
        archived_count, dropped_count, failed_count = await archive_and_drop_expired(
            queries,
            session,
            s3_bucket=config.s3_bucket,
            retention_days=config.retention_days,
            today=today,
        )

    logger.info(
        "Partition management complete: %d archived, %d dropped, %d failed",
        archived_count,
        dropped_count,
        failed_count,
    )
    return archived_count, dropped_count, failed_count


async def main() -> None:
    """CLI entry point for daily partition management."""
    setup_logging(level=settings.observability.log_level)
    settings.search_events.validate_prod(environment=settings.environment)

    try:
        _, _, failed_count = await run_partition_management()
        sys.exit(2 if failed_count else 0)
    except SystemExit:
        raise
    except Exception:
        logger.exception("Partition management failed")
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
