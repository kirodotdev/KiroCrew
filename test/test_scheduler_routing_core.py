"""Routing part ``scheduler``: each service fires at the same times on the shared clock.

Every service runs its real code on a :class:`ManualClock`; the shared
:class:`DeadlineClock` reads the same virtual clocks, and the test runs what is due
with ``fire_due()``. ``off`` is driven through the seam each service waits on
today (``shutdown_event``), so both modes are read on the same virtual timeline.
"""

from __future__ import annotations

import ast
import asyncio
import datetime as dt
import inspect
import textwrap
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from test_cron_merge_result_busy_store import _ADMITTED

import kiro_crew.autonudge as autonudge_mod
import kiro_crew.cron as cron_mod
from kiro_crew import heartbeat as heartbeat_mod
from kiro_crew import routing_core
from kiro_crew.autonudge import _OVERDUE_REARM_SECS, AutoNudgeService, NudgeLoop
from kiro_crew.autonudge_service import firing, mutations, subject_reads, timers
from kiro_crew.config.service_sections import RoutingConfig
from kiro_crew.cron import CronJob, CronService
from kiro_crew.cron_service import claims as claims_mod
from kiro_crew.cron_service import schedule as schedule_mod
from kiro_crew.cron_service.service import wake_timer
from kiro_crew.cron_service.service.wake_timer import CRON_TIMER_ID
from kiro_crew.deadline_clock import DeadlineClock, DueFanout
from kiro_crew.event_core import DeferWhenBusy, SkipWhenBusy
from kiro_crew.heartbeat import HEARTBEAT_TICK_ID, HeartbeatService
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import async_wait_until


def _set_mode(monkeypatch: pytest.MonkeyPatch, core: str) -> None:
    routing = RoutingConfig(core=core)
    monkeypatch.setattr(routing_core, "routing_of", lambda _cfg: routing)


def _shared(manual: ManualClock) -> tuple[DeadlineClock, DueFanout]:
    fanout = DueFanout()
    return DeadlineClock(fanout, monotonic=manual.monotonic, wall=manual.time), fanout


class _VirtualShutdown:
    """``shutdown_event`` for the off path: each wait moves the virtual clock instead."""

    def __init__(self, manual: ManualClock, delay_of, until: float, settle=None) -> None:
        self._manual, self._delay_of, self._until = manual, delay_of, until
        self._settle = settle
        self._set = asyncio.Event()
        #: Set by the test once its setup is done: no virtual time passes before.
        self.go = asyncio.Event()

    def is_set(self) -> bool:
        return self._set.is_set()

    def set(self) -> None:
        self._set.set()

    async def wait(self) -> None:
        await self.go.wait()
        await asyncio.sleep(0)  # let what the last wake started settle first
        if self._settle is not None:
            await self._settle()  # no virtual time passes while a run is under way
        if self._manual.time() >= self._until:
            await self._set.wait()  # parked until the test ends
            return
        self._manual.advance(self._delay_of())
        raise asyncio.TimeoutError


# ── Cron ──

_EVERY = 600
_RUN = 480


async def _cron_timeline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, core: str, manual: ManualClock
):
    """Arm delays, sweep times and run starts of one ``every`` job over 25 minutes."""
    _set_mode(monkeypatch, core)
    monkeypatch.setattr(cron_mod, "admission_check", lambda *a, **k: _ADMITTED)
    clock, fanout = _shared(manual)
    if core == "on":
        clock.start()
    t0 = manual.time()
    starts: list[float] = []

    async def on_job(job: CronJob) -> None:
        starts.append(manual.time() - t0)
        manual.advance(_RUN)
        job.last_status, job.last_error = "ok", ""

    service = CronService(base_dir=tmp_path, on_job=on_job)
    service.attach_deadline_clock(clock, fanout)
    delays: list[float] = []
    real_delay = service._effective_delay

    def recorded_delay() -> float:
        delays.append(real_delay())
        return delays[-1]

    service._effective_delay = recorded_delay  # type: ignore[method-assign]
    sweeps: list[float] = []
    real_on_timer = service._on_timer

    async def recorded_on_timer() -> None:
        sweeps.append(manual.time() - t0)
        await real_on_timer()

    service._on_timer = recorded_on_timer  # type: ignore[method-assign]
    end = t0 + 25 * 60
    virtual = _VirtualShutdown(manual, lambda: delays[-1], end, lambda: _settle_runs(service))
    monkeypatch.setattr(wake_timer, "shutdown_event", virtual)
    await service.start()
    try:
        await service.add_job_async("check", "check it", every_secs=_EVERY)
        virtual.go.set()
        if core == "on":
            while manual.time() < end:
                await _settle_runs(service)
                ((key, left),) = clock.pending()
                assert key == CRON_TIMER_ID
                assert left == delays[-1]  # the delay today's timer would wait
                manual.advance(left)
                assert clock.fire_due() == 1
                await asyncio.wait_for(service._timer_task, 10)
        else:
            await async_wait_until(lambda: manual.time() >= end and not service._on_timer_running)
        await _settle_runs(service)
    finally:
        await service.stop()
        virtual.set()
        await clock.stop()
    return delays, sweeps, starts, clock


async def _settle_runs(service: CronService) -> None:
    tasks = [c.task for c in service._claims.values() if c.task is not None]
    if tasks:
        await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 10)


@pytest.mark.asyncio
async def test_cron_on_wakes_and_runs_at_the_same_times_as_off(tmp_path, monkeypatch) -> None:
    seen = {}
    for core in ("off", "on"):
        # One fresh virtual clock per mode: a job's creation stamp reads the real
        # clock, so both runs must start where the real one is.
        with monkeypatch.context() as mp:
            manual = ManualClock()
            for module in (cron_mod, claims_mod, schedule_mod):
                manual.install(mp, module)
            seen[core] = await _cron_timeline(tmp_path / core, mp, core, manual)
    off, on = seen["off"], seen["on"]
    # The on driver stops one wake past the end, so it may arm once or twice more.
    assert on[0][: len(off[0])] == off[0]
    assert on[1][: len(off[1])] == off[1] and on[2] == off[2]
    delays, _sweeps, starts, _clock = on
    # The run-start anchor: a run that starts at 0 and takes 8 minutes, every 10
    # minutes, runs next at 10 minutes, not 18.
    assert starts == [0.0, _EVERY, 2 * _EVERY]
    assert max(delays) == 30.0  # the poll cap


@pytest.mark.asyncio
async def test_cron_shadow_keeps_its_task_and_only_notes_the_deadline(
    tmp_path, monkeypatch
) -> None:
    _set_mode(monkeypatch, "shadow")
    clock, fanout = _shared(ManualClock())
    service = CronService(base_dir=tmp_path, on_job=lambda job: None)
    service.attach_deadline_clock(clock, fanout)
    await service.start()
    try:
        assert service._timer_task is not None and not service._timer_task.done()
        assert clock.pending() == []
        ((key, left),) = clock.shadow_pending()
        assert key == CRON_TIMER_ID and left == service._effective_delay()
    finally:
        await service.stop()
    assert clock.shadow_pending() == []


# ── Heartbeat ──

_BEAT = 5.0


async def _heartbeat_ticks(monkeypatch: pytest.MonkeyPatch, core: str, tmp_path: Path):
    _set_mode(monkeypatch, core)
    monkeypatch.setattr(heartbeat_mod, "workspace_dir", lambda: tmp_path / "ws")
    manual = ManualClock()
    clock, fanout = _shared(manual)
    if core == "on":
        clock.start()
    t0 = manual.time()
    svc = HeartbeatService(MagicMock(), interval=60)
    svc.attach_deadline_clock(clock, fanout, SkipWhenBusy())
    beats: list[tuple[int, float]] = []

    async def beat() -> None:
        beats.append((svc._tick, manual.time() - t0))
        manual.advance(_BEAT)  # the beat's own awaited work

    monkeypatch.setattr(svc, "_beat", beat)
    end = t0 + 4 * 60
    virtual = _VirtualShutdown(manual, lambda: svc._interval, end)
    monkeypatch.setattr(heartbeat_mod, "shutdown_event", virtual)
    await svc.start()
    virtual.go.set()
    try:
        if core == "on":
            while manual.time() < end:
                ((key, left),) = clock.pending()
                assert key == HEARTBEAT_TICK_ID and left == 60
                manual.advance(left)
                assert clock.fire_due() == 1
                await asyncio.wait_for(svc._task, 10)
        else:
            await async_wait_until(lambda: manual.time() >= end)
    finally:
        svc.stop()
        virtual.set()
        await svc.wait_closed()
        await clock.stop()
    return beats


@pytest.mark.asyncio
async def test_heartbeat_on_ticks_at_the_same_times_as_off(tmp_path, monkeypatch) -> None:
    off = await _heartbeat_ticks(monkeypatch, "off", tmp_path)
    on = await _heartbeat_ticks(monkeypatch, "on", tmp_path)
    assert on == off
    # The interval is counted from the END of the previous beat.
    assert off[:3] == [(1, 60.0), (2, 125.0), (3, 190.0)]


@pytest.mark.asyncio
async def test_heartbeat_on_stop_cancels_the_pending_tick(tmp_path, monkeypatch) -> None:
    _set_mode(monkeypatch, "on")
    monkeypatch.setattr(heartbeat_mod, "workspace_dir", lambda: tmp_path / "ws")
    clock, fanout = _shared(ManualClock())
    clock.start()
    svc = HeartbeatService(MagicMock(), interval=60)
    svc.attach_deadline_clock(clock, fanout)
    try:
        await svc.start()
        assert [key for key, _left in clock.pending()] == [HEARTBEAT_TICK_ID]
        svc.stop()
        await svc.wait_closed()
        assert clock.pending() == []
    finally:
        await clock.stop()


# ── AutoNudge ──

_NINE = dt.datetime(2026, 12, 21, 9, 0, tzinfo=dt.timezone.utc).timestamp()
_SLOT = "chat-1-123"
_INTERVAL = 30 * 60


def _at(hh: int, mm: int, ss: int = 0) -> float:
    return _NINE + (hh - 9) * 3600 + mm * 60 + ss


@pytest.mark.asyncio
async def test_autonudge_on_keeps_the_deadline_through_a_user_turn(tmp_path, monkeypatch) -> None:
    """The defer timeline of ``test_char_autonudge_defer_timeline``, with real sleeps on the clock."""
    _set_mode(monkeypatch, "on")
    monkeypatch.setenv("KIROCREW_AUTONUDGE", "1")
    monkeypatch.setattr(autonudge_mod, "_RECONCILE_INTERVAL_SECS", 10**6)
    manual = ManualClock(start=_NINE)
    for module in (timers, firing, mutations, subject_reads):
        manual.install(monkeypatch, module)
    clock, fanout = _shared(manual)
    clock.start()
    fired_at: list[float] = []

    async def on_fire(_loop: NudgeLoop) -> bool:
        fired_at.append(manual.time())
        return True

    svc = AutoNudgeService(base_dir=tmp_path)
    svc._on_fire = on_fire
    svc.attach_deadline_clock(clock, fanout, DeferWhenBusy(retry_secs=_OVERDUE_REARM_SECS))
    await svc.start()
    try:
        loop = await svc.add(slot_key=_SLOT, message="keep going", idle_secs=_INTERVAL)
        key = subject_reads.nap_schedule_id(loop.id)
        assert loop.next_due_ts == _at(9, 30)
        await async_wait_until(lambda: dict(clock.pending()).get(key) == _INTERVAL)

        manual.advance(_at(9, 25) - manual.time())
        assert clock.fire_due() == 0
        svc.notify_user_input(_SLOT)  # the pending fire is cancelled
        await async_wait_until(lambda: key not in dict(clock.pending()))

        manual.advance(_at(9, 35) - manual.time())
        svc.notify_turn_complete(_SLOT)
        await async_wait_until(lambda: dict(clock.pending()).get(key) == _OVERDUE_REARM_SECS)
        assert loop.next_due_ts == _at(9, 30)  # the deadline is kept

        timer = svc._timers[loop.id]
        manual.advance(_OVERDUE_REARM_SECS)
        clock.fire_due()
        await asyncio.wait_for(timer, 10)
        assert fired_at == [_at(9, 35, 10)]
        assert loop.next_due_ts == 0.0  # a delivered fire clears the deadline

        manual.advance(_at(9, 38) - manual.time())
        svc.notify_turn_complete(_SLOT)
        assert loop.next_due_ts == _at(10, 8)
        await async_wait_until(lambda: dict(clock.pending()).get(key) == _INTERVAL)
    finally:
        svc.stop()
        await clock.stop()


@pytest.mark.asyncio
async def test_autonudge_shadow_sleeps_as_today_and_notes_the_deadline(
    tmp_path, monkeypatch
) -> None:
    _set_mode(monkeypatch, "shadow")
    clock, fanout = _shared(ManualClock())
    svc = MagicMock(deadline_clock=clock, _clock_mode="shadow")
    loop = NudgeLoop(id="L1", slot_key=_SLOT, message="m", idle_secs=60, gate=True)
    napped: list[float] = []

    async def nap(secs: float, due: float = 0.0) -> None:
        napped.append(secs)
        assert [k for k, _left in clock.shadow_pending()] == [subject_reads.nap_schedule_id("L1")]

    monkeypatch.setattr(subject_reads, "_nap", nap)
    await subject_reads.sleep_until_cycle(svc, loop, 60)
    assert napped == [60]
    assert clock.pending() == [] and clock.shadow_pending() == []


# ── Gateway order ──


def _calls_in_order(fn) -> list[str]:
    tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
    names: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            names.append((node.lineno, node.func.attr))
    return [name for _line, name in sorted(names)]


def test_the_gateway_starts_the_clock_before_the_services_and_stops_it_after() -> None:
    from kiro_crew.slack.gateway_runtime import exit_path, service_boot

    boot = _calls_in_order(service_boot.run)
    start = boot.index("start")
    assert start < boot.index("_start_cron_after_memory_ready")
    assert start < boot.index("_init_heartbeat") < boot.index("_init_autonudge")
    teardown = _calls_in_order(exit_path._stop_services_and_sessions)
    clock_stop = len(teardown) - 1 - teardown[::-1].index("stop")
    assert teardown.index("wait_closed") < clock_stop  # heartbeat drained first
    shutdown = _calls_in_order(exit_path._shutdown)
    assert "shutdown" in shutdown  # AutoNudge drains before the teardown runs
