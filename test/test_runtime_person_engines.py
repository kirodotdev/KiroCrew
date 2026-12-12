"""A person's chat and background starts go to shared engines of their own class.

One KAS engine answers every session's start and turn on one node thread. With 100
spawn_run workers starting, a person's chat that joined their engine waited 14 s for
``session/new`` and 13 s for its first event, against 3 s alone (hum.sh, s21).
"""

from __future__ import annotations

import asyncio
import contextvars
import itertools

import pytest

import kiro_crew.runtime_ownership as ro
from kiro_crew import cpu_lane
from kiro_crew.start_priority import StartPriority
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import finished

#: These tests exercise the runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


class _Runtime:
    def __init__(self, offset: int) -> None:
        self.pid = UNALLOCATABLE_PID + offset

    def is_alive(self) -> bool:
        return True


@pytest.fixture(autouse=True)
def _table():
    ro._reset_for_tests()
    yield
    ro._reset_for_tests()


def _spawner():
    counter = itertools.count(1)

    async def spawn():
        return _Runtime(next(counter))

    return spawn


async def _place(session_key: str, spawn, priority: StartPriority) -> ro.Acquisition:
    async def run() -> ro.Acquisition:
        cpu_lane.set_priority(priority)
        return await ro.RUNTIME_OWNERSHIP.acquire("k", session_key, spawn, cap=64)

    return await asyncio.create_task(run(), context=contextvars.copy_context())


@pytest.mark.asyncio
async def test_a_person_does_not_join_the_workers_engine():
    spawn = _spawner()
    worker = await _place("subagent:w1", spawn, StartPriority.BACKGROUND)
    person = await _place("dashboard:chat-1-1", spawn, StartPriority.FOREGROUND)
    assert person.runtime is not worker.runtime and not person.joined


@pytest.mark.asyncio
async def test_people_share_their_engine_and_workers_share_theirs():
    spawn = _spawner()
    w1 = await _place("subagent:w1", spawn, StartPriority.BACKGROUND)
    p1 = await _place("dashboard:chat-1-1", spawn, StartPriority.FOREGROUND)
    w2 = await _place("subagent:w2", spawn, StartPriority.BACKGROUND)
    p2 = await _place("dashboard:chat-2-1", spawn, StartPriority.FOREGROUND)
    assert w2.runtime is w1.runtime and w2.joined
    assert p2.runtime is p1.runtime and p2.joined


@pytest.mark.asyncio
async def test_with_no_person_placement_is_as_before():
    spawn = _spawner()
    a = await _place("subagent:w1", spawn, StartPriority.BACKGROUND)
    b = await _place("subagent:w2", spawn, StartPriority.BACKGROUND)
    assert b.runtime is a.runtime and b.joined


@pytest.mark.asyncio
async def test_a_worker_does_not_wait_on_a_persons_founding():
    gate = asyncio.Event()
    counter = itertools.count(1)

    async def slow_spawn():
        await gate.wait()
        return _Runtime(next(counter))

    person = asyncio.ensure_future(
        _place("dashboard:chat-1-1", slow_spawn, StartPriority.FOREGROUND)
    )
    for _ in range(5):
        await asyncio.sleep(0)
    worker = asyncio.ensure_future(_place("subagent:w1", slow_spawn, StartPriority.BACKGROUND))
    for _ in range(5):
        await asyncio.sleep(0)
    assert len(ro.RUNTIME_OWNERSHIP._foundings) == 2
    gate.set()
    p, w = await finished(asyncio.gather(person, worker), "asyncio.gather(person, worker)")
    assert p.runtime is not w.runtime and not w.joined


@pytest.mark.asyncio
async def test_a_burst_founds_no_more_engines_than_the_host_ceiling(monkeypatch):
    monkeypatch.setattr(ro, "start_burst", lambda: 4)
    monkeypatch.setattr(ro, "engine_ceiling", lambda: 2)
    gate = asyncio.Event()
    counter = itertools.count(1)
    spawned: list[int] = []

    async def slow_spawn():
        spawned.append(1)
        await gate.wait()
        return _Runtime(next(counter))

    starts = [
        asyncio.ensure_future(_place(f"subagent:w{i}", slow_spawn, StartPriority.BACKGROUND))
        for i in range(20)
    ]
    for _ in range(20):
        await asyncio.sleep(0)
    gate.set()
    # At the ceiling the starts past two bursts wait for a place; each start that
    # comes up frees one, and nothing founds a third engine.
    placed = []
    pending = set(starts)
    while pending:
        done, pending = await asyncio.wait(
            pending, timeout=10.0, return_when=asyncio.FIRST_COMPLETED
        )
        assert done, "a start waited without a place ever freeing"
        for task in done:
            placed.append(task)
            ro.RUNTIME_OWNERSHIP.mark_started(task.result().lease)
    assert len({t.result().runtime for t in placed}) == 2 and len(spawned) == 2


def test_the_ceiling_follows_host_memory(monkeypatch):
    from kiro_crew import limits_off, platform_compat

    monkeypatch.delenv(limits_off.ENV, raising=False)
    monkeypatch.setattr(platform_compat, "host_total_mib", lambda: 32 * 1024)
    assert ro.engine_ceiling() == 40
    monkeypatch.setattr(platform_compat, "host_total_mib", lambda: 1024)
    assert ro.engine_ceiling() == 4
    monkeypatch.setattr(platform_compat, "host_total_mib", lambda: 0)
    assert ro.engine_ceiling() == limits_off.UNLIMITED
    monkeypatch.setattr(platform_compat, "host_total_mib", lambda: 32 * 1024)
    monkeypatch.setenv(limits_off.ENV, limits_off.START_BURST)
    assert ro.engine_ceiling() == limits_off.UNLIMITED


@pytest.mark.asyncio
async def test_a_worker_spawned_inside_a_persons_turn_is_still_background():
    spawn = _spawner()
    person = await _place("dashboard:chat-1-1", spawn, StartPriority.FOREGROUND)
    # spawn_run runs in the parent's turn, so it inherits the person's priority.
    worker = await _place("subagent:w1", spawn, StartPriority.FOREGROUND)
    assert worker.runtime is not person.runtime and not worker.joined


@pytest.mark.asyncio
async def test_a_chat_last_on_a_workers_engine_does_not_rejoin_it_as_a_person():
    """The engine a session last landed on is reused only when it is of the start's class."""
    spawn = _spawner()
    worker = await _place("subagent:w1", spawn, StartPriority.BACKGROUND)
    chat = await _place("dashboard:chat-1-1", spawn, StartPriority.BACKGROUND)
    assert chat.runtime is worker.runtime
    await ro.RUNTIME_OWNERSHIP.release(chat.lease)
    person = await _place("dashboard:chat-1-1", spawn, StartPriority.FOREGROUND)
    assert person.runtime is not worker.runtime and not person.joined
