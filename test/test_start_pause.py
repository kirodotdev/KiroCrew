"""New session starts wait while the watchdog sees the gateway paging (``start_pause``).

A small host paged until the loop went silent past its budget and the watchdog ended
the gateway. A paging loop now defers the exit and pauses new starts instead.
"""

from __future__ import annotations

import asyncio
import contextlib

import pytest

from kiro_crew import limits_off, start_pause
from kiro_crew.dashboard import loop_watchdog
from kiro_crew.start_priority import StartPriority
from kiro_crew.testing.wait import async_wait_until, finished

#: These tests exercise the runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_BOUND_SECS = 10.0


@pytest.fixture(autouse=True)
def _clean(_floor_monkeypatch):
    _floor_monkeypatch.delenv(limits_off.ENV, raising=False)
    start_pause.reset_for_tests()
    clock = [1000.0]
    _floor_monkeypatch.setattr(start_pause, "_now", lambda: clock[0])
    _floor_monkeypatch.setattr(start_pause, "_POLL_SECS", 0.0)  # flake-ok: the clock decides
    _floor_monkeypatch.setattr(start_pause, "_FOREGROUND_POLL_SECS", 0.0)  # flake-ok: same
    yield clock
    start_pause.reset_for_tests()


def test_paging_pauses_starts_for_the_pause_window(_clean):
    clock = _clean
    assert not start_pause.paused()
    start_pause.note_paging()
    assert start_pause.paused()
    clock[0] += start_pause.PAUSE_SECS - 1
    start_pause.note_paging()  # paging again extends it
    clock[0] += start_pause.PAUSE_SECS - 1
    assert start_pause.paused()
    clock[0] += 2
    assert not start_pause.paused()


def test_no_limits_turns_the_pause_off(_clean, monkeypatch):
    start_pause.note_paging()
    monkeypatch.setenv(limits_off.ENV, limits_off.START_PAUSE)
    assert not start_pause.paused()


@pytest.mark.asyncio
async def test_a_start_waits_until_the_pause_ends(_clean):
    clock = _clean
    start_pause.note_paging()
    waiter = asyncio.ensure_future(start_pause.wait_clear(StartPriority.BACKGROUND))
    for _ in range(5):
        await asyncio.sleep(0)
    assert not waiter.done()
    clock[0] += start_pause.PAUSE_SECS
    assert await finished(waiter, "waiter") == start_pause.PAUSE_SECS


@pytest.mark.asyncio
async def test_no_start_waits_past_the_cap(_clean):
    clock = _clean
    start_pause.note_paging()

    async def keep_paging() -> None:
        while True:
            clock[0] += 100.0
            start_pause.note_paging()
            await asyncio.sleep(0)

    pager = asyncio.ensure_future(keep_paging())
    try:
        waited = await finished(start_pause.wait_clear(), "start_pause.wait_clear()")
    finally:
        pager.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await pager
    assert waited >= start_pause.MAX_WAIT_SECS


@pytest.mark.asyncio
async def test_a_session_claim_waits_on_the_pause(_clean, monkeypatch):
    from kiro_crew.session_parts import claims

    clock = _clean
    start_pause.note_paging()
    entered: list[str] = []

    async def claim() -> None:
        async with claims._budget_claim("dashboard:chat-1-1", StartPriority.FOREGROUND):
            entered.append("in")

    task = asyncio.ensure_future(claim())
    for _ in range(5):
        await asyncio.sleep(0)
    assert entered == []
    clock[0] += start_pause.PAUSE_SECS
    await async_wait_until(lambda: entered == ["in"])
    await finished(task, "task")
    from kiro_crew.agent_budget import AGENT_BUDGET

    AGENT_BUDGET.release(claims.canonical_key("dashboard:chat-1-1"))


@pytest.mark.asyncio
async def test_a_claim_on_a_live_session_is_not_held(_clean, monkeypatch):
    """The pause holds only a session that has to be started, never a turn on a live one."""
    from types import SimpleNamespace

    from kiro_crew.agent_budget import AGENT_BUDGET
    from kiro_crew.session_parts import claims

    start_pause.note_paging()
    key = "dashboard:chat-live-1"

    async def held(_manager, _key, **_kwargs):
        return "provider", False, False

    monkeypatch.setattr(claims, "_get_or_create_held", held)
    manager = SimpleNamespace(
        cancel_idle_compaction=lambda _k: None, get_provider=lambda _k: _running()
    )
    try:
        result = await finished(claims.get_or_create(manager, key), "get_or_create")
    finally:
        AGENT_BUDGET.release(claims.canonical_key(key))
    assert result == ("provider", False, False)
    assert start_pause.paused()


def _running(alive: bool = True):
    from types import SimpleNamespace

    return SimpleNamespace(is_process_alive=lambda: alive)


@pytest.mark.asyncio
async def test_a_claim_on_a_dead_session_waits_on_the_pause(_clean, monkeypatch):
    """A map entry whose process died is evicted and started again in the same call,
    so its claim is a cold start the pause holds."""
    from types import SimpleNamespace

    from kiro_crew.agent_budget import AGENT_BUDGET
    from kiro_crew.session_parts import claims

    key = "dashboard:chat-dead-1"
    waited: list[str] = []

    async def wait_clear(priority=StartPriority.BACKGROUND):
        waited.append(key)
        return 0.0

    async def held(_manager, _key, **_kwargs):
        return "provider", True, False

    monkeypatch.setattr(start_pause, "wait_clear", wait_clear)
    monkeypatch.setattr(claims, "_get_or_create_held", held)
    manager = SimpleNamespace(
        cancel_idle_compaction=lambda _k: None,
        has_session=lambda _k: True,  # the entry is still in the map
        get_provider=lambda _k: _running(alive=False),
    )
    try:
        result = await finished(claims.get_or_create(manager, key), "get_or_create")
    finally:
        AGENT_BUDGET.release(claims.canonical_key(key))
    assert result == ("provider", True, False)
    assert waited == [key]


@pytest.mark.asyncio
async def test_a_task_session_open_on_a_live_session_is_not_held(_clean):
    from types import SimpleNamespace

    from kiro_crew.agent_budget import AGENT_BUDGET
    from kiro_crew.session_parts import claims, runtimes

    start_pause.note_paging()
    key = "taskrunner:run-live-1:step"

    async def open_task_session(*_args, **_kwargs):
        return "provider", False, False

    @contextlib.asynccontextmanager
    async def identity(**_kwargs):
        yield

    boundary = SimpleNamespace(open_task_session=open_task_session)
    manager = SimpleNamespace(
        get_provider=lambda _k: _running(),
        _acquire_after_identity_check=identity,
        _allocation_boundary=lambda: boundary,
    )
    try:
        result = await finished(
            runtimes.open_task_session(manager, "dashboard:chat-live-1", key), "open_task_session"
        )
    finally:
        AGENT_BUDGET.release(claims.canonical_key(key))
    assert result == ("provider", False, False)


@pytest.mark.asyncio
async def test_a_task_session_open_on_a_dead_entry_waits_on_the_pause(monkeypatch):
    """A task step whose session process died is started again, so the pause holds it."""
    from types import SimpleNamespace

    from kiro_crew.agent_budget import AGENT_BUDGET
    from kiro_crew.session_parts import claims, runtimes

    key = "taskrunner:run-dead-1:step"
    waited: list[str] = []

    async def wait_clear(priority=StartPriority.BACKGROUND):
        waited.append(key)
        return 0.0

    async def open_task_session(*_args, **_kwargs):
        return "provider", True, False

    @contextlib.asynccontextmanager
    async def identity(**_kwargs):
        yield

    monkeypatch.setattr(start_pause, "wait_clear", wait_clear)
    manager = SimpleNamespace(
        has_session=lambda _k: True,  # the entry is still in the map
        get_provider=lambda _k: _running(alive=False),
        _acquire_after_identity_check=identity,
        _allocation_boundary=lambda: SimpleNamespace(open_task_session=open_task_session),
    )
    try:
        result = await finished(
            runtimes.open_task_session(manager, "dashboard:chat-dead-1", key), "open_task_session"
        )
    finally:
        AGENT_BUDGET.release(claims.canonical_key(key))
    assert result == ("provider", True, False)
    assert waited == [key]


def test_the_windows_reader_counts_faults_only_under_pressure():
    read = loop_watchdog.read_process_pagefaults_under_pressure
    assert read(None, under_pressure=lambda: False, page_faults=lambda: 5) is None
    assert read(None, under_pressure=lambda: True, page_faults=lambda: 5) == 5


def test_windows_pressure_reads_free_memory_or_commit(monkeypatch):
    from kiro_crew import platform_compat

    monkeypatch.setattr(platform_compat, "system_memory", lambda: (100, 50))
    monkeypatch.setattr(platform_compat, "system_commit", lambda: (100, 50))
    assert not loop_watchdog._windows_under_pressure()
    monkeypatch.setattr(platform_compat, "system_commit", lambda: (100, 9))
    assert loop_watchdog._windows_under_pressure()
    monkeypatch.setattr(platform_compat, "system_memory", lambda: None)
    monkeypatch.setattr(platform_compat, "system_commit", lambda: None)
    assert not loop_watchdog._windows_under_pressure()
