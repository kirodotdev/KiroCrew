"""A pre-warm predicts its start's place in the engine class its claim will place it in.

Pins runtime-ownership.md, "People and background on their own engines": the owner's
reopen and a person's ``/clear`` respawn place on a person's engine, so the pre-warm's
prediction (``join_place_free``) asks about a person's engine too. A predicted join
takes no start permit and skips the memory admission, so a wrong answer founds an
engine past the admission, or waits for a permit it does not need.
"""

from __future__ import annotations

import asyncio
import itertools
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from eager_spawn_helpers import (  # noqa: F401 -- fixtures are used by name
    _bindings,
    _cfg,
    _isolate_armed_registry,
    _mock_state,
    _native_resume_cfg,
    _pin_prewarm_allowance,
)

from kiro_crew import cpu_lane
from kiro_crew import runtime_ownership as ro
from kiro_crew.dashboard import chat_eager_spawn_fabric, chat_runner
from kiro_crew.dashboard.chat_runner import _eager_spawn
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.start_priority import PrioritySemaphore, StartPriority
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import async_wait_until

#: The runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

#: The bound on every wait here: generous, so a slow CI host still passes.
_BOUND_SECS = 30.0
_PIDS = itertools.count(1)


class _Runtime:
    def __init__(self) -> None:
        self.pid = UNALLOCATABLE_PID + next(_PIDS)

    def is_alive(self) -> bool:
        return True


@pytest.fixture(autouse=True)
def _no_debounce(_floor_monkeypatch):
    _floor_monkeypatch.setattr(chat_runner, "_EAGER_SPAWN_DEBOUNCE_SECS", 0)
    _floor_monkeypatch.setattr(
        chat_eager_spawn_fabric, "_SEM", PrioritySemaphore(chat_runner._EAGER_SPAWN_MAX_CONCURRENT)
    )
    ro._reset_for_tests()
    yield
    ro._reset_for_tests()


async def _engine_with_room(person: bool) -> None:
    """One shared engine of *person*'s class, one chat on it, room for more."""
    priority = StartPriority.FOREGROUND if person else StartPriority.BACKGROUND
    previous = cpu_lane.PRIORITY.get()
    cpu_lane.PRIORITY.set(priority)
    try:
        runtime = _Runtime()

        async def spawn() -> _Runtime:
            return runtime

        placed = await ro.table().acquire("k", "dashboard:chat-5-5", spawn, cap=16)
    finally:
        cpu_lane.PRIORITY.set(previous)
    ro.table().mark_started(placed.lease)


def _sessions() -> MagicMock:
    sessions = MagicMock()
    sessions.get_or_create = AsyncMock(return_value=(MagicMock(), True, False))
    sessions.release = MagicMock()
    sessions.reset = AsyncMock()
    sessions.remove = AsyncMock()
    sessions.remove_if_unclaimed = AsyncMock(return_value=True)
    sessions.resumable_hint = MagicMock(return_value=True)
    return sessions


def _load(allow_resume: bool):
    """The config a pre-warm reads: a reopen's resume needs a native resume to run here."""
    return _native_resume_cfg() if allow_resume else _cfg(True)


def _person_starts():
    """The two starts that carry the flag: the owner's reopen and a person's /clear respawn."""
    return pytest.mark.parametrize("allow_resume", [True, False], ids=["reopen", "clear"])


async def _prewarm(*, focus_resume: bool, allow_resume: bool, allowance: int) -> MagicMock:
    slot = _ChatSlot("t1")
    state = _mock_state(slot)
    state.sessions = _sessions()
    with (
        patch.object(chat_runner.KiroCrewConfig, "load", _load(allow_resume)),
        patch.object(chat_runner, "resolve_agent_bindings", return_value=_bindings()),
        patch.object(chat_runner, "_prewarm_allowance", lambda: allowance),
    ):
        await asyncio.wait_for(
            _eager_spawn(state, slot, allow_resume=allow_resume, focus_resume=focus_resume),
            _BOUND_SECS,
        )
    return state.sessions


@_person_starts()
@pytest.mark.asyncio
async def test_a_persons_start_beside_only_background_room_is_admitted_as_a_founding(
    allow_resume,
):
    """Predicted to join the background engine, it would skip the memory admission and
    its claim would found a person's engine at an allowance of 0: it founds, so it is
    admitted as a founding, and at an allowance of 0 it does not start."""
    await _engine_with_room(person=False)
    sessions = await _prewarm(focus_resume=True, allow_resume=allow_resume, allowance=0)
    sessions.get_or_create.assert_not_awaited()


@_person_starts()
@pytest.mark.asyncio
async def test_a_persons_start_beside_a_persons_room_joins_without_a_permit(allow_resume):
    """Predicted to found a background engine, it would wait for a start permit with every
    permit held, though a person's engine has room: it joins that engine instead."""
    await _engine_with_room(person=True)
    for _ in range(chat_runner._EAGER_SPAWN_MAX_CONCURRENT):
        await chat_eager_spawn_fabric._SEM.acquire(StartPriority.BACKGROUND)
    slot = _ChatSlot("t1")
    state = _mock_state(slot)
    state.sessions = _sessions()
    with (
        patch.object(chat_runner.KiroCrewConfig, "load", _load(allow_resume)),
        patch.object(chat_runner, "resolve_agent_bindings", return_value=_bindings()),
        patch.object(chat_runner, "_prewarm_allowance", lambda: 0),
    ):
        task = asyncio.create_task(
            _eager_spawn(state, slot, allow_resume=allow_resume, focus_resume=True)
        )
        try:
            await async_wait_until(lambda: state.sessions.get_or_create.await_count == 1)
        finally:
            for _ in range(chat_runner._EAGER_SPAWN_MAX_CONCURRENT):
                chat_eager_spawn_fabric._SEM.release(StartPriority.BACKGROUND)
            await asyncio.wait_for(task, _BOUND_SECS)


@pytest.mark.asyncio
async def test_a_background_prewarm_predicts_as_before():
    """As before: with a background engine's room it joins, admission skipped;
    with only a person's engine's room it is a founding and the allowance of 0 refuses it."""
    await _engine_with_room(person=False)
    joined = await _prewarm(focus_resume=False, allow_resume=False, allowance=0)
    joined.get_or_create.assert_awaited_once()
    ro._reset_for_tests()
    await _engine_with_room(person=True)
    refused = await _prewarm(focus_resume=False, allow_resume=False, allowance=0)
    refused.get_or_create.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_background_prewarm_from_a_persons_task_predicts_its_own_class():
    """Scheduled from a task at a person's priority, a pre-warm that predicted a person's
    engine would find none and be refused, though its claim joins the background engine
    that has room: it predicts its own class."""
    await _engine_with_room(person=False)
    previous = cpu_lane.PRIORITY.get()
    cpu_lane.PRIORITY.set(StartPriority.FOREGROUND)  # the scheduling turn's priority
    try:
        joined = await _prewarm(focus_resume=False, allow_resume=False, allowance=0)
    finally:
        cpu_lane.PRIORITY.set(previous)
    joined.get_or_create.assert_awaited_once()
