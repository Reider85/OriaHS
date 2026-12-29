"""Persistent maintenance scheduler (PS-17, ARCHITECT §17.2).

Runs periodic maintenance in the deployment container (compose profile
``app``): daily partition management, session-profile expiration, tenant
stats refresh and nightly offline eval. Every job is guarded by a PostgreSQL
advisory lock so multiple replicas / restarts never execute the same job
concurrently. Job errors are logged and metricated without killing the
process; SIGTERM/SIGINT triggers a graceful stop that waits for the active
job to finish.

Run standalone: ``python -m app.workers.scheduler``.
"""

from __future__ import annotations

import asyncio
import logging
import signal
import time
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncEngine

from app.config import EvalConfig, SchedulerConfig, settings
from app.db.session import engine as default_engine
from app.observability import metrics
from app.observability.logging import setup_logging
from app.workers.advisory_lock import advisory_lock
from app.workers.cron import parse_cron
from app.workers.metrics_server import MetricsServer, start_metrics_server, stop_metrics_server

logger = logging.getLogger(__name__)

JobHandler = Callable[[], Awaitable[object]]
LockFactory = Callable[[int], AbstractAsyncContextManager[bool]]


@dataclass(frozen=True)
class ScheduledJob:
    """One scheduled maintenance job with a fixed advisory-lock key."""

    name: str
    cron: str
    handler: JobHandler
    lock_key: int
    run_on_startup: bool = False
    timeout_seconds: float | None = None


async def _partition_management_job() -> None:
    from scripts.run_partition_management import run_partition_management

    _, _, failed_count = await run_partition_management()
    if failed_count:
        raise RuntimeError(f"Partition management failed for {failed_count} partition(s)")


async def _expire_session_profiles_job() -> None:
    from scripts.expire_session_profiles import run_expire_session_profiles

    await run_expire_session_profiles()


async def _update_tenant_stats_job() -> None:
    from scripts.update_tenant_stats import main as update_tenant_stats

    return_code = await update_tenant_stats()
    if return_code != 0:
        raise RuntimeError("update_tenant_stats failed")


async def _nightly_eval_job() -> None:
    from app.eval.nightly import NightlyEvalJob

    report = await NightlyEvalJob().run()
    if report.regression_detected and settings.eval.block_release:
        raise RuntimeError("Nightly eval detected regressions")


def build_jobs(
    config: SchedulerConfig | None = None,
    *,
    eval_config: EvalConfig | None = None,
) -> list[ScheduledJob]:
    """Build the fixed, bounded set of maintenance jobs (PS-17).

    ``seed_eval_corpus`` and one-shot deployment jobs (migrate, init-qdrant)
    are intentionally excluded — they are never run by the scheduler in prod.
    """
    cfg = config or settings.scheduler
    eval_cfg = eval_config or settings.eval
    return [
        ScheduledJob(
            name="partition_management",
            cron=cfg.partition_management_cron,
            handler=_partition_management_job,
            lock_key=1,
            run_on_startup=True,
        ),
        ScheduledJob(
            name="expire_session_profiles",
            cron=cfg.expire_session_profiles_cron,
            handler=_expire_session_profiles_job,
            lock_key=2,
            run_on_startup=True,
        ),
        ScheduledJob(
            name="update_tenant_stats",
            cron=cfg.update_tenant_stats_cron,
            handler=_update_tenant_stats_job,
            lock_key=3,
            run_on_startup=True,
        ),
        ScheduledJob(
            name="nightly_eval",
            cron=cfg.nightly_eval_cron or eval_cfg.cron,
            handler=_nightly_eval_job,
            lock_key=4,
            timeout_seconds=7200.0,
        ),
    ]


class Scheduler:
    """Cron loop with advisory locking, error isolation and graceful stop."""

    def __init__(
        self,
        config: SchedulerConfig | None = None,
        jobs: list[ScheduledJob] | None = None,
        *,
        engine: AsyncEngine | None = None,
        lock_factory: LockFactory | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._config = config or settings.scheduler
        self._jobs = jobs if jobs is not None else build_jobs(self._config)
        self._crons = {job.name: parse_cron(job.cron) for job in self._jobs}
        self._engine: AsyncEngine = engine or default_engine
        self._lock_factory: LockFactory = lock_factory or self._default_lock
        self._clock = clock or (lambda: datetime.now(UTC))
        self._stop = asyncio.Event()
        self._last_run_slot: dict[str, datetime] = {}
        self._metrics_server: MetricsServer | None = None

    def _default_lock(self, key: int) -> AbstractAsyncContextManager[bool]:
        return advisory_lock(self._engine, self._config.lock_namespace, key)

    @property
    def jobs(self) -> list[ScheduledJob]:
        """Expose the registered job set (used by tests and diagnostics)."""
        return list(self._jobs)

    def request_stop(self) -> None:
        """Signal graceful shutdown after the active job completes."""
        self._stop.set()

    def _install_signal_handlers(self) -> None:
        loop = asyncio.get_running_loop()
        try:
            for sig in (signal.SIGTERM, signal.SIGINT):
                loop.add_signal_handler(sig, self.request_stop)
        except NotImplementedError:
            # asyncio loop signal handlers are unavailable on Windows;
            # KeyboardInterrupt still triggers asyncio.run() teardown.
            logger.warning("Loop signal handlers unavailable on this platform")

    async def _sleep_with_stop(self, seconds: float) -> None:
        try:
            await asyncio.wait_for(self._stop.wait(), timeout=seconds)
        except TimeoutError:
            pass

    async def _execute_job(self, job: ScheduledJob) -> None:
        started = time.monotonic()
        status = "error"
        try:
            async with self._lock_factory(job.lock_key) as acquired:
                if not acquired:
                    status = "skipped"
                    logger.info(
                        "Scheduler job skipped: advisory lock held by another worker",
                        extra={"job": job.name},
                    )
                    return
                timeout = job.timeout_seconds or self._config.job_timeout_seconds
                logger.info("Scheduler job started", extra={"job": job.name})
                await asyncio.wait_for(job.handler(), timeout=timeout)
                status = "success"
                metrics.scheduler_job_last_success_timestamp.labels(job=job.name).set(time.time())
                logger.info("Scheduler job succeeded", extra={"job": job.name})
        except Exception:
            logger.exception("Scheduler job failed", extra={"job": job.name})
        finally:
            metrics.scheduler_job_duration_seconds.labels(job=job.name).observe(
                time.monotonic() - started
            )
            metrics.scheduler_job_runs_total.labels(job=job.name, status=status).inc()

    async def _execute_with_grace(self, job: ScheduledJob) -> None:
        """Run a job, granting ``shutdown_timeout_seconds`` to finish on SIGTERM."""
        job_task = asyncio.create_task(self._execute_job(job))
        stop_task = asyncio.create_task(self._stop.wait())
        try:
            done, _ = await asyncio.wait({job_task, stop_task}, return_when=asyncio.FIRST_COMPLETED)
            if job_task in done:
                await job_task
                return
            try:
                await asyncio.wait_for(
                    asyncio.shield(job_task), timeout=self._config.shutdown_timeout_seconds
                )
            except TimeoutError:
                logger.warning(
                    "Scheduler job exceeded shutdown grace period; cancelling",
                    extra={"job": job.name},
                )
                job_task.cancel()
                try:
                    await job_task
                except asyncio.CancelledError:
                    pass
        finally:
            stop_task.cancel()

    async def run_forever(self, *, start_metrics: bool = True) -> None:
        """Run the scheduler loop until a stop is requested."""
        logger.info("Maintenance scheduler started", extra={"jobs": [j.name for j in self._jobs]})
        self._install_signal_handlers()
        if start_metrics and not self._stop.is_set():
            self._metrics_server = start_metrics_server(
                self._config.metrics_port,
                token=settings.security.metrics_token or "",
            )
        try:
            for job in self._jobs:
                if job.run_on_startup and not self._stop.is_set():
                    await self._execute_with_grace(job)

            last_tick = self._clock()
            while not self._stop.is_set():
                await self._sleep_with_stop(self._config.poll_seconds)
                if self._stop.is_set():
                    break
                now = self._clock()
                for job in self._jobs:
                    if self._stop.is_set():
                        break
                    cron = self._crons[job.name]
                    for slot in reversed(cron.due_slots(last_tick, now)):
                        if self._last_run_slot.get(job.name) == slot:
                            break
                        self._last_run_slot[job.name] = slot
                        await self._execute_with_grace(job)
                        break
                last_tick = now
        finally:
            if self._metrics_server is not None:
                stop_metrics_server(self._metrics_server)
                self._metrics_server = None
            logger.info("Maintenance scheduler stopped")

    async def run_tick(self, start: datetime, end: datetime) -> None:
        """Execute due jobs for ``(start, end]``; useful for deterministic tests."""
        for job in self._jobs:
            cron = self._crons[job.name]
            for slot in reversed(cron.due_slots(start, end)):
                if self._last_run_slot.get(job.name) == slot:
                    break
                self._last_run_slot[job.name] = slot
                await self._execute_job(job)
                break


async def _main() -> None:
    setup_logging(level=settings.observability.log_level)
    settings.search_events.validate_prod(environment=settings.environment)
    scheduler = Scheduler()
    await scheduler.run_forever()


if __name__ == "__main__":
    try:
        asyncio.run(_main())
    except KeyboardInterrupt:
        pass

__all__ = ["ScheduledJob", "Scheduler", "build_jobs"]
