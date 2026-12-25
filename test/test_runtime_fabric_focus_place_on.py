"""With the runtime fabric on, a pre-warm that would found a process waits for a place
in ``chat_eager_spawn_fabric.place_sem()`` instead of being skipped at the cap. These
pin who takes a freed place: a focused chat and a FOREGROUND start go before every
BACKGROUND start queued ahead of them, as main serves them (main skips those
BACKGROUND starts), and every permit comes back at the class it was taken at.

Main's four focus-permit tests (``test_eager_spawn_slot_frames.py``,
``test_eager_spawn_admission.py``) are kept line for line with only the permit swapped
(``chat_runner._eager_spawn_sem`` -> ``place_sem()``, ``acquire()`` ->
``acquire(priority)``, ``release()`` -> ``release(priority)``). The switch is turned
on here, so the file passes in an off run and in a truly-on run.
"""

from __future__ import annotations

import asyncio
import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import test_eager_spawn_admission as adm_mod
import test_eager_spawn_slot_frames as sf_mod
from eager_spawn_helpers import (  # noqa: F401
    _cfg,
    _fresh_eager_spawn_sem,
    _isolate_armed_registry,
    _mock_state,
    _native_resume_cfg,
    _pin_prewarm_allowance,
    _prime,
)

from kiro_crew import runtime_ownership
from kiro_crew.dashboard import chat_eager_spawn_fabric as fab
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.chat_turn.eager_spawn import _eager_spawn
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.start_priority import StartPriority
from kiro_crew.testing.wait import async_wait_until, await_until

BG = StartPriority.BACKGROUND
FG = StartPriority.FOREGROUND


@pytest.fixture(autouse=True)
def _fresh_place(runtime_fabric_on, _floor_monkeypatch):
    assert os.environ.get("KIROCREW_RUNTIME_FABRIC") == "1"
    from kiro_crew.edition_locks import runtime_fabric_on as _on

    assert _on()
    _floor_monkeypatch.setattr(fab, "_SEM", None)
    _floor_monkeypatch.setattr(runtime_ownership, "_FABRIC_TABLE", [])
    yield


def _record(monkeypatch, sem, waiting):
    """Record the eager-spawn task (not the inner acquire task) that enters the
    fabric's wait for a place while every founding permit is held."""
    inner = fab._start_place

    async def recording_start_place(priority, **_known):
        if sem.locked(priority):
            waiting.append(asyncio.current_task())
        return await inner(priority)

    monkeypatch.setattr(fab, "_start_place", recording_start_place)
    return sem.acquire


async def _hold_every_place(monkeypatch, slots):
    from kiro_crew.dashboard.ws import _handle_slot_focused

    monkeypatch.setattr(chat_runner, "_EAGER_SPAWN_DEBOUNCE_SECS", 0)
    monkeypatch.setattr(chat_runner, "_prewarm_allowance", lambda: 3)
    state = _mock_state(slots["t1"])
    state.get_slot = MagicMock(side_effect=slots.get)
    state.sessions.has_session = MagicMock(return_value=False)
    starts: asyncio.Queue[str] = asyncio.Queue()
    finish = asyncio.Event()

    async def load(session_key, *_args, **_kwargs):
        starts.put_nowait(session_key)
        await finish.wait()
        return MagicMock(), True, True

    state.sessions.get_or_create = AsyncMock(side_effect=load)
    sem = fab.place_sem()
    waiting: list[asyncio.Task] = []
    _record(monkeypatch, sem, waiting)
    _prime(True)
    first = _handle_slot_focused(state, "t1", None, owner=True)
    await asyncio.wait_for(starts.get(), timeout=30.0)
    second = _handle_slot_focused(state, "t2", first, owner=True)
    await asyncio.wait_for(starts.get(), timeout=30.0)
    assert chat_runner.eager_spawn_is_starting(first)
    assert chat_runner.eager_spawn_is_starting(second)
    assert sem.locked(BG)
    return state, (first, second), second, starts, finish, waiting


_settle = sf_mod.TestSlotFocusedFrame._settle


@pytest.mark.asyncio
async def test_on_a_focus_waiting_for_a_place_is_cancelled_by_the_next_focus(monkeypatch):
    from kiro_crew.dashboard.ws import _handle_slot_focused

    slots = {key: _ChatSlot(key) for key in ("t1", "t2", "t3")}
    with patch.object(chat_runner.KiroCrewConfig, "load", _native_resume_cfg()):
        state, kept, prev, starts, finish, waiting = await _hold_every_place(monkeypatch, slots)
        third = _handle_slot_focused(state, "t3", prev, owner=True)
        assert third is not None
        try:
            await async_wait_until(lambda: third in waiting or third.done())
            assert not chat_runner.eager_spawn_is_starting(third)
            assert _handle_slot_focused(state, None, third, owner=True) is None
            assert third.cancelling()
        finally:
            await _settle(slots, (*kept, third), finish)
        assert third.cancelled()
        assert starts.empty()
        assert fab.place_sem()._value == chat_runner._EAGER_SPAWN_MAX_CONCURRENT


@pytest.mark.asyncio
async def test_on_kept_starts_holding_every_place_do_not_skip_the_focused_chat(monkeypatch):
    from kiro_crew.dashboard.ws import _handle_slot_focused

    slots = {key: _ChatSlot(key) for key in ("t1", "t2", "t3", "n")}
    with patch.object(chat_runner.KiroCrewConfig, "load", _native_resume_cfg()):
        state, kept, prev, starts, finish, waiting = await _hold_every_place(monkeypatch, slots)
        third = _handle_slot_focused(state, "t3", prev, owner=True)
        new_chat = chat_runner.schedule_eager_spawn(
            state, slots["n"], start_priority=StartPriority.FOREGROUND, debounce=0.0
        )
        assert third is not None and new_chat is not None
        try:
            await async_wait_until(lambda: len(waiting) == 2 or third.done() or new_chat.done())
            assert not third.done()
            assert not new_chat.done()
            assert set(waiting) == {third, new_chat}
        finally:
            await _settle(slots, (*kept, third, new_chat), finish)
        assert fab.place_sem()._value == chat_runner._EAGER_SPAWN_MAX_CONCURRENT
        started = {
            await asyncio.wait_for(starts.get(), timeout=30.0),
            await asyncio.wait_for(starts.get(), timeout=30.0),
        }
        assert started == {
            chat_runner.effective_session_key(slots["t3"]),
            chat_runner.effective_session_key(slots["n"]),
        }


@pytest.mark.asyncio
async def test_on_a_focus_after_a_cancelled_waiter_gets_a_place_and_runs(monkeypatch):
    from kiro_crew.dashboard.ws import _handle_slot_focused

    slots = {key: _ChatSlot(key) for key in ("t1", "t2", "t3", "t4")}
    with patch.object(chat_runner.KiroCrewConfig, "load", _native_resume_cfg()):
        state, kept, prev, starts, finish, waiting = await _hold_every_place(monkeypatch, slots)
        third = _handle_slot_focused(state, "t3", prev, owner=True)
        assert third is not None
        fourth = None
        try:
            await async_wait_until(lambda: third in waiting or third.done())
            assert not third.done()
            fourth = _handle_slot_focused(state, "t4", third, owner=True)
            assert fourth is not None and fourth is not third
            assert third.cancelling()
            await async_wait_until(lambda: fourth in waiting or fourth.done())
            assert not fourth.done()
        finally:
            await _settle(slots, (*kept, third, *([fourth] if fourth else [])), finish)
        assert third.cancelled()
        assert not fourth.cancelled()
        assert await asyncio.wait_for(starts.get(), timeout=30.0) == (
            chat_runner.effective_session_key(slots["t4"])
        )
        assert starts.empty()
        assert fab.place_sem()._value == chat_runner._EAGER_SPAWN_MAX_CONCURRENT


@pytest.mark.asyncio
async def test_on_a_focused_worker_start_closed_while_it_waits_for_a_place_returns(monkeypatch):
    from kiro_crew.dashboard import crewmate_worktree_scope
    from kiro_crew.mate_worker import MATE_WORKER_AGENT

    slot = _ChatSlot("w1")
    slot.agent = MATE_WORKER_AGENT
    slots = {"w1": slot}
    state = _mock_state(slot)
    state.get_slot = MagicMock(side_effect=slots.get)
    settled = asyncio.Event()

    async def settle(_state, _slot):
        settled.set()
        return True

    monkeypatch.setattr(crewmate_worktree_scope, "settle_worker_project", settle)
    reads: list[str] = []
    project = _ChatSlot.project

    def read_project(self):
        if self is slot and settled.is_set():
            reads.append(self.key)
        return project.fget(self)

    monkeypatch.setattr(_ChatSlot, "project", property(read_project, project.fset))
    consume = AsyncMock()
    monkeypatch.setattr(chat_runner, "_consume_pending_reset", consume)
    sem = fab.place_sem()
    waiting_list: list = []
    acquire = _record(monkeypatch, sem, waiting_list)
    for _ in range(chat_runner._EAGER_SPAWN_MAX_CONCURRENT):
        await acquire(BG)
    held = chat_runner._EAGER_SPAWN_MAX_CONCURRENT
    bindings = adm_mod.TestPrewarmAdmission._bindings()
    try:
        with (
            patch.object(chat_runner.KiroCrewConfig, "load", _cfg(True)),
            patch.object(chat_runner, "resolve_agent_bindings", return_value=bindings),
        ):
            task = asyncio.ensure_future(
                _eager_spawn(state, slot, allow_resume=True, focus_resume=True)
            )
            await async_wait_until(lambda: bool(waiting_list) or task.done())
            assert settled.is_set()
            assert not task.done()
            reads.clear()  # its folder, for the place it asks: read while it was still open
            del slots["w1"]
            for _ in range(held):
                sem.release(BG)
            held = 0
            await await_until(task)
    finally:
        for _ in range(held):
            sem.release(BG)
    assert reads == []
    consume.assert_not_awaited()
    state.sessions.get_or_create.assert_not_awaited()
    assert sem._value == chat_runner._EAGER_SPAWN_MAX_CONCURRENT
    assert chat_runner._armed_prefetches == {}


@pytest.mark.asyncio
async def test_on_extra_focus_after_queued_background_starts_gets_the_next_place(monkeypatch):
    """BACKGROUND starts queued before the focus do not take the first place freed:
    main skips those at the cap, so a focus never waits behind them there. The order
    asserted is the one places are given in: a start's later reads run off the loop, so
    the order the starts themselves begin in says nothing about the queue."""
    from kiro_crew.dashboard.ws import _handle_slot_focused

    slots = {key: _ChatSlot(key) for key in ("t1", "t2", "b1", "b2", "t3")}
    with patch.object(chat_runner.KiroCrewConfig, "load", _native_resume_cfg()):
        state, kept, prev, starts, finish, waiting = await _hold_every_place(monkeypatch, slots)
        placed: list[asyncio.Task] = []
        wait_for_place = fab._start_place

        async def noting_start_place(priority, **_known):
            joined = await wait_for_place(priority)
            placed.append(asyncio.current_task())
            return joined

        monkeypatch.setattr(fab, "_start_place", noting_start_place)
        bgs = [
            chat_runner.schedule_eager_spawn(state, slots[k], debounce=0.0) for k in ("b1", "b2")
        ]
        await async_wait_until(lambda: len(waiting) == 2)
        third = _handle_slot_focused(state, "t3", prev, owner=True)
        await async_wait_until(lambda: third in waiting or third.done())
        try:
            finish.set()
            began = {await asyncio.wait_for(starts.get(), timeout=30.0) for _ in range(3)}
        finally:
            await _settle(slots, (*kept, *bgs, third), finish)
        assert placed[0] is third
        assert set(placed[1:]) == set(bgs)
        assert began == {chat_runner.effective_session_key(slots[k]) for k in ("t3", "b1", "b2")}
        assert starts.empty()
    assert fab.place_sem()._value == chat_runner._EAGER_SPAWN_MAX_CONCURRENT


def _assert_every_permit_back(sem):
    assert sem._value == chat_runner._EAGER_SPAWN_MAX_CONCURRENT
    assert sem._held == {FG: 0, BG: 0}
    assert sem.queued == 0


async def _hold_places_directly(monkeypatch, slots):
    """Every place held by the test itself at BACKGROUND, and starts that finish at
    once, so freeing one place serves the waiters one by one in the order they win."""
    monkeypatch.setattr(chat_runner, "_EAGER_SPAWN_DEBOUNCE_SECS", 0)
    monkeypatch.setattr(chat_runner, "_prewarm_allowance", lambda: 10)
    state = _mock_state(next(iter(slots.values())))
    state.get_slot = MagicMock(side_effect=slots.get)
    state.sessions.has_session = MagicMock(return_value=False)
    starts: list[str] = []

    async def load(session_key, *_args, **_kwargs):
        starts.append(session_key)
        return MagicMock(), True, True

    state.sessions.get_or_create = AsyncMock(side_effect=load)
    sem = fab.place_sem()
    waiting: list[asyncio.Task] = []
    _record(monkeypatch, sem, waiting)
    _prime(True)
    for _ in range(chat_runner._EAGER_SPAWN_MAX_CONCURRENT):
        await sem.acquire(BG)
    return state, sem, starts, waiting


async def _wait_queued(sem, waiting, count, by_priority=None):
    """Wait until *count* starts are recorded AND their acquires are in the queue.

    The recorder appends before ``_start_place`` creates its ``sem.acquire`` task, so
    the row queues a loop turn later. With Windows' 15.6 ms clock a 10 ms poll is due
    in that same turn, so waiting on ``waiting`` alone can return before it queues."""

    def ready():
        if len(waiting) != count:
            return False
        if by_priority is not None:
            return sem.queued_by_priority() == by_priority
        return sem.queued == count

    await async_wait_until(ready, describe=lambda: (len(waiting), sem.queued_by_priority()))


async def _free_held_places(slots, sem, tasks):
    """Free one place, so the waiters start one after another, then the rest."""
    sem.release(BG)
    await _settle(slots, tasks, asyncio.Event())
    for _ in range(chat_runner._EAGER_SPAWN_MAX_CONCURRENT - 1):
        sem.release(BG)


@pytest.mark.asyncio
async def test_on_a_focus_and_a_foreground_start_go_before_background_in_arrival_order(
    monkeypatch,
):
    from kiro_crew.dashboard.ws import _handle_slot_focused

    slots = {key: _ChatSlot(key) for key in ("b1", "n", "t3")}
    with patch.object(chat_runner.KiroCrewConfig, "load", _native_resume_cfg()):
        state, sem, starts, waiting = await _hold_places_directly(monkeypatch, slots)
        b1 = chat_runner.schedule_eager_spawn(state, slots["b1"], debounce=0.0)
        await _wait_queued(sem, waiting, 1)
        n = chat_runner.schedule_eager_spawn(state, slots["n"], start_priority=FG, debounce=0.0)
        await _wait_queued(sem, waiting, 2)
        t3 = _handle_slot_focused(state, "t3", None, owner=True)
        await _wait_queued(sem, waiting, 3)
        assert sem.queued_by_priority() == (2, 1)
        await _free_held_places(slots, sem, (b1, n, t3))
    key = chat_runner.effective_session_key
    assert starts[:2] == [key(slots["n"]), key(slots["t3"])]
    assert set(starts) == {key(s) for s in slots.values()}
    _assert_every_permit_back(sem)


@pytest.mark.asyncio
async def test_on_a_second_focus_cancels_the_first_and_still_goes_before_background(
    monkeypatch,
):
    from kiro_crew.dashboard.ws import _handle_slot_focused

    slots = {key: _ChatSlot(key) for key in ("b1", "t3", "t4")}
    with patch.object(chat_runner.KiroCrewConfig, "load", _native_resume_cfg()):
        state, sem, starts, waiting = await _hold_places_directly(monkeypatch, slots)
        b1 = chat_runner.schedule_eager_spawn(state, slots["b1"], debounce=0.0)
        await _wait_queued(sem, waiting, 1)
        t3 = _handle_slot_focused(state, "t3", None, owner=True)
        await _wait_queued(sem, waiting, 2)
        t4 = _handle_slot_focused(state, "t4", t3, owner=True)
        assert t3.cancelling()
        # t3's acquire leaves the queue and t4's joins it: one focus, one background.
        await _wait_queued(sem, waiting, 3, by_priority=(1, 1))
        await _free_held_places(slots, sem, (b1, t3, t4))
    key = chat_runner.effective_session_key
    assert t3.cancelled()
    assert starts == [key(slots["t4"]), key(slots["b1"])]
    _assert_every_permit_back(sem)


@pytest.mark.asyncio
async def test_on_a_background_only_queue_keeps_its_arrival_order(monkeypatch):
    slots = {key: _ChatSlot(key) for key in ("b1", "b2", "b3")}
    with patch.object(chat_runner.KiroCrewConfig, "load", _native_resume_cfg()):
        state, sem, starts, waiting = await _hold_places_directly(monkeypatch, slots)
        tasks = []
        for k in slots:
            tasks.append(chat_runner.schedule_eager_spawn(state, slots[k], debounce=0.0))
            await _wait_queued(sem, waiting, len(tasks))
        assert sem.queued_by_priority() == (0, 3)
        await _free_held_places(slots, sem, tasks)
    key = chat_runner.effective_session_key
    assert starts == [key(slots[k]) for k in ("b1", "b2", "b3")]
    _assert_every_permit_back(sem)


class _Ownership:
    """A runtime table whose shared place opens when the test says so."""

    def __init__(self):
        self.free = False
        self.changed = asyncio.Event()

    def join_place_free(self, **_known):
        return self.free

    async def wait_for_place_change(self):
        await self.changed.wait()
        self.changed.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize("focus_resume", [True, False])
async def test_on_a_waiting_start_that_joins_a_shared_place_holds_no_permit(
    monkeypatch, focus_resume
):
    ownership = _Ownership()
    monkeypatch.setattr(fab, "table", lambda: ownership)
    sem = fab.place_sem()
    for _ in range(sem.limit):
        await sem.acquire(BG)
    joined: list[bool] = []

    async def start():
        async with fab.start_place(BG, focus_resume) as joins_shared:
            joined.append(joins_shared is fab.join)

    task = asyncio.ensure_future(start())
    await async_wait_until(lambda: sem.queued == 1)
    assert sem.queued_by_priority() == ((1, 0) if focus_resume else (0, 1))
    ownership.free = True
    ownership.changed.set()
    await await_until(task)
    assert joined == [True]
    for _ in range(sem.limit):
        sem.release(BG)
    _assert_every_permit_back(sem)


@pytest.mark.asyncio
@pytest.mark.parametrize("focus_resume", [True, False])
@pytest.mark.parametrize("acquire_finished", [False, True])
async def test_on_a_start_cancelled_right_after_its_grant_gives_the_permit_back(
    monkeypatch, focus_resume, acquire_finished
):
    ownership = _Ownership()
    monkeypatch.setattr(fab, "table", lambda: ownership)
    sem = fab.place_sem()
    for _ in range(sem.limit):
        await sem.acquire(BG)
    entered = asyncio.Event()

    async def start():
        async with fab.start_place(BG, focus_resume):
            entered.set()

    task = asyncio.ensure_future(start())
    await async_wait_until(lambda: sem.queued == 1)
    sem.release(BG)
    if acquire_finished:
        # The inner acquire task resumes and completes; the start has not resumed yet.
        await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not entered.is_set()
    for _ in range(sem.limit - 1):
        sem.release(BG)
    _assert_every_permit_back(sem)


@pytest.mark.asyncio
async def test_on_a_held_focus_permit_is_released_at_the_class_it_was_taken_at(monkeypatch):
    ownership = _Ownership()
    monkeypatch.setattr(fab, "table", lambda: ownership)
    sem = fab.place_sem()
    async with fab.start_place(BG, True) as joins_shared:
        assert joins_shared is None
        assert sem._held == {FG: 1, BG: 0}
        await sem.acquire(BG)
    assert sem._held == {FG: 0, BG: 1}
    sem.release(BG)
    _assert_every_permit_back(sem)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("priority", "focus_resume"), [(BG, True), (BG, False), (FG, False)], ids=["focus", "bg", "fg"]
)
async def test_on_a_place_keeps_the_starts_own_class_for_what_reads_it(
    monkeypatch, priority, focus_resume
):
    """A focus waits at FOREGROUND in the place queue, but the start's own class (what
    its claim sets, and what the prediction and the turn admission read) stays its
    priority, with the person's placement beside it."""
    from kiro_crew import cpu_lane

    monkeypatch.setattr(fab, "table", lambda: MagicMock(join_place_free=lambda **_known: True))

    async def inside() -> tuple:
        async with fab.start_place(priority, focus_resume) as joins_shared:
            return (
                joins_shared is fab.join,
                cpu_lane.PRIORITY.get(),
                cpu_lane.PERSON_PLACEMENT.get(),
            )

    # A task of its own, so the context it sets ends with it.
    assert await asyncio.create_task(inside()) == (True, priority, focus_resume)
