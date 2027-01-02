"""How the chats of a dead shared engine come back, with the runtime fabric on.

Pins runtime-ownership.md, "When a shared engine dies": the wave opens a bounded number of
engines, a chat under two shared deaths in a row starts alone, the streak table keeps every
chat still recovering, a start leaves a stuck launch, and a workflow's chat goes to the
engine that claimed its run. Each has the switch-off answer beside it where main has one.
"""

from __future__ import annotations

import asyncio
import itertools
from types import SimpleNamespace

import pytest

import kiro_crew.runtime_ownership as ro
import kiro_crew.runtime_ownership_leases_fabric as rof
from kiro_crew import agent_budget, cpu_lane, limits_off, runtime_death
from kiro_crew import runtime_recovery_fabric as recovery
from kiro_crew.providers.chat_share_fabric import ChatSharePlacement
from kiro_crew.start_waits_fabric import StartWaits
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, finished

fabric = pytest.mark.usefixtures("runtime_fabric_on")


class _Runtime:
    def __init__(self, offset: int) -> None:
        self.pid = UNALLOCATABLE_PID + offset
        self.alive = True
        self._turn_active_sessions: set[str] = set()

    def is_alive(self) -> bool:
        return self.alive


class _Room:
    """The agent budget as the placement reads it, with the room the test sets."""

    reading_at = 0.0
    unread_host = False
    room: float | None = None

    def __init__(self) -> None:
        self.waits = StartWaits()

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
def streaks(monkeypatch):
    rows: dict[str, int] = {}
    monkeypatch.setattr(runtime_death, "_shared_streaks", rows)
    return rows


@pytest.fixture
def clock(monkeypatch):
    now = SimpleNamespace(at=1000.0)
    monkeypatch.setattr(recovery, "_now", lambda: now.at)
    return now


@pytest.fixture
def engines(runtime_fabric_on, room, streaks, monkeypatch):
    """Start sessions on the real lease table; ``made`` holds every engine opened."""
    monkeypatch.setattr(rof, "engine_ceiling", lambda: 40)
    monkeypatch.setattr(rof, "burst_processes", lambda: limits_off.UNLIMITED)
    ro._reset_for_tests()
    offsets = itertools.count(1)
    made: list[_Runtime] = []

    async def start(key: str, *, turn: bool = True, cap: int = 64) -> _Runtime:
        async def spawn():
            api.spawning()
            await asyncio.sleep(0)
            made.append(_Runtime(next(offsets)))
            return made[-1]

        before = cpu_lane.PERSON_PLACEMENT.get()
        cpu_lane.PERSON_PLACEMENT.set(True)
        try:
            got = await finished(ro.table().acquire("k", key, spawn, cap=cap), f"{key} placed")
        finally:
            cpu_lane.PERSON_PLACEMENT.set(before)
        if turn:  # its turn runs from here on, as a re-queued one does
            got.runtime._turn_active_sessions.add(key)
        await asyncio.sleep(0)
        ro.table().mark_started(got.lease)
        return got.runtime

    api = SimpleNamespace(start=start, made=made, spawning=lambda: None)
    yield api
    ro._reset_for_tests()


def _chat(i: int) -> str:
    return f"dashboard:chat-{i}-1"


def _die(runtime: _Runtime, *, tenants: int) -> None:
    runtime.alive = False
    runtime_death.announce(
        runtime, reason="exit", expected=False, leases=tenants, acp_sessions=tenants
    )


async def _kill_under(engines, chats: list[str]) -> list[_Runtime]:
    """One engine carries *chats*, dies, and every one of them starts again."""
    first = await engines.start(chats[0], turn=False)
    for chat in chats[1:]:
        assert await engines.start(chat, turn=False) is first
    _die(first, tenants=len(chats))
    for chat in chats:
        recovery.note_lost_turn(first, chat, chat)
    del engines.made[:]
    return await asyncio.gather(*(engines.start(chat) for chat in chats))


@pytest.mark.asyncio
@pytest.mark.parametrize("tenants, most", [(16, 1), (40, 3), (64, 4)])
async def test_rf_row_19_the_chats_of_a_dead_engine_come_back_on_few(engines, tenants, most):
    chats = [_chat(i) for i in range(tenants)]
    homes = await _kill_under(engines, chats)
    assert len(engines.made) == most
    assert {id(r) for r in homes} <= {id(r) for r in engines.made}


@pytest.mark.asyncio
async def test_rf_row_19_a_wave_that_took_too_long_places_like_any_start(engines, clock):
    """Nothing keeps a chat behind its wave once it is over."""
    chats = [_chat(i) for i in range(20)]
    first = await engines.start(chats[0], turn=False)
    _die(first, tenants=20)
    for chat in chats:
        recovery.note_lost_turn(first, chat, chat)
    clock.at += recovery.WAVE_SECS
    assert recovery.place(ro.table(), "k", chats[0], 64, True) is None


@pytest.mark.asyncio
async def test_rf_row_19_two_deaths_at_once_are_two_waves(engines):
    """Each wave is bounded by its own chats, so together they open one engine each."""
    left, right = _Runtime(900), _Runtime(901)
    chats = [_chat(i) for i in range(20)]
    for engine, members in ((left, chats[:10]), (right, chats[10:])):
        _die(engine, tenants=10)
        for chat in members:
            recovery.note_lost_turn(engine, chat, chat)
    await asyncio.gather(*(engines.start(chat) for chat in chats))
    assert len(engines.made) <= 2


@pytest.mark.asyncio
async def test_rf_row_114_a_wave_passes_over_an_engine_whose_heap_is_full(engines, monkeypatch):
    """The wave's one engine takes 4 of its 10 chats: the rest open others, not wait for it."""
    monkeypatch.setattr(ro.table().heap, "admits", lambda entry, _key="": len(entry.leases) < 4)
    dead = _Runtime(900)
    chats = [_chat(i) for i in range(10)]
    _die(dead, tenants=10)
    for chat in chats:
        recovery.note_lost_turn(dead, chat, chat)
    homes = [await engines.start(chat) for chat in chats]
    assert len(engines.made) == 3
    assert max(homes.count(engine) for engine in engines.made) == 4


@pytest.mark.asyncio
async def test_a_wave_passes_over_an_engine_at_a_lowered_cap(engines):
    """Four chats of one engine, two an engine from now on: the last two open another."""
    dead = _Runtime(900)
    chats = [_chat(i) for i in range(4)]
    _die(dead, tenants=4)
    for chat in chats:
        recovery.note_lost_turn(dead, chat, chat)
    homes = [await engines.start(chat, cap=2) for chat in chats]
    assert [homes.count(engine) for engine in engines.made] == [2, 2]


@fabric
def test_rf_row_19_two_shared_deaths_in_a_row_start_the_chat_alone(streaks, room):
    chat, slot = _chat(1), "chat-1-1"
    engine = _Runtime(1)
    _die(engine, tenants=5)
    recovery.note_lost_turn(engine, chat, slot)
    runtime_death.note_shared_death(slot)
    assert recovery.starts_alone(chat) is False
    runtime_death.note_shared_death(slot)
    assert recovery.starts_alone(chat) is True
    room.room = rof.ENGINE_COST_MB - 1
    assert recovery.starts_alone(chat) is False, "a host short of memory opens no extra engine"
    room.room = None
    runtime_death.clear_shared_deaths(slot)  # what a landed turn does
    assert recovery.starts_alone(chat) is False


@fabric
@pytest.mark.asyncio
async def test_rf_row_19_a_suspect_is_placed_on_an_engine_nothing_joins(streaks, room, monkeypatch):
    placement = object.__new__(ChatSharePlacement)
    placement.session_key = _chat(1)
    placement._agent, placement._tool_surface_pinned = "kirocrew", False
    engine = _Runtime(1)

    async def place_alone(self, spawn, why):
        return await spawn()

    async def spawn():
        return engine

    monkeypatch.setattr(ChatSharePlacement, "_place_alone", place_alone)
    for _ in range(recovery.ALONE_AFTER):
        runtime_death.note_shared_death(_chat(1))
    assert await placement._place(spawn) is engine


def test_rf_row_61_513_sessions_dying_in_turn_keep_their_count(streaks, clock, runtime_fabric_on):
    for i in range(513):
        assert runtime_death.note_shared_death(f"s{i}") == 1
    assert runtime_death.note_shared_death("s0") == 2, "s0 is still on its retry ladder"
    # A row whose chat has not died for longer than any ladder runs goes first.
    clock.at += recovery.STREAK_KEEP_SECS
    runtime_death.note_shared_death("late")
    assert len(streaks) <= runtime_death._SHARED_STREAK_MAX_KEYS
    assert "late" in streaks


def test_rf_row_61_off_keeps_mains_512(streaks, monkeypatch):
    monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)
    for i in range(513):
        runtime_death.note_shared_death(f"s{i}")
    assert len(streaks) == 512
    assert runtime_death.note_shared_death("s0") == 1


@pytest.mark.asyncio
async def test_rf_row_61_a_start_leaves_a_launch_that_hangs(engines, monkeypatch):
    # The bound has passed for the hung launch, and is far off for the one opened next.
    monkeypatch.setattr(rof, "LAUNCH_WAIT_SECS", 0.0)
    engines.spawning = lambda: monkeypatch.setattr(rof, "LAUNCH_WAIT_SECS", FALLBACK_TIMEOUT_SECS)
    hung = asyncio.Event()

    async def never():
        await hung.wait()
        return _Runtime(800)

    async def launch():
        before = cpu_lane.PERSON_PLACEMENT.get()
        cpu_lane.PERSON_PLACEMENT.set(True)
        try:
            return await ro.table().acquire("k", _chat(0), never, cap=64)
        finally:
            cpu_lane.PERSON_PLACEMENT.set(before)

    stuck = asyncio.ensure_future(launch())
    await async_wait_until(lambda: ro.table()._foundings)
    homes = await asyncio.gather(*(engines.start(_chat(i), turn=False) for i in (1, 2, 3)))
    assert len({id(r) for r in homes}) == 1, "the siblings share one new engine"
    assert not stuck.done(), "the slow launch goes on for its own session"
    hung.set()
    assert (await finished(stuck, "the slow launch landed")).runtime.pid == UNALLOCATABLE_PID + 800


@pytest.mark.asyncio
async def test_rf_row_62_the_chat_starts_on_the_engine_that_claimed_its_run(engines):
    """The claimer takes it even while busy, and only for that one start."""
    first = await engines.start(_chat(1))
    claimer = await _second_engine(engines, first)
    recovery.aim(_chat(7), frozenset({claimer.pid}))
    assert await engines.start(_chat(7)) is claimer
    assert not recovery._aimed


@pytest.mark.asyncio
async def test_rf_row_62_a_claiming_engine_with_a_full_heap_takes_no_chat(engines, monkeypatch):
    """One more session would end every chat on it; the reconnect is tried again later."""
    first = await engines.start(_chat(1))
    claimer = await _second_engine(engines, first)
    monkeypatch.setattr(
        ro.table().heap, "admits", lambda entry, _key="": entry.runtime is not claimer
    )
    recovery.aim(_chat(7), frozenset({claimer.pid}))
    assert await engines.start(_chat(7)) is not claimer


async def _second_engine(engines, first: _Runtime) -> _Runtime:
    first._turn_active_sessions.update(f"busy-{i}" for i in range(rof.BUSY_TURNS))
    second = await engines.start(_chat(2))
    assert second is not first
    first._turn_active_sessions.clear()
    second._turn_active_sessions.update(f"busy-{i}" for i in range(rof.BUSY_TURNS))
    return second


@pytest.mark.asyncio
async def test_a_chat_whose_start_failed_is_still_in_its_wave(engines):
    """It has no engine yet, so its next start waits for the wave's one, not opens another."""
    dead = _Runtime(900)
    chats = [_chat(i) for i in range(5)]
    _die(dead, tenants=5)
    for chat in chats:
        recovery.note_lost_turn(dead, chat, chat)
    table = ro.table()

    async def fails():
        raise RuntimeError("the launch failed")

    async def spawn():
        engines.made.append(_Runtime(1))
        return engines.made[-1]

    with pytest.raises(RuntimeError, match="the launch failed"):
        await table.acquire("k", chats[0], fails, cap=64)
    placed = [await table.acquire("k", chat, spawn, cap=64) for chat in chats[1:]]
    again = asyncio.ensure_future(table.acquire("k", chats[0], spawn, cap=64))
    await async_wait_until(lambda: again.done() or bool(table._place_waiters))
    assert len(engines.made) == 1
    table.mark_started(placed[0].lease)
    assert (await finished(again, "the chat's second start")).runtime is engines.made[0]
