"""One piece of background work is held for people at most ``THREAD_HOLD_TOTAL_SECS`` in all.

A session start makes dozens of thread calls one after another. Each may wait
``THREAD_HOLD_MAX_SECS`` for a person's turn, and with dozens of people sending somebody's
turn is always open, so without a total a cron's session took minutes to open.
"""

from __future__ import annotations

import asyncio

import pytest

from kiro_crew import cpu_lane
from kiro_crew.start_priority import StartPriority

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


@pytest.fixture()
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """``cpu_lane``'s monotonic clock, moved by the test."""
    now = [1000.0]

    class _Time:
        monotonic = staticmethod(lambda: now[0])

    monkeypatch.setattr(cpu_lane, "time", _Time)
    return now


@pytest.fixture()
def gate(monkeypatch: pytest.MonkeyPatch, clock: list[float]) -> cpu_lane.ThreadGate:
    held = cpu_lane.ThreadGate()
    monkeypatch.setattr(held, "_arm_locked", lambda: None)  # the test releases by hand
    held.person_started()
    return held


def _held_call(gate: cpu_lane.ThreadGate, clock: list[float]) -> bool:
    """Submit one background call and run the clock to its bound; False when not held."""
    if not gate.background_now():
        return False
    ran: list[bool] = []
    gate.admit(lambda: ran.append(True) or True)
    assert not ran
    clock[0] += cpu_lane.THREAD_HOLD_MAX_SECS
    gate._release()
    assert ran == [True]
    gate.done()
    return True


def _calls_held(gate: cpu_lane.ThreadGate, clock: list[float], calls: int = 40) -> int:
    return sum(_held_call(gate, clock) for _ in range(calls))


@pytest.mark.asyncio
async def test_a_start_of_many_calls_is_held_for_the_total_only(gate, clock):
    cpu_lane.set_priority(StartPriority.BACKGROUND)
    began = clock[0]
    _calls_held(gate, clock)
    held = clock[0] - began
    assert held < cpu_lane.THREAD_HOLD_TOTAL_SECS + cpu_lane.THREAD_HOLD_MAX_SECS


@pytest.mark.asyncio
async def test_the_tasks_a_start_makes_spend_the_same_budget(gate, clock):
    cpu_lane.set_priority(StartPriority.BACKGROUND)

    async def part() -> int:
        return _calls_held(gate, clock)

    first = await asyncio.create_task(part())
    assert first > 0
    assert await asyncio.create_task(part()) == 0


@pytest.mark.asyncio
async def test_the_next_piece_of_work_has_a_budget_of_its_own(gate, clock):
    cpu_lane.set_priority(StartPriority.BACKGROUND)
    first = _calls_held(gate, clock)
    cpu_lane.set_priority(StartPriority.BACKGROUND)
    assert _calls_held(gate, clock) == first > 0


@pytest.mark.asyncio
async def test_the_build_gate_does_not_hold_work_whose_budget_is_spent(gate, clock, monkeypatch):
    # The build gate would wait out the test: only the spent budget lets the build pass.
    cpu_lane.set_priority(StartPriority.BACKGROUND)
    _calls_held(gate, clock)
    build_gate = cpu_lane._BackgroundGate()
    build_gate.people = 1
    assert await build_gate.enter() is False


@pytest.mark.asyncio
async def test_held_builds_and_held_calls_spend_the_same_budget(gate, clock, monkeypatch):
    cpu_lane.set_priority(StartPriority.BACKGROUND)
    loop, began = asyncio.get_running_loop(), clock[0]
    at = loop.time()
    monkeypatch.setattr(loop, "time", lambda: at + clock[0] - began)  # the build gate's clock
    build_gate = cpu_lane._BackgroundGate()
    while gate.background_now() and clock[0] - began < 2 * cpu_lane.THREAD_HOLD_TOTAL_SECS:
        build_gate.people = 1
        build = asyncio.create_task(build_gate.enter())
        while not (build_gate._waiters or build.done()):
            await asyncio.sleep(0)
        clock[0] += cpu_lane.THREAD_HOLD_MAX_SECS
        build_gate.people = 0
        build_gate._wake()
        assert await build is True
    assert clock[0] - began >= cpu_lane.THREAD_HOLD_TOTAL_SECS
    assert not gate.background_now()
