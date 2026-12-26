"""No cron run is claimed while the restart gate's committed hold stands.

The desktop app stops an idle older gateway with no dialog only when the commit
answer of ``POST /api/restart/when-idle`` counts ``cron_claims: 0``. A run claimed
after that answer and before the stop would be cut by ``CronService.stop()``, so
the hold the commit takes also holds back every new claim: the timer claims
nothing, a manual run is refused, and a job that falls due stays due. It is
claimed when the hold is released or expires, or by the next gateway.

Synthetic data only; no network; virtual clock for the jobs.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import kiro_crew.cron as cron_mod
from kiro_crew import quiescence, restart_admission
from kiro_crew.cron import CronJob, CronService
from kiro_crew.cron_service import fields as fields_mod
from kiro_crew.cron_service.schedule import _TIMER_POLL_SECS
from kiro_crew.dashboard import cron_deny_allow
from kiro_crew.dashboard.handlers import cron_runs, job_deny_rules, restart_gate
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import async_wait_until

_ADMITTED = SimpleNamespace(admitted=True, reason="")
_START = datetime(2026, 12, 14, 10, 0, 30, tzinfo=timezone.utc).timestamp()


async def _retire_real_timer(svc: CronService) -> None:
    """Make the test's own ``_on_timer()`` calls the only ticks."""
    svc._arm_timer = lambda: None  # type: ignore[method-assign]
    task, svc._timer_task = svc._timer_task, None
    if task is not None:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def _service(tmp_path: Path, runs: list[str]) -> CronService:
    async def on_job(job: CronJob) -> None:
        runs.append(job.id)

    svc = CronService(base_dir=tmp_path, on_job=on_job)
    await svc.start()
    await _retire_real_timer(svc)
    return svc


async def _tick(svc: CronService) -> None:
    """One timer tick, waiting for every run it claimed to finish."""
    with patch("kiro_crew.cron.admission_check", return_value=_ADMITTED):
        await svc._on_timer()
    for claim in list(svc._claims.values()):
        if claim.task is not None:
            await asyncio.wait_for(claim.task, timeout=30)


def _gate(svc: CronService) -> SimpleNamespace:
    """A dashboard state wired to ``svc`` through the gateway's own seams; the rest are stubs."""
    orch = SimpleNamespace(cron_svc=svc, _cron_fires_in_flight=set(), _cron_runs_holding=set())
    state = SimpleNamespace()
    restart_admission.wire(state, orch)
    census = quiescence.Quiescence()
    state._quiescence_probe = MagicMock(return_value=census)
    state._restart_admission = AsyncMock(
        return_value=restart_admission.RestartAdmission(True, "", census)
    )
    state._restart_release = AsyncMock()
    return state


async def _ask(state: SimpleNamespace, body: object = None) -> dict[str, object]:
    req = MagicMock()
    req.remote = "127.0.0.1"
    req.transport = None
    req.headers = {}
    req.can_read_body = body is not None
    req.json = AsyncMock(return_value=body)
    req.get = {"internal_auth": True}.get
    req.app = {"state": state}
    return json.loads((await restart_gate.api_restart_when_idle(req)).body)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> ManualClock:
    clock = ManualClock(start=_START)
    clock.install(monkeypatch, cron_mod)
    clock.install(monkeypatch, fields_mod)  # the job's created_ts
    return clock


@pytest.mark.asyncio
async def test_a_job_due_after_the_commit_answer_waits_for_the_release(
    tmp_path: Path, clock: ManualClock
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    state = _gate(svc)
    try:
        job = await svc.add_job_async("once", "m", at_ts=_START + 10, strict_schedule=True)
        await _tick(svc)  # not due yet
        answer = await _ask(state, {"commit": True})
        assert (answer["idle"], answer["cron_claims"]) == (True, 0)
        clock.advance(20)
        await _tick(svc)
        assert (runs, svc.is_running(job.id)) == ([], False), "claimed while the hold stands"
        assert (await _ask(state, {"release": True}))["released"] is True
        await _tick(svc)
        assert runs == [job.id]
    finally:
        restart_gate._cancel_commit_hold(state)
        await svc.stop()


@pytest.mark.asyncio
async def test_a_job_due_during_the_hold_runs_once_the_hold_expires(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(restart_gate, "COMMIT_HOLD_SECS", 0.05)  # flake-ok: waited on by state
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    state = _gate(svc)
    try:
        job = await svc.add_job_async("every", "m", every_secs=60, strict_schedule=True)
        await _ask(state, {"commit": True})
        clock.advance(61)
        await _tick(svc)
        assert runs == []
        # The expiry is the gate's own call_later, on the real loop.
        await async_wait_until(lambda: not svc.claims_held(), describe=lambda: "hold expiry")
        await _tick(svc)
        assert runs == [job.id]
    finally:
        restart_gate._cancel_commit_hold(state)
        await svc.stop()


@pytest.mark.asyncio
async def test_a_cron_minute_passed_during_the_hold_is_caught_up_after_it(
    tmp_path: Path, clock: ManualClock
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    state = _gate(svc)
    try:
        job = await svc.add_job_async(
            "minute", "m", cron_expr="1 10 * * *", timezone="UTC", strict_schedule=True
        )
        await _tick(svc)  # 10:00:30, the previous tick
        await _ask(state, {"commit": True})
        clock.advance(45)  # 10:01:15, the job's minute
        await _tick(svc)
        clock.advance(60)  # 10:02:15, past it
        await _tick(svc)
        assert runs == []
        await _ask(state, {"release": True})
        await _tick(svc)
        assert runs == [job.id]
    finally:
        restart_gate._cancel_commit_hold(state)
        await svc.stop()


@pytest.mark.asyncio
async def test_a_hold_taken_during_a_tick_stops_that_tick_from_claiming(
    tmp_path: Path, clock: ManualClock
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    state = _gate(svc)
    try:
        await svc.add_job_async("once", "m", at_ts=_START - 1, strict_schedule=True)

        def admitted_after_a_hold() -> SimpleNamespace:
            # The tick's admission check runs off the loop; the hold lands meanwhile.
            asyncio.run_coroutine_threadsafe(_ask(state, {"commit": True}), loop).result(60)
            return _ADMITTED

        loop = asyncio.get_running_loop()
        with patch("kiro_crew.cron.admission_check", side_effect=admitted_after_a_hold):
            await svc._on_timer()
        assert (runs, dict(svc._claims)) == ([], {})
    finally:
        restart_gate._cancel_commit_hold(state)
        await svc.stop()


@pytest.mark.asyncio
async def test_a_manual_run_during_the_hold_is_refused(tmp_path: Path, clock: ManualClock) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    state = _gate(svc)
    try:
        job = await svc.add_job_async("job", "m", every_secs=3600, strict_schedule=True)
        await _ask(state, {"commit": True})
        assert svc.trigger_run(job.id) is False
        assert await svc.run_job(job.id) is False
        req = MagicMock()
        req.get = {}.get
        req.match_info = {"job_id": job.id}
        req.app = {"state": SimpleNamespace(crons=svc)}
        # No app and no owner mark: the route's caller checks pass through.
        resp = await cron_runs.api_cron_run(req)
        assert resp.status == 409
        assert json.loads(resp.body) == {
            "error": "the gateway is restarting; connect again once it is back",
            "code": "restarting",
        }
        assert (runs, svc.is_running(job.id)) == ([], False)
        # The refusal consumes nothing and marks nothing run.
        stored = await svc.get_job_async(job.id)
        assert stored is not None and stored.enabled
        assert stored.last_run_ts == job.last_run_ts
        await _ask(state, {"release": True})
        assert svc.trigger_run(job.id) is True
    finally:
        restart_gate._cancel_commit_hold(state)
        await svc.stop()


@pytest.mark.asyncio
async def test_a_hold_handed_to_a_restart_claims_nothing_until_the_restart_ends(
    tmp_path: Path, clock: ManualClock
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    state = _gate(svc)
    try:
        job = await svc.add_job_async("every", "m", every_secs=60, strict_schedule=True)
        await _ask(state, {"commit": True})
        clock.advance(61)
        # The in-place restart's task exists and takes the hold over; its cron
        # stop is still ahead of it.
        restart = asyncio.get_running_loop().create_future()
        state._gateway_restart_task = restart
        restart_gate._hand_over_commit_hold(state)
        assert state._restart_commit_hold is None
        await _tick(svc)
        assert (runs, svc.is_running(job.id)) == ([], False), "claimed before the cron stop"
        # A restart that stops short reopens the claims.
        restart.set_result(None)
        await async_wait_until(lambda: not svc.claims_held(), describe=lambda: "restart end")
        await _tick(svc)
        assert runs == [job.id]
    finally:
        restart_gate._cancel_commit_hold(state)
        await svc.stop()


@pytest.mark.asyncio
async def test_allow_once_and_rerun_during_the_hold_says_restarting(
    tmp_path: Path, clock: ManualClock
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    state = _gate(svc)
    try:
        job = await svc.add_job_async("job", "m", every_secs=3600, strict_schedule=True)
        await _ask(state, {"commit": True})
        req = SimpleNamespace(app={"state": SimpleNamespace(crons=svc)})
        with (
            patch.object(job_deny_rules, "_sel"),
            patch.object(cron_deny_allow, "refusal_offered", return_value=True),
            patch.object(cron_deny_allow, "allow_once") as allow_once,
        ):
            work = cron_deny_allow.work_digest(job)
            resp = await job_deny_rules._decide(req, job.id, "once", "rule-a", work)
        assert resp.status == 409
        assert json.loads(resp.body) == {
            "error": "the gateway is restarting; connect again once it is back",
            "code": "restarting",
        }
        allow_once.assert_not_called()
        assert (runs, svc.is_running(job.id)) == ([], False)
    finally:
        restart_gate._cancel_commit_hold(state)
        await svc.stop()


@pytest.mark.asyncio
async def test_the_plain_check_holds_nothing_and_a_held_timer_does_not_spin(
    tmp_path: Path, clock: ManualClock
) -> None:
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    state = _gate(svc)
    try:
        job = await svc.add_job_async("once", "m", at_ts=_START - 1, strict_schedule=True)
        assert "cron_claims" not in await _ask(state)
        assert svc.claims_held() is False
        await _ask(state, {"commit": True})
        assert svc._effective_delay() == _TIMER_POLL_SECS, "an overdue job re-arms at zero"
        await _ask(state, {"release": True})
        await _ask(state)
        await _tick(svc)
        assert runs == [job.id]
    finally:
        restart_gate._cancel_commit_hold(state)
        await svc.stop()


@pytest.mark.asyncio
async def test_a_one_shot_due_during_the_hold_runs_on_the_next_gateway(
    tmp_path: Path, clock: ManualClock
) -> None:
    """The stop comes while the hold stands: the one-shot is still there, still due."""
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    state = _gate(svc)
    job = await svc.add_job_async(
        "once", "m", at_ts=_START + 10, delete_after_run=True, strict_schedule=True
    )
    await _ask(state, {"commit": True})
    clock.advance(20)
    await _tick(svc)
    restart_gate._cancel_commit_hold(state)  # the loop's call_later goes with the process
    await svc.stop()
    assert runs == []

    after = await _service(tmp_path, runs)
    try:
        kept = next(j for j in after._jobs if j.id == job.id)
        assert kept.enabled
        await _tick(after)
        assert runs == [job.id]
    finally:
        await after.stop()
