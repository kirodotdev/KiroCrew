"""A finished delete_after_run one-shot is not run again while its result merge waits.

``_run_job_isolated`` releases a finished run's claim and then waits for the store
lock in ``_merge_job_result``, the step that deletes the one-shot's row. A timer
wake that takes the lock first, or a gateway stop and start, must find the one-shot
already owed its removal, never due again. A one-shot another process made
recurring while it ran owes none, and stays enabled on its new schedule, unless
its script returned Done(): that removal is the script's own, whatever the schedule.

The merge is held at its start on a threading event; the real ``_on_timer``,
``_run_job_isolated``, ``_merge_job_result``, ``stop`` and ``start`` run unmodified.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import kiro_crew.cron as cron_mod
from kiro_crew.cron import CronJob, CronService
from kiro_crew.cron_service.store import CronStoreUnreadable
from kiro_crew.testing.wait import async_wait_until, await_until

_ADMITTED = SimpleNamespace(admitted=True, reason="")

#: A ceiling only: every test releases the held merges itself.
_HOLD_CEILING_SECS = 120


class _Recorder:
    def __init__(self) -> None:
        self.events: list[dict] = []

    def log_api_access(self, **event) -> None:
        self.events.append(event)


@pytest.fixture
def recorder(monkeypatch) -> _Recorder:
    value = _Recorder()
    monkeypatch.setattr(cron_mod, "sel", SimpleNamespace(sel=lambda: value))
    return value


class _HeldMerges:
    """Holds each result merge of *service* at its start until :meth:`release`."""

    def __init__(self, service: CronService) -> None:
        self.entered = 0
        self._go = threading.Event()
        self._count = threading.Lock()
        real_merge = service._merge_job_result

        def merge(terminal: CronJob) -> None:
            with self._count:
                self.entered += 1
            self._go.wait(_HOLD_CEILING_SECS)
            real_merge(terminal)

        service._merge_job_result = merge  # type: ignore[method-assign]

    def release(self) -> None:
        self._go.set()


async def _started(
    tmp_path, runs: list[str], hold: asyncio.Event | None = None, then=None
) -> CronService:
    """A started service whose timer only fires when the test ticks it.

    *then*, when given, is called with the service and the job at the end of each run.
    """

    async def on_job(job: CronJob) -> None:
        runs.append(job.id)
        if hold is not None:
            await hold.wait()
        if then is not None:
            then(service, job)

    service = CronService(base_dir=tmp_path, on_job=on_job)
    await service.start()
    service._arm_timer = lambda: None  # type: ignore[method-assign]
    task, service._timer_task = service._timer_task, None
    if task is not None:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await await_until(task, what="the cancelled timer task retiring")
    return service


async def _wake(service: CronService, job_id: str, held: _HeldMerges, runs: list) -> None:
    """One timer wake; a run it starts is followed until its merge is held."""
    await service._on_timer()
    claim = service._claims.get(job_id)
    if claim is not None and claim.task is not None:
        runs.append(claim.task)
        await async_wait_until(
            lambda: held.entered >= len(runs),
            describe=lambda: f"{held.entered} of {len(runs)} merges held",
        )


def _one_shot_removals(recorder: _Recorder) -> list[dict]:
    return [e for e in recorder.events if e.get("outcome") == "one_shot_completed"]


@pytest.mark.asyncio
async def test_wakes_while_the_merge_waits_do_not_run_the_one_shot_again(tmp_path, recorder):
    payloads: list[str] = []
    service = await _started(tmp_path, payloads)
    job = await service.add_job_async(
        "remind-once", "msg", at_ts=time.time() - 1, delete_after_run=True
    )
    held = _HeldMerges(service)
    runs: list[asyncio.Task] = []
    try:
        with patch("kiro_crew.cron.admission_check", return_value=_ADMITTED):
            # The first wake after a sleep fires the overdue one-shot; its merge waits.
            await _wake(service, job.id, held, runs)
            assert service._claims.get(job.id) is None, "precondition: the claim is released"
            for _ in range(2):  # two more wakes take the store lock before the merge
                await _wake(service, job.id, held, runs)
            held.release()
            for run in runs:
                await await_until(run, what="a run's held merge")
    finally:
        held.release()
        await service.stop()

    assert payloads == [job.id], f"the one-shot ran {len(payloads)} times"
    assert CronService(base_dir=tmp_path).get_job(job.id) is None, "consumed one-shot left on disk"
    assert len(_one_shot_removals(recorder)) == 1


@pytest.mark.asyncio
async def test_a_restart_while_the_merge_waits_does_not_run_the_one_shot_again(tmp_path):
    payloads: list[str] = []
    first = await _started(tmp_path, payloads)
    job = await first.add_job_async(
        "remind-once", "msg", at_ts=time.time() - 1, delete_after_run=True
    )
    held = _HeldMerges(first)
    runs: list[asyncio.Task] = []
    try:
        with patch("kiro_crew.cron.admission_check", return_value=_ADMITTED):
            await _wake(first, job.id, held, runs)
            await first.stop()  # the gateway stops before the held merge lands
            second = await _started(tmp_path, payloads)  # the next gateway start
            try:
                await second._on_timer()
                claim = second._claims.get(job.id)
                if claim is not None and claim.task is not None:
                    await await_until(claim.task, what="the run the restarted gateway started")
            finally:
                await second.stop()
            held.release()
            for run in runs:
                await await_until(run, what="the first run's held merge")
    finally:
        held.release()

    assert payloads == [job.id], f"the one-shot ran {len(payloads)} times across one restart"
    assert CronService(base_dir=tmp_path).get_job(job.id) is None, "consumed one-shot left on disk"


@pytest.mark.asyncio
async def test_a_one_shot_made_recurring_while_it_runs_stays_scheduled(tmp_path):
    payloads: list[str] = []
    hold = asyncio.Event()
    service = await _started(tmp_path, payloads, hold)
    job = await service.add_job_async(
        "remind-once", "msg", at_ts=time.time() - 1, delete_after_run=True
    )
    try:
        with patch("kiro_crew.cron.admission_check", return_value=_ADMITTED):
            await service._on_timer()
            run = service._claims[job.id].task
            await async_wait_until(lambda: payloads, describe=lambda: "the one-shot never ran")
            # Another process's edit while the run goes, read back by a tick: the
            # listed row is recurring, the run's own record is still the one-shot.
            assert CronService(base_dir=tmp_path).update_job(job.id, every_secs=3600)
            await asyncio.to_thread(service._tick_scan_locked)
            assert service.get_job(job.id).schedule.kind == "every", "precondition: reloaded"
            hold.set()
            await await_until(run, what="the edited job's run and its merge")
            listed = service.get_job(job.id)
            assert listed is not None and listed.enabled, "the recurring job was switched off"
            assert job.id not in service._pending_removals
    finally:
        hold.set()
        await service.stop()

    stored = CronService(base_dir=tmp_path).get_job(job.id)
    assert stored is not None and (stored.schedule.kind, stored.enabled) == ("every", True)


@pytest.mark.asyncio
async def test_a_queued_done_removal_still_removes_a_job_made_recurring(tmp_path):
    payloads: list[str] = []

    def done_on_a_busy_store(service: CronService, job: CronJob) -> None:
        # The script returned Done() and the store was busy, so the gateway queued
        # the removal (cron_exec); then another process made the job recurring.
        service.defer_removal(job.id)
        assert CronService(base_dir=tmp_path).update_job(job.id, every_secs=3600)

    service = await _started(tmp_path, payloads, then=done_on_a_busy_store)
    job = await service.add_job_async(
        "remind-once", "msg", at_ts=time.time() - 1, delete_after_run=True
    )
    try:
        with patch("kiro_crew.cron.admission_check", return_value=_ADMITTED):
            await service._on_timer()
            await await_until(service._claims[job.id].task, what="the run and its merge")
            await asyncio.to_thread(service._tick_scan_locked)  # the drain
    finally:
        await service.stop()

    assert payloads == [job.id]
    assert CronService(base_dir=tmp_path).get_job(job.id) is None, "the script's Done() was dropped"


@pytest.mark.parametrize("arm", ["grant-epoch-bump", "save"])
@pytest.mark.asyncio
async def test_a_done_removal_holds_over_a_consume_that_lands_while_a_drain_runs(tmp_path, arm):
    service = await _started(tmp_path, [])
    job = await service.add_job_async(
        "remind-later", "msg", at_ts=time.time() + 3600, delete_after_run=True
    )
    service.defer_removal(job.id)  # a script's Done() on a busy store
    assert CronService(base_dir=tmp_path).update_job(job.id, every_secs=3600)
    # The run's consume lands after the drain claimed the queue, and the drain's
    # removal then fails, so it puts the id back for the next tick.
    target = "_bump_grant_epochs_for" if arm == "grant-epoch-bump" else "_save"
    real = getattr(service, target)
    failed: list[None] = []

    def consume_then_fail(*args):
        if failed:
            return real(*args)
        failed.append(None)
        service.defer_removal(job.id, copy.copy(job))
        raise (
            OSError("epoch store busy")
            if arm == "grant-epoch-bump"
            else CronStoreUnreadable("busy")
        )

    try:
        with patch.object(service, target, side_effect=consume_then_fail):
            await asyncio.to_thread(service._tick_scan_locked)
            assert failed, "precondition: the drain reached its removal"
            await asyncio.to_thread(service._tick_scan_locked)  # the next tick's drain
    finally:
        await service.stop()

    assert CronService(base_dir=tmp_path).get_job(job.id) is None, "the Done() removal was dropped"


@pytest.mark.parametrize(
    "order",
    [("done", "consume"), ("consume", "done")],
    ids=["done-then-consume", "consume-then-done"],
)
@pytest.mark.asyncio
async def test_a_done_removal_outranks_a_consume_queued_before_or_after_it(tmp_path, order):
    service = await _started(tmp_path, [])
    job = await service.add_job_async(
        "remind-later", "msg", at_ts=time.time() + 3600, delete_after_run=True
    )
    try:
        for kind in order:
            if kind == "done":
                service.defer_removal(job.id)  # a script's Done() on a busy store
            else:
                service.defer_removal(job.id, copy.copy(job))  # its run's consume
        assert CronService(base_dir=tmp_path).update_job(job.id, every_secs=3600)
        await asyncio.to_thread(service._tick_scan_locked)
    finally:
        await service.stop()

    assert CronService(base_dir=tmp_path).get_job(job.id) is None, "the Done() removal was dropped"
