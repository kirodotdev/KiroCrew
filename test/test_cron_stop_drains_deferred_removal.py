"""A removal a busy store deferred to the next tick is not lost to a stop and restart.

Only the result merge's lock attempt is made busy; the real timer, run, merge, ``stop``
and ``start`` run unmodified.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from kiro_crew.cron import CronJob, CronService, CronStoreBusy
from kiro_crew.testing.wait import await_until

_ADMITTED = SimpleNamespace(admitted=True, reason="")


async def _started(tmp_path, runs: list[str]) -> CronService:
    """A started service whose timer only fires when the test ticks it."""

    async def on_job(job: CronJob) -> None:
        runs.append(job.id)

    service = CronService(base_dir=tmp_path, on_job=on_job)
    await service.start()
    service._arm_timer = lambda: None  # type: ignore[method-assign]
    task, service._timer_task = service._timer_task, None
    if task is not None:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    return service


async def _tick(service: CronService, job_id: str) -> None:
    """One timer tick, then wait for the run it dispatched, if any."""
    await service._on_timer()
    claim = service._claims.get(job_id)
    if claim is not None and claim.task is not None:
        await await_until(claim.task, what="the run the tick dispatched")


def _busy_merges(service: CronService) -> None:
    """The result merge's lock attempt raises CronStoreBusy; every other lock works."""
    real_lock = service._file_lock
    real_merge = service._merge_job_result
    merging = {"on": False}

    def lock(*args, **kwargs):
        if merging["on"]:
            raise CronStoreBusy("simulated: another writer held the store lock")
        return real_lock(*args, **kwargs)

    def merge(terminal: CronJob) -> None:
        merging["on"] = True
        try:
            real_merge(terminal)
        finally:
            merging["on"] = False

    service._file_lock = lock  # type: ignore[method-assign]
    service._merge_job_result = merge  # type: ignore[method-assign]


@pytest.mark.asyncio
async def test_a_deferred_one_shot_consume_survives_a_stop(tmp_path):
    runs: list[str] = []
    with patch("kiro_crew.cron.admission_check", return_value=_ADMITTED):
        first = await _started(tmp_path, runs)
        try:
            job = await first.add_job_async(
                "remind-once", "msg", at_ts=time.time() - 1, delete_after_run=True
            )
            _busy_merges(first)
            await _tick(first, job.id)  # fires; its merge cannot lock the store
            assert job.id in first._pending_removals, "precondition: the consume was deferred"
        finally:
            await first.stop()  # the gateway stops before the next tick drains it

        left = CronService(base_dir=tmp_path).get_job(job.id)
        assert left is None, f"stop() left the consumed one-shot on disk (enabled={left.enabled})"

        second = await _started(tmp_path, runs)  # the next gateway start
        try:
            await _tick(second, job.id)
        finally:
            await second.stop()

    assert runs == [job.id], f"the one-shot ran {len(runs)} times across one restart"


@pytest.mark.asyncio
async def test_a_deferred_done_removal_of_a_recurring_job_survives_a_stop(tmp_path):
    service = await _started(tmp_path, [])
    try:
        job = await service.add_job_async("hourly", "msg", every_secs=3600)
        # What the gateway does with a script's Done() when the store is busy.
        service.defer_removal(job.id)
    finally:
        with patch.object(service, "audit_one_shot_removal") as audit:
            await service.stop()

    audit.assert_called_once_with(job.id, "cron_deferred_drain")
    assert (
        CronService(base_dir=tmp_path).get_job(job.id) is None
    ), "stop() left a job whose script asked to be removed on its schedule"
