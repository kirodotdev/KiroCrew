"""A timer tick does not start a job another process changed during its admission await.

``_on_timer`` scans the due jobs, then awaits the memory admission check in a worker
thread. ``kirocrew cron remove``, ``pause`` and ``update`` write the store from the
CLI's own ``CronService``; a write that lands in that await must stop the tick from
starting the job as it was. The patched admission check makes the CLI's
change itself, in the tick's own worker thread, so the write always lands inside the
await, with no sleep or event.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from kiro_crew.cron import CronJob, CronService
from kiro_crew.testing.wait import default_timeout

_ADMITTED = SimpleNamespace(admitted=True, reason="")


def _remove(cli: CronService, job_id: str) -> None:
    cli.remove_job(job_id, actor="cli", source="cli")


def _pause(cli: CronService, job_id: str) -> None:
    cli.enable_job(job_id, enabled=False)


def _reschedule(cli: CronService, job_id: str) -> None:
    cli.update_job(job_id, every_secs=3600, message="v2")


def _new_message(cli: CronService, job_id: str) -> None:
    cli.update_job(job_id, message="v2")


def _no_change(cli: CronService, job_id: str) -> None:
    return None


async def _gateway(tmp_path: Path, runs: list[tuple[str, str]]) -> tuple[CronService, str]:
    """A gateway service with one job due now, whose timer only the test ticks."""

    async def on_job(job: CronJob) -> None:
        runs.append((job.id, job.message))

    svc = CronService(base_dir=tmp_path, on_job=on_job)
    svc._sessions = None
    svc._arm_timer = lambda: None  # type: ignore[method-assign]
    job = await svc.add_job_async("report job", "report", every_secs=60)

    def _backdate() -> None:
        # In memory and on disk, so the tick's store reads keep it due.
        with svc._file_lock():
            svc._sync()
            live = next(j for j in svc._jobs if j.id == job.id)
            live.last_run_ts = time.time() - 120
            live.strict_schedule = True  # no jitter wait before the run
            svc._save()

    await asyncio.to_thread(_backdate)
    return svc, job.id


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("change", "expect_message"),
    [
        (_remove, None),
        (_pause, None),
        (_reschedule, None),
        (_new_message, "v2"),
        (_no_change, "report"),
    ],
    ids=["remove", "pause", "reschedule", "new-message", "no-change"],
)
async def test_a_change_during_the_admission_await_stops_the_tick(
    tmp_path: Path, change: Callable[[CronService, str], None], expect_message: str | None
) -> None:
    runs: list[tuple[str, str]] = []
    svc, job_id = await _gateway(tmp_path, runs)

    def admission_check() -> SimpleNamespace:
        # A worker thread, as the CLI's own process would be.
        change(CronService(base_dir=tmp_path), job_id)
        return _ADMITTED

    try:
        with patch("kiro_crew.cron.admission_check", admission_check):
            await svc._on_timer()
        if expect_message is None:
            assert job_id not in svc._claims, f"the tick started the job after a {change.__name__}"
            assert runs == []
            return
        claim = svc._claims.get(job_id)
        assert claim is not None and claim.task is not None, "premise: an unchanged due job runs"
        await asyncio.wait_for(
            asyncio.gather(claim.task, return_exceptions=True), default_timeout()
        )
        assert runs == [(job_id, expect_message)]
    finally:
        for claim in list(svc._claims.values()):
            task = getattr(claim, "task", None)
            if task is not None and not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task


@pytest.mark.asyncio
async def test_a_store_that_cannot_be_read_again_keeps_the_cached_jobs(tmp_path: Path) -> None:
    runs: list[tuple[str, str]] = []
    svc, job_id = await _gateway(tmp_path, runs)

    def _unreadable(include_disabled: bool, strict: bool = False) -> list[CronJob]:
        raise OSError("lock file cannot be opened")

    def admission_check() -> SimpleNamespace:
        # The scan already read the store; from here on every read fails.
        svc._synced_snapshot = _unreadable  # type: ignore[method-assign]
        return _ADMITTED

    try:
        with patch("kiro_crew.cron.admission_check", admission_check):
            await svc._on_timer()
        claim = svc._claims.get(job_id)
        assert claim is not None and claim.task is not None, "the tick dropped the due job"
        await asyncio.wait_for(
            asyncio.gather(claim.task, return_exceptions=True), default_timeout()
        )
        assert runs == [(job_id, "report")]
    finally:
        for claim in list(svc._claims.values()):
            task = getattr(claim, "task", None)
            if task is not None and not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
