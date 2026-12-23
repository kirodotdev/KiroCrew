"""The cron callback on the Event Router (``routing.core``): off, shadow and on agree.

The callback is the real one ``_init_cron`` builds (the ``test_cron_host_sign_in_hold``
harness); where the service's own bookkeeping is the point, the real ``CronService``
runs it. Only the fire-time gate's pool and the agent turn are stand-ins.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from cron_gateway_integration_helpers import _make_gw_for_llm, _make_llm_job
from test_cron_host_sign_in_hold import _fire, _gateway_callback
from test_cron_merge_result_busy_store import _ADMITTED, _service, _tick

import kiro_crew.cron as cron_mod
from kiro_crew import routing_core
from kiro_crew.config.service_sections import RoutingConfig
from kiro_crew.cron import CronJob, CronSchedule
from kiro_crew.cron_service import claims as claims_mod
from kiro_crew.cron_service import schedule as schedule_mod
from kiro_crew.cron_service.execution import run_parks_one_shot
from kiro_crew.cron_service.schedule import compute_next_run_ts
from kiro_crew.dashboard import stale_wake
from kiro_crew.event_core import (
    NO_ROUTE,
    OUTCOME_CANCELLED,
    OUTCOME_COMPLETED,
    OUTCOME_UNROUTED,
    EventRouter,
)
from kiro_crew.event_handlers import cron as cron_handlers
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import await_until

MODES = ("off", "shadow", "on")


def _set_mode(monkeypatch: pytest.MonkeyPatch, core: str, fallback: tuple[str, ...] = ()) -> None:
    routing = RoutingConfig(core=core, fallback=list(fallback))
    monkeypatch.setattr(routing_core, "routing_of", lambda _cfg: routing)


def _outcome(job: CronJob) -> tuple:
    return (job.last_status, job.last_error, job.run_never_started, job.run_skipped, job.enabled)


@pytest.mark.asyncio
async def test_a_message_job_ends_the_same_in_every_mode(monkeypatch) -> None:
    seen = {}
    for core in MODES:
        _set_mode(monkeypatch, core)
        gw, job = _make_gw_for_llm(), _make_llm_job()
        result, stream, _ = await _fire(gw, job)
        seen[core] = (result, stream.await_count, _outcome(job))
    assert seen["shadow"] == seen["off"]
    assert seen["on"] == seen["off"]
    assert seen["off"][1] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("trigger", ["scheduled", "manual"])
async def test_on_records_each_stage_of_the_attempt_for_timer_and_run_now(
    monkeypatch, trigger: str
) -> None:
    _set_mode(monkeypatch, "on")
    gw, job = _make_gw_for_llm(), _make_llm_job()
    await _fire(gw, job, trigger=trigger)
    (attempt,) = gw._cron_router.attempts()
    assert (attempt.source, attempt.resource_id, attempt.trigger) == ("cron", job.id, trigger)
    assert attempt.event_id.startswith(f"{job.id}@")
    assert attempt.binding == cron_handlers.BINDING_AUTOMATION
    assert attempt.outcome == OUTCOME_COMPLETED
    assert list(attempt.stages) == ["triggered", "routed", "accepted", "completed"]


@pytest.mark.asyncio
@pytest.mark.parametrize("core", MODES)
async def test_the_stale_wake_job_reaches_its_own_handler(monkeypatch, core: str) -> None:
    _set_mode(monkeypatch, core)
    gw = _make_gw_for_llm()
    job = _make_llm_job(managed_by=stale_wake.MANAGED_KEY)
    fire = AsyncMock(return_value="woke nobody")
    with patch.object(stale_wake, "fire", fire):
        result, stream, _ = await _fire(gw, job)
    assert result == "woke nobody"
    fire.assert_awaited_once()
    stream.assert_not_awaited()
    if core == "on":
        assert gw._cron_router.attempts()[0].binding == cron_handlers.BINDING_STALE_WAKE
    if core == "shadow":
        assert gw._cron_router.shadow_stats.mismatches == 0
        assert gw._cron_router.shadow_stats.resolved == 1


@pytest.mark.asyncio
async def test_a_fallback_sends_cron_back_to_todays_path(monkeypatch) -> None:
    _set_mode(monkeypatch, "on", ("cron",))
    gw, job = _make_gw_for_llm(), _make_llm_job()
    await _fire(gw, job)
    # The part is off, so its router is never built.
    assert gw._cron_router is None


def _router_resolves(monkeypatch, resolve) -> None:
    """The cron router's own resolve answers through *resolve*; the path's own
    registry read (which picks today's binding) is untouched."""
    built = EventRouter.__init__

    class _Registry:
        def __init__(self, registry) -> None:
            self.source = registry.source

        def resolve(self, evt):
            return resolve(evt)

    def init(self, registry, **kw) -> None:
        built(self, registry, **kw)
        self.registry = _Registry(registry)

    monkeypatch.setattr(EventRouter, "__init__", init)


def _raise(evt):
    raise RuntimeError("shadow bug")


@pytest.mark.asyncio
async def test_a_shadow_that_raises_never_reaches_the_run(monkeypatch) -> None:
    _set_mode(monkeypatch, "off")
    base_gw, base_job = _make_gw_for_llm(), _make_llm_job()
    base_result, _, _ = await _fire(base_gw, base_job)

    _set_mode(monkeypatch, "shadow")
    _router_resolves(monkeypatch, _raise)
    gw, job = _make_gw_for_llm(), _make_llm_job()
    result, stream, _ = await _fire(gw, job)
    assert result == base_result
    assert _outcome(job) == _outcome(base_job)
    stream.assert_awaited_once()
    stats = gw._cron_router.shadow_stats
    assert (stats.resolved, stats.errors, stats.mismatches) == (1, 1, 0)
    # The latency counter covers the shadow's own time.
    assert stats.total_ns > 0


@pytest.mark.asyncio
async def test_a_shadow_would_be_refusal_is_counted_and_the_old_path_still_acts(
    monkeypatch,
) -> None:
    _set_mode(monkeypatch, "shadow")
    _router_resolves(monkeypatch, lambda evt: None)
    gw, job = _make_gw_for_llm(), _make_llm_job()
    _, stream, _ = await _fire(gw, job)
    stream.assert_awaited_once()
    assert gw._cron_router.shadow_stats.mismatches == 1


@pytest.mark.asyncio
async def test_a_router_refusal_under_on_keeps_the_run_unstarted(monkeypatch) -> None:
    _set_mode(monkeypatch, "on")
    _router_resolves(monkeypatch, lambda evt: None)
    gw = _make_gw_for_llm()
    job = _make_llm_job(schedule=CronSchedule(kind="at", at_ts=1.0))
    service = cron_mod.CronService(base_dir=None)
    async with _gateway_callback(gw) as (on_job, stream, _):
        service._on_job = on_job
        await service._execute(job)
    stream.assert_not_awaited()
    assert job.run_never_started is True
    assert job.last_error == NO_ROUTE
    assert run_parks_one_shot(job) is False and job.enabled is True
    assert gw._cron_router.attempts()[0].outcome == OUTCOME_UNROUTED


@pytest.mark.asyncio
async def test_on_passes_a_cancellation_through_to_the_run(monkeypatch) -> None:
    _set_mode(monkeypatch, "on")
    gw, job = _make_gw_for_llm(), _make_llm_job()
    started = asyncio.Event()

    async def hang(*_a, **_kw):
        started.set()
        await asyncio.Event().wait()

    async with _gateway_callback(gw) as (on_job, stream, _):
        stream.side_effect = hang
        task = asyncio.create_task(on_job(job))
        await asyncio.wait_for(started.wait(), 30)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert gw._cron_router.attempts()[0].outcome == OUTCOME_CANCELLED


@pytest.mark.asyncio
@pytest.mark.parametrize("core", MODES)
async def test_a_one_shot_that_could_not_start_is_kept(monkeypatch, core: str) -> None:
    _set_mode(monkeypatch, core)
    gw = _make_gw_for_llm()
    gw.sessions.admission_closed = True
    job = _make_llm_job(schedule=CronSchedule(kind="at", at_ts=1.0), notify_only=True)
    service = cron_mod.CronService(base_dir=None)
    async with _gateway_callback(gw) as (on_job, _stream, _):
        service._on_job = on_job
        await service._execute(job)
    assert job.run_never_started is True
    assert run_parks_one_shot(job) is False
    assert job.enabled is True


def _clock(monkeypatch: pytest.MonkeyPatch) -> ManualClock:
    clock = ManualClock()
    for module in (cron_mod, claims_mod, schedule_mod):
        clock.install(monkeypatch, module)
    return clock


@pytest.mark.asyncio
@pytest.mark.parametrize("core", MODES)
async def test_the_interval_anchor_is_the_run_start_in_every_mode(
    tmp_path, monkeypatch, core: str
) -> None:
    """9:00 start, 8-minute run, every 10 minutes: next due 9:10 (main's anchor)."""
    _set_mode(monkeypatch, core)
    clock = _clock(monkeypatch)
    service = await _service(tmp_path, [])
    gw = _make_gw_for_llm()
    try:
        async with _gateway_callback(gw) as (on_job, stream, _):

            async def runs_eight_minutes(*_a, **_kw):
                clock.advance(480)
                return "PONG"

            stream.side_effect = runs_eight_minutes
            service._on_job = on_job
            job = await service.add_job_async("check", "check it", every_secs=600)
            clock.advance(600)
            started = clock.time()
            monkeypatch.setattr(cron_mod, "admission_check", lambda *a, **k: _ADMITTED)
            await _tick(service, job.id)
            ran = service.get_job(job.id)
            assert stream.await_count == 1
    finally:
        await service.stop()
    assert ran is not None
    assert ran.last_run_ts == started
    assert compute_next_run_ts(ran, now=clock.time()) == started + 600


@pytest.mark.asyncio
@pytest.mark.parametrize("core", MODES)
async def test_run_now_and_the_timer_never_start_two_runs(tmp_path, monkeypatch, core: str) -> None:
    _set_mode(monkeypatch, core)
    clock = _clock(monkeypatch)
    service = await _service(tmp_path, [])
    gw = _make_gw_for_llm()
    release = asyncio.Event()
    started = asyncio.Event()

    async def held(*_a, **_kw):
        started.set()
        await release.wait()
        return "PONG"

    try:
        async with _gateway_callback(gw, trigger="manual") as (on_job, stream, _):
            stream.side_effect = held
            service._on_job = on_job
            job = await service.add_job_async("check", "check it", every_secs=600)
            monkeypatch.setattr(cron_mod, "admission_check", lambda *a, **k: _ADMITTED)
            manual = asyncio.create_task(service.run_job(job.id))
            await asyncio.wait_for(started.wait(), 30)
            clock.advance(600)  # the timer is due while Run Now still runs
            await service._on_timer()
            assert stream.await_count == 1
            release.set()
            await await_until(manual, what="the manual run")
            claim = service._claims.get(job.id)
            if claim is not None and claim.task is not None:
                await await_until(claim.task, what="the manual run's task")
            assert stream.await_count == 1
    finally:
        await service.stop()


@pytest.mark.asyncio
async def test_run_now_on_the_real_service_goes_through_the_router(
    tmp_path, monkeypatch, caplog
) -> None:
    """Boot wiring plus the service's own Run Now: with the core on, the claimed run is
    dispatched by the router (an attempt with the manual trigger), and the boot logs
    the router's mode and bindings."""
    import logging

    _set_mode(monkeypatch, "on")
    gw = _make_gw_for_llm()
    caplog.set_level(logging.INFO)
    service = await _service(tmp_path, [])
    try:
        async with _gateway_callback(gw, trigger="manual") as (on_job, stream, _):
            service._on_job = on_job
            gw.cron_svc = service
            monkeypatch.setattr(cron_mod, "admission_check", lambda *a, **k: _ADMITTED)
            job = await service.add_job_async("check", "check it", every_secs=600)
            assert await service.run_job(job.id) is True
            claim = service._claims.get(job.id)
            if claim is not None and claim.task is not None:
                await await_until(claim.task, what="the manual run")
            assert stream.await_count == 1
    finally:
        await service.stop()
    records = [r.getMessage() for r in caplog.records]
    (attempt,) = gw._cron_router.attempts()
    assert (attempt.resource_id, attempt.trigger, attempt.binding) == (
        job.id,
        "manual",
        "automation",
    )
    assert attempt.outcome == OUTCOME_COMPLETED
    assert any(
        m.startswith("routing.core=on: cron router bound 4 handlers") for m in records
    ), records
    assert any(m.startswith("cron router: manual") and "-> completed" in m for m in records)


def test_a_run_is_named_by_its_claim_so_a_retry_keeps_its_id() -> None:
    job = _make_llm_job()
    first = cron_handlers.cron_event(job, "scheduled", 1_800_000_000.25)
    retry = cron_handlers.cron_event(job, "scheduled", 1_800_000_000.25)
    later = cron_handlers.cron_event(job, "scheduled", 1_800_000_600.25)
    assert first.id == retry.id != later.id
    assert first.resource_id == later.resource_id == job.id
    assert first.occurred_at == 1_800_000_000.25


@pytest.mark.asyncio
async def test_the_gateway_names_a_run_by_its_claim_stamp(monkeypatch) -> None:
    from unittest.mock import MagicMock

    from kiro_crew.event_core import occurrence_id

    _set_mode(monkeypatch, "on")
    gw, job = _make_gw_for_llm(), _make_llm_job()
    async with _gateway_callback(gw) as (on_job, _stream, _):
        gw.cron_svc.running_since = MagicMock(return_value=1_800_000_000.5)
        await on_job(job)
    (attempt,) = gw._cron_router.attempts()
    assert attempt.event_id == occurrence_id(job.id, 1_800_000_000.5)
    assert attempt.resource_id == job.id
