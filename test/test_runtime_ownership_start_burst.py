"""A burst of chats is spread across shared processes, then fills them up to the cap.

A KAS engine opens every session on one node thread, so chats started together on
one process wait for each other's starts (on a test host: first token
at 55 s for 16 chats on one engine against 29 s with a process each). At most
``START_BURST`` starts are in flight on one process at once; a start counts until
its session is up (``mark_started``), or for ``START_BURST_WINDOW_SECS`` at most,
and a later arrival joins it again.
"""

from __future__ import annotations

import asyncio
import itertools

import pytest

import kiro_crew.runtime_ownership as ro
import kiro_crew.runtime_ownership_leases_fabric as rof
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import async_wait_until, finished

#: These tests exercise the runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


class _Runtime:
    def __init__(self, offset: int) -> None:
        self.pid = UNALLOCATABLE_PID + offset

    def is_alive(self) -> bool:
        return True


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(rof, "_now", lambda: now[0])
    ro._reset_for_tests()
    yield now
    ro._reset_for_tests()


def _spawner():
    counter = itertools.count(1)

    async def spawn():
        return _Runtime(next(counter))

    return spawn


def test_a_concurrent_burst_founds_one_process_per_start_burst(clock, monkeypatch):
    monkeypatch.setattr(rof, "burst_processes", lambda: 3)
    spawn = _spawner()
    n = rof.START_BURST * 3

    async def burst():
        return await asyncio.gather(
            *(ro.table().acquire("k", f"dashboard:chat-{i}-1", spawn, cap=16) for i in range(n))
        )

    placed = asyncio.run(burst())
    per_runtime = {}
    for acq in placed:
        per_runtime.setdefault(id(acq.runtime), []).append(acq)
    assert len(per_runtime) == 3
    assert all(len(v) == rof.START_BURST for v in per_runtime.values())


def test_a_later_arrival_joins_once_the_window_passed(clock):
    spawn = _spawner()

    async def place(keys):
        return [await ro.table().acquire("k", key, spawn, cap=16) for key in keys]

    first = asyncio.run(place([f"dashboard:chat-{i}-1" for i in range(rof.START_BURST)]))
    assert len({id(a.runtime) for a in first}) == 1
    clock[0] += rof.START_BURST_WINDOW_SECS + 1
    [later] = asyncio.run(place(["dashboard:chat-late-1"]))
    assert later.runtime is first[0].runtime
    assert later.joined


def test_a_finished_start_frees_its_place_at_once(clock):
    """A process takes the next chat as soon as one of its starts is up, not a
    window after it began: a start takes about a second once its servers are not
    waited for, and a 30 s window spread a 100-chat burst over 25 processes."""
    spawn = _spawner()

    async def place(keys):
        return [await ro.table().acquire("k", key, spawn, cap=16) for key in keys]

    first = asyncio.run(place([f"dashboard:chat-{i}-1" for i in range(rof.START_BURST)]))
    [full] = asyncio.run(place(["dashboard:chat-full-1"]))
    assert full.runtime is not first[0].runtime
    ro.table().mark_started(first[0].lease)
    [later] = asyncio.run(place(["dashboard:chat-late-1"]))
    assert later.runtime is first[0].runtime
    assert later.joined


def test_a_burst_past_the_process_budget_waits_for_a_place(clock, monkeypatch):
    """Past ``burst_processes`` a start waits for a start to finish rather than
    founding one more process per ``START_BURST`` arrivals."""
    monkeypatch.setattr(rof, "burst_processes", lambda: 2)
    spawn = _spawner()
    n = rof.START_BURST * 3

    async def burst():
        tasks = [
            asyncio.ensure_future(ro.table().acquire("k", f"dashboard:chat-{i}-1", spawn, cap=64))
            for i in range(n)
        ]
        for _ in range(50):
            await asyncio.sleep(0)
        placed = [t.result() for t in tasks if t.done()]
        assert len(placed) == rof.START_BURST * 2
        assert len({id(a.runtime) for a in placed}) == 2
        for acq in placed:
            ro.table().mark_started(acq.lease)
        rest = await finished(asyncio.gather(*tasks), "asyncio.gather(*tasks)")
        return rest

    placed = asyncio.run(burst())
    assert len({id(a.runtime) for a in placed}) == 2


@pytest.mark.parametrize(("cpus", "processes"), [(4, 2), (16, 4), (32, 8), (64, 16)])
def test_a_burst_spreads_over_a_quarter_of_the_cores(monkeypatch, cpus, processes):
    """Each process answers its starts on one node thread, so a burst goes as fast
    as the processes it spreads over: 5 on a 32-core host left 100 chats waiting
    26 s for a start place. The place budget is in force where chats do not share."""
    from types import SimpleNamespace

    from kiro_crew import limits_off, session_start_sizing

    monkeypatch.setattr(limits_off, "_shares", lambda: False)

    monkeypatch.setattr(session_start_sizing, "host_capacity", lambda: SimpleNamespace(cpus=cpus))
    assert rof.burst_processes() == processes


def test_a_wait_for_a_place_is_start_queue_time(clock, monkeypatch):
    """The wait shows in the turn's timing record and the queue-wait log line."""
    from kiro_crew import turn_timing_fabric

    seen: list[float] = []
    monkeypatch.setattr(turn_timing_fabric, "place_wait", seen.append)
    monkeypatch.setattr(rof, "burst_processes", lambda: 1)
    spawn = _spawner()

    async def burst():
        first = [
            await ro.table().acquire("k", f"dashboard:chat-{i}-1", spawn, cap=16)
            for i in range(rof.START_BURST)
        ]
        late = asyncio.ensure_future(
            ro.table().acquire("k", "dashboard:chat-late-1", spawn, cap=16)
        )
        for _ in range(20):
            await asyncio.sleep(0)
        assert not late.done()
        ro.table().mark_started(first[0].lease)
        return await finished(late, "late")

    asyncio.run(burst())
    assert len(seen) == 1 and seen[0] >= 0.0


def test_a_start_still_connecting_past_half_a_minute_still_holds_its_place(clock):
    """A 1000-worker run: starts took up to 330 s to connect their
    MCP servers, a start stopped counting after 30 s, and 150-200 joins landed on
    each of 5 engines until 454 starts timed out. A start counts until its session
    is up (``mark_started``) or its lease goes."""
    spawn = _spawner()

    async def place(keys):
        return [await ro.table().acquire("k", key, spawn, cap=64) for key in keys]

    first = asyncio.run(place([f"dashboard:worker-{i}-1" for i in range(rof.START_BURST)]))
    clock[0] += 60
    [later] = asyncio.run(place(["dashboard:worker-late-1"]))
    assert later.runtime is not first[0].runtime
    assert not later.joined


def test_at_the_engine_ceiling_a_worker_start_waits_for_a_place(clock, monkeypatch):
    """Engines are the bound: a worker's start waits for one of the starts in
    flight to finish, it does not pile onto an engine still connecting."""
    monkeypatch.setattr(rof, "engine_ceiling", lambda: 1)
    spawn = _spawner()

    async def scenario():
        first = [
            await ro.table().acquire("k", f"dashboard:worker-{i}-1", spawn, cap=64)
            for i in range(rof.START_BURST)
        ]
        late = asyncio.ensure_future(
            ro.table().acquire("k", "dashboard:worker-late-1", spawn, cap=64)
        )
        for _ in range(20):
            await asyncio.sleep(0)
        waited = not late.done()
        ro.table().mark_started(first[0].lease)
        got = await finished(late, "late")
        return first, waited, got

    first, waited, got = asyncio.run(scenario())
    assert waited
    assert got.runtime is first[0].runtime and got.joined


def test_at_the_engine_ceiling_a_persons_start_joins_the_engine_holding_the_fewest(
    clock, monkeypatch
):
    """``engine_ceiling``'s other half: with every engine of the class mid-burst at the
    ceiling, a person's start does not wait as a worker's does; it joins the engine
    holding the fewest sessions."""
    from kiro_crew import cpu_lane

    monkeypatch.setattr(rof, "engine_ceiling", lambda: 2)
    spawn = _spawner()

    async def scenario():
        cpu_lane.PERSON_PLACEMENT.set(True)
        place = ro.table().acquire
        a = [await place("k", f"dashboard:chat-a{i}-1", spawn, cap=64) for i in range(4)]
        for acq in a[:2]:
            ro.table().mark_started(acq.lease)
        a += [await place("k", f"dashboard:chat-a{i}-1", spawn, cap=64) for i in range(4, 6)]
        b = [await place("k", f"dashboard:chat-b{i}-1", spawn, cap=64) for i in range(4)]
        late = await finished(
            asyncio.ensure_future(place("k", "dashboard:chat-late-1", spawn, cap=64)), "late"
        )
        return a, b, late

    a, b, late = asyncio.run(scenario())
    assert len({acq.runtime for acq in a}) == 1 and len({acq.runtime for acq in b}) == 1
    assert b[0].runtime is not a[0].runtime  # two engines: the ceiling
    assert late.joined and late.runtime is b[0].runtime  # 4 sessions against 6


class _AgingRuntime(_Runtime):
    aged = False

    def _stale_by_age(self) -> bool:
        return self.aged


async def _a_worker_parked_at_a_ceiling_of_one(spawn):
    """Fill the one engine the ceiling allows with starts in flight, then park one more."""
    first = [
        await ro.table().acquire("k", f"dashboard:worker-{i}-1", spawn, cap=64)
        for i in range(rof.START_BURST)
    ]
    late = asyncio.ensure_future(ro.table().acquire("k", "dashboard:worker-late-1", spawn, cap=64))
    await async_wait_until(lambda: ro.table()._place_waiters, describe=lambda: "no start parked")
    assert not late.done()
    return first[0].runtime, late


async def _woken_start(late):
    """The parked start's placement if the close woke it, else None (it would wait out
    ``PLACE_RECHECK_SECS``)."""
    if ro.table()._place_waiters:
        late.cancel()
        return None
    return await finished(late, "late")


@pytest.mark.parametrize("by", ["pid", "object"])
def test_at_the_engine_ceiling_an_engine_closed_to_joins_frees_its_place_at_once(
    clock, monkeypatch, by
):
    """The ceiling counts engines open to joins (``_engines``): an engine closed to joins
    (``close_to_joins`` by pid, ``close_runtimes_to_joins`` by object: a failed start, a
    failed sign-in, RSS, an unconfirmed close) drains outside it, and its close wakes a
    worker's start parked at the ceiling, which founds at once."""
    monkeypatch.setattr(rof, "engine_ceiling", lambda: 1)
    spawn = _spawner()

    async def scenario():
        engine, late = await _a_worker_parked_at_a_ceiling_of_one(spawn)
        if by == "pid":
            closed = ro.table().close_to_joins(engine.pid)
        else:
            closed = ro.table().close_runtimes_to_joins(lambda runtime: runtime is engine)
        return engine, closed, await _woken_start(late)

    engine, closed, got = asyncio.run(scenario())
    assert closed == 1
    assert got is not None, "the close left the parked start waiting for its recheck"
    assert not got.joined and got.runtime is not engine


def test_at_the_engine_ceiling_an_engine_drained_for_age_frees_its_place_at_once(
    clock, monkeypatch
):
    """The age drain (``_drained_for_age``, here read by ``join_place_free``) is a close
    to joins too: it wakes the worker's start parked at the ceiling."""
    monkeypatch.setattr(rof, "engine_ceiling", lambda: 1)
    counter = itertools.count(1)

    async def spawn():
        return _AgingRuntime(next(counter))

    async def scenario():
        engine, late = await _a_worker_parked_at_a_ceiling_of_one(spawn)
        engine.aged = True
        ro.table().join_place_free()
        return engine, await _woken_start(late)

    engine, got = asyncio.run(scenario())
    assert got is not None, "the age drain left the parked start waiting for its recheck"
    assert not got.joined and got.runtime is not engine


def test_a_persons_start_waits_on_no_background_start_in_flight(clock, monkeypatch):
    """The wait for a place counts only engines of the start's own class: a person's
    start never joins a background engine, so background starts in flight on one are
    no reason for it to wait."""
    from kiro_crew import cpu_lane

    monkeypatch.setattr(rof, "burst_processes", lambda: 1)
    spawn = _spawner()

    async def as_person():
        cpu_lane.PERSON_PLACEMENT.set(True)
        return await ro.table().acquire("k", "dashboard:chat-person-1", spawn, cap=16)

    async def burst():
        background = [
            await ro.table().acquire("k", f"dashboard:chat-{i}-1", spawn, cap=16)
            for i in range(rof.START_BURST)
        ]
        person = asyncio.ensure_future(as_person())
        for _ in range(20):
            await asyncio.sleep(0)
        assert person.done(), "a person's start waited on background starts"
        return background, person.result()

    background, person = asyncio.run(burst())
    assert person.runtime is not background[0].runtime


def test_a_persons_start_waits_on_no_background_founding_in_flight(clock, monkeypatch):
    """A background launch still in flight is no engine a person's start could join."""
    from kiro_crew import cpu_lane

    monkeypatch.setattr(rof, "burst_processes", lambda: 1)
    counter = itertools.count(100)

    async def spawn():
        return _Runtime(next(counter))

    async def scenario():
        hold = asyncio.Event()

        async def slow():
            await hold.wait()
            return _Runtime(next(counter))

        background = [
            asyncio.ensure_future(ro.table().acquire("k", f"dashboard:chat-{i}-1", slow, cap=16))
            for i in range(rof.START_BURST)
        ]
        for _ in range(20):
            await asyncio.sleep(0)

        async def as_person():
            cpu_lane.PERSON_PLACEMENT.set(True)
            return await ro.table().acquire("k", "dashboard:chat-person-1", spawn, cap=16)

        person = asyncio.ensure_future(as_person())
        for _ in range(20):
            await asyncio.sleep(0)
        done = person.done()
        if not done:
            person.cancel()
        hold.set()
        await asyncio.gather(*background)
        return done

    assert asyncio.run(scenario()), "a person's start waited on a background founding"
