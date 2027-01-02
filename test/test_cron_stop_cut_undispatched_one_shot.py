"""A ``delete_after_run`` job that ``stop()`` cuts before its payload started stays scheduled.

``CronService.stop()`` cancels a run that is still publishing its in-flight marker,
before ``_execute`` ran (``claim.outcome_reset`` stays False). ``close_run`` files that
run as ``cancelled`` with ``interruption_note(dispatched=False)`` and, for a
``delete_after_run`` job, marks the run's own record ``run_never_started``: the run ran
nothing, so ``one_shot_consume_owed`` keeps the job instead of consuming it, and the
next gateway runs it. The mark is the record's alone: the shared job keeps its own
flag, so a later run of the job reads nothing from this one. A one-shot that keeps its
row ends as it did, its park included. A STARTED one-shot the stop cuts is consumed,
pinned by ``test_a_stopped_one_shot_is_consumed_or_left_due``
(``test_cron_stop_interrupt_notice.py``).
"""

from __future__ import annotations

import asyncio
import json
import threading

import pytest
from test_cron_oneshot_cut_at_shutdown import _next_start
from test_cron_waiting_run_withdrawn import _waiting_run

from kiro_crew import cron_inflight
from kiro_crew.cron import CronJob, CronService
from kiro_crew.cron_service.execution import interruption_note
from kiro_crew.cron_service.store_location import store_path
from kiro_crew.testing.wait import (
    FALLBACK_TIMEOUT_SECS,
    async_wait_until,
    await_until,
    finished,
)

pytestmark = pytest.mark.usefixtures("ample_host_free_memory")

_SLOT = 1_700_000_000.0


def _hold_running_marker_write(monkeypatch, loop):
    """Hold the running-phase marker write the run awaits before ``_execute`` (a slow
    disk at shutdown); the finally's notice rewrite goes through."""
    entered, release, held = asyncio.Event(), threading.Event(), threading.Event()
    real_write = cron_inflight.write_marker

    def held_write(*args, **kwargs):
        if kwargs.get("notice") is None and not held.is_set():
            held.set()
            loop.call_soon_threadsafe(entered.set)
            release.wait(FALLBACK_TIMEOUT_SECS)
        return real_write(*args, **kwargs)

    monkeypatch.setattr(cron_inflight, "write_marker", held_write)
    return entered, release


async def _stop_in_the_marker_write(svc: CronService, job_id: str, monkeypatch):
    """A manual Run of ``job_id`` is cut by ``stop()`` while its marker write is in
    flight; returns the run's claim once ``stop()`` has finished."""
    entered, release = _hold_running_marker_write(monkeypatch, asyncio.get_running_loop())
    assert svc.trigger_run(job_id)
    claim = svc._claims[job_id]
    try:
        await await_until(entered, what="the run's marker write")
        assert not claim.outcome_reset, "the run reached _execute before stop()"
        stop_task = asyncio.ensure_future(svc.stop())
        # stop() cancelled the run at its marker-write await: its finally has begun.
        await async_wait_until(
            lambda: claim.settling, describe=lambda: f"settling={claim.settling}"
        )
    finally:
        release.set()
    await finished(stop_task, what="stop()")
    return claim


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("schedule", "delete_after_run"),
    [
        ({"at_ts": _SLOT}, True),
        ({"at_ts": _SLOT}, False),
        ({"every_secs": 3600.0}, True),
    ],
    ids=["delete_after_run", "keeps-row", "every-delete_after_run"],
)
async def test_a_stop_in_the_marker_write_keeps_a_job_whose_payload_never_ran(
    tmp_path, monkeypatch, schedule: dict, delete_after_run: bool
) -> None:
    """The run ran nothing, so the job is still stored, enabled and not paused, its row
    and notice say the service stopped before the run started, and the next start runs
    it. An ``every`` job carrying ``delete_after_run`` (a shape only the service API
    makes) is kept the same way."""
    ran: list[str] = []
    notices: list[tuple[str, str]] = []

    async def on_job(job: CronJob) -> str | None:
        ran.append(job.id)
        return None

    async def notice(job: CronJob, detail: str) -> None:
        notices.append((job.id, detail))

    svc = CronService(base_dir=tmp_path, on_job=on_job)
    svc.set_interrupt_alert(notice)
    job = await svc.add_job_async(
        "release-step", "run the release step", delete_after_run=delete_after_run, **schedule
    )

    claim = await _stop_in_the_marker_write(svc, job.id, monkeypatch)

    assert ran == [], "the payload ran"
    rows, _total = await svc._history.get_job_history(job.id)
    assert [(r["status"], r["error"]) for r in rows] == [
        ("cancelled", interruption_note(dispatched=False))
    ]
    assert notices == [(job.id, interruption_note(dispatched=False))]
    stored = CronService(base_dir=tmp_path).get_job(job.id)
    assert stored is not None, "a job whose payload never ran was consumed"
    assert (stored.enabled, stored.user_paused, stored.auto_paused) == (True, False, False)
    # The mark is the record's: the job the run executed on, and the listed job, keep
    # their own flag, so a later run of this job starts from a clean one.
    assert claim.job is not None and claim.job.run_never_started is False
    listed = svc.get_job(job.id)
    assert listed is not None and listed.run_never_started is False
    # An ``at`` job is due with its time passed, so the next gateway's first due scan
    # runs it; an ``every`` job waits for its interval, as every stopped run of one does.
    ran_next, _notices, next_svc = await _next_start(tmp_path)
    try:
        assert ran_next == ([job.id] if "at_ts" in schedule else [])
    finally:
        await finished(next_svc.stop(), what="the next start's stop()")
    if "at_ts" not in schedule:
        kept = CronService(base_dir=tmp_path).get_job(job.id)
        assert kept is not None and kept.enabled


def _store_auto_paused_by_the_loop_stall_breaker(tmp_path, job_id: str) -> None:
    """The row a plain one-shot has after the loop-stall breaker paused it
    (``_pause_for_loop_stall``): disabled and ``auto_paused`` with ``user_paused``
    False, the one disabled state a one-shot reaches without a user's pause."""
    path = store_path(tmp_path)
    doc = json.loads(path.read_text(encoding="utf-8"))
    for rec in doc["jobs"]:
        if rec["id"] == job_id:
            rec["enabled"] = False
            rec["auto_paused"] = True
            rec["last_status"] = "error"
            rec["last_run_ts"] = _SLOT
            rec["last_error"] = "Paused: the gateway was terminated by the loop-stall watchdog"
    path.write_text(json.dumps(doc, indent=2), encoding="utf-8")


@pytest.mark.asyncio
async def test_a_kept_one_shot_cut_in_the_marker_write_still_lands_its_park(
    tmp_path, monkeypatch
) -> None:
    """Control for the shape the mark must not change: a plain ``at`` job left
    ``auto_paused`` with ``user_paused`` False by the loop-stall breaker, whose manual
    Run a stop cuts in the marker write. Its record says disabled, so the merge lands
    the park (``user_paused``), as it does without this change; the mark reaches no
    reader of a one-shot that keeps its row."""

    async def on_job(job: CronJob) -> str | None:
        raise AssertionError("the payload ran")

    svc0 = CronService(base_dir=tmp_path, on_job=on_job)
    job = await svc0.add_job_async("release-step", "run the release step", at_ts=_SLOT)
    _store_auto_paused_by_the_loop_stall_breaker(tmp_path, job.id)
    svc = CronService(base_dir=tmp_path, on_job=on_job)

    claim = await _stop_in_the_marker_write(svc, job.id, monkeypatch)

    stored = CronService(base_dir=tmp_path).get_job(job.id)
    assert stored is not None
    assert (stored.enabled, stored.user_paused) == (False, True)
    assert claim.job is not None and claim.job.run_never_started is False


@pytest.mark.asyncio
async def test_a_run_withdrawn_in_its_jitter_wait_leaves_no_mark_on_the_job(
    tmp_path, monkeypatch
) -> None:
    """Control for the shared job: a recurring job paused during its jitter wait runs
    nothing and is filed through the same ``close_run`` branch, and the job object it
    ran on keeps ``run_never_started`` False, so the next run of that job is judged on
    its own (a reap of it still counts, as on main)."""
    run = await _waiting_run(tmp_path, monkeypatch)
    claim = run.svc._claims[run.job.id]
    try:
        assert await run.svc.enable_job_async(run.job.id, enabled=False) is True
        await run.end_wait()
        assert run.ran == []
        assert claim.job is not None and claim.job.run_never_started is False
        listed = run.svc.get_job(run.job.id)
        assert listed is not None and listed.run_never_started is False
    finally:
        await finished(run.svc.stop(), what="stop()")
