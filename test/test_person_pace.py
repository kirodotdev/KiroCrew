"""Automated worker starts are spaced by one pace (``cpu_lane.pace_background_start``).

Each start in ``work_dispatch``'s batch lane waits ``THREAD_HOLD_MAX_SECS`` first, whether
a person spoke a second ago, an hour ago or never; a person's own start never waits.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import cpu_lane
from kiro_crew.dashboard import work_dispatch_batch as batch
from kiro_crew.start_priority import StartPriority
from kiro_crew.testing.wait import async_wait_until, finished

#: These tests exercise the runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


class _Clock:
    def __init__(self) -> None:
        self.t = 1000.0
        self.sleeps: list[float] = []

    def now(self) -> float:
        return self.t

    async def sleep(self, secs: float) -> None:
        self.sleeps.append(secs)
        self.t += secs


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    c = _Clock()
    monkeypatch.setattr(cpu_lane, "_now", c.now)
    monkeypatch.setattr(cpu_lane, "_sleep", c.sleep)
    return c


@pytest.fixture(autouse=True)
def fresh_lane(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(batch, "STARTS", batch._Starts())


def _record_starts(monkeypatch: pytest.MonkeyPatch, clock: _Clock, step: float = 0.0) -> list[str]:
    started: list[str] = []

    async def start_one(state: Any, key: str, session: Any, item_id: str, spec: Any, **_k: Any):
        started.append(item_id)
        clock.t += step

    monkeypatch.setattr(batch, "_start_one", start_one)
    return started


async def _run(items: int) -> None:
    async def write(*_a: Any) -> str:
        return ""

    queue = [(f"i{n}", {}) for n in range(items)]
    batch.STARTS.add("k", [i for i, _ in queue])
    await batch.start_items(SimpleNamespace(), "k", {}, queue, fence=None, write=write, bind=write)


class _ChatTurn:
    def __init__(self, priority: StartPriority) -> None:
        self._turn_priority = priority


def _person_turn(priority: StartPriority = StartPriority.FOREGROUND) -> _ChatTurn:
    turn = _ChatTurn(priority)
    cpu_lane.person_turn_begin(turn)
    cpu_lane.person_turn_end(turn)
    return turn


async def _waits_the_hold(clock: _Clock, t: float) -> bool:
    """Whether one automated start at clock time *t* waits exactly the hold."""
    clock.t = t
    before = len(clock.sleeps)
    cpu_lane.set_priority(StartPriority.BACKGROUND)
    await finished(cpu_lane.pace_background_start(), "an automated start")
    return clock.sleeps[before:] == [cpu_lane.THREAD_HOLD_MAX_SECS]


@pytest.mark.asyncio
async def test_with_no_person_ever_each_start_waits_the_hold(monkeypatch, clock):
    started = _record_starts(monkeypatch, clock)
    await finished(_run(5), "the batch")
    assert started == [f"i{n}" for n in range(5)]
    assert clock.sleeps == [cpu_lane.THREAD_HOLD_MAX_SECS] * 5


@pytest.mark.asyncio
async def test_a_start_301_s_and_an_hour_after_a_persons_turn_waits_the_hold(clock):
    turn = _person_turn()
    end = clock.t
    assert turn is not None
    assert await _waits_the_hold(clock, end + 1)
    assert await _waits_the_hold(clock, end + 301)
    assert await _waits_the_hold(clock, end + 3600)


@pytest.mark.asyncio
async def test_a_start_slower_than_the_hold_still_waits_it(monkeypatch, clock):
    started = _record_starts(monkeypatch, clock, step=cpu_lane.THREAD_HOLD_MAX_SECS + 5)
    await finished(_run(3), "the batch")
    assert len(started) == 3
    assert clock.sleeps == [cpu_lane.THREAD_HOLD_MAX_SECS] * 3


@pytest.mark.asyncio
async def test_a_conductors_turn_and_a_persons_turn_leave_the_same_pace(monkeypatch, clock):
    started = _record_starts(monkeypatch, clock)
    _person_turn(StartPriority.BACKGROUND)
    await finished(_run(2), "after a conductor's turn")
    _person_turn()
    await finished(_run(2), "after a person's turn")
    assert len(started) == 4
    assert clock.sleeps == [cpu_lane.THREAD_HOLD_MAX_SECS] * 4


@pytest.mark.asyncio
async def test_a_second_end_uncounts_nothing(clock):
    other = _ChatTurn(StartPriority.FOREGROUND)
    turn = _ChatTurn(StartPriority.FOREGROUND)
    cpu_lane.person_turn_end(turn)  # never begun
    cpu_lane.person_turn_begin(other)
    cpu_lane.person_turn_begin(turn)
    try:
        cpu_lane.person_turn_end(turn)
        people = cpu_lane._background_gate().people
        threads = cpu_lane.THREAD_GATE.people
        cpu_lane.person_turn_end(turn)
        assert cpu_lane._background_gate().people == people == 1
        assert cpu_lane.THREAD_GATE.people == threads
    finally:
        cpu_lane.person_turn_end(other)


@pytest.mark.asyncio
async def test_a_cancel_during_the_hold_frees_the_lane_for_the_next_batch(monkeypatch, clock):
    started = _record_starts(monkeypatch, clock)
    waiting = asyncio.Event()

    async def hold(_secs: float) -> None:
        waiting.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(cpu_lane, "_sleep", hold)
    task = asyncio.ensure_future(_run(3))
    await async_wait_until(waiting.is_set)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await finished(task, "the cancelled batch")
    assert started == []
    assert not batch.STARTS.lane().locked()
    monkeypatch.setattr(cpu_lane, "_sleep", clock.sleep)
    batch.STARTS.done("k", "i1")
    batch.STARTS.done("k", "i2")
    await finished(_run(2), "the next batch")
    assert started == ["i0", "i1"]


def test_a_start_on_each_of_two_event_loops_waits_the_hold(clock):
    async def one_start() -> None:
        cpu_lane.set_priority(StartPriority.BACKGROUND)
        await cpu_lane.pace_background_start()

    first = asyncio.new_event_loop()
    second = asyncio.new_event_loop()
    try:
        first.run_until_complete(one_start())
        second.run_until_complete(one_start())
    finally:
        first.close()
        second.close()
    assert clock.sleeps == [cpu_lane.THREAD_HOLD_MAX_SECS] * 2


@pytest.mark.asyncio
async def test_two_conductors_batches_wait_one_hold_per_start(monkeypatch, clock):
    # A tree: each sub-conductor dispatches its own batch, all through one lane.
    started = _record_starts(monkeypatch, clock)

    async def run(key: str) -> None:
        async def write(*_a: Any) -> str:
            return ""

        queue = [(f"{key}{n}", {}) for n in range(3)]
        batch.STARTS.add(key, [i for i, _ in queue])
        await batch.start_items(
            SimpleNamespace(), key, {}, queue, fence=None, write=write, bind=write
        )

    await finished(asyncio.gather(run("a"), run("b")), "two batches")
    assert len(started) == 6
    assert clock.sleeps == [cpu_lane.THREAD_HOLD_MAX_SECS] * 6


@pytest.mark.asyncio
async def test_a_cancel_during_the_hold_makes_nothing_and_frees_the_lane(monkeypatch, clock):
    started = _record_starts(monkeypatch, clock)
    held = asyncio.Event()

    async def hold(_secs: float) -> None:
        held.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(cpu_lane, "_sleep", hold)
    _person_turn()
    task = asyncio.ensure_future(_run(3))
    await async_wait_until(held.is_set)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await finished(task, "the cancelled batch")
    assert started == []
    assert not batch.STARTS.lane().locked()
    assert "i0" not in batch.STARTS.queued("k")


@pytest.mark.asyncio
async def test_a_persons_own_start_is_never_held(clock):
    _person_turn()
    cpu_lane.set_priority(StartPriority.FOREGROUND)
    await finished(cpu_lane.pace_background_start(), "a person's start")
    assert clock.sleeps == []


@pytest.mark.asyncio
async def test_two_batches_at_once_are_spaced_by_one_hold_per_start(monkeypatch, clock):
    events: list[str] = []

    async def start_one(state: Any, key: str, session: Any, item_id: str, spec: Any, **_k: Any):
        events.append("start")

    async def hold(secs: float) -> None:
        events.append("hold")
        clock.t += secs
        await asyncio.sleep(0)  # lets the other batch reach its own hold if it can

    monkeypatch.setattr(batch, "_start_one", start_one)
    monkeypatch.setattr(cpu_lane, "_sleep", hold)
    _person_turn()

    async def run(key: str) -> None:
        async def write(*_a: Any) -> str:
            return ""

        queue = [(f"{key}{n}", {}) for n in range(3)]
        batch.STARTS.add(key, [i for i, _ in queue])
        await batch.start_items(
            SimpleNamespace(), key, {}, queue, fence=None, write=write, bind=write
        )

    await finished(asyncio.gather(run("a"), run("b")), "two batches")
    assert events == ["hold", "start"] * 6


@pytest.mark.asyncio
async def test_after_a_channel_persons_turn_each_start_waits_the_hold(monkeypatch, clock):
    started = _record_starts(monkeypatch, clock)
    with cpu_lane.person_turn():
        pass
    cpu_lane.set_priority(StartPriority.BACKGROUND)
    await finished(_run(2), "the batch")
    assert len(started) == 2
    assert clock.sleeps == [cpu_lane.THREAD_HOLD_MAX_SECS] * 2


@pytest.mark.asyncio
async def test_with_the_cpu_lane_lifted_back_to_back_starts_wait_nothing(monkeypatch, clock):
    from kiro_crew import limits_off

    monkeypatch.setenv(limits_off.ENV, limits_off.CPU_LANE)
    assert limits_off.lifted(limits_off.CPU_LANE)
    _person_turn()
    cpu_lane.set_priority(StartPriority.BACKGROUND)
    await finished(cpu_lane.pace_background_start(), "a first start")
    await finished(cpu_lane.pace_background_start(), "a start right after it")
    assert clock.sleeps == []
