"""A held store lock that stops the one-time move reads as a busy store.

On a home whose old top-level ``crons.json`` has not moved yet, the first write moves
it under the store lock. When that lock is held, the writer gets ``CronStoreBusy``, as
for any other contended write, so the handlers that retry a busy store still run: a
finished ``delete_after_run`` one-shot is disabled and its removal deferred, ``stop()``
leaves the held run records unsaved, and a scheduled settlement stays pending. A move
that fails for another reason refuses writers with ``CronStoreMigrationError``, and the
same handlers treat that as a write that did not land.

The move's lock is made to raise what the real spin raises after its timeout (or a
permission error); the service code runs unmodified.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from kiro_crew.cron import CronJob, CronSchedule, CronService, CronStoreBusy
from kiro_crew.cron_service import store_location
from kiro_crew.cron_service.store import _CRONS_FILE
from kiro_crew.cron_service.store_location import LEGACY_CRONS_FILE, writable_store_path
from kiro_crew.testing.wait import await_until

_ADMITTED = SimpleNamespace(admitted=True, reason="")


def _busy() -> Exception:
    return CronStoreBusy("simulated: another writer held the store lock")


def _refused() -> Exception:
    return PermissionError(13, "Permission denied", ".crons.lock")


_FAILURES = pytest.mark.parametrize("failure", [_busy, _refused], ids=["busy", "refused"])


class _HeldMoveLock:
    """While ``on``, the move's store lock raises what *failure* builds."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, failure=_busy) -> None:
        self.on = True
        real = store_location.cron_store_lock

        @contextmanager
        def lock(*args: object, **kwargs: object):
            if self.on:
                raise failure()
            with real(*args, **kwargs):  # type: ignore[arg-type]
                yield

        monkeypatch.setattr(store_location, "cron_store_lock", lock)


def _unmoved_home(base: Path, job: CronJob) -> None:
    """A home whose only store is at the old top-level location, holding *job*."""
    scratch = CronService(base_dir=base / "scratch-writer")
    scratch._jobs = [job]
    scratch._save()
    (base / LEGACY_CRONS_FILE).write_bytes((base / "scratch-writer" / _CRONS_FILE).read_bytes())


def test_a_held_lock_during_the_move_raises_cron_store_busy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _unmoved_home(tmp_path, CronJob(id="j", name="j", message="m"))
    before = (tmp_path / LEGACY_CRONS_FILE).read_bytes()
    _HeldMoveLock(monkeypatch)

    with pytest.raises(CronStoreBusy):
        writable_store_path(tmp_path)
    with pytest.raises(CronStoreBusy):
        CronService(base_dir=tmp_path).add_job(name="late", message="go", every_secs=3600)

    assert (tmp_path / LEGACY_CRONS_FILE).read_bytes() == before
    assert not (tmp_path / _CRONS_FILE).exists()


async def _started(base: Path, runs: list[str]) -> CronService:
    """A started service whose timer only fires when the test ticks it."""

    async def on_job(job: CronJob) -> None:
        runs.append(job.id)

    service = CronService(base_dir=base, on_job=on_job)
    await service.start()
    service._arm_timer = lambda: None  # type: ignore[method-assign]
    task, service._timer_task = service._timer_task, None
    if task is not None:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    return service


async def _tick(service: CronService, job_id: str) -> None:
    await service._on_timer()
    claim = service._claims.get(job_id)
    if claim is not None and claim.task is not None:
        await await_until(claim.task, what="the run the tick dispatched")


@pytest.mark.asyncio
@_FAILURES
async def test_a_finished_one_shot_does_not_fire_again_while_the_move_waits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure
) -> None:
    job = CronJob(
        id="remind-once",
        name="remind-once",
        message="msg",
        schedule=CronSchedule(kind="at", at_ts=time.time() - 1),
        delete_after_run=True,
    )
    _unmoved_home(tmp_path, job)
    held = _HeldMoveLock(monkeypatch, failure)
    runs: list[str] = []
    service = await _started(tmp_path, runs)
    try:
        with patch("kiro_crew.cron.admission_check", return_value=_ADMITTED):
            await _tick(service, job.id)  # fires; its merge cannot move the store
            assert job.id in service._pending_removals
            live = next(j for j in service._jobs if j.id == job.id)
            assert live.enabled is False
            for _ in range(2):
                await _tick(service, job.id)
            held.on = False
            await _tick(service, job.id)  # moves the store, then drains the removal
    finally:
        held.on = False
        await service.stop()

    assert runs == [job.id], f"one-shot ran {len(runs)} times"
    assert (tmp_path / _CRONS_FILE).is_file()
    assert CronService(base_dir=tmp_path).get_job(job.id) is None


@pytest.mark.asyncio
@_FAILURES
async def test_stop_leaves_held_run_records_unsaved_while_the_move_waits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure
) -> None:
    _unmoved_home(tmp_path, CronJob(id="j", name="j", message="m"))
    _HeldMoveLock(monkeypatch, failure)
    service = await _started(tmp_path, [])

    await service.stop()

    await asyncio.to_thread(service._flush_held_run_records)
    assert not (tmp_path / _CRONS_FILE).exists()


@pytest.mark.asyncio
@_FAILURES
async def test_a_scheduled_settlement_stays_pending_while_the_move_waits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure
) -> None:
    job = CronJob(
        id="scheduled-terminal",
        name="minutely",
        message="go",
        schedule=CronSchedule(kind="cron", cron_expr="* * * * *"),
        timezone="UTC",
        last_run_ts=1_767_333_540.0,
    )
    _unmoved_home(tmp_path, job)
    _HeldMoveLock(monkeypatch, failure)
    service = CronService(base_dir=tmp_path)

    reason = await service._merge_terminal_state_with_retry(
        job,
        job.id,
        scheduled=True,
        last_status="error",
        last_error="cancelled",
        last_run_ts=1_767_333_610.0,
        run_generation=1,
    )

    expected = "CronStoreBusy" if failure is _busy else "CronStoreMigrationError"
    assert reason is not None and reason.startswith(expected)
    assert service._held_run_records[job.id].last_error == "cancelled"
