"""A host suspend or a wall-clock step spends none of a structured watch's runtime budget.

A prompt loop's runtime budget is awake time while the gateway runs
(``test_autonudge_budget.py``): ``platform_compat.awake_now()`` stops while the
host is suspended, and does not step. A structured watch read its
budget as ``now - created_ts`` on the wall clock alone, so a laptop closed for the
night retired every pull-request watch armed before it, at the first probe after
the lid opened. These tests move the wall clock and the awake clock apart, the
way a suspend and a clock step do, with
``time.monotonic()`` counting a suspend as on Windows or not as on Linux and macOS,
and drive the real service and controller.
"""

from __future__ import annotations

import time

import pytest
from monitor_controller_helpers import _Provider, _result

from kiro_crew import platform_compat
from kiro_crew.autonudge import AutoNudgeService
from kiro_crew.autonudge_service import model as model_module
from kiro_crew.monitoring.controller import MonitorController
from kiro_crew.monitoring.models import (
    MONITOR_STOP_RUNTIME_BUDGET,
    MonitorActionCompletion,
    MonitorActionDisposition,
    MonitorBudgets,
    MonitorObservationStatus,
    MonitorOutcome,
)

_HOUR = 3600.0
#: The budget ``monitor_watch`` arms by default and the babysit skill passes.
_BUDGET_SECS = 14_400
_CADENCE_SECS = 300


class _Clocks:
    """A ``time`` whose ``time()`` and ``monotonic()``, and an awake clock, move only when told.

    Bound as the budget model's own ``time`` and as ``platform_compat.awake_now``, never
    over the stdlib clock, so the event loop and every other module keep real time.
    """

    def __init__(self, monotonic_counts_suspend: bool) -> None:
        self._wall = 1_800_000_000.0
        self._mono = 5_000.0
        self._awake = 5_000.0
        self._monotonic_counts_suspend = monotonic_counts_suspend

    def time(self) -> float:
        return self._wall

    def monotonic(self) -> float:
        return self._mono

    def awake_now(self) -> float:
        return self._awake

    def run(self, secs: float) -> None:
        """The host is awake: every clock moves."""
        self._wall += secs
        self._mono += secs
        self._awake += secs

    def suspend(self, secs: float) -> None:
        """The host sleeps (a positive span) or the wall clock steps (either sign).

        A sleep moves ``time.monotonic()`` too where it counts one; a step never does.
        """
        self._wall += secs
        if self._monotonic_counts_suspend and secs > 0:
            self._mono += secs

    def __getattr__(self, name: str):
        return getattr(time, name)


@pytest.fixture(params=[False, True], ids=["linux_macos", "windows"])
def clocks(request, monkeypatch):
    clocks = _Clocks(monotonic_counts_suspend=request.param)
    monkeypatch.setattr(model_module, "time", clocks)
    monkeypatch.setattr(platform_compat, "awake_now", clocks.awake_now)
    return clocks


@pytest.fixture
def service(tmp_path, clocks):
    service = AutoNudgeService(base_dir=tmp_path)
    yield service
    service.stop()


async def _watches(service, clocks, count: int = 1):
    loops = [
        await service.add_monitor(
            slot_key=f"chat-{n}",
            kind="github_pull_request",
            target=f"https://github.com/acme/widgets/pull/{n + 7}",
            objective="review_ready",
            cadence_secs=_CADENCE_SECS,
            budgets=MonitorBudgets(max_runtime_secs=_BUDGET_SECS),
            now=clocks.time(),
        )
        for n in range(count)
    ]
    controller = MonitorController(
        service,
        lambda _loop, _envelope: None,
        providers={"github_pull_request": _Provider(_result(MonitorObservationStatus.PENDING))},
        clock=clocks.time,
    )
    return loops, controller


def _running(loop) -> bool:
    return loop.active and loop.monitor is not None and loop.monitor.outcome is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("awake_before", "sleep"),
    [
        (_CADENCE_SECS, 8 * _HOUR),
        (3.5 * _HOUR, 1 * _HOUR),
        (_CADENCE_SECS, 3 * 24 * _HOUR),
    ],
    ids=["overnight", "an_hour_late_in_the_budget", "a_long_weekend"],
)
async def test_a_suspend_does_not_spend_a_watch_armed_before_it(
    service, clocks, awake_before, sleep
):
    (loop,), controller = await _watches(service, clocks)
    clocks.run(awake_before)
    await controller.tick(loop, now=clocks.time())
    assert _running(loop)

    clocks.suspend(sleep)
    clocks.run(_CADENCE_SECS)
    await controller.tick(loop, now=clocks.time())

    assert _running(loop), (
        f"a watch with {(_BUDGET_SECS - awake_before - _CADENCE_SECS) / _HOUR:.2f} h of its "
        f"{_BUDGET_SECS // 3600} h budget left was stopped as "
        f"{loop.monitor.stopped_reason!r} after a suspend of {sleep / _HOUR:g} h"
    )


@pytest.mark.asyncio
async def test_every_watch_armed_before_a_suspend_keeps_running(service, clocks):
    loops, controller = await _watches(service, clocks, count=3)
    clocks.run(_CADENCE_SECS)
    for loop in loops:
        await controller.tick(loop, now=clocks.time())

    clocks.suspend(8 * _HOUR)
    clocks.run(_CADENCE_SECS)
    for loop in loops:
        await controller.tick(loop, now=clocks.time())

    stopped = [loop.monitor.stopped_reason for loop in loops if not _running(loop)]
    assert (
        stopped == []
    ), f"{len(stopped)} of {len(loops)} watches stopped after an 8 h suspend: {stopped}"


@pytest.mark.asyncio
async def test_awake_time_still_spends_the_budget_after_a_suspend(service, clocks):
    (loop,), controller = await _watches(service, clocks)
    clocks.run(_CADENCE_SECS)
    await controller.tick(loop, now=clocks.time())
    clocks.suspend(8 * _HOUR)
    clocks.run(_CADENCE_SECS)
    await controller.tick(loop, now=clocks.time())

    clocks.run(_BUDGET_SECS - 3 * _CADENCE_SECS)
    await controller.tick(loop, now=clocks.time())
    assert _running(loop), "the budget ran out before its awake time did"

    clocks.run(2 * _CADENCE_SECS)
    await controller.tick(loop, now=clocks.time())
    assert not loop.active
    assert loop.monitor is not None
    assert loop.monitor.outcome is MonitorOutcome.BUDGET
    assert loop.monitor.stopped_reason == MONITOR_STOP_RUNTIME_BUDGET


@pytest.mark.asyncio
async def test_a_wall_clock_step_back_does_not_give_the_budget_back(service, clocks):
    (loop,), controller = await _watches(service, clocks)
    clocks.run(_BUDGET_SECS - 2 * _CADENCE_SECS)
    await controller.tick(loop, now=clocks.time())
    assert _running(loop)

    clocks.suspend(-1 * _HOUR)
    clocks.run(3 * _CADENCE_SECS)
    await controller.tick(loop, now=clocks.time())

    assert loop.monitor is not None
    assert (
        loop.monitor.outcome is MonitorOutcome.BUDGET
    ), "a 1 h step back gave a watch past its budget another hour of probes"


@pytest.mark.asyncio
async def test_a_restart_keeps_a_suspend_a_tick_saw_out_of_the_budget(tmp_path, service, clocks):
    (loop,), controller = await _watches(service, clocks)
    clocks.run(_CADENCE_SECS)
    await controller.tick(loop, now=clocks.time())
    clocks.suspend(8 * _HOUR)
    clocks.run(_CADENCE_SECS)
    await controller.tick(loop, now=clocks.time())
    service.stop()

    reloaded = AutoNudgeService(base_dir=tmp_path)
    try:
        reloaded._load()
        restored = reloaded.get_by_id(loop.id)
    finally:
        reloaded.stop()
    assert restored is not None and restored.monitor is not None
    spent = clocks.time() - restored.monitor.created_ts
    assert spent == pytest.approx(2 * _CADENCE_SECS), (
        f"the stored watch reads {spent / _HOUR:.2f} h spent after 10 min awake "
        "and an 8 h suspend a tick saw"
    )


@pytest.mark.asyncio
async def test_a_suspend_before_the_first_probe_does_not_spend_the_budget(service, clocks):
    (loop,), controller = await _watches(service, clocks)
    clocks.suspend(8 * _HOUR)
    clocks.run(_CADENCE_SECS)
    await controller.tick(loop, now=clocks.time())

    assert _running(loop), (
        f"a watch armed just before an 8 h suspend was stopped as "
        f"{loop.monitor.stopped_reason!r} at its first probe"
    )


@pytest.mark.asyncio
async def test_a_turn_that_ends_after_a_suspend_does_not_spend_the_budget(service, clocks):
    (loop,), controller = await _watches(service, clocks)
    clocks.run(_CADENCE_SECS)
    await controller.tick(loop, now=clocks.time())
    assert await service.mark_monitor_action_in_flight(loop.id, "fp-1", now=clocks.time())
    await service.record_monitor_dispatched(loop.id, "fp-1", now=clocks.time())

    clocks.suspend(8 * _HOUR)
    clocks.run(60)
    await service.record_monitor_turn_completion(
        MonitorActionCompletion(
            monitor_id=loop.id,
            fingerprint="fp-1",
            disposition=MonitorActionDisposition.SUCCESS,
            completed_ts=clocks.time(),
            input_tokens=10,
            output_tokens=5,
        )
    )

    assert _running(loop), (
        f"a wake turn that ended after an 8 h suspend stopped its watch as "
        f"{loop.monitor.stopped_reason!r}"
    )

    clocks.suspend(8 * _HOUR)
    clocks.run(_CADENCE_SECS)
    await controller.tick(loop, now=clocks.time())
    assert _running(loop), (
        f"an 8 h suspend after a wake turn ended stopped its watch as "
        f"{loop.monitor.stopped_reason!r} at the next probe"
    )
