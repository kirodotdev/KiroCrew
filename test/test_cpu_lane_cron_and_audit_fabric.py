"""What background work starts and must not be late is held at no gate of the CPU lane.

A task and a thread call copy their creator's context, its work class included. The cron
timer a finished run arms, the audit row a background turn writes, and the work on a
shared engine that a background turn starts and every chat there waits for would
therefore wait at the gate that holds background calls while a person's turn is built
(``cpu_lane.ThreadGate``).
"""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace
from typing import Any, Awaitable, Callable

import pytest

from kiro_crew import cpu_lane, engine_heap_fabric
from kiro_crew.acp import engine_stuck_fabric, fabric_runtime_wire, kas_mcp_list_ask
from kiro_crew.acp.fabric_runtime_tree_kill import record_tree_queued
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp.runtime_tree_kill import wait_tree_recorded
from kiro_crew.cron import CronService
from kiro_crew.dashboard.session_control_parts import caller_access
from kiro_crew.enqueue_only_pool_fabric import GatedEnqueueOnlyThreadPoolExecutor
from kiro_crew.runtime_ownership_leases_fabric import FabricRuntimeOwnership
from kiro_crew.start_priority import StartPriority
from kiro_crew.testing.wait import (
    FALLBACK_TIMEOUT_SECS,
    async_wait_until,
    await_until,
    finished,
)

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


def _background_beside_a_person(monkeypatch: pytest.MonkeyPatch) -> cpu_lane.ThreadGate:
    """The caller is background work, and a person's turn is being built: the gate of the
    loop's default pool, which now holds each call the caller makes."""
    monkeypatch.setattr(cpu_lane, "THREAD_HOLD_MAX_SECS", FALLBACK_TIMEOUT_SECS)
    gate = cpu_lane.ThreadGate()
    gate.person_started()
    pool = GatedEnqueueOnlyThreadPoolExecutor(2, "mc-default", gate=gate)
    asyncio.get_running_loop().set_default_executor(pool)
    cpu_lane.set_priority(StartPriority.BACKGROUND)
    return gate


@pytest.mark.asyncio
async def test_an_audit_row_of_background_work_is_held_at_no_gate(monkeypatch):
    """It names the time it is written at. The work that writes it is held as before."""
    gate = _background_beside_a_person(monkeypatch)
    loop = asyncio.get_running_loop()
    held, written = threading.Event(), threading.Event()
    before = loop.run_in_executor(None, held.set)
    caller_access._sel_off_loop(written.set, "a row")
    await async_wait_until(written.is_set)
    after = loop.run_in_executor(None, held.set)
    assert len(gate._held) == 2 and not held.is_set()
    gate.person_ended()
    await await_until(before)
    await await_until(after)


def _frozen_engine_watch(monkeypatch: pytest.MonkeyPatch, call: Callable[[], None]) -> Any:
    engine = AcpRuntime(work_dir=".")
    monkeypatch.setattr(engine_stuck_fabric, "_watch", lambda *_: asyncio.to_thread(call))
    engine_stuck_fabric.note_ask(engine, "session/load", 1)
    return engine_stuck_fabric._watches[engine].task


def _dead_engine_reap(_monkeypatch: pytest.MonkeyPatch, call: Callable[[], None]) -> Any:
    process = SimpleNamespace(returncode=None)

    async def kill(**_named: Any) -> None:
        await asyncio.to_thread(call)
        process.returncode = 0

    table = FabricRuntimeOwnership()
    table._reap_dead(SimpleNamespace(_process=process, kill=kill), ["dashboard:chat-a"])
    return table._await_reap("dashboard:chat-a")


def _engine_cpu_reading(monkeypatch: pytest.MonkeyPatch, call: Callable[[], None]) -> Any:
    monkeypatch.setattr(fabric_runtime_wire, "_tree_cpu", lambda _pid: call())
    return fabric_runtime_wire._shared_tree_cpu(SimpleNamespace(), 1, newer_than=0)


def _tool_list_ask(monkeypatch: pytest.MonkeyPatch, call: Callable[[], None]) -> Any:
    monkeypatch.setattr(kas_mcp_list_ask, "running_launchers", lambda _key: call() or [])
    return kas_mcp_list_ask._shared_ask("a-server")


def _tree_record_a_kill_waits_for(_monkeypatch: pytest.MonkeyPatch, call: Any) -> Any:
    async def snapshot(**_named: Any) -> None:
        await asyncio.to_thread(call)

    engine: Any = SimpleNamespace(_snapshot_descendants=snapshot)
    record_tree_queued(engine)
    return wait_tree_recorded(engine)


def _open_histories_look(monkeypatch: pytest.MonkeyPatch, call: Callable[[], None]) -> Any:
    monkeypatch.setattr(engine_heap_fabric, "_read_histories", lambda *_: call() or {})
    heap = engine_heap_fabric.EngineHeap(arriving={"dashboard:chat-a": ("a-session", 0.0)})
    heap._look_at_all([], set(), 0.0, "")
    return heap._look


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "start",
    [
        _frozen_engine_watch,
        _dead_engine_reap,
        _engine_cpu_reading,
        _tool_list_ask,
        _tree_record_a_kill_waits_for,
        _open_histories_look,
    ],
)
async def test_what_every_chat_on_an_engine_waits_for_is_held_at_no_gate(monkeypatch, start):
    """Background work came first and started it. The person's turn that is being built can
    be the one waiting for it, and would hold up its own answer."""
    gate = _background_beside_a_person(monkeypatch)
    ran = threading.Event()
    waited_for: Awaitable[Any] = asyncio.ensure_future(start(monkeypatch, ran.set))
    await async_wait_until(lambda: ran.is_set() or gate._held)
    assert not gate._held
    await finished(waited_for, "what the chats wait for")


async def _timer_after_a_run(service: CronService) -> "asyncio.Task[None]":
    """The timer a finished run armed, from its own task. By hand: no jitter to sleep out."""
    job = await service.add_job_async("job", "message", every_secs=3600)
    run = service._claim_run(job.id, "manual")
    await finished(asyncio.create_task(service._run_job_isolated(service._jobs[0], run)), "the run")
    timer = service._timer_task
    assert timer is not None and not timer.done()
    return timer


async def _background_run(_job: Any) -> None:
    cpu_lane.set_priority(StartPriority.BACKGROUND)


@pytest.mark.asyncio
async def test_a_cron_tick_after_a_run_is_held_at_no_gate(tmp_path):
    """A run's task arms the next tick. Its work is background and the tick is not: a tick
    that waits starts its due jobs late, and every tick after it copies the class."""
    service = CronService(base_dir=tmp_path, on_job=_background_run)
    await service.start()
    try:
        timer = await _timer_after_a_run(service)
        assert not timer.get_context().run(cpu_lane.THREAD_GATE.background_now)
    finally:
        await service.stop()


@pytest.mark.asyncio
async def test_off_a_cron_tick_and_an_audit_row_go_mains_way(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")

    def asked(*_args: Any) -> Any:
        raise AssertionError("the fabric's lane was asked with the switch off")

    monkeypatch.setattr(cpu_lane, "outliving_task", asked)
    monkeypatch.setattr(cpu_lane, "run_unheld", asked)
    written = threading.Event()
    caller_access._sel_off_loop(written.set, "a row")
    await async_wait_until(written.is_set)
    service = CronService(base_dir=tmp_path, on_job=_background_run)
    await service.start()
    try:
        await _timer_after_a_run(service)
    finally:
        await service.stop()
