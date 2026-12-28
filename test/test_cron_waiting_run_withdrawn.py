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
import threading
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from cron_gate_pool_stub import run_gate_inline
from cron_gateway_integration_helpers import _make_gw

from kiro_crew import cron as cron_module
from kiro_crew.cron import CronService
from kiro_crew.cron_service.service import run_execution
from kiro_crew.cron_service.service.run_execution import WITHDRAWN_PAUSED_NOTE
from kiro_crew.cron_service.store_location import store_path
from kiro_crew.executors import CronQueueTimeout
from kiro_crew.slack import gateway
from kiro_crew.testing.clock import ManualClock

_NINE = datetime(2026, 12, 1, 9, 0, 0, tzinfo=timezone.utc).timestamp()
_JITTER = 1500.0
#: Bounds each await the test itself must unblock, well under the suite's
#: 120 s timeout, so a missed handoff fails at its own line.
_HANDOFF_SECS = 30
#: A one-shot, which its run would consume: a withdrawn one has to stay.
_ONCE = {"at_ts": _NINE, "delete_after_run": True}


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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("when", "trigger", "act", "runs", "filed"),
    [
        (_ONCE, "scheduled", "pause", 0, [("cancelled", WITHDRAWN_PAUSED_NOTE)]),
        ({"every_secs": 300}, "scheduled", "pause", 0, [("cancelled", WITHDRAWN_PAUSED_NOTE)]),
        (_ONCE, "scheduled", "remove", 0, []),
        (_ONCE, "manual", "pause", 1, [("success", "")]),
    ],
)
async def test_a_job_paused_or_removed_before_a_cron_worker_takes_its_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    when: dict[str, Any],
    trigger: str,
    act: str,
    runs: int,
    filed: list[tuple[str, str]],
) -> None:
    svc = await CronService.create(base_dir=tmp_path, on_job=_make_gw()._cron_run_command)
    job = await svc.add_job_async(name="sync", message="", command="sync-it", **when)
    started: list[Any] = []
    vetted: list[Any] = []

    async def gate_then_act(*args: Any, **kwargs: Any) -> Any:
        verdict = await run_gate_inline(*args, **kwargs)
        # `kirocrew cron pause` or `remove` from a shell, once the run only waits for a worker.
        other = await CronService.create(base_dir=tmp_path, on_job=None)
        if act == "pause":
            assert await other.enable_job_async(job.id, enabled=False) is True
        else:
            assert await other.remove_job_async(job.id, actor="test", source="test") is True
        return verdict

    def run_command(*args: Any, **_kwargs: Any) -> dict[str, Any]:
        started.append(args)
        return {"status": "ok", "output": ""}

    monkeypatch.setattr(gateway, "run_in_cron_gate_pool", gate_then_act)
    monkeypatch.setattr(gateway, "vet_job_at_fire_time", vetted.append)
    monkeypatch.setattr(gateway, "run_command_sandboxed", run_command)
    monkeypatch.setattr(gateway, "sel", MagicMock())

    await svc._run_job_isolated(job, svc._runs.claim(job.id, trigger))

    assert len(started) == runs
    # The gate's vet, then the worker's own, which a withdrawn run does not reach.
    assert len(vetted) == 1 + runs
    rows, _total = await svc._history.get_job_history(job.id)
    assert [(row["status"], row["error"]) for row in rows] == filed
    kept = [
        (row["enabled"], row.get("last_status"), row.get("last_run_ts") or None)
        for row in _stored_jobs(tmp_path)
    ]
    # No time of a run either: it would put off the next run of a job that is resumed.
    assert kept == ([(False, None, None)] if (trigger, act) == ("scheduled", "pause") else [])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "act", "alerts", "filed"),
    [
        ("command", "pause", 0, [("cancelled", WITHDRAWN_PAUSED_NOTE)]),
        ("script", "pause", 0, [("cancelled", WITHDRAWN_PAUSED_NOTE)]),
        ("script", "remove", 0, []),
        ("command", "pause, seen too late", 1, [("failure", "queued 900s, never ran")]),
        ("script", "pause, seen too late", 1, [("failure", "queued 900s, never ran")]),
    ],
)
async def test_what_is_told_of_a_run_that_no_cron_worker_took(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    act: str,
    alerts: int,
    filed: list[tuple[str, str]],
) -> None:
    gw = _make_gw()
    alert = AsyncMock()
    monkeypatch.setattr(gw, "_alert_cron_failure", alert)
    on_job = gw._cron_run_script if kind == "script" else gw._cron_run_command
    svc = await CronService.create(base_dir=tmp_path, on_job=on_job)
    job = await svc.add_job_async(name="sync", message="", every_secs=300, **{kind: "sync.py:run"})

    async def act_then_starve(*_args: Any, **_kwargs: Any) -> None:
        # `kirocrew cron pause` or `remove` from a shell, and every worker stays busy.
        other = await CronService.create(base_dir=tmp_path, on_job=None)
        if act == "remove":
            assert await other.remove_job_async(job.id, actor="test", source="test") is True
        else:
            assert await other.enable_job_async(job.id, enabled=False) is True
        raise CronQueueTimeout(900.0)

    claim = svc._runs.claim(job.id, "scheduled")
    told, loop = threading.Event(), asyncio.get_running_loop()
    held, answered = asyncio.Event(), asyncio.Event()
    if act == "pause, seen too late":
        # This run's look has found the pause and is held with its answer until the run is told
        # as starved. The answer then comes before the scheduler files the run.
        look = run_execution._withdraw_at_worker

        def held_look(service: Any, its_job: Any, its_claim: Any) -> Any:
            answer = look(service, its_job, its_claim)
            if its_claim is claim:
                loop.call_soon_threadsafe(held.set)
                told.wait(_HANDOFF_SECS)
                loop.call_soon_threadsafe(answered.set)
            return answer

        async def time_out_once_held(awaitable: Any, _bound: float) -> Any:
            # The gateway's wait for the look runs out when the look is held, not by a clock.
            waited = asyncio.ensure_future(awaitable)
            await asyncio.wait_for(held.wait(), _HANDOFF_SECS)
            waited.cancel()
            raise asyncio.TimeoutError

        async def answer_after_alert(*_args: Any, **_kwargs: Any) -> None:
            told.set()
            await asyncio.wait_for(answered.wait(), _HANDOFF_SECS)

        gateway_asyncio = SimpleNamespace(**{**vars(asyncio), "wait_for": time_out_once_held})
        monkeypatch.setattr(gateway, "asyncio", gateway_asyncio)
        monkeypatch.setattr(run_execution, "_withdraw_at_worker", held_look)
        alert.side_effect = answer_after_alert

    monkeypatch.setattr(gateway, "run_in_cron_gate_pool", run_gate_inline)
    monkeypatch.setattr(gateway, "vet_job_at_fire_time", lambda _job: None)
    monkeypatch.setattr(gateway, "run_in_cron_pool", act_then_starve)
    monkeypatch.setattr(gateway, "sel", MagicMock())

    try:
        await svc._run_job_isolated(job, claim)
    finally:
        told.set()
        if held.is_set():
            await asyncio.wait_for(answered.wait(), _HANDOFF_SECS)

    assert alert.await_count == alerts
    rows, _total = await svc._history.get_job_history(job.id)
    assert [(row["status"], row["error"]) for row in rows] == filed
