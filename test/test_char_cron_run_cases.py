"""Characterization: cron run cases the event-routing matrix found unpinned.

Event-routing plan, matrix ``cron.md`` (rows CR-28, CR-44, CR-50, CR-72, CR-148,
CR-155). Each test pins what ``main`` does TODAY so the owner's Phase 3 (the Event
Router inside the cron run claim) can be held to it; a docstring ``Finding:`` names
where today's behaviour differs from the plan or the owner design.

The real ``CronService`` timer pass, manual trigger, run body and result merge run
unmodified. The job callback is a recorder, and where time matters the cron modules
read one ``ManualClock``.
"""

from __future__ import annotations

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from _hot_reload_helpers import prime_live
from test_cron_merge_result_busy_store import _ADMITTED, _service

import kiro_crew.cron as cron_mod
from kiro_crew import usage_limit_pause
from kiro_crew.cron import CronService
from kiro_crew.cron_service import claims as claims_mod
from kiro_crew.cron_service import fields as fields_mod
from kiro_crew.cron_service import model as model_mod
from kiro_crew.cron_service import schedule as schedule_mod
from kiro_crew.cron_service.schedule import compute_next_run_ts, jitter_bound
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import await_until, default_timeout

#: A Unix time at the top of a UTC hour, so an hourly cron slot is easy to name.
_HOUR_START = 1_699_999_200.0
_MANAGED_KEY = "acme:owner/version-check"


def _clock(monkeypatch: pytest.MonkeyPatch, start: float = _HOUR_START) -> ManualClock:
    """One clock for every cron module that stamps or judges a time."""
    clock = ManualClock(start)
    for module in (cron_mod, claims_mod, schedule_mod, fields_mod, model_mod):
        clock.install(monkeypatch, module)
    return clock


async def _manual_run(service: CronService, job_id: str) -> None:
    """Start a Run Now through ``trigger_run`` and wait until its task ends."""
    done = asyncio.Event()
    assert service.trigger_run(job_id, on_done=done.set) is True
    await await_until(done, what=f"the manual run of {job_id}")


async def _tick_all(service: CronService) -> None:
    """One timer pass, then wait for every run it dispatched."""
    await service._on_timer()
    tasks = [c.task for c in service._claims.values() if c.task is not None]
    if tasks:
        await await_until(asyncio.gather(*tasks), what="the runs the tick dispatched")


@pytest.mark.asyncio
async def test_a_manual_run_waits_out_no_jitter(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CR-28: Run Now never waits a jitter, even on a job whose band is 59 minutes.

    ``_run_job_isolated`` draws jitter only for a non-manual trigger
    (``service/run_execution.py:174``), so a jitter the service would draw is never
    slept and the run starts at once.
    """
    runs: list[str] = []
    waits: list[float] = []

    async def _record_wait(jitter: float, **_kw: object) -> None:
        waits.append(jitter)

    monkeypatch.setattr(cron_mod, "_sleep_out_jitter", _record_wait)
    service = await _service(tmp_path, runs)
    # Were it asked, the service would wait two minutes.
    service._compute_jitter = lambda _job: 120.0  # type: ignore[method-assign]
    try:
        job = await service.add_job_async("daily", "m", every_secs=86400)
        assert jitter_bound(job) == 59 * 60
        await _manual_run(service, job.id)
    finally:
        await service.stop()
    assert runs == [job.id]
    assert waits == []


@pytest.mark.asyncio
async def test_run_now_on_a_paused_job_runs_it_and_it_stays_paused(tmp_path) -> None:
    """CR-44: Run Now on a user-paused job runs it once; the job stays paused.

    Finding: the owner design says "A paused job stays paused", which holds, but
    neither ``trigger_run`` (``service/run_registry.py:316``) nor the run route
    (``dashboard/handlers/cron_runs.py:207``) checks ``enabled``, so a paused job
    still runs on a manual request. A router that refuses paused jobs changes this.
    """
    runs: list[str] = []
    service = await _service(tmp_path, runs)
    try:
        job = await service.add_job_async("nightly", "m", every_secs=3600)
        assert await service.enable_job_async(job.id, False) is True
        await _manual_run(service, job.id)
    finally:
        await service.stop()
    assert runs == [job.id]
    stored = CronService(base_dir=tmp_path).get_job(job.id)
    assert stored is not None
    assert (stored.enabled, stored.user_paused, stored.last_status) == (False, True, "ok")


@pytest.mark.asyncio
async def test_run_now_ignores_the_initial_usage_read_hold(tmp_path) -> None:
    runs: list[str] = []
    service = await _service(tmp_path, runs)
    try:
        job = await service.add_job_async("nightly", "m", every_secs=3600)
        prime_live("agent", usage_pause_enabled=True, usage_pause_percent=85)
        usage_limit_pause.begin_initial_read()
        await _manual_run(service, job.id)
    finally:
        usage_limit_pause.finish_initial_read()
        await service.stop()
    assert runs == [job.id]


@pytest.mark.asyncio
async def test_a_manual_run_whose_store_refresh_raises_releases_its_claim(tmp_path) -> None:
    """CR-50: a failed store refresh in a manual run releases the claim, then re-raises.

    ``_run_claimed_manual`` releases the claim it was handed when its off-loop
    refresh raises (``service/run_registry.py:381``), so the job is not left
    reading as running and the next Run Now starts.
    """
    runs: list[str] = []
    service = await _service(tmp_path, runs)
    try:
        job = await service.add_job_async("nightly", "m", every_secs=3600)

        def _unreadable(_include_disabled: bool) -> list:
            raise OSError("simulated: the store could not be read")

        service._synced_snapshot = _unreadable  # type: ignore[method-assign]
        with pytest.raises(OSError, match="could not be read"):
            await service.run_job(job.id)
        assert job.id not in service._claims
        assert service.is_running(job.id) is False
        del service._synced_snapshot  # the class's own refresh again
        await _manual_run(service, job.id)
    finally:
        await service.stop()
    assert runs == [job.id]


@pytest.mark.asyncio
async def test_resuming_an_overdue_every_job_runs_it_once_at_once(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CR-72: a resumed ``every`` job whose interval passed while paused is due at once, once.

    The resume keeps ``last_run_ts`` (``cron.py:1138``), so the next run is "now"
    rather than a fresh interval from the resume; one run fires, and a second pass
    at the same instant fires none.
    """
    clock = _clock(monkeypatch)
    monkeypatch.setattr(cron_mod, "admission_check", lambda *a, **k: _ADMITTED)
    runs: list[str] = []
    service = await _service(tmp_path, runs)
    try:
        job = await service.add_job_async("poll", "m", every_secs=600)
        clock.advance(600)
        await _tick_all(service)
        assert runs == [job.id]
        assert await service.enable_job_async(job.id, False) is True
        clock.advance(3000)  # five intervals pass while it is paused
        await _tick_all(service)
        assert runs == [job.id]
        assert await service.enable_job_async(job.id, True) is True
        resumed = service.get_job(job.id)
        assert resumed is not None
        now = clock.time()
        assert compute_next_run_ts(resumed, now=now) == now
        await _tick_all(service)
        await _tick_all(service)
    finally:
        await service.stop()
    assert runs == [job.id, job.id]


def test_two_installers_racing_on_one_managed_key_persist_one_job(tmp_path) -> None:
    """CR-148: two writers adding under one ``managed_by`` key at once persist one job.

    The key check runs inside the store lock after the in-lock reload
    (``service/job_writes.py:204``), so exactly one add returns and the other is
    refused naming the existing job.
    """
    installers = [CronService(base_dir=tmp_path), CronService(base_dir=tmp_path)]
    start = threading.Barrier(len(installers), timeout=default_timeout())

    def _install(service: CronService) -> object:
        start.wait()
        try:
            return service.add_managed_job(
                _MANAGED_KEY, name="version-check", message="m", every_secs=3600
            )
        except ValueError as exc:
            return exc

    with ThreadPoolExecutor(max_workers=len(installers)) as pool:
        outcomes = list(pool.map(_install, installers))

    refused = [o for o in outcomes if isinstance(o, ValueError)]
    assert len(refused) == 1, outcomes
    assert "already managed by" in str(refused[0])
    stored = CronService(base_dir=tmp_path).list_jobs(include_disabled=True)
    assert [j.managed_by for j in stored] == [_MANAGED_KEY]


@pytest.mark.asyncio
async def test_a_gateway_back_after_hours_runs_overdue_interval_and_one_shot_only(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CR-155: after three hours down, the first pass runs what is owed, not what was missed.

    An overdue ``every`` job runs once and an overdue one-shot runs; an hourly cron
    job does not catch up the three slots it missed, because a process's first tick
    has no previous tick to catch up from (``schedule.py:1142``). It next runs at its
    own next slot.
    """
    clock = _clock(monkeypatch, start=_HOUR_START + 300)  # 22:05 UTC
    monkeypatch.setattr(cron_mod, "admission_check", lambda *a, **k: _ADMITTED)
    before = CronService(base_dir=tmp_path)  # the gateway that went down
    every = await before.add_job_async("poll", "m", every_secs=600)
    once = await before.add_job_async("remind", "m", at_ts=clock.time() + 60)
    hourly = await before.add_job_async("hourly", "m", cron_expr="0 * * * *", strict_schedule=True)

    clock.advance(3 * 3600 + 120)  # back at 01:07 UTC
    runs: list[str] = []
    after = await _service(tmp_path, runs)
    try:
        await _tick_all(after)
        assert sorted(runs) == sorted([every.id, once.id])
        runs.clear()
        clock.advance(53 * 60 + 10)  # 02:00:10 UTC, the cron job's next slot
        await _tick_all(after)
    finally:
        await after.stop()
    assert hourly.id in runs
    assert once.id not in runs
