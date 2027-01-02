"""What background work starts and must not be late is held at no gate of the CPU lane.

A task and a thread call copy their creator's context, its work class included. The cron
timer a finished run arms, and the audit row a background turn writes, would therefore
wait at the gate that holds background calls while a person's turn is built
(``cpu_lane.ThreadGate``).
"""

from __future__ import annotations

import asyncio
import threading
from typing import Any

import pytest

from kiro_crew import cpu_lane
from kiro_crew.cron import CronService
from kiro_crew.dashboard.session_control_parts import caller_access
from kiro_crew.enqueue_only_pool_fabric import GatedEnqueueOnlyThreadPoolExecutor
from kiro_crew.start_priority import StartPriority
from kiro_crew.testing.wait import (
    FALLBACK_TIMEOUT_SECS,
    async_wait_until,
    await_until,
    finished,
)

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


@pytest.mark.asyncio
async def test_an_audit_row_of_background_work_is_held_at_no_gate(monkeypatch):
    """It names the time it is written at. The work that writes it is held as before."""
    monkeypatch.setattr(cpu_lane, "THREAD_HOLD_MAX_SECS", FALLBACK_TIMEOUT_SECS)
    gate = cpu_lane.ThreadGate()
    gate.person_started()
    loop = asyncio.get_running_loop()
    loop.set_default_executor(GatedEnqueueOnlyThreadPoolExecutor(2, "mc-default", gate=gate))
    cpu_lane.set_priority(StartPriority.BACKGROUND)
    held, written = threading.Event(), threading.Event()
    before = loop.run_in_executor(None, held.set)
    caller_access._sel_off_loop(written.set, "a row")
    await async_wait_until(written.is_set)
    after = loop.run_in_executor(None, held.set)
    assert len(gate._held) == 2 and not held.is_set()
    gate.person_ended()
    await await_until(before)
    await await_until(after)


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
