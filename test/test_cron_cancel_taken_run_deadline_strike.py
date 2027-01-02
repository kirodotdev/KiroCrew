"""A run ``cancel()`` has taken is the user's to end: its deadline must not count it as a strike.

``cancel()`` takes the run's claim and flags it (``claim.cancelled``) before its
kill awaits, and cancels the task only after them (``finish_taken``). The kill
awaits an executor hop (``kill_running_process``) and, for an agent job, the
session reset under a 30 s bound per round (``_REAPER_RESET_TIMEOUT``), so the
run's own deadline (``_wait_awake``) can expire inside that window whenever the
run is outside a provider turn. The deadline arm of ``_execute_with_timeout``
must then leave the run alone: no ``record_failure`` moving
``consecutive_failures`` (and no auto-pause at the limit), no ``_alert_timeout``
(the bell and the tab's ending row), because the user owns the run's end. A
cancelled one-shot is still parked, which is ``cancel()``'s own rule. The control
run reaches its deadline without cancellation and still counts and alerts.
"""

from __future__ import annotations

import asyncio
import threading
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from test_cron_agent_arm_parity import _DeadlineWhen
from test_cron_reaper import _kill_seam, _make_job, _mock_sessions  # noqa: F401
from test_cron_timeout_alert import _hang, _settle, short_deadline  # noqa: F401

from kiro_crew import cron_script
from kiro_crew.cron import CronJob, CronSchedule, CronService, _RunClaim
from kiro_crew.cron_history import CronHistoryStore
from kiro_crew.cron_service.service import run_execution
from kiro_crew.testing.wait import async_wait_until, await_until, default_timeout


@pytest.fixture
def deadline_due(monkeypatch: pytest.MonkeyPatch) -> asyncio.Event:
    """Hold the run's deadline until the test signals it from inside the kill."""
    due = asyncio.Event()
    monkeypatch.setattr(run_execution, "_wait_awake", _DeadlineWhen(due).wait_for)
    return due


def _service(tmp_path) -> tuple[CronService, AsyncMock, MagicMock]:
    """A cron service on a real history store, with the two deadline alerts registered."""
    svc = CronService(base_dir=None, on_job=_hang)
    svc._history = CronHistoryStore(base_dir=tmp_path)
    svc._sessions = _mock_sessions()
    alert = AsyncMock()
    svc.set_timeout_alert(alert)
    ending = MagicMock()  # the tab's "run ended without a result" row
    svc.set_run_ending_alert(ending)
    return svc, alert, ending


def _hold_reset(svc: CronService) -> tuple[asyncio.Event, asyncio.Event]:
    """Make the session reset hold until released: the kill sits inside its reset bound."""
    reset_entered = asyncio.Event()
    release_reset = asyncio.Event()

    async def _slow_reset(*args, **kwargs) -> bool:
        reset_entered.set()
        await release_reset.wait()
        return True

    svc._sessions.reset = _slow_reset
    return reset_entered, release_reset


def _one_strike_short(svc: CronService, job_id: str) -> CronJob:
    """A job one failure below its auto-pause limit, listed on the service."""
    job = _make_job(job_id)
    job.auto_pause_after_failures = 2
    job.consecutive_failures = 1
    svc._jobs = [job]
    return job


async def _start_run(svc: CronService, job: CronJob, trigger: str) -> _RunClaim:
    """Claim the job and run it as the timer does, up to its callback (deadline armed)."""
    entered = asyncio.Event()

    async def _enter_then_hang(running: CronJob) -> None:
        entered.set()
        await _hang(running)

    svc._on_job = _enter_then_hang
    claim = svc._claim_run(job.id, trigger)
    claim.task = asyncio.create_task(svc._run_job_isolated(job, claim))
    await await_until(entered)
    assert claim.deadline_awake is not None and not claim.taken
    return claim


async def _cancel_inside_the_held_reset(
    svc: CronService, job_id: str, claim: _RunClaim, deadline_due: asyncio.Event
) -> bool:
    """``cancel()`` the run; its deadline expires while the kill awaits the held reset."""
    reset_entered, release_reset = _hold_reset(svc)
    cancel = asyncio.create_task(svc.cancel(job_id))
    try:
        await await_until(reset_entered)
        assert claim.taken and claim.cancelled
        deadline_due.set()
        await await_until(claim.task)
    finally:
        release_reset.set()
    return await await_until(cancel)


async def _row_statuses(svc: CronService, job_id: str) -> list[str]:
    rows, _total = await svc._history.get_job_history(job_id, 0, 10)
    return [row["status"] for row in rows]


def _no_strike(job: CronJob, alert: AsyncMock, ending: MagicMock) -> tuple:
    """What a cancelled run must leave: the count, no pause, no bell, no tab row."""
    return job.consecutive_failures, job.auto_paused, alert.await_count, ending.call_count


@pytest.mark.asyncio
async def test_a_cancelled_run_whose_deadline_fires_during_the_kill_is_not_a_strike(
    tmp_path, deadline_due
) -> None:
    svc, alert, ending = _service(tmp_path)
    job = _one_strike_short(svc, "agent1")

    with patch("kiro_crew.sel.sel"), patch.object(svc, "_save"):
        claim = await _start_run(svc, job, "manual")
        assert await _cancel_inside_the_held_reset(svc, job.id, claim, deadline_due) is True
    await _settle(svc)

    # cancel() leaves consecutive_failures untouched (its docstring): the run it
    # took is no strike, pauses nothing, and tells nobody it timed out.
    assert job.last_error is not None and job.last_error.startswith("Cancelled by user")
    assert (job.enabled, *_no_strike(job, alert, ending)) == (True, 1, False, 0, 0)
    assert await _row_statuses(svc, job.id) == ["cancelled"]


@pytest.mark.asyncio
async def test_a_timeout_the_user_did_not_cancel_still_strikes_and_alerts(
    tmp_path, short_deadline  # noqa: F811  (imported fixture used as a parameter)
) -> None:
    svc, alert, ending = _service(tmp_path)
    job = _one_strike_short(svc, "agent2")
    claim = svc._claim_run(job.id, "scheduled")
    claim.task = asyncio.create_task(svc._execute_with_timeout(job, claim))

    with patch("kiro_crew.sel.sel"), patch.object(svc, "_save"):
        await await_until(claim.task)  # the deadline ends the run; nobody cancelled it
    await _settle(svc)

    assert job.last_error is not None and job.last_error.startswith("Timed out after")
    assert (job.enabled, *_no_strike(job, alert, ending)) == (False, 2, True, 1, 1)
    assert ending.call_args.args[1].startswith("Timed out after")


@pytest.mark.asyncio
async def test_a_cancelled_plain_one_shot_is_parked_and_not_struck(tmp_path, deadline_due) -> None:
    # cancel() parks a one-shot it took (enabled False, user_paused True); the
    # deadline firing inside its kill adds no strike, no auto-pause and no alert.
    svc, alert, ending = _service(tmp_path)
    job = _one_strike_short(svc, "oneshot1")
    job.schedule = CronSchedule(kind="at", at_ts=time.time())

    with patch("kiro_crew.sel.sel"), patch.object(svc, "_save"):
        claim = await _start_run(svc, job, "scheduled")
        assert await _cancel_inside_the_held_reset(svc, job.id, claim, deadline_due) is True
    await _settle(svc)

    assert job.last_error is not None and job.last_error.startswith("Cancelled by user")
    assert (job.enabled, job.user_paused, *_no_strike(job, alert, ending)) == (
        False,
        True,
        1,
        False,
        0,
        0,
    )
    assert await _row_statuses(svc, job.id) == ["cancelled"]


@pytest.mark.asyncio
async def test_a_cancelled_delete_after_run_one_shot_is_auto_paused_in_memory_not_struck(
    tmp_path, deadline_due
) -> None:
    # A failed delete_after_run one-shot is auto-paused, not consumed
    # (auto_pause_failed_one_shot): a cancel inside its deadline keeps that park
    # and still adds no strike and no alert. In memory only: on disk the pause
    # races the cancel's write (test_cron_cancel.py), so no stored shape is pinned.
    svc, alert, ending = _service(tmp_path)
    job = _one_strike_short(svc, "oneshot2")
    job.schedule = CronSchedule(kind="at", at_ts=time.time())
    job.delete_after_run = True

    with patch("kiro_crew.sel.sel"), patch.object(svc, "_save"):
        claim = await _start_run(svc, job, "scheduled")
        assert await _cancel_inside_the_held_reset(svc, job.id, claim, deadline_due) is True
    await _settle(svc)

    assert (job.enabled, *_no_strike(job, alert, ending)) == (False, 1, True, 0, 0)


@pytest.mark.asyncio
async def test_a_command_run_cancelled_while_its_kill_hop_blocks_is_not_a_strike(
    tmp_path, deadline_due, monkeypatch
) -> None:
    # A command job's kill is the executor hop of kill_running_process (step 1,
    # no session reset): a hop stuck behind a busy executor is the same window.
    svc, alert, ending = _service(tmp_path)
    entered, release = threading.Event(), threading.Event()

    def _slow_kill(job_id: str) -> bool:
        entered.set()
        release.wait(default_timeout())
        return True

    monkeypatch.setattr(cron_script, "kill_running_process", _slow_kill)
    job = _one_strike_short(svc, "cmd1")
    job.command = "true"

    with patch("kiro_crew.sel.sel"), patch.object(svc, "_save"):
        claim = await _start_run(svc, job, "scheduled")
        cancel = asyncio.create_task(svc.cancel(job.id))
        try:
            await async_wait_until(entered.is_set)
            assert claim.taken and claim.cancelled
            deadline_due.set()
            await await_until(claim.task)
        finally:
            release.set()
        assert await await_until(cancel) is True
    await _settle(svc)

    assert job.last_error is not None and job.last_error.startswith("Cancelled by user")
    assert (job.enabled, *_no_strike(job, alert, ending)) == (True, 1, False, 0, 0)
    assert await _row_statuses(svc, job.id) == ["cancelled"]


@pytest.mark.asyncio
async def test_a_second_cancel_inside_the_kill_window_leaves_one_cancelled_row_and_no_strike(
    tmp_path, deadline_due
) -> None:
    # A double-clicked Cancel: the second cancel() finds the claim taken, answers
    # False and touches nothing; the deadline then expires inside the first's kill.
    svc, alert, ending = _service(tmp_path)
    job = _one_strike_short(svc, "agent3")
    reset_entered, release_reset = _hold_reset(svc)

    with patch("kiro_crew.sel.sel"), patch.object(svc, "_save"):
        claim = await _start_run(svc, job, "scheduled")
        first = asyncio.create_task(svc.cancel(job.id))
        try:
            await await_until(reset_entered)
            assert claim.taken and claim.cancelled
            assert await svc.cancel(job.id) is False
            deadline_due.set()
            await await_until(claim.task)
        finally:
            release_reset.set()
        assert await await_until(first) is True
    await _settle(svc)

    assert job.id not in svc._claims
    assert job.last_error is not None and job.last_error.startswith("Cancelled by user")
    assert (job.enabled, *_no_strike(job, alert, ending)) == (True, 1, False, 0, 0)
    assert await _row_statuses(svc, job.id) == ["cancelled"]
