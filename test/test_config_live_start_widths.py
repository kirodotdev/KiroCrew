"""The three start widths apply with no restart.

``agent.session_start_concurrency`` sizes the per-loop ``session/new`` gate, and
``agent.cold_start_concurrency`` and ``agent.runtime_spawn_concurrency`` size the
two cold-start queues. A saved change resizes each one in place
(``PrioritySemaphore.resize``): a wider limit hands the new permits to the
waiters at once, a narrower one admits no new holder until fewer than the new
limit hold it, and nothing that holds a permit is cancelled. The gate reads the
setting at each lookup; the session manager's applier resizes the queues.
"""

from __future__ import annotations

import asyncio
import weakref
from types import SimpleNamespace

import pytest

from kiro_crew import cold_start_sizing, session_start_sizing
from kiro_crew.acp import runtime_start
from kiro_crew.config.live import ConfigChange
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.schema import requires_restart
from kiro_crew.session import SessionManager
from kiro_crew.session_allocation import FOREGROUND_COLD_START_RESERVE
from kiro_crew.start_priority import PrioritySemaphore, StartPriority
from kiro_crew.testing.wait import async_wait_until, await_until, finished

_PATHS = (
    "agent.session_start_concurrency",
    "agent.cold_start_concurrency",
    "agent.runtime_spawn_concurrency",
)
_BG = StartPriority.BACKGROUND
_FG = StartPriority.FOREGROUND


@pytest.fixture(autouse=True)
def _isolate(_floor_monkeypatch: pytest.MonkeyPatch):
    """Fresh per-loop gates and admissions, and a fixed host width of 8."""
    _floor_monkeypatch.setattr(runtime_start, "_cold_start_admissions", weakref.WeakKeyDictionary())
    _floor_monkeypatch.setattr(cold_start_sizing, "_configured_runtime_spawn_width", None)
    _floor_monkeypatch.setattr(
        session_start_sizing,
        "_host_cached",
        session_start_sizing.HostCapacity(
            affinity_cpus=32, quota_cpus=None, cpus=32, available_gb=1000.0
        ),
    )
    runtime_start._session_start_gates.clear()
    yield
    runtime_start._session_start_gates.clear()


def _config(**agent: object) -> KiroCrewConfig:
    cfg = KiroCrewConfig()
    for name, value in agent.items():
        setattr(cfg.agent, name, value)
    return cfg


def _manager(cfg: KiroCrewConfig) -> SessionManager:
    return SessionManager(cfg, provider_factory=lambda *a, **k: object())


async def _apply(mgr: SessionManager, old: KiroCrewConfig, new: KiroCrewConfig, path: str) -> None:
    await mgr._on_config_change(ConfigChange(old=old, new=new, changed=frozenset({path})))


async def _waiting(sem: PrioritySemaphore, priority: StartPriority = _BG) -> asyncio.Task[bool]:
    before = sem.queued
    task = asyncio.create_task(sem.acquire(priority))
    await async_wait_until(lambda: sem.queued > before)
    return task


def test_none_of_the_three_widths_needs_a_restart() -> None:
    for path in _PATHS:
        assert not requires_restart(path), path


# PrioritySemaphore.resize


@pytest.mark.asyncio
async def test_a_smaller_limit_admits_no_new_holder_until_fewer_hold_it() -> None:
    sem = PrioritySemaphore(3)
    for _ in range(3):
        await finished(sem.acquire(_BG), "acquire")

    sem.resize(1)
    waiter = await _waiting(sem)
    assert sem.held_count == 3  # nothing held was taken back

    sem.release(_BG)
    sem.release(_BG)
    await asyncio.sleep(0)
    assert not waiter.done()  # one still holds a permit of a one-permit limit

    sem.release(_BG)
    await finished(waiter, "waiter")
    assert sem.held_count == 1 and sem.limit == 1
    assert sem.locked(_BG) and sem.locked(_FG)


@pytest.mark.asyncio
async def test_a_larger_limit_hands_its_new_permits_to_the_waiters() -> None:
    sem = PrioritySemaphore(1)
    await finished(sem.acquire(_BG), "acquire")
    first, second = await _waiting(sem), await _waiting(sem)

    sem.resize(3)

    await finished(first, "first")
    await finished(second, "second")
    assert sem.held_count == 3 and sem.limit == 3


@pytest.mark.asyncio
async def test_a_drain_after_a_cut_waits_for_every_holder() -> None:
    sem = PrioritySemaphore(4)
    for _ in range(3):
        await finished(sem.acquire(_BG), "acquire")
    sem.resize(1)
    entered = asyncio.Event()
    leave = asyncio.Event()

    async def sweep() -> None:
        async with sem.drain():
            entered.set()
            await leave.wait()

    task = asyncio.create_task(sweep())
    sem.release(_BG)
    sem.release(_BG)
    await asyncio.sleep(0)
    assert not entered.is_set()
    sem.release(_BG)
    await await_until(entered)
    leave.set()
    await finished(task, "sweep")
    assert sem.held_count == 0 and not sem.locked(_BG)
    await finished(sem.acquire(_BG), "acquire")
    assert sem.locked(_BG)


def test_the_foreground_reserve_keeps_background_one_permit() -> None:
    sem = PrioritySemaphore(6, foreground_reserve=2)
    sem.resize(2)
    assert sem._background_cap == 1
    sem.resize(8)
    assert sem._background_cap == 6
    with pytest.raises(ValueError):
        sem.resize(0)


# agent.session_start_concurrency


@pytest.mark.asyncio
async def test_agent_session_start_concurrency_applies_without_restart(monkeypatch) -> None:
    holder = SimpleNamespace(agent=SimpleNamespace(session_start_concurrency=3))
    monkeypatch.setattr(runtime_start.live, "snapshot", lambda: holder)
    gate = await runtime_start.session_start_gate()
    assert gate.limit == 3

    holder.agent = SimpleNamespace(session_start_concurrency=1)
    assert (await runtime_start.session_start_gate()) is gate
    assert gate.limit == 1 and gate.semaphore.limit == 1

    holder.agent = SimpleNamespace(session_start_concurrency="auto")
    assert (await runtime_start.session_start_gate()) is gate
    assert gate.auto and gate.limit == 8


@pytest.mark.asyncio
async def test_a_narrower_gate_lets_a_running_start_finish(monkeypatch) -> None:
    holder = SimpleNamespace(agent=SimpleNamespace(session_start_concurrency=2))
    monkeypatch.setattr(runtime_start.live, "snapshot", lambda: holder)
    gate = await runtime_start.session_start_gate()
    first = await finished(gate.acquire(), "first")
    second = await finished(gate.acquire(), "second")

    holder.agent = SimpleNamespace(session_start_concurrency=1)
    gate = await runtime_start.session_start_gate()
    third = asyncio.create_task(gate.acquire())
    await async_wait_until(lambda: gate.queued == 1)

    first.release()
    await asyncio.sleep(0)
    assert not third.done()
    second.release()
    permit = await finished(third, "third")
    permit.release()
    assert gate.releases == 3


# agent.cold_start_concurrency and agent.runtime_spawn_concurrency


@pytest.mark.asyncio
async def test_agent_cold_start_concurrency_applies_without_restart() -> None:
    old = _config(cold_start_concurrency=4)
    mgr = _manager(old)
    assert mgr._start_sem._background_cap == 4

    narrower = _config(cold_start_concurrency=2)
    await _apply(mgr, old, narrower, "agent.cold_start_concurrency")
    assert mgr._start_sem._background_cap == 2
    assert mgr._start_sem.limit == 2 + FOREGROUND_COLD_START_RESERVE

    wider = _config(cold_start_concurrency=6)
    await _apply(mgr, narrower, wider, "agent.cold_start_concurrency")
    assert mgr._start_sem._background_cap == 6


@pytest.mark.asyncio
async def test_agent_runtime_spawn_concurrency_applies_without_restart() -> None:
    old = _config(runtime_spawn_concurrency=6)
    mgr = _manager(old)
    admission = runtime_start._cold_start_admission()
    assert admission.semaphore.limit == 6

    new = _config(runtime_spawn_concurrency=1)
    await _apply(mgr, old, new, "agent.runtime_spawn_concurrency")
    assert cold_start_sizing.configured_runtime_spawn_width() == 1
    assert runtime_start._cold_start_admission() is admission
    assert admission.semaphore.limit == 1


@pytest.mark.asyncio
async def test_the_auto_queues_follow_a_new_session_start_width() -> None:
    old = _config(session_start_concurrency=16)
    mgr = _manager(old)
    assert mgr._start_sem._background_cap == 16

    new = _config(session_start_concurrency=4)
    await _apply(mgr, old, new, "agent.session_start_concurrency")
    assert mgr._start_sem._background_cap == 4
    assert cold_start_sizing.configured_runtime_spawn_width() == 2


@pytest.mark.asyncio
async def test_a_change_to_auto_before_any_host_reading_sizes_from_the_host(
    _floor_monkeypatch: pytest.MonkeyPatch,
) -> None:
    old = _config(cold_start_concurrency=2, runtime_spawn_concurrency=1)
    mgr = _manager(old)
    _floor_monkeypatch.setattr(session_start_sizing, "_host_cached", None)
    host = session_start_sizing.HostCapacity(
        affinity_cpus=32, quota_cpus=None, cpus=32, available_gb=1000.0
    )
    _floor_monkeypatch.setattr(session_start_sizing, "probe_host_capacity", lambda: host)
    new = _config(cold_start_concurrency="auto", runtime_spawn_concurrency="auto")

    await _apply(mgr, old, new, "agent.cold_start_concurrency")

    assert session_start_sizing._host_cached is host
    assert mgr._start_sem._background_cap == cold_start_sizing.cached_cold_start_concurrency(
        new.agent
    )
    assert mgr._start_sem._background_cap > 2
    assert cold_start_sizing.configured_runtime_spawn_width() > 1


@pytest.mark.asyncio
async def test_host_widening_after_a_change_sizes_from_the_new_settings() -> None:
    old = _config(cold_start_concurrency="auto", runtime_spawn_concurrency="auto")
    mgr = _manager(old)
    new = _config(cold_start_concurrency=3, runtime_spawn_concurrency=1)
    await _apply(mgr, old, new, "agent.cold_start_concurrency")

    mgr.widen_cold_start_queues()

    assert mgr._start_sem._background_cap == 3
    assert cold_start_sizing.configured_runtime_spawn_width() == 1


# The subagent in-startup bound tracks the gate


def test_the_subagent_startup_bound_follows_a_new_session_start_width() -> None:
    from unittest.mock import AsyncMock, MagicMock

    from kiro_crew.subagent import SubagentManager

    mgr = SubagentManager(
        sessions=MagicMock(),
        ctx_builder=MagicMock(),
        max_concurrent=32,
        default_turn_limit=100,
        default_timeout=1800,  # flake-ok: a sub-agent run's budget, not a wait
        stall_idle_secs=300,
    )
    mgr._fire_event = AsyncMock()
    mgr._on_done = AsyncMock()
    assert "agent.session_start_concurrency" in SubagentManager.LIVE_CONFIG_PATHS

    mgr.apply_limits(_config(session_start_concurrency=3), max_concurrent=32)
    assert mgr._startup_cap() == 6

    mgr.apply_limits(_config(session_start_concurrency=8), max_concurrent=32)
    assert mgr._startup_cap() == 16
