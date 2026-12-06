"""A loop whose mutations are over must not leave a quiesce Event behind in the service.

``_acquire_mutation_lock`` registers an ``asyncio.Event`` per loop id so a maintenance
quiesce can wake a mutation queued behind it. The Event leaves with the last mutation
waiting on it, so a loop or monitor that was updated, paused, removed, stopped or
cleared keeps none for the life of the gateway, and a mutation parked on the mutex is
still woken by a quiesce that begins while it waits.
"""

from __future__ import annotations

import asyncio

import pytest

from kiro_crew.autonudge import AutoNudgeService, _maintenance_lock
from kiro_crew.monitoring.models import MonitorBudgets
from kiro_crew.testing.wait import async_wait_until, finished


@pytest.fixture(autouse=True)
def _enable(_floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_AUTONUDGE", "1")


async def _end(svc: AutoNudgeService, path: str, i: int) -> None:
    if path in ("stop_clear", "remove_monitor"):
        loop = await svc.add_monitor(
            slot_key=f"ended-slot-{i}",
            kind="github_pull_request",
            target=f"ended/repo#{i}",
            objective="review_ready",
            cadence_secs=60,
            budgets=MonitorBudgets(),
            loop_id=f"ended-{i}",
        )
    else:
        loop = await svc.add(f"ended-slot-{i}", "check", idle_secs=60, loop_id=f"ended-{i}")
    if path == "update_remove":
        await svc.update(loop.id, idle_secs=120)
        assert await svc.remove(loop.id)
    elif path == "pause_remove":
        await svc.update(loop.id, active=False)
        assert await svc.remove(loop.id)
    elif path == "stop_clear":
        await svc.stop_monitor(loop.id)
        await svc.clear_terminal_monitor(loop.id)
    elif path == "remove_monitor":
        assert await svc.remove(loop.id)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["update_remove", "pause_remove", "stop_clear", "remove_monitor"])
@pytest.mark.parametrize("n", [10, 50, 200])
async def test_ended_loops_leave_no_quiesce_event(tmp_path, n, path):
    svc = AutoNudgeService(base_dir=tmp_path)
    try:
        for i in range(n):
            await _end(svc, path, i)
        assert svc.list_all() == []
        left = sorted(svc._maintenance_quiesce_events)
        assert left == [], (
            f"{len(left)} quiesce events left after {n} loops were armed and ended by"
            f" {path}: {left[:3]}"
        )
        assert svc._maintenance_quiesce_waiters == {}
    finally:
        await svc.shutdown()


async def _cancel(task: asyncio.Task) -> None:
    if not task.done():
        task.cancel()
    await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_a_quiesce_still_wakes_a_mutation_parked_on_the_mutex(tmp_path):
    svc = AutoNudgeService(base_dir=tmp_path)
    try:
        loop = await svc.add("ended-slot-live", "check", idle_secs=60, loop_id="ended-live")
        mutex = _maintenance_lock(svc._base_dir)
        await mutex.acquire()
        parked = asyncio.create_task(svc._acquire_mutation_lock(loop.id))
        try:
            await async_wait_until(lambda: loop.id in svc._maintenance_quiesce_events)
            svc._begin_maintenance_quiesce(loop.id)
            assert await finished(parked, "the parked mutation waking on the quiesce") is None
        finally:
            await _cancel(parked)
            mutex.release()
        svc._end_maintenance_quiesce(loop.id)
        assert svc._maintenance_quiesce_events == {}
        assert svc._maintenance_quiesce_waiters == {}
        assert svc.get_by_id(loop.id) is not None
    finally:
        await svc.shutdown()


@pytest.mark.asyncio
async def test_the_event_stays_while_another_mutation_of_the_loop_still_waits(tmp_path):
    svc = AutoNudgeService(base_dir=tmp_path)
    try:
        loop = await svc.add("ended-slot-pair", "check", idle_secs=60, loop_id="ended-pair")
        mutex = _maintenance_lock(svc._base_dir)
        await mutex.acquire()
        first = asyncio.create_task(svc._acquire_mutation_lock(loop.id))
        second = asyncio.create_task(svc._acquire_mutation_lock(loop.id))
        try:
            await async_wait_until(lambda: svc._maintenance_quiesce_waiters.get(loop.id) == 2)
            shared = svc._maintenance_quiesce_events[loop.id]
            await _cancel(first)
            assert svc._maintenance_quiesce_waiters == {loop.id: 1}
            assert svc._maintenance_quiesce_events[loop.id] is shared
            svc._begin_maintenance_quiesce(loop.id)
            assert await finished(second, "the remaining mutation waking on the quiesce") is None
        finally:
            await _cancel(first)
            await _cancel(second)
            mutex.release()
        svc._end_maintenance_quiesce(loop.id)
        assert svc._maintenance_quiesce_events == {}
        assert svc._maintenance_quiesce_waiters == {}
    finally:
        await svc.shutdown()
