"""A new person's chat skips a shared engine that is busy running turns.

Pins runtime-ownership.md, "A busy engine takes no new person's chat": the next engine or a
new one at ``BUSY_TURNS`` running turns, the least busy one when no engine may be opened,
and no change for idle chats, returning chats, workers and the start burst.
"""

from __future__ import annotations

import itertools

import pytest

import kiro_crew.runtime_ownership as ro
import kiro_crew.runtime_ownership_leases_fabric as rof
from kiro_crew import agent_budget, cpu_lane, limits_off
from kiro_crew.acp.runtime_class import AcpRuntime
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import finished

#: These tests exercise the runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


class _Runtime:
    """An engine whose turns are marked as ``AcpSessionHandle.prompt`` marks them."""

    mark_turn_active = AcpRuntime.mark_turn_active

    def __init__(self, offset: int) -> None:
        self.pid = UNALLOCATABLE_PID + offset
        self._turn_active_sessions: set[str] = set()
        self._session_queues: dict[str, object] = {}
        self._unconfirmed_teardowns: set[str] = set()

    def is_alive(self) -> bool:
        return True

    def run(self, turns: int) -> None:
        """Exactly *turns* turns run here now."""
        for sid in list(self._turn_active_sessions):
            self.mark_turn_active(sid, False)
        for i in range(turns):
            self.mark_turn_active(f"sid-{i}", True)


class _Room:
    """The agent budget as the placement reads it, with a room the test sets."""

    reading_at = 0.0
    unread_host = False

    def __init__(self) -> None:
        self.room: float | None = None

    def founding_room_mb(self) -> float | None:
        return self.room

    def note_founding(self, mb: float) -> None:
        return None

    def drop_founding(self, record: object) -> None:
        return None


@pytest.fixture
def room(monkeypatch):
    planted = _Room()
    monkeypatch.setattr(agent_budget, "AGENT_BUDGET", planted)
    return planted


@pytest.fixture
def table(room, monkeypatch):
    async def park(*_args: object) -> bool:
        raise AssertionError("a start waited for a place")

    monkeypatch.setattr(rof.FabricRuntimeOwnership, "_park", park)
    monkeypatch.setattr(rof, "engine_ceiling", lambda: 40)
    monkeypatch.setattr(rof, "burst_processes", lambda: limits_off.UNLIMITED)
    ro._reset_for_tests()
    yield ro.table()
    ro._reset_for_tests()


@pytest.fixture
def start():
    """Start one session and see it up; a person's chat unless told otherwise."""
    offsets = itertools.count(1)

    async def start(key: str, *, person: bool = True, up: bool = True):
        async def spawn():
            return _Runtime(next(offsets))

        previous = cpu_lane.PERSON_PLACEMENT.get()
        cpu_lane.PERSON_PLACEMENT.set(person)
        try:
            got = await finished(ro.table().acquire("k", key, spawn, cap=64), "the start placed")
        finally:
            cpu_lane.PERSON_PLACEMENT.set(previous)
        if up:
            ro.table().mark_started(got.lease)
        return got

    return start


def _chat(i: int | str) -> str:
    return f"dashboard:chat-{i}-1"


def _free(table) -> bool:
    """What a pre-warm of a person's chat is told (``chat_eager_spawn_fabric``)."""
    previous = cpu_lane.PERSON_PLACEMENT.get()
    cpu_lane.PERSON_PLACEMENT.set(True)
    try:
        return table.join_place_free()
    finally:
        cpu_lane.PERSON_PLACEMENT.set(previous)


@pytest.mark.asyncio
async def test_an_engine_under_the_line_takes_a_new_chat(table, start):
    first = (await start(_chat(0))).runtime
    first.run(rof.BUSY_TURNS - 1)
    assert _free(table) is True
    assert (await start(_chat(1))).runtime is first


@pytest.mark.asyncio
async def test_a_busy_engine_sends_a_new_chat_on_until_a_turn_ends(table, start):
    first = (await start(_chat(0))).runtime
    first.run(rof.BUSY_TURNS)
    assert _free(table) is False, "a pre-warm would found an engine, so it takes a permit"
    second = (await start(_chat(1))).runtime
    assert second is not first
    # The next one takes the engine already opened rather than a third.
    assert _free(table) is True
    assert (await start(_chat(2))).runtime is second
    first.run(rof.BUSY_TURNS - 1)
    assert (await start(_chat(3))).runtime is first
    assert len(table._entries) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["memory", "ceiling", "spread"])
async def test_with_no_engine_to_open_it_joins_the_least_busy(table, start, room, monkeypatch, why):
    first = (await start(_chat(0))).runtime
    first.run(4)
    second = (await start(_chat(1))).runtime
    second.run(4)
    third = (await start(_chat(2))).runtime
    for i in range(3, 6):  # the third holds four leases, the others one
        await start(_chat(i))
    first.run(6)
    second.run(5)
    third.run(5)
    if why == "memory":
        room.room = rof.ENGINE_COST_MB - 1
    else:
        monkeypatch.setattr(
            rof, "engine_ceiling" if why == "ceiling" else "burst_processes", lambda: 3
        )
    assert _free(table) is True
    assert (await start(_chat("new"))).runtime is second, "fewest turns, then fewest leases"
    third.run(4)
    assert (await start(_chat("newer"))).runtime is third, "turns come before leases"
    assert len(table._entries) == 3


@pytest.mark.asyncio
async def test_no_memory_and_a_free_engine_still_takes_the_free_one(table, start, room):
    first = (await start(_chat(0))).runtime
    first.run(4)
    second = (await start(_chat(1))).runtime
    second.run(3)
    room.room = 0
    assert (await start(_chat(2))).runtime is second


@pytest.mark.asyncio
async def test_sixty_idle_chats_opened_one_by_one_share_one_engine(table, start):
    placed = [await start(_chat(i)) for i in range(60)]
    assert len({id(got.runtime) for got in placed}) == 1


@pytest.mark.asyncio
async def test_the_cap_still_bounds_an_engine(table, start, room):
    """The rule never puts a 65th lease on an engine, busy with no memory included."""
    first = (await start(_chat(0))).runtime
    for i in range(1, 64):
        await start(_chat(i))
    first.run(4)
    room.room = 0
    assert (await start(_chat(64))).runtime is not first


@pytest.mark.asyncio
async def test_a_chat_returns_to_its_own_engine_however_busy(table, start):
    await start(_chat("anchor"))
    left = await start(_chat("a"))
    await table.release(left.lease, keep_spare=True)
    left.runtime.run(8)
    assert (await start(_chat("a"))).runtime is left.runtime


@pytest.mark.asyncio
async def test_the_start_burst_still_comes_first(table, start):
    """An engine mid-burst is skipped by the burst, not joined as the least busy one."""
    first = (await start(_chat(0))).runtime
    for i in range(1, 1 + rof.START_BURST):
        await start(_chat(i), up=False)
    first.run(8)
    assert (await start(_chat("new"))).runtime is not first


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["dashboard:work-{}", "subagent:w{}"])
async def test_workers_open_the_same_engines_however_busy(table, start, key, monkeypatch):
    """400 workers, each running its turn: as many engines as with no busy line at all."""

    async def engines(line: int) -> int:
        monkeypatch.setattr(rof, "BUSY_TURNS", line)
        ro._reset_for_tests()
        for i in range(400):
            got = await start(key.format(i), person=False)
            got.runtime.mark_turn_active(f"sid-{i}", True)
        return len(ro.table()._entries)

    assert await engines(rof.BUSY_TURNS) == await engines(limits_off.UNLIMITED)
