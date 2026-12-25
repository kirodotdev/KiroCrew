"""Eager spawn on a shared runtime: a start that joins a process already running takes no
start permit and no pre-warm population place, and a start that must found a process
waits its turn at its priority instead of being skipped.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from eager_spawn_helpers import (  # noqa: F401 -- fixtures are used by name
    _bindings,
    _cfg,
    _isolate_armed_registry,
    _mock_state,
    _pin_prewarm_allowance,
)

from kiro_crew import runtime_ownership as ro
from kiro_crew.acp.types import ACP_BACKEND_CODEX, ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.dashboard import chat_eager_spawn_fabric, chat_runner
from kiro_crew.dashboard.chat_runner import _eager_spawn
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.start_priority import PrioritySemaphore, StartPriority
from kiro_crew.testing.wait import async_wait_until, finished

#: The runtime fabric's own behaviour (``conftest_limits_on``); with it off a
#: pre-warm past the permits is skipped, as on main
#: (``test_runtime_fabric_admission_recovery.py``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

#: The bound on every wait here: generous, so a slow CI host still passes.
_BOUND_SECS = 30.0


class _Runtime:
    def __init__(self, pid: int) -> None:
        self.pid = pid

    def is_alive(self) -> bool:
        return True


def _shared_provider() -> MagicMock:
    provider = MagicMock()
    provider._shared_runtime = True
    return provider


def _sessions(gate: asyncio.Event, provider_factory=MagicMock) -> MagicMock:
    sessions = MagicMock()
    started: list[str] = []

    async def get_or_create(key, *args, **kwargs):
        started.append(key)
        await gate.wait()
        return provider_factory(), True, False

    sessions.get_or_create = AsyncMock(side_effect=get_or_create)
    sessions.release = MagicMock()
    sessions.reset = AsyncMock()
    sessions.remove = AsyncMock()
    sessions.remove_if_unclaimed = AsyncMock(return_value=True)
    sessions.resumable_hint = MagicMock(return_value=True)
    sessions.started = started
    return sessions


@pytest.fixture(autouse=True)
def _no_debounce(_floor_monkeypatch):
    _floor_monkeypatch.setattr(chat_runner, "_EAGER_SPAWN_DEBOUNCE_SECS", 0)
    _floor_monkeypatch.setattr(
        chat_eager_spawn_fabric, "_SEM", PrioritySemaphore(chat_runner._EAGER_SPAWN_MAX_CONCURRENT)
    )
    ro._reset_for_tests()
    # Each mocked shared provider rides an engine other sessions hold too.
    _floor_monkeypatch.setattr(type(ro.table()), "leases_on_runtime", lambda *_a: 2)
    yield
    ro._reset_for_tests()


def _slots(n: int, sessions: MagicMock) -> list[tuple[_ChatSlot, MagicMock]]:
    out = []
    for i in range(n):
        slot = _ChatSlot(f"t{i}")
        state = _mock_state(slot)
        state.sessions = sessions
        out.append((slot, state))
    return out


@pytest.mark.asyncio
async def test_a_hundred_chats_on_a_shared_runtime_all_start_their_session():
    """Opening 100 chats at once, with a shared process that has room, starts every one.

    Before, the third concurrent eager start found the two permits held and was
    skipped, and the pre-warm population cap then evicted all but three of the
    sessions that did start."""
    gate = asyncio.Event()
    sessions = _sessions(gate, _shared_provider)
    with (
        patch.object(chat_runner.KiroCrewConfig, "load", _cfg(True)),
        patch.object(chat_runner, "resolve_agent_bindings", return_value=_bindings()),
        patch.object(ro.table(), "join_place_free", return_value=True),
    ):
        tasks = [
            asyncio.create_task(_eager_spawn(state, slot)) for slot, state in _slots(100, sessions)
        ]
        await async_wait_until(lambda: len(sessions.started) == 100)
        gate.set()
        await asyncio.wait_for(asyncio.gather(*tasks), _BOUND_SECS)
    assert sessions.get_or_create.await_count == 100
    sessions.remove_if_unclaimed.assert_not_awaited()
    assert sessions.release.call_count == 100


@pytest.mark.asyncio
async def test_starts_that_found_a_process_queue_instead_of_being_skipped():
    """No shared place: at most the permit count found at once, and every one runs in turn."""
    gate = asyncio.Event()
    sessions = _sessions(gate)
    with (
        patch.object(chat_runner.KiroCrewConfig, "load", _cfg(True)),
        patch.object(chat_runner, "resolve_agent_bindings", return_value=_bindings()),
        patch.object(chat_runner, "_prewarm_allowance", lambda: 10),
        patch.object(chat_runner, "_prewarm_start_allowance", lambda: 10),
    ):
        tasks = [
            asyncio.create_task(_eager_spawn(state, slot)) for slot, state in _slots(5, sessions)
        ]
        await async_wait_until(
            lambda: len(sessions.started) == chat_runner._EAGER_SPAWN_MAX_CONCURRENT
        )
        await async_wait_until(lambda: chat_eager_spawn_fabric._SEM.queued == 3)
        assert len(sessions.started) == chat_runner._EAGER_SPAWN_MAX_CONCURRENT
        gate.set()
        await asyncio.wait_for(asyncio.gather(*tasks), _BOUND_SECS)
    assert sessions.get_or_create.await_count == 5


@pytest.mark.asyncio
async def test_a_queued_start_stands_down_once_a_person_sends_a_message():
    """The person's own turn starts the session at its own priority; the queued pre-warm
    neither waits for it nor starts a second one."""
    gate = asyncio.Event()
    sessions = _sessions(gate)
    pairs = _slots(3, sessions)
    with (
        patch.object(chat_runner.KiroCrewConfig, "load", _cfg(True)),
        patch.object(chat_runner, "resolve_agent_bindings", return_value=_bindings()),
        patch.object(chat_runner, "_prewarm_allowance", lambda: 10),
        patch.object(chat_runner, "_prewarm_start_allowance", lambda: 10),
    ):
        tasks = [asyncio.create_task(_eager_spawn(state, slot)) for slot, state in pairs]
        await async_wait_until(lambda: len(sessions.started) == 2)
        pairs[2][0]._turn_admission_reserved = True
        gate.set()
        await asyncio.wait_for(asyncio.gather(*tasks), _BOUND_SECS)
    assert sessions.get_or_create.await_count == 2


@pytest.mark.asyncio
async def test_a_queued_start_joins_once_a_shared_place_opens():
    """A start queued behind the founders goes as soon as a shared process has room."""
    gate = asyncio.Event()
    sessions = _sessions(gate)
    free = {"now": False}
    with (
        patch.object(chat_runner.KiroCrewConfig, "load", _cfg(True)),
        patch.object(chat_runner, "resolve_agent_bindings", return_value=_bindings()),
        patch.object(chat_runner, "_prewarm_allowance", lambda: 10),
        patch.object(chat_runner, "_prewarm_start_allowance", lambda: 10),
        patch.object(ro.table(), "join_place_free", side_effect=lambda **_known: free["now"]),
    ):
        tasks = [
            asyncio.create_task(_eager_spawn(state, slot)) for slot, state in _slots(6, sessions)
        ]
        await async_wait_until(lambda: len(sessions.started) == 2)
        free["now"] = True
        ro.table()._wake_place_waiters()
        await async_wait_until(lambda: len(sessions.started) == 6)
        gate.set()
        await asyncio.wait_for(asyncio.gather(*tasks), _BOUND_SECS)


@pytest.mark.asyncio
async def test_a_join_in_the_critical_band_still_ends_the_idle_pre_warms():
    """A joiner takes no place, but the band's zero allowance keeps no idle process."""
    gate = asyncio.Event()
    gate.set()
    sessions = _sessions(gate, _shared_provider)
    chat_runner._armed_prefetches["dashboard:idle"] = 1.0
    [(slot, state)] = _slots(1, sessions)
    with (
        patch.object(chat_runner.KiroCrewConfig, "load", _cfg(True)),
        patch.object(chat_runner, "resolve_agent_bindings", return_value=_bindings()),
        patch.object(chat_runner, "_prewarm_allowance", lambda: 0),
        patch.object(chat_runner, "_prewarm_start_allowance", lambda: 0),
        patch.object(ro.table(), "join_place_free", return_value=True),
    ):
        await asyncio.wait_for(_eager_spawn(state, slot), _BOUND_SECS)
    assert [c.args[0] for c in sessions.remove_if_unclaimed.await_args_list] == ["dashboard:idle"]
    assert sessions.started and "dashboard:idle" not in chat_runner._armed_prefetches


# -- the ownership table's answer --


def _fresh_table():
    """A new table of the class the gateway's ``ro.table()`` is, so the switch picks it."""
    return type(ro.table())()


@pytest.mark.asyncio
async def test_join_place_free_answers_for_a_shared_process_with_room():
    table = _fresh_table()
    assert table.join_place_free() is False
    got = await table.acquire("k", "s1", AsyncMock(return_value=_Runtime(11)), cap=2)
    assert table.join_place_free() is True
    table.mark_started(got.lease)
    await table.acquire("k", "s2", AsyncMock(), cap=2)
    assert table.join_place_free() is False, "full"


@pytest.mark.asyncio
async def test_join_place_free_ignores_a_process_nothing_can_join():
    table = _fresh_table()
    await table.acquire("k", "s1", AsyncMock(return_value=_Runtime(11)), cap=1)
    assert table.join_place_free() is False, "an unshared process takes no joiner"
    runtime = _Runtime(12)
    runtime.chat_joinable = False  # type: ignore[attr-defined]
    await table.acquire("j", "s2", AsyncMock(return_value=runtime), cap=4)
    assert table.join_place_free() is False, "closed to joins"


@pytest.mark.asyncio
async def test_join_place_free_counts_a_launch_in_flight_with_room():
    table = _fresh_table()
    release = asyncio.Event()

    async def spawn():
        await release.wait()
        return _Runtime(13)

    task = asyncio.create_task(table.acquire("k", "s1", spawn, cap=4))
    await async_wait_until(table.join_place_free)
    release.set()
    await task


@pytest.mark.asyncio
async def test_an_engine_keyed_by_another_folder_is_no_free_place(tmp_path):
    """macOS and Windows key an engine by its folder: a pre-warm in project B founds one of
    its own however much room project A's has, so it goes through the pre-warm admission."""
    table = _fresh_table()
    ours, other = str(tmp_path / "b"), str(tmp_path / "a")
    release = asyncio.Event()

    async def slow():
        await release.wait()
        return _Runtime(22)

    keyed = SimpleNamespace(work_dir=other)
    await table.acquire(keyed, "s1", AsyncMock(return_value=_Runtime(21)), cap=4)
    assert table.join_place_free(work_dir=other) and not table.join_place_free(work_dir=ours)
    launching = asyncio.create_task(
        table.acquire(SimpleNamespace(work_dir=ours), "s2", slow, cap=4)
    )
    await async_wait_until(lambda: table.join_place_free(work_dir=ours))
    assert not table.join_place_free(work_dir=str(tmp_path / "c"))
    release.set()
    await launching
    # Off those platforms the key holds no folder.
    shared = _fresh_table()
    await shared.acquire(
        SimpleNamespace(work_dir=""), "s1", AsyncMock(return_value=_Runtime(23)), cap=4
    )
    assert shared.join_place_free(work_dir=ours)


@pytest.mark.asyncio
async def test_an_engine_of_another_harness_is_no_free_place():
    """A chat created on one harness joins no engine of another, however much room it has."""
    table = _fresh_table()
    keyed = SimpleNamespace(work_dir="", acp_backend=ACP_BACKEND_KAS)
    await table.acquire(keyed, "s1", AsyncMock(return_value=_Runtime(31)), cap=4)
    assert table.join_place_free(acp_backend=ACP_BACKEND_KAS)
    assert not table.join_place_free(acp_backend=ACP_BACKEND_KIRO)
    assert table.join_place_free(acp_backend=None)  # not told: no engine is ruled out


@pytest.mark.asyncio
@pytest.mark.parametrize(("picked", "joins"), [(ACP_BACKEND_CODEX, False), ("", True)])
async def test_a_pre_warm_joins_only_an_engine_of_its_own_harness(monkeypatch, picked, joins):
    """Its slot's own pick, else what the gateway runs the chat on. A start that founds a
    process holds a permit."""
    from kiro_crew import worker_mcp_selection
    from kiro_crew.config import live
    from kiro_crew.start_priority import StartPriority

    monkeypatch.setattr(live, "snapshot", lambda: SimpleNamespace())
    monkeypatch.setattr(worker_mcp_selection, "runs_on", lambda _cfg, _key: ACP_BACKEND_KAS)
    table = _fresh_table()
    monkeypatch.setattr(chat_eager_spawn_fabric, "table", lambda: table)
    keyed = SimpleNamespace(work_dir="", acp_backend=ACP_BACKEND_KAS)
    await table.acquire(keyed, "s1", AsyncMock(return_value=_Runtime(32)), cap=4)
    [(slot, _state)] = _slots(1, _sessions(asyncio.Event()))
    slot.backend = picked
    start = chat_eager_spawn_fabric.start_place(StartPriority.BACKGROUND, False, slot)
    async with start as joins_shared:
        assert joins_shared is (chat_eager_spawn_fabric.join if joins else None)


@pytest.mark.asyncio
async def test_a_pre_warm_asks_for_a_place_in_its_own_folder():
    """Its project, or the gateway's workspace without one."""
    asked: list[str] = []

    def place(**known: str) -> bool:
        asked.append(known["work_dir"])
        return True

    for project in ("/work/b", ""):
        gate = asyncio.Event()
        gate.set()
        sessions = _sessions(gate, _shared_provider)
        sessions._pool_cwd = "/home/u/workspace"
        with (
            patch.object(chat_runner.KiroCrewConfig, "load", _cfg(True)),
            patch.object(chat_runner, "resolve_agent_bindings", return_value=_bindings()),
            patch.object(ro.table(), "join_place_free", side_effect=place),
        ):
            [(slot, state)] = _slots(1, sessions)
            slot.project = project
            await asyncio.wait_for(_eager_spawn(state, slot), _BOUND_SECS)
    assert asked == [str(Path("/work/b")), str(Path("/home/u/workspace"))]


@pytest.mark.asyncio
async def test_a_start_replaced_as_its_shared_place_opens_ends_there():
    """The cancel is its own, not the queued permit's: going on, a replaced reload would
    report an end nobody waits for."""
    fab = chat_eager_spawn_fabric
    asked: list[None] = []

    def free(**_known) -> bool:
        asked.append(None)
        if len(asked) < 2:
            return False
        task = asyncio.current_task()
        assert task is not None
        task.cancel()
        return True

    sem = fab.place_sem()
    held = sem._value
    for _ in range(held):
        await sem.acquire(StartPriority.BACKGROUND)
    try:
        with (
            patch.object(ro.table(), "join_place_free", side_effect=free),
            patch.object(ro.table(), "wait_for_place_change", new=AsyncMock()),
        ):
            start = asyncio.create_task(fab._start_place(StartPriority.BACKGROUND))
            with pytest.raises(asyncio.CancelledError):
                await finished(start, "the replaced start")
        assert sem.queued == 0
    finally:
        for _ in range(held):
            sem.release(StartPriority.BACKGROUND)
