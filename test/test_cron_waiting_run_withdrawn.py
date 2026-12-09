"""A run waiting out its jitter starts nothing once its job is paused or removed.

A recurring job that is not on a strict schedule is claimed at its scheduled
minute and then waits a random jitter, up to 59 minutes for a daily job, before
it executes (the Schedule page shows it as Waiting). Pausing or removing the job
during that wait is the user saying "do not run this", so when the wait ends the
run looks the job up again and runs nothing if it is gone or paused:

* a paused job's run is filed as ``cancelled`` with a row that says why, the job
  keeps the outcome of its last completed run, and nobody is alerted;
* a removed job's run files nothing, since its history went with the job;
* a job resumed before the wait ends runs as scheduled.

The service, the store and the timer tick are real. Time is a ``ManualClock``
installed on ``kiro_crew.cron``, and the wait itself is the ``_sleep_out_jitter``
seam held open on an event: no test here sleeps out a delay.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import cron as cron_module
from kiro_crew.cron import CronService
from kiro_crew.cron_service.service.run_execution import WITHDRAWN_PAUSED_NOTE
from kiro_crew.cron_service.store_location import store_path
from kiro_crew.testing.clock import ManualClock

_NINE = datetime(2026, 12, 1, 9, 0, 0, tzinfo=timezone.utc).timestamp()
_JITTER = 1500.0
#: Bounds each await the test itself must unblock, well under the suite's
#: 120 s timeout, so a missed handoff fails at its own line.
_HANDOFF_SECS = 30


def _stored_jobs(base_dir: Path) -> list[dict[str, Any]]:
    return json.loads(store_path(base_dir).read_text(encoding="utf-8"))["jobs"]


async def _waiting_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """A daily job whose 09:00 run is claimed and held in its jitter wait."""
    ran: list[str] = []
    alerts: list[Any] = []

    async def on_job(job: Any) -> str:
        ran.append(job.id)
        return "report posted"

    svc = await CronService.create(base_dir=tmp_path, on_job=on_job)
    monkeypatch.setattr(svc, "_alert_interrupt", lambda *a: alerts.append(a))
    job = await svc.add_job_async(
        name="daily report", message="post the report", cron_expr="0 9 * * *", timezone="UTC"
    )
    clock = ManualClock(start=_NINE)
    clock.install(monkeypatch, cron_module)
    waiting, gate = asyncio.Event(), asyncio.Event()

    async def wait_out(_seconds: float) -> None:
        waiting.set()
        await asyncio.wait_for(gate.wait(), _HANDOFF_SECS)

    monkeypatch.setattr(cron_module, "_sleep_out_jitter", wait_out)
    monkeypatch.setattr(svc, "_compute_jitter", lambda _job: _JITTER)

    await svc._on_timer()  # the 09:00 tick claims the job
    claim = svc._claims[job.id]
    await asyncio.wait_for(waiting.wait(), _HANDOFF_SECS)
    assert svc.run_waiting_until(job.id) is not None and ran == []
    clock.advance(300)  # 09:05, inside the wait

    async def end_wait() -> None:
        clock.advance(_JITTER - 300)
        gate.set()
        await asyncio.wait_for(claim.task, _HANDOFF_SECS)

    return SimpleNamespace(
        svc=svc, job=job, ran=ran, alerts=alerts, end_wait=end_wait, base_dir=tmp_path
    )


@pytest.mark.asyncio
async def test_a_job_paused_during_the_wait_is_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = await _waiting_run(tmp_path, monkeypatch)
    assert await run.svc.enable_job_async(run.job.id, enabled=False) is True

    await run.end_wait()

    assert run.ran == []
    assert not run.svc.is_running(run.job.id)
    (stored,) = _stored_jobs(run.base_dir)
    # still paused, and no outcome of a run that never happened
    assert (stored["enabled"], stored["user_paused"], stored.get("last_status")) == (
        False,
        True,
        None,
    )
    rows, total = await run.svc._history.get_job_history(run.job.id)
    assert total == 1
    assert (rows[0]["status"], rows[0]["error"]) == ("cancelled", WITHDRAWN_PAUSED_NOTE)
    # the pause was the user's own act: no "the cron service stopped" notice
    assert run.alerts == []


@pytest.mark.asyncio
async def test_a_job_removed_during_the_wait_is_not_run_and_files_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = await _waiting_run(tmp_path, monkeypatch)
    assert await run.svc.remove_job_async(run.job.id, actor="test", source="test") is True

    await run.end_wait()

    assert run.ran == []
    assert not run.svc.is_running(run.job.id)
    assert _stored_jobs(run.base_dir) == []
    # the removal deleted the job's history; the dropped run must not start a new one
    assert await run.svc._history.get_job_history(run.job.id) == ([], 0)
    assert run.alerts == []


@pytest.mark.asyncio
async def test_a_job_resumed_before_the_wait_ends_still_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = await _waiting_run(tmp_path, monkeypatch)
    assert await run.svc.enable_job_async(run.job.id, enabled=False) is True
    assert await run.svc.enable_job_async(run.job.id, enabled=True) is True

    await run.end_wait()

    assert run.ran == [run.job.id]
    (stored,) = _stored_jobs(run.base_dir)
    assert (stored["enabled"], stored["last_status"]) == (True, "ok")


@pytest.mark.asyncio
async def test_a_pause_written_by_another_process_is_seen_after_a_timer_tick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = await _waiting_run(tmp_path, monkeypatch)
    # `kirocrew cron pause` from a shell: a second service on the same store.
    other = await CronService.create(base_dir=tmp_path, on_job=None)
    assert await other.enable_job_async(run.job.id, enabled=False) is True
    # The gateway's next tick reloads the store; the claimed job is not fired again.
    await run.svc._on_timer()

    await run.end_wait()

    assert run.ran == []
    rows, _total = await run.svc._history.get_job_history(run.job.id)
    assert [row["error"] for row in rows] == [WITHDRAWN_PAUSED_NOTE]


@pytest.mark.asyncio
async def test_a_store_that_fails_to_load_during_the_wait_does_not_drop_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = await _waiting_run(tmp_path, monkeypatch)
    # A hand edit breaks the store; the next tick's reload fails and empties the jobs.
    store_path(run.base_dir).write_text("{not json", encoding="utf-8")
    await run.svc._on_timer()
    assert run.svc._load_failed and run.svc.get_job(run.job.id) is None

    await run.end_wait()

    # The job is unknown, not removed: its run still goes ahead.
    assert run.ran == [run.job.id]
