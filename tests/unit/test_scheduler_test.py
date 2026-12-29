"""Unit tests for the maintenance scheduler (PS-17)."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from app.config import EvalConfig, SchedulerConfig
from app.observability import metrics
from app.workers.metrics_server import start_metrics_server, stop_metrics_server
from app.workers.scheduler import LockFactory, ScheduledJob, Scheduler, build_jobs


def _runs(job: str, status: str) -> float:
    return float(metrics.scheduler_job_runs_total.labels(job=job, status=status)._value.get())


def _always_lock() -> LockFactory:
    @asynccontextmanager
    async def factory(key: int) -> AsyncIterator[bool]:
        yield True

    return factory


def _lock_result(acquired: bool) -> LockFactory:
    @asynccontextmanager
    async def factory(key: int) -> AsyncIterator[bool]:
        yield acquired

    return factory


def test_build_jobs_registry_is_fixed_and_respects_cron() -> None:
    config = SchedulerConfig(
        partition_management_cron="15 1 * * *",
        update_tenant_stats_cron="45 1 * * *",
        nightly_eval_cron=None,
    )
    jobs = build_jobs(config, eval_config=EvalConfig(cron="0 3 * * *"))
    assert {job.name for job in jobs} == {
        "partition_management",
        "expire_session_profiles",
        "update_tenant_stats",
        "nightly_eval",
    }
    assert "seed_eval_corpus" not in {job.name for job in jobs}
    assert len({job.lock_key for job in jobs}) == len(jobs)
    by_name = {job.name: job for job in jobs}
    assert by_name["partition_management"].cron == "15 1 * * *"
    assert by_name["update_tenant_stats"].cron == "45 1 * * *"
    assert by_name["nightly_eval"].cron == "0 3 * * *"
    assert by_name["partition_management"].run_on_startup is True
    assert by_name["nightly_eval"].run_on_startup is False


async def test_due_job_runs_once_per_slot() -> None:
    calls: list[str] = []

    async def handler() -> None:
        calls.append("partition")

    job = ScheduledJob("partition", "0 1 * * *", handler, lock_key=1)
    scheduler = Scheduler(SchedulerConfig(), [job], lock_factory=_always_lock())

    start = datetime(2026, 1, 1, 0, 59, tzinfo=UTC)
    end = datetime(2026, 1, 1, 1, 0, 15, tzinfo=UTC)
    before = _runs("partition", "success")
    await scheduler.run_tick(start, end)
    await scheduler.run_tick(start, end)  # same slot already handled
    assert calls == ["partition"]
    assert _runs("partition", "success") == before + 1


async def test_advisory_lock_prevents_duplicate_execution() -> None:
    calls: list[str] = []

    async def handler() -> None:
        calls.append("run")

    job = ScheduledJob("locked_job", "0 1 * * *", handler, lock_key=7)
    scheduler = Scheduler(SchedulerConfig(), [job], lock_factory=_lock_result(False))

    before_skip = _runs("locked_job", "skipped")
    await scheduler.run_tick(
        datetime(2026, 1, 1, 0, 59, tzinfo=UTC),
        datetime(2026, 1, 1, 1, 0, 15, tzinfo=UTC),
    )
    assert calls == []
    assert _runs("locked_job", "skipped") == before_skip + 1


async def test_job_error_does_not_stop_scheduler() -> None:
    ran_after_error = asyncio.Event()

    async def failing() -> None:
        raise RuntimeError("boom")

    async def succeeding() -> None:
        ran_after_error.set()

    jobs = [
        ScheduledJob("failing_job", "0 1 * * *", failing, lock_key=1, run_on_startup=True),
        ScheduledJob("healthy_job", "0 1 * * *", succeeding, lock_key=2, run_on_startup=True),
    ]
    scheduler = Scheduler(
        SchedulerConfig(poll_seconds=0.01),
        jobs,
        lock_factory=_always_lock(),
    )
    before_errors = _runs("failing_job", "error")
    before_success = _runs("healthy_job", "success")
    task = asyncio.create_task(scheduler.run_forever(start_metrics=False))
    try:
        await asyncio.wait_for(ran_after_error.wait(), timeout=2)
        assert not task.done()  # loop keeps running after the failing job
    finally:
        scheduler.request_stop()
        await asyncio.wait_for(task, timeout=2)
    assert _runs("failing_job", "error") == before_errors + 1
    assert _runs("healthy_job", "success") == before_success + 1
    assert metrics.scheduler_job_last_success_timestamp.labels(job="healthy_job")._value.get() > 0
    samples = metrics.scheduler_job_duration_seconds.collect()[0].samples
    assert any(
        sample.name == "scheduler_job_duration_seconds_count" and sample.value >= 1
        for sample in samples
    )


async def test_graceful_stop_waits_for_active_job() -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    finished = asyncio.Event()

    async def slow_job() -> None:
        started.set()
        await release.wait()
        finished.set()

    scheduler = Scheduler(
        SchedulerConfig(poll_seconds=0.01),
        [ScheduledJob("slow_job", "0 1 * * *", slow_job, lock_key=1, run_on_startup=True)],
        lock_factory=_always_lock(),
    )
    task = asyncio.create_task(scheduler.run_forever(start_metrics=False))
    await asyncio.wait_for(started.wait(), timeout=2)
    scheduler.request_stop()
    assert not finished.is_set()
    release.set()
    await asyncio.wait_for(task, timeout=2)
    assert finished.is_set()


async def test_timeout_marks_job_error_and_loop_survives() -> None:
    async def hanging() -> None:
        await asyncio.sleep(10)

    scheduler = Scheduler(
        SchedulerConfig(job_timeout_seconds=0.02),
        [ScheduledJob("hanging_job", "0 1 * * *", hanging, lock_key=1, run_on_startup=True)],
        lock_factory=_always_lock(),
    )
    before = _runs("hanging_job", "error")
    task = asyncio.create_task(scheduler.run_forever(start_metrics=False))
    try:
        await asyncio.sleep(0.1)
        assert not task.done()
    finally:
        scheduler.request_stop()
        await asyncio.wait_for(task, timeout=2)
    assert _runs("hanging_job", "error") == before + 1


def test_metrics_server_requires_token_and_exposes_scheduler_metrics() -> None:
    server = start_metrics_server(0, token="secret-token", host="127.0.0.1")
    port = server.server_address[1]
    url = f"http://127.0.0.1:{port}/metrics"
    try:
        with pytest.raises(HTTPError) as exc:
            urlopen(url, timeout=2)
        assert exc.value.code == 401

        with urlopen(Request(url, headers={"X-Metrics-Token": "secret-token"}), timeout=2) as resp:
            body = resp.read().decode("utf-8")
        assert resp.status == 200
        assert "scheduler_job_runs_total" in body
    finally:
        stop_metrics_server(server)
