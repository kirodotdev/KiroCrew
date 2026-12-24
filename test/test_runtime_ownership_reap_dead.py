"""A runtime declared dead while its process still runs is killed and reaped before
its sessions are placed anywhere else.

A stalled stdin write marks a shared engine dead with its process unreaped. Dropping
the entry forgot every lease, so nothing ever killed the engine, and the session it
still owned was refused by the next engine: "This session is loaded in another
program".
"""

from __future__ import annotations

import asyncio
import gc
from types import SimpleNamespace

import pytest

from kiro_crew import runtime_ownership
from kiro_crew.runtime_ownership_leases_fabric import FabricRuntimeOwnership
from kiro_crew.testing.wait import async_wait_until, finished


class _Engine:
    def __init__(self, pid: int, events: list[str]) -> None:
        self.pid = pid
        self.dead = False
        self._process = SimpleNamespace(returncode=None, pid=pid)
        self.events = events

    def is_alive(self) -> bool:
        return not self.dead

    async def kill(self, *, expected: bool = False, reason: str = "") -> None:
        self.events.append(f"kill {self.pid}")
        await asyncio.sleep(0)
        self._process.returncode = -9


@pytest.mark.asyncio
async def test_a_dead_but_alive_engine_is_reaped_before_its_session_moves(runtime_fabric_on):
    events: list[str] = []
    table = FabricRuntimeOwnership()
    old = _Engine(11, events)

    async def spawn_old():
        return old

    async def spawn_new():
        events.append("spawn new")
        return _Engine(12, events)

    await table.acquire("k", "dashboard:chat-1", spawn_old, cap=4)
    old.dead = True  # a stalled write declared it dead; the process runs on
    placed = await finished(
        table.acquire("k", "dashboard:chat-1", spawn_new, cap=4),
        'table.acquire("k", "dashboard:chat-1", spawn_new, cap=4)',
    )
    assert placed.runtime.pid == 12
    assert events == ["kill 11", "spawn new"]
    assert old._process.returncode is not None


@pytest.mark.asyncio
async def test_a_session_whose_close_went_unanswered_waits_for_the_reap_too(runtime_fabric_on):
    """The wedged engine never answered its close, so it holds no lease and is still loaded
    there when a stalled write for a chat beside it declares the engine dead."""
    events: list[str] = []
    table = FabricRuntimeOwnership()
    old = _Engine(41, events)
    old._unconfirmed_teardowns = {"sid-a"}

    async def spawn_old():
        return old

    async def spawn_new():
        events.append("spawn new")
        return _Engine(42, events)

    left = await table.acquire("k", "dashboard:chat-a", spawn_old, cap=4)
    await table.acquire("k", "dashboard:chat-b", spawn_old, cap=4)
    table.note_unconfirmed_close(41, "dashboard:chat-a", "sid-a")
    await table.release(left.lease)
    old.dead = True
    await finished(table.acquire("k", "dashboard:chat-a", spawn_new, cap=4), "its return")
    assert events == ["kill 41", "spawn new"]


@pytest.mark.asyncio
async def test_an_engine_that_dies_while_the_heaps_are_read_is_reaped_first(
    runtime_fabric_on, monkeypatch
):
    events: list[str] = []
    table = FabricRuntimeOwnership()
    old = _Engine(51, events)

    async def spawn_old():
        return old

    async def spawn_new():
        events.append("spawn new")
        return _Engine(52, events)

    await table.acquire("k", "dashboard:chat-1", spawn_old, cap=4)

    async def dies(*_args: object) -> None:
        old.dead = True

    monkeypatch.setattr(table.heap, "measure", dies)
    await finished(table.acquire("k", "dashboard:chat-1", spawn_new, cap=4), "its return")
    assert events == ["kill 51", "spawn new"]


@pytest.mark.asyncio
async def test_a_runtime_whose_process_already_exited_is_not_killed_again(runtime_fabric_on):
    events: list[str] = []
    table = FabricRuntimeOwnership()
    old = _Engine(21, events)

    async def spawn_old():
        return old

    async def spawn_new():
        return _Engine(22, events)

    await table.acquire("k", "dashboard:chat-2", spawn_old, cap=4)
    old.dead = True
    old._process.returncode = 0
    await finished(
        table.acquire("k", "dashboard:chat-2", spawn_new, cap=4),
        'table.acquire("k", "dashboard:chat-2", spawn_new, cap=4)',
    )
    assert events == []


@pytest.mark.asyncio
async def test_off_a_dead_but_alive_engine_is_forgotten_and_not_killed(monkeypatch):
    """Main's table only forgets a dead entry: no kill, and no wait before the next start."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    runtime_ownership._reset_for_tests()
    events: list[str] = []
    table = runtime_ownership.table()
    old = _Engine(31, events)

    async def spawn_old():
        return old

    async def spawn_new():
        events.append("spawn new")
        return _Engine(32, events)

    try:
        await table.acquire(old, "dashboard:chat-3", spawn_old)
        old.dead = True
        placed = await table.acquire(old, "dashboard:chat-3", spawn_new)
        assert placed.runtime.pid == 32
        assert events == ["spawn new"]
        assert old._process.returncode is None
    finally:
        runtime_ownership._reset_for_tests()


class _Held(_Engine):
    """An engine whose process ends only when the test lets its kill through."""

    def __init__(self, pid: int, events: list[str]) -> None:
        super().__init__(pid, events)
        self.lets_go = asyncio.Event()

    async def kill(self, *, expected: bool = False, reason: str = "") -> None:
        self.events.append(f"kill {self.pid}")
        await self.lets_go.wait()
        self._process.returncode = -9


@pytest.mark.asyncio
async def test_a_session_on_two_dead_engines_waits_for_both_reaps(runtime_fabric_on):
    """One engine never answered its close and the next one took it; a host that stalls has
    both declared dead at once, and either may still own the session."""
    events: list[str] = []
    table = FabricRuntimeOwnership()
    first, second = _Held(61, events), _Held(62, events)
    first._unconfirmed_teardowns = {"sid-a"}
    chat = "dashboard:chat-a"

    async def spawn_first():
        return first

    async def spawn_second():
        return second

    async def spawn_new():
        events.append("spawn new")
        return _Engine(63, events)

    left = await table.acquire("old key", chat, spawn_first, cap=4)
    await table.acquire("old key", "dashboard:chat-b", spawn_first, cap=4)
    table.note_unconfirmed_close(61, chat, "sid-a")
    await table.release(left.lease)
    await table.acquire("k", chat, spawn_second, cap=4)
    first.dead = second.dead = True
    placing = asyncio.ensure_future(table.acquire("k", chat, spawn_new, cap=4))
    await async_wait_until(lambda: events == ["kill 61", "kill 62"], describe=lambda: events)
    second.lets_go.set()
    await async_wait_until(lambda: second._process.returncode is not None)
    for _ in range(5):  # the placement had its turns: only the first engine's reap holds it
        await asyncio.sleep(0)
    assert events == ["kill 61", "kill 62"]
    first.lets_go.set()
    await finished(placing, "its return")
    assert events == ["kill 61", "kill 62", "spawn new"]


@pytest.mark.asyncio
async def test_the_reap_of_an_engine_nobody_was_on_runs_to_its_end(runtime_fabric_on):
    """The loop holds a task weakly: with no session to file it under, the reap of a stuck
    engine was collected in the middle of its kill."""

    class _Lone(_Engine):
        async def kill(self, *, expected: bool = False, reason: str = "") -> None:
            self.events.append("kill")
            await asyncio.get_running_loop().create_future()  # held by this kill alone

    def reaps() -> int:
        return sum(t.get_coro().__qualname__.endswith("._reap") for t in asyncio.all_tasks())

    events: list[str] = []
    table = FabricRuntimeOwnership()
    table.end_stuck(_Lone(71, events))
    await asyncio.sleep(0)
    assert events == ["kill"]
    gc.collect()
    assert reaps() == 1
