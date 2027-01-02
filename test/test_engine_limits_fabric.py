"""What bounds the fabric's shared engines beside their cap of chats: heap and host memory.

Pins runtime-ownership.md, "An engine's JavaScript heap", "Warm spares" and "An engine
ceiling by host memory", and resource-protection.md's background OOM order. The slice pair a
clean stop gives back is in ``test_agents_slice_sticky.py``.
"""

from __future__ import annotations

import asyncio
import contextvars
import itertools
import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

import kiro_crew.runtime_ownership as ro
import kiro_crew.runtime_ownership_leases_fabric as rof
from kiro_crew import (
    agent_budget,
    cpu_lane,
    engine_heap_fabric,
    limits_off,
    platform_compat,
    runtime_spare,
)
from kiro_crew.acp import launch_fabric, runtime_liveness
from kiro_crew.acp.kas_transport import build_kas_bundle_argv
from kiro_crew.acp_backends import ACP_BACKEND_KAS
from kiro_crew.config import paths
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import async_wait_until, default_timeout, finished

fabric = pytest.mark.usefixtures("runtime_fabric_on")

_MEMORY_SHORT = runtime_spare._memory_short  # the fabric fixture plants its own
_MIB = 1024 * 1024
#: A MiB of history in these tests' files: they would be 4 GiB otherwise.
_SMALL_MIB = 1024


class _Runtime:
    acp_backend = ACP_BACKEND_KAS

    def __init__(self, offset: int) -> None:
        self.pid = UNALLOCATABLE_PID + offset
        self._session_queues: dict[str, object] = {}
        self._unconfirmed_teardowns: set[str] = set()
        self.killed: list[str] = []
        self.ended = asyncio.Event()

    def is_alive(self) -> bool:
        return not self.killed

    async def kill(self, *, expected: bool, reason: str) -> None:
        self.killed.append(reason)
        self.ended.set()


class _Budget:
    """The agent budget as the lease table reads it."""

    enabled = True
    floor_lost = False

    def __init__(self) -> None:
        self.room: float | None = None
        self.unread_host = False
        self.reading_at = 0.0

    def founding_room_mb(self) -> float | None:
        return self.room

    def reading_due_in(self) -> float:
        return 30.0

    def note_founding(self, _mb: float) -> None:
        return None

    def drop_founding(self, _record: object) -> None:
        return None


class _Parked(Exception):
    """A start began to wait for a place."""


@pytest.fixture
def budget(runtime_fabric_on, monkeypatch):
    planted = _Budget()
    monkeypatch.setattr(agent_budget, "AGENT_BUDGET", planted)
    return planted


@pytest.fixture
def table(budget, monkeypatch, tmp_path):
    async def park(*_args: object) -> bool:
        raise _Parked

    monkeypatch.setattr(rof.FabricRuntimeOwnership, "_park", park)
    monkeypatch.setattr(rof, "engine_ceiling", lambda: 40)
    monkeypatch.setattr(rof, "burst_processes", lambda: limits_off.UNLIMITED)
    monkeypatch.setattr(paths, "_sessions_dir_override", lambda: tmp_path / "sessions" / "cli")
    monkeypatch.setattr(engine_heap_fabric, "_engine_memory_mib", lambda _pid: 64 * 1024.0)
    monkeypatch.setattr(engine_heap_fabric, "_RESIDENT_REFRESH_SECS", 0.0)
    monkeypatch.setattr(engine_heap_fabric, "_LOOK_WAIT_SECS", default_timeout())
    monkeypatch.setattr(engine_heap_fabric, "_MIB", _SMALL_MIB)
    monkeypatch.setattr(engine_heap_fabric, "_SMALL_FILE_BYTES", _SMALL_MIB)
    ro._reset_for_tests()
    yield ro.table()
    ro._reset_for_tests()


def _as_class(person: bool, work) -> asyncio.Task:
    """*work* in a context of its own, as a start for a person or for background work."""
    context = contextvars.copy_context()
    context.run(cpu_lane.PERSON_PLACEMENT.set, person)
    return asyncio.get_running_loop().create_task(work, context=context)


@pytest.fixture
def place(table):
    """Place one background start and bring it up."""
    offsets = itertools.count(1000)

    async def place(key: str, session_key: str, cap: int = 64):
        async def spawn():
            return _Runtime(next(offsets))

        got = await _as_class(False, table.acquire(key, session_key, spawn, cap=cap))
        table.mark_started(got.lease)
        return got

    return place


@pytest.fixture
def start(table):
    """Place one chat that resumes *loads*, and open its session on the engine."""
    offsets = itertools.count(1)

    async def start(name: int | str, *, loads: str = "", person: bool = True, key: str = "k"):
        async def spawn():
            return _Runtime(next(offsets))

        placed = table.acquire(key, f"dashboard:chat-{name}-1", spawn, cap=64, loads=loads)
        got = await finished(_as_class(person, placed), "the start placed")
        got.runtime._session_queues[loads or f"sess_new-{name}"] = object()
        table.mark_started(got.lease)
        return got

    return start


@pytest.fixture
def record(tmp_path):
    """Write a session's ``messages.jsonl`` as the engine keeps it; answers its id."""

    def record(name: int | str, *rows: dict) -> str:
        sid = f"sess_{name}"
        folder = tmp_path / "sessions" / "0" / sid
        folder.mkdir(parents=True, exist_ok=True)
        lines = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
        (folder / "messages.jsonl").write_text(lines, encoding="utf-8")
        return sid

    return record


def _said(mib: float, unit: int = _SMALL_MIB) -> dict:
    return {"id": "m", "payload": {"type": "user", "content": "x" * int(mib * unit)}}


_COMPACTED = {
    "id": "tombstone_summarize_1",
    "payload": {"type": "tombstone", "kind": "summarization", "effectiveFromMessageId": "m"},
}


# -- row 114: the heap --


@pytest.mark.asyncio
async def test_rf_row_114_an_engine_near_its_heap_limit_founds_a_sibling(table, start, record):
    """100 screenshots a chat, about 66 MiB each: 4,144 MiB ended an engine at the 56th."""
    placed = [await start(i, loads=record(i, _said(66))) for i in range(50)]
    first = [p for p in placed if p.runtime is placed[0].runtime]
    assert 40 < len(first) < 56
    assert len(table._entries) == 2


@pytest.mark.asyncio
async def test_rf_row_114_a_start_that_waited_on_a_launch_asks_the_new_engines_heap(table, record):
    """Two chats of 2,000 MiB each, resumed together: one engine's 4,096 MiB holds one."""
    launching, go = asyncio.Event(), asyncio.Event()
    offsets = itertools.count(1)

    async def spawn():
        launching.set()
        await go.wait()
        return _Runtime(next(offsets))

    def resume(name: str):
        loads = record(name, _said(2000))
        placed = table.acquire("k", f"dashboard:chat-{name}-1", spawn, cap=64, loads=loads)
        return _as_class(True, placed)

    first = resume("a")
    await finished(launching.wait(), "the launch began")
    second = resume("b")
    await finished(
        async_wait_until(lambda: any(len(f.sessions) == 2 for f in table._foundings)),
        "the second start waits on it",
    )
    go.set()
    placed = await finished(asyncio.gather(first, second), "both placed")
    assert placed[0].runtime is not placed[1].runtime


@pytest.mark.asyncio
async def test_rf_row_114_chats_of_text_still_fill_an_engine_to_the_cap(table, start, record):
    """90 turns with tool results, 2 MiB each: 64 of them hold a tenth of the limit."""
    placed = [await start(i, loads=record(i, _said(2))) for i in range(65)]
    assert len({p.runtime for p in placed[:64]}) == 1
    assert placed[64].runtime is not placed[0].runtime, "the cap of 64 chats stays"


@pytest.mark.asyncio
async def test_rf_row_114_the_limit_is_the_engines_own(table, start, monkeypatch, record):
    """A host or scope with less memory gives node a smaller heap."""
    monkeypatch.setattr(engine_heap_fabric, "_engine_memory_mib", lambda _pid: 2048.0)
    placed = [await start(i) for i in range(64)]
    first = [p for p in placed if p.runtime is placed[0].runtime]
    assert len(first) == int((1024 - 230) / 14.4)


@pytest.mark.asyncio
async def test_rf_row_114_a_returning_chat_leaves_an_engine_that_filled_up(table, start, record):
    heavy = record("heavy", _said(3000))
    first = await start("a", loads=record("a", _said(2000)))
    back = await start("b", loads=heavy)
    assert back.runtime is not first.runtime
    # It left; meanwhile the engine it would go back to took other history.
    await table.release(back.lease)
    back.runtime._session_queues.clear()
    other = await start("c", loads=record("c", _said(1900)))
    assert other.runtime is not first.runtime
    again = await start("b", loads=heavy)
    assert again.runtime not in (first.runtime, other.runtime)


@pytest.mark.asyncio
async def test_rf_row_114_a_worker_founds_past_full_heaps_with_the_room_short(
    table, start, budget, record
):
    """Its key has engines with leases free and none it can join, so it takes the floor
    founding instead of waiting behind them."""
    first = await start("a", loads=record("a", _said(3900)), person=False)
    budget.room, budget.reading_at = 0.0, 30.0
    second = await start("b", person=False)
    assert second.runtime is not first.runtime
    # And the sibling takes the next one: it has room in both.
    assert (await start("c", person=False)).runtime is second.runtime


@pytest.mark.asyncio
async def test_rf_row_114_a_heavy_worker_founds_where_a_light_one_could_join(
    table, start, budget, record
):
    first = await start("a", loads=record("a", _said(3000)), person=False)
    budget.room, budget.reading_at = 0.0, 30.0
    heavy = await start("b", loads=record("b", _said(3000)), person=False)
    assert heavy.runtime is not first.runtime


@pytest.mark.asyncio
async def test_rf_row_114_starts_with_no_session_yet_count_beside_the_open_ones(table, start):
    """Sub-agents are sessions with no lease, so they hid as many starts from the estimate."""
    first = await start("a", person=False)
    entry = table._entries[0]
    first.runtime._session_queues.update({f"sess_sub-{i}": object() for i in range(9)})
    before = table.heap.estimate_mib(entry)
    table._mint(entry, "dashboard:chat-b-1", cap=64, joined=True)
    chat = engine_heap_fabric.SESSION_MIB + engine_heap_fabric.TURN_MIB
    assert table.heap.estimate_mib(entry) == pytest.approx(before + chat)


@pytest.mark.asyncio
async def test_rf_row_114_history_an_open_chat_adds_counts(table, start, record):
    first = await start("a", loads=record("a", _said(2)))
    assert (await start("b")).runtime is first.runtime
    record("a", _said(2), _said(3900))
    assert (await start("c")).runtime is not first.runtime


@pytest.mark.asyncio
async def test_rf_row_114_a_compaction_voids_what_came_before(table, start, record):
    """2,000 turns: a 44 MiB file, 3.4 MiB of heap."""
    sid = record("a", _said(3900), _COMPACTED, _said(2))
    first = await start("a", loads=sid)
    assert table.heap._carried(sid) == pytest.approx(2, abs=0.2)
    assert (await start("b")).runtime is first.runtime


def test_rf_row_114_text_outside_ascii_takes_two_heap_bytes_a_character(tmp_path):
    path = tmp_path / "messages.jsonl"
    row = {"payload": {"content": "\u4e2d" * _MIB, "images": [{"data": "A" * _MIB}]}}
    path.write_text(json.dumps(row, ensure_ascii=False) + "\n", encoding="utf-8")
    history = engine_heap_fabric._History(path)
    history.refresh()
    assert history.mib == pytest.approx(3, abs=0.01)


def test_a_character_outside_the_bmp_takes_four_heap_bytes():
    assert engine_heap_fabric._heap_bytes("\U0001f600" * 10) == 40
    assert engine_heap_fabric._heap_bytes("\ud83d" * 10) == 20


def test_a_row_nested_too_deep_to_walk_is_estimated_by_its_size(tmp_path):
    """The parser takes a row the walk cannot; an estimate never fails a start."""
    depth = sys.getrecursionlimit() * 3 // 4
    row = json.dumps({"content": "\u4e2d" * _MIB}, ensure_ascii=False)
    row = row[:-1] + ', "schema": ' + "[" * depth + "]" * depth + "}"
    path = tmp_path / "messages.jsonl"
    path.write_bytes((row + "\n").encode("utf-8"))
    history = engine_heap_fabric._History(path)
    history.refresh()
    assert history.live == 2 * path.stat().st_size


def test_rf_row_114_a_row_still_being_written_is_read_once_whole(tmp_path):
    path = tmp_path / "messages.jsonl"
    row = json.dumps(_said(2, _MIB)) + "\n"
    path.write_text(row + row[: _MIB // 2], encoding="utf-8")
    history = engine_heap_fabric._History(path)
    history.refresh()
    assert history.mib == pytest.approx(2, abs=0.01)
    path.write_text(row + row, encoding="utf-8")
    history.refresh()
    assert history.mib == pytest.approx(4, abs=0.01)


@pytest.mark.parametrize("memory, heap", [(2048, 1024), (4096, 2048), (12288, 2048), (15360, 4096)])
def test_rf_row_114_the_heap_limit_node_takes(memory, heap):
    assert engine_heap_fabric.default_heap_mib(memory) == heap


@pytest.mark.asyncio
async def test_rf_row_114_a_record_that_cannot_be_read_fails_no_start(table, start):
    first = await start("a", loads="sess_gone")
    assert (await start("b", loads="../../etc")).runtime is first.runtime


@pytest.mark.asyncio
async def test_a_look_reads_the_store_once_for_all_the_sessions_without_a_record(
    table, start, record, monkeypatch
):
    """Hundreds of opened sessions wait for their first request with nothing on disk yet."""
    for n in range(30):
        await start(n)
    record("other", _said(1))
    listed: list[str] = []
    scandir = os.scandir
    monkeypatch.setattr(os, "scandir", lambda at=".": listed.append(str(at)) or scandir(at))
    await table.heap.measure(table._entries)
    assert len([at for at in listed if "sessions" in at]) == 1


@pytest.mark.asyncio
async def test_a_new_chat_waits_for_no_slow_look_at_the_others(table, start, record, monkeypatch):
    """The look at the sessions already open goes on in its thread, one at a time."""
    monkeypatch.setattr(engine_heap_fabric, "_LOOK_WAIT_SECS", 0.0)
    loop, begun, go = asyncio.get_running_loop(), asyncio.Event(), threading.Event()
    looks: list[Path] = []
    refresh = engine_heap_fabric._History.refresh

    def held(history: engine_heap_fabric._History) -> None:
        if slow in str(history.path):
            looks.append(history.path)
            loop.call_soon_threadsafe(begun.set)
            assert go.wait(default_timeout())
        refresh(history)

    slow = record("slow", _said(2))
    first = await start("a", loads=slow)
    record("slow", _said(2), _said(3900))
    monkeypatch.setattr(engine_heap_fabric._History, "refresh", held)
    try:
        for name in ("b", "c", "d"):
            assert (await start(name)).runtime is first.runtime, "by the last readings"
        await finished(begun.wait(), "the look began")
        assert len(looks) == 1
    finally:
        go.set()
    await finished(async_wait_until(lambda: table.heap._look is None), "the look ended")
    assert (await start("e")).runtime is not first.runtime, "its readings count once it ends"


@pytest.mark.asyncio
async def test_a_look_that_fails_ends_and_the_next_one_reads(table, start, record, monkeypatch):
    sid = record("a", _said(2))
    first = await start("a", loads=sid)

    def broken(*_args: object) -> None:
        raise RuntimeError("no look")

    with monkeypatch.context() as patched:
        patched.setattr(engine_heap_fabric, "_read_histories", broken)
        assert (await start("b")).runtime is first.runtime
    record("a", _said(2), _said(3900))
    assert (await start("c")).runtime is not first.runtime


@fabric
def test_rf_row_114_no_heap_flag_is_added_on():
    """Measured: the default holds 64 chats, and a raised one leaves memory resident."""
    argv = build_kas_bundle_argv("/n/node", "/e/acp-server.js", environ={})
    assert not [arg for arg in argv if "old-space" in arg]


def test_rf_row_114_no_heap_flag_is_added_off():
    argv = build_kas_bundle_argv("/n/node", "/e/acp-server.js", environ={})
    assert not [arg for arg in argv if "old-space" in arg]


class _Exited:
    recording_allowed = False
    _stderr_lines: list[str] = []

    def __init__(self) -> None:
        self.pid = UNALLOCATABLE_PID


@fabric
@pytest.mark.parametrize(
    "line",
    [
        "FATAL ERROR: Reached heap limit Allocation failed - JavaScript heap out of memory",
        " 4: 0xe3 node::OOMErrorHandler(char const*, v8::OOMDetails const&) [node]\n"
        " 5: 0x11 v8::Utils::ReportOOMFailure v8::internal::V8::FatalProcessOutOfMemory [node]",
    ],
)
def test_rf_row_114_a_heap_full_exit_has_its_own_reason(line):
    engine = _Exited()
    assert runtime_liveness._exit_reason(engine, 1) == "process exited (rc=1)"
    engine_heap_fabric.note_stderr(engine, line)
    assert runtime_liveness._exit_reason(engine, 1) == (
        "process exited (rc=1): the engine's JavaScript heap was full"
    )
    engine.pid += 1  # the same handle, started again
    assert runtime_liveness._exit_reason(engine, 1) == "process exited (rc=1)"


def test_rf_row_114_off_the_reason_is_mains(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    engine = _Exited()
    engine_heap_fabric.note_stderr(engine, "JavaScript heap out of memory")
    assert runtime_liveness._exit_reason(engine, 1) == "process exited (rc=1)"


# -- row 52: a host with no memory reading --


@pytest.mark.asyncio
async def test_rf_row_52_with_no_reading_the_ceiling_counts_every_key(
    table, start, budget, monkeypatch
):
    monkeypatch.setattr(rof, "engine_ceiling", lambda: 2)
    budget.unread_host = True
    budget.reading_at = 30.0
    first = await start("a", person=False, key="k1")
    await start("b", person=False, key="k2")
    # A third key has no engine to join: one a reading may still found, the next waits.
    await start("c", person=False, key="k3")
    with pytest.raises(_Parked):
        await start("d", person=False, key="k4")
    budget.reading_at = 60.0
    await start("d", person=False, key="k4")
    # A key with an engine joins it; a person's start is never held.
    assert (await start("e", person=False, key="k1")).runtime is first.runtime
    await start("f", person=True, key="k5")


@pytest.mark.asyncio
@pytest.mark.parametrize("unread", [True, False])
@pytest.mark.parametrize("step", ["subagent:", "wf:"])
async def test_rf_row_52_at_the_ceiling_a_step_joins_its_keys_engine(
    table, place, budget, monkeypatch, step, unread
):
    """Two steps an engine is where the next would found one. Parked instead, it could wait
    for good: the two on that engine may be the parents that wait for it."""
    monkeypatch.setattr(rof, "engine_ceiling", lambda: 4 if unread else 1)
    budget.unread_host = unread
    for i in range(3):
        await place(f"k{i}", f"cron:{i}")
    placed = [await place("w", f"{step}{i}") for i in range(5)]
    assert len({id(got.runtime) for got in placed}) == 1


@pytest.mark.asyncio
async def test_rf_row_52_an_engine_that_holds_the_session_is_no_place_for_its_second_start(
    table, place, budget, monkeypatch
):
    """The first start may be released only once the second is up, so it founds, one a
    reading, as a start whose key has no engine does."""
    monkeypatch.setattr(rof, "engine_ceiling", lambda: 2)
    budget.unread_host = True
    first = await place("k0", "cron:a")
    await place("k1", "cron:b")
    budget.reading_at = 30.0
    assert (await place("k0", "cron:a")).runtime is not first.runtime
    with pytest.raises(_Parked):
        await place("k1", "cron:b")


@pytest.mark.asyncio
async def test_rf_row_52_a_stuck_launch_is_no_place_to_wait_for(table, place, budget, monkeypatch):
    monkeypatch.setattr(rof, "engine_ceiling", lambda: 1)
    budget.unread_host = True
    budget.reading_at = 30.0
    launch = rof._Founding(
        key="k0", done=asyncio.get_running_loop().create_future(), sessions=["cron:a"], cap=64
    )
    table._foundings.append(launch)
    with pytest.raises(_Parked):
        # A launch under way is waited for: here its burst is full.
        launch.sessions = [f"cron:{i}" for i in range(rof.start_burst())]
        await place("k0", "cron:b")
    launch.stuck = True
    assert (await place("k0", "cron:b")).runtime.is_alive()


@pytest.mark.asyncio
async def test_rf_row_52_with_a_reading_the_ceiling_is_a_keys_own(table, start, monkeypatch):
    monkeypatch.setattr(rof, "engine_ceiling", lambda: 2)
    for i in range(6):
        await start(i, person=False, key=f"k{i}")
    assert len(table._entries) == 6


@fabric
def test_rf_row_52_the_budget_says_when_its_host_is_unread(monkeypatch):
    from kiro_crew import platform_compat

    budget = agent_budget.AgentBudget(read_free=lambda: 50, read_machine=lambda: 100)
    monkeypatch.setattr(platform_compat, "IS_MACOS", False)
    monkeypatch.setattr(budget.capacity, "below_line", lambda: False)
    assert budget.unread_host is False, "no reading was due yet"
    budget.limit()
    assert budget.unread_host is False
    monkeypatch.setattr(platform_compat, "IS_MACOS", True)
    budget._limit = None
    budget.limit()
    assert budget.unread_host is True


@pytest.mark.asyncio
async def test_rf_row_52_with_no_reading_a_busy_engine_still_opens_another(
    table, start, budget, monkeypatch
):
    """The spread of one key's burst stays that key's, whatever other keys run."""
    monkeypatch.setattr(rof, "burst_processes", lambda: 2)
    budget.unread_host = True
    for i in range(2):
        await start(f"w{i}", person=False, key=f"w{i}")
    first = await start("a")
    first.runtime._turn_active_sessions = {f"s{i}" for i in range(rof.BUSY_TURNS)}
    assert (await start("b")).runtime is not first.runtime


@pytest.fixture
def unread_budget(table, budget, monkeypatch):
    """The real budget on a host whose free memory is never read, on a clock the test moves;
    nothing but the lease table asks it for a reading."""
    clock = [1000.0]
    real = agent_budget.AgentBudget(read_free=lambda: 50, read_machine=lambda: 100)
    monkeypatch.setattr(platform_compat, "IS_MACOS", True)
    monkeypatch.setattr(agent_budget, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(agent_budget, "AGENT_BUDGET", real)
    monkeypatch.setattr(rof, "engine_ceiling", lambda: 2)
    real.limit()  # the first claim's
    assert real.unread_host is True
    return clock


async def _background_keys(table, monkeypatch, keys: int):
    """One background start for each of *keys* keys; answers its tasks and a function that
    wakes the parked ones, as their bound does, and waits until each is placed or parked."""
    offsets = itertools.count(1)
    changed = asyncio.Event()
    waiters: list[asyncio.Future] = []

    async def park(*_args: object) -> bool:
        waiters.append(asyncio.get_running_loop().create_future())
        changed.set()
        await waiters[-1]
        return True

    monkeypatch.setattr(rof.FabricRuntimeOwnership, "_park", park)

    async def one(key: str) -> None:
        async def spawn():
            return _Runtime(next(offsets))

        try:
            await table.acquire(key, f"cron:{key}", spawn, cap=64)
        finally:
            changed.set()

    tasks = [_as_class(False, one(f"k{i}")) for i in range(keys)]

    async def look() -> int:
        woken, waiters[:] = list(waiters), []
        for waiter in woken:
            waiter.set_result(None)
        while sum(t.done() for t in tasks) + len(waiters) < keys:
            changed.clear()
            await finished(changed.wait(), "every start placed or parked")
        return sum(t.done() for t in tasks)

    return tasks, look


async def _ended(tasks) -> None:
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_rf_row_52_held_starts_take_the_reading_that_lets_them_found(
    table, unread_budget, monkeypatch
):
    """Two engines reach the ceiling, then one key a reading, with no claim to take one."""
    tasks, look = await _background_keys(table, monkeypatch, 6)
    try:
        placed = [await look()]
        assert await look() == placed[0], "no reading was due"
        for _ in range(3):
            unread_budget[0] += agent_budget.LIMIT_TTL_SECS + 1
            placed.append(await look())
        assert placed == [3, 4, 5, 6]
    finally:
        await _ended(tasks)


@pytest.mark.asyncio
async def test_rf_row_52_a_start_held_past_the_bound_founds_a_few_a_reading(
    table, unread_budget, monkeypatch
):
    """A holder may be waiting for the held one, so the wait has the end it has elsewhere."""
    tasks, look = await _background_keys(table, monkeypatch, 12)
    try:
        assert await look() == 3
        held = rof.FabricRuntimeOwnership.FLOOR_HOLD_READINGS * agent_budget.LIMIT_TTL_SECS
        unread_budget[0] += held + 1
        few = rof.FabricRuntimeOwnership.OVERDUE_FOUNDINGS
        assert await look() == 3 + 1 + few  # the reading's own one, then those past the bound
        unread_budget[0] += agent_budget.LIMIT_TTL_SECS + 1
        assert await look() == 3 + 1 + 2 * few == len(tasks)
    finally:
        await _ended(tasks)


# -- row 60: warm spares below main's critical line --


@pytest.mark.asyncio
async def test_rf_row_60_a_host_short_of_memory_ends_every_spare(table, start, monkeypatch):
    monkeypatch.setattr(runtime_spare, "PRESSURE_CHECK_SECS", 0.0)
    monkeypatch.setattr(rof, "spread_processes", lambda: 4)
    loop, on_loop = asyncio.get_running_loop(), threading.get_ident()
    looked: asyncio.Queue[None] = asyncio.Queue()
    short = threading.Event()

    def memory_short() -> bool:
        assert threading.get_ident() != on_loop, "the host was read on the loop"
        loop.call_soon_threadsafe(looked.put_nowait, None)
        return short.is_set()

    monkeypatch.setattr(runtime_spare, "_memory_short", memory_short)
    spares = [await start(i, key=f"k{i}") for i in range(2)]
    busy = await start("busy", key="k9")
    for spare in spares:
        assert await table.release(spare.lease, keep_spare=True) is None
    for _ in range(3):
        await finished(looked.get(), "a look at the host")
    assert [s.runtime.killed for s in spares] == [[], []], "above the line they stay"
    short.set()
    for spare in spares:
        await finished(spare.runtime.ended.wait(), "the spare ended")
        assert spare.runtime.killed == ["host memory short"]
    assert busy.runtime.is_alive(), "only an engine nobody is on goes"
    await finished(table.spare_watch, "the watch, with no spare left")
    # A new one is looked at as it is kept, not a whole pace later.
    never = 1e6
    monkeypatch.setattr(runtime_spare, "PRESSURE_CHECK_SECS", never)  # flake-ok: never waited
    assert await table.release(busy.lease, keep_spare=True) is None
    await finished(busy.runtime.ended.wait(), "the new spare ended")


@pytest.mark.asyncio
async def test_rf_row_60_a_shutdown_ends_the_watch_and_a_failed_look_does_not(
    table, start, monkeypatch
):
    monkeypatch.setattr(runtime_spare, "PRESSURE_CHECK_SECS", 0.0)
    monkeypatch.setitem(runtime_spare._state, "closing", False)
    loop = asyncio.get_running_loop()
    looked: asyncio.Queue[None] = asyncio.Queue()

    def unread() -> bool:
        loop.call_soon_threadsafe(looked.put_nowait, None)
        raise OSError("no reading")

    monkeypatch.setattr(runtime_spare, "_memory_short", unread)
    spare = await start("a")
    assert await table.release(spare.lease, keep_spare=True) is None
    for _ in range(3):
        await finished(looked.get(), "a look at the host")
    assert spare.runtime.is_alive()
    watch = table.spare_watch
    await finished(runtime_spare.kill_spares(table), "the shutdown")
    assert spare.runtime.killed == ["graceful shutdown"]
    await finished(asyncio.wait({watch}), "the watch")
    assert watch.done()


@fabric
@pytest.mark.parametrize("free_mb, short", [(1024.0, True), (4096.0, False)])
def test_rf_row_60_the_line_is_mains_critical_line(monkeypatch, free_mb, short):
    from kiro_crew import platform_compat
    from kiro_crew.fabric_engine_capacity import EngineCapacity

    monkeypatch.setattr(platform_compat, "IS_MACOS", False)
    capacity = EngineCapacity(lambda: free_mb, lambda: 2048.0)
    monkeypatch.setattr(agent_budget.AGENT_BUDGET, "capacity", capacity)
    assert _MEMORY_SHORT() is short


# -- row 19: who the OOM killer takes first --


_SCOPED = ["/usr/bin/systemd-run", "--user", "--scope", "-p", "CPUWeight=100", "--", "kas", "a b"]


@pytest.mark.asyncio
@fabric
@pytest.mark.parametrize("person", [True, False])
async def test_rf_row_19_only_a_background_engine_goes_first(person):
    class _Host:
        async def _to_thread_guarding_sandbox(self, call, *args):
            return call(*args)

    launch = launch_fabric.scope_argv(
        _Host(), ACP_BACKEND_KAS, lambda argv: [*_SCOPED[:6], *argv], _SCOPED[6:]
    )
    argv, background = await _as_class(person, launch)
    assert background is not person
    assert ("oom_score_adj" in " ".join(argv)) is background
    assert argv[-2:] == _SCOPED[6:]


def test_rf_row_19_with_no_scope_the_launch_is_as_it_was():
    """``session_host``'s unscoped profile already starts every engine at the top score."""
    assert launch_fabric.ends_first(["kas", "acp"]) == ["kas", "acp"]
    assert launch_fabric.ends_first(["kas", "--", "x"]) == ["kas", "--", "x"]


@pytest.mark.skipif(sys.platform != "linux", reason="oom_score_adj is Linux's")
def test_rf_row_19_the_score_is_raised_and_the_command_runs_as_given():
    command = launch_fabric.ends_first(
        ["run", "--scope", "--", shutil.which("cat") or "cat", "/proc/self/oom_score_adj"]
    )[3:]
    before = int(Path("/proc/self/oom_score_adj").read_text(encoding="utf-8"))
    ran = subprocess.run(
        command, capture_output=True, text=True, encoding="utf-8", timeout=default_timeout()
    )
    assert int(ran.stdout) == min(1000, before + launch_fabric.BACKGROUND_OOM_POINTS)
    odd = launch_fabric.ends_first(["run", "--scope", "--", "printf", "%s|", "a b", "$x", ""])[3:]
    ran = subprocess.run(
        odd, capture_output=True, text=True, encoding="utf-8", timeout=default_timeout()
    )
    assert ran.stdout == "a b|$x||"


@pytest.mark.asyncio
async def test_an_engine_at_a_lowered_cap_is_no_reason_to_hold_a_worker(table, place, budget):
    """It takes no more starts, so with the room short the worker founds the floor's engine."""
    full = [await place("k", f"dashboard:chat-{i}-1") for i in range(4)]
    assert len({got.runtime for got in full}) == 1
    budget.room = rof.ENGINE_COST_MB - 1
    got = await place("k", "dashboard:chat-late-1", 4)
    assert got.runtime is not full[0].runtime


@pytest.mark.asyncio
async def test_starts_of_a_harness_with_no_heap_reading_are_forgotten(table, monkeypatch):
    """A gateway whose engines are not KAS takes no full look, which drops the old names."""
    now = [1000.0]
    monkeypatch.setattr(engine_heap_fabric, "time", SimpleNamespace(monotonic=lambda: now[0]))
    for n in range(50):
        await table.heap.measure([], f"dashboard:chat-{n}-1", f"thread-{n}")
        now[0] += engine_heap_fabric._ARRIVING_SECS / 10
    assert len(table.heap.arriving) <= 11
