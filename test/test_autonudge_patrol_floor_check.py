"""A work-ledger watch's floor turn runs the code check first, under a hard backstop.

At the quiet floor the gate asks :mod:`kiro_crew.probes.ledger_floor_check` whether
the turn is needed. A ``quiet`` answer spends no turn and restarts the streak. The
backstop sits outside the check: once the loop has gone
``gate._PATROL_BACKSTOP_SECS`` without a delivered turn, any quiet tick delivers,
whatever the check says, and the stamp it reads survives a restart.
"""

from __future__ import annotations

import asyncio
import time

import pytest

from kiro_crew import autonudge as _an
from kiro_crew.autonudge import AutoNudgeService, NudgeLoop
from kiro_crew.autonudge_service import gate as _gate
from kiro_crew.monitoring.models import MonitorState
from kiro_crew.probes import ledger_floor_check as check
from kiro_crew.probes import work_ledger as ledger_probe

_SLOT = "chat-1-123"
_FLOOR = _gate._IDLE_LEDGER_QUIET_FLOOR
_BACKSTOP = _gate._PATROL_BACKSTOP_SECS


@pytest.fixture(autouse=True)
def _enable(_floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_AUTONUDGE", "1")


class _Check:
    """Stands in for the ledger read; counts how often the gate asked."""

    def __init__(self, wake: bool) -> None:
        self.wake = wake
        self.calls = 0

    def gather(self, conductor, *, ledger_idle, **_resolvers):
        self.calls += 1
        item = check.ItemFacts(
            item_id="it_1",
            status="done",
            verdict="pending",
            worker_owns_move=False,
            stale=False,
            orphaned=False,
            pending_overdue=False,
            report_undelivered=False,
            budget_secs=None,
            elapsed_secs=60.0,
            worker_running=False,
            worker_closed=self.wake,
            worker_looping=True,
            worker_loop_held=False,
            worker_loop_failing=False,
        )
        return check.FloorFacts(conductor, ledger_idle, (item,))


def _quiet_poll(_identity, _message, probe):
    probe.revision = "rev-1"
    return _an.irq.Verdict(_an.irq.Outcome.QUIET, "nothing new", ())


def _service(tmp_path, monkeypatch, fired: list[str]) -> AutoNudgeService:
    async def on_fire(loop):
        fired.append(loop.id)
        return True

    monkeypatch.setattr(_an.irq, "poll", _quiet_poll)
    return AutoNudgeService(base_dir=tmp_path, on_fire=on_fire)


def _loop(service: AutoNudgeService, *, last_fire_ts: float, created_ts: float = 0.0) -> NudgeLoop:
    monitor = MonitorState(
        kind="work-ledger",
        target=_SLOT,
        objective="review_ready",
        created_ts=1_000.0,
        ledger_revision="rev-1",
        ledger_delivered_revision="rev-1",
    )
    loop = NudgeLoop(
        id="patrol-check",
        slot_key=_SLOT,
        message="wake the conductor from its work ledger",
        idle_secs=30,
        monitor=monitor,
        gate=True,
        last_fire_ts=last_fire_ts,
        created_ts=created_ts,
    )
    service._loops[loop.id] = loop
    return loop


def _use(monkeypatch, fake: _Check) -> None:
    monkeypatch.setattr(ledger_probe, "floor_facts", fake.gather)


@pytest.mark.asyncio
async def test_a_quiet_check_skips_the_floor_turn_and_restarts_the_streak(tmp_path, monkeypatch):
    fired: list[str] = []
    fake = _Check(wake=False)
    _use(monkeypatch, fake)
    service = _service(tmp_path, monkeypatch, fired)
    loop = _loop(service, last_fire_ts=time.time() - 60)
    try:
        for _ in range(3 * _FLOOR):
            assert await service._monitor_tick_is_quiet(loop) is True
        assert loop.monitor is not None
        assert fake.calls == 3, "asked once per floor"
        assert loop.monitor.quiet_streak == 0 and not loop.monitor.floor_fire_pending
        assert fired == []
    finally:
        service.stop()


@pytest.mark.asyncio
async def test_a_waking_check_delivers_the_floor_turn(tmp_path, monkeypatch):
    fired: list[str] = []
    _use(monkeypatch, _Check(wake=True))
    service = _service(tmp_path, monkeypatch, fired)
    loop = _loop(service, last_fire_ts=time.time() - 60)
    try:
        for _ in range(_FLOOR - 1):
            assert await service._monitor_tick_is_quiet(loop) is True
        assert await service._monitor_tick_is_quiet(loop) is False
        assert loop.monitor is not None and loop.monitor.floor_fire_pending is True
    finally:
        service.stop()


@pytest.mark.asyncio
async def test_a_check_that_raises_delivers(tmp_path, monkeypatch):
    def broken(*_a, **_k):
        raise RuntimeError("bug")

    monkeypatch.setattr(ledger_probe, "floor_facts", broken)
    fired: list[str] = []
    service = _service(tmp_path, monkeypatch, fired)
    loop = _loop(service, last_fire_ts=time.time() - 60)
    try:
        for _ in range(_FLOOR - 1):
            assert await service._monitor_tick_is_quiet(loop) is True
        assert await service._monitor_tick_is_quiet(loop) is False
    finally:
        service.stop()


@pytest.mark.asyncio
async def test_the_backstop_delivers_whatever_the_check_says(tmp_path, monkeypatch):
    # Mutation check: the check is forced to answer quiet on every call, so only the
    # backstop can deliver. It does, on the first quiet tick past the bound, without
    # waiting for the floor.
    fake = _Check(wake=False)
    _use(monkeypatch, fake)
    monkeypatch.setattr(check, "decide", lambda _facts: check.FloorVerdict(False, "forced"))
    fired: list[str] = []
    service = _service(tmp_path, monkeypatch, fired)
    stale_stamp = time.time() - _BACKSTOP - 1
    loop = _loop(service, last_fire_ts=stale_stamp)
    try:
        assert await service._monitor_tick_is_quiet(loop) is False
        assert fake.calls == 0, "the backstop does not ask the check"
        await service._run_fire_cycle(loop)
        assert fired == [loop.id]
        assert loop.last_fire_ts > stale_stamp + _BACKSTOP, "the delivery writes a fresh stamp"
        for _ in range(2 * _FLOOR):
            assert await service._monitor_tick_is_quiet(loop) is True
    finally:
        service.stop()


@pytest.mark.parametrize("stamp", [0.0, float("nan"), "soon", "future"])
@pytest.mark.asyncio
async def test_an_unreadable_stamp_skips_the_check_and_the_floor_delivers(
    tmp_path, monkeypatch, stamp
):
    fake = _Check(wake=False)
    _use(monkeypatch, fake)
    fired: list[str] = []
    service = _service(tmp_path, monkeypatch, fired)
    loop = _loop(service, last_fire_ts=time.time() - 60)
    loop.last_fire_ts = time.time() + 3600 if stamp == "future" else stamp  # type: ignore[assignment]
    try:
        for _ in range(_FLOOR - 1):
            assert await service._monitor_tick_is_quiet(loop) is True
        assert await service._monitor_tick_is_quiet(loop) is False
        assert fake.calls == 0
    finally:
        service.stop()


@pytest.mark.asyncio
async def test_a_loop_that_never_fired_is_measured_from_its_creation(tmp_path, monkeypatch):
    fake = _Check(wake=False)
    _use(monkeypatch, fake)
    fired: list[str] = []
    service = _service(tmp_path, monkeypatch, fired)
    young = _loop(service, last_fire_ts=0.0, created_ts=time.time() - 60)
    try:
        for _ in range(_FLOOR):
            assert await service._monitor_tick_is_quiet(young) is True
        assert fake.calls == 1
        young.created_ts = time.time() - _BACKSTOP - 1
        assert await service._monitor_tick_is_quiet(young) is False
    finally:
        service.stop()


@pytest.mark.parametrize("age, delivers", [(_BACKSTOP + 30, True), (30 * 60, False)])
@pytest.mark.asyncio
async def test_the_backstop_stamp_survives_a_restart(tmp_path, monkeypatch, age, delivers):
    fake = _Check(wake=False)
    _use(monkeypatch, fake)
    monkeypatch.setattr(check, "decide", lambda _facts: check.FloorVerdict(False, "forced"))
    fired: list[str] = []
    service = _service(tmp_path, monkeypatch, fired)
    loop = _loop(service, last_fire_ts=time.time())
    try:
        # A real delivery, so the stamp is written by the code path that owns it.
        await service._run_fire_cycle(loop)
        assert fired == [loop.id]
        stamp = time.time() - age
        loop.last_fire_ts = stamp
        async with service._lock:
            await service._write_monitor_snapshot_locked()
        await asyncio.gather(*tuple(service._inflight_adds))
    finally:
        service.stop()

    restarted = _service(tmp_path, monkeypatch, fired)
    restarted._load()
    try:
        revived = restarted._loops[loop.id]
        assert revived.last_fire_ts == pytest.approx(stamp)
        if delivers:
            assert await restarted._monitor_tick_is_quiet(revived) is False
        else:
            for _ in range(2 * _FLOOR):
                assert await restarted._monitor_tick_is_quiet(revived) is True
    finally:
        restarted.stop()


@pytest.mark.asyncio
async def test_a_pull_request_watch_keeps_its_plain_floor(tmp_path, monkeypatch):
    fake = _Check(wake=False)
    _use(monkeypatch, fake)

    def pr_poll(_identity, _message, _probe):
        return _an.irq.Verdict(_an.irq.Outcome.QUIET, "nothing new", ())

    fired: list[str] = []
    service = _service(tmp_path, monkeypatch, fired)
    monkeypatch.setattr(_an.irq, "poll", pr_poll)
    monitor = MonitorState(
        kind="gh-pr", target="acme/widgets#42", objective="review_ready", created_ts=1_000.0
    )
    loop = NudgeLoop(
        id="pr-watch",
        slot_key=_SLOT,
        message="watch https://github.com/acme/widgets/pull/42",
        idle_secs=30,
        monitor=monitor,
        gate=True,
        last_fire_ts=time.time() - _BACKSTOP - 1,
    )
    service._loops[loop.id] = loop
    try:
        assert await service._monitor_tick_is_quiet(loop) is True, "no backstop off the ledger"
        assert fake.calls == 0
    finally:
        service.stop()
