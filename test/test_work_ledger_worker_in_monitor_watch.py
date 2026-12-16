"""A worker that waits inside its own ``monitor_watch`` is not a stalled worker.

``ledger_wake.worker_looping`` exempts a quiet worker whose session holds an active,
bounded loop with budget left, and names both kinds the loop table holds: a
``monitor_start`` prompt loop or a structured monitor. A structured monitor keeps its
bound in ``monitor.budgets`` (a runtime budget is mandatory), so it must count. These
tests arm a real structured monitor through ``AutoNudgeService.add_monitor`` and drive
the real work-ledger store, the patrol probe and ``work_ledger.is_stale``.
"""

from __future__ import annotations

import json

import pytest
from autonudge_helpers import _enable  # noqa: F401
from autonudge_helpers import svc_fixture  # noqa: F401

from kiro_crew import ledger_wake, work_ledger
from kiro_crew.monitoring.models import MonitorBudgets, MonitorOutcome
from kiro_crew.probes.work_ledger import WorkLedgerProbe

CONDUCTOR = "chat-1-conductor"
LONG_AGO = "2000-01-01T00:00:00+00:00"


class _PatrolCtx:
    class job:  # noqa: N801 - the probe reads ctx.job.id
        id = "loop-patrol"

    message = json.dumps({"conductor": CONDUCTOR})


def _worker(index: int) -> str:
    return f"chat-2-worker-{index}"


def _items_waiting_on_ci(count: int) -> list[str]:
    work_ledger.ensure_conductor(CONDUCTOR, goal="ship the fixes")
    work_ledger.apply_conductor_action(
        CONDUCTOR, "goal", concurrency_cap=work_ledger.MAX_GOAL_CONCURRENCY_CAP
    )
    ids = []
    for index in range(count):
        item = work_ledger.apply_conductor_action(
            CONDUCTOR, "create", title=f"fix {index}", acceptance={"kind": "human_approval"}
        )["item"]
        work_ledger.apply_conductor_action(
            CONDUCTOR, "bind", item_id=item.item_id, worker_session_key=_worker(index)
        )
        work_ledger.apply_worker_report(
            CONDUCTOR, item.item_id, status="progress", summary="PR open, watching CI"
        )
        ids.append(item.item_id)
    return ids


async def _watch_own_pull_request(svc, index: int) -> None:
    await svc.add_monitor(
        slot_key=_worker(index),
        kind="github_pull_request",
        target=f"owner/repo#{100 + index}",
        objective="review_ready",
        cadence_secs=300,
        budgets=MonitorBudgets(),
    )


def _past_the_stale_window(item: work_ledger.WorkItem) -> work_ledger.WorkItem:
    item.last_report_at = LONG_AGO
    item.created_at = LONG_AGO
    return item


@pytest.mark.asyncio
@pytest.mark.parametrize("workers", [1, 5])
async def test_the_patrol_raises_no_stall_for_workers_inside_their_monitor(
    svc, monkeypatch, workers
):
    await svc.start()
    try:
        ids = set(_items_waiting_on_ci(workers))
        for index in range(workers):
            await _watch_own_pull_request(svc, index)
        real_list = work_ledger.list_work_items
        monkeypatch.setattr(
            work_ledger,
            "list_work_items",
            lambda key, *a, **kw: [
                _past_the_stale_window(i) if i.item_id in ids else i
                for i in real_list(key, *a, **kw)
            ],
        )
        probe = WorkLedgerProbe(
            worker_running=lambda _key: False,
            worker_closed=lambda _key: False,
            worker_looping=svc._worker_looping,
            worker_loop_held=svc._worker_loop_held,
        )
        ctx = _PatrolCtx()
        probe.identity(ctx)
        stalls = [o for o in probe.observe(ctx).observations if "reason=stall" in o.brief]
        assert stalls == [], (
            f"{len(stalls)} stall wake(s) for {workers} worker(s) each inside an active "
            "monitor_watch on its own session"
        )
    finally:
        svc.stop()


@pytest.mark.asyncio
async def test_an_active_monitor_keeps_the_item_off_stale(svc):
    await svc.start()
    try:
        (item_id,) = _items_waiting_on_ci(1)
        await _watch_own_pull_request(svc, 0)
        looping = ledger_wake.worker_looping(svc, _worker(0))
        assert looping is True
        item = work_ledger.read_work_item(CONDUCTOR, item_id)
        assert item is not None
        assert (
            work_ledger.is_stale(
                _past_the_stale_window(item),
                worker_running=False,
                worker_looping=looping,
                worker_loop_held=ledger_wake.worker_loop_held(svc, _worker(0)),
            )
            is False
        )
    finally:
        svc.stop()


@pytest.mark.asyncio
async def test_a_stopped_monitor_leaves_the_worker_flaggable(svc):
    await svc.start()
    try:
        (item_id,) = _items_waiting_on_ci(1)
        await _watch_own_pull_request(svc, 0)
        loop = svc.get_by_slot(_worker(0))
        assert loop is not None
        await svc.stop_monitor(loop.id)
        looping = ledger_wake.worker_looping(svc, _worker(0))
        assert looping is False
        item = work_ledger.read_work_item(CONDUCTOR, item_id)
        assert item is not None
        assert (
            work_ledger.is_stale(
                _past_the_stale_window(item), worker_running=False, worker_looping=looping
            )
            is True
        )
    finally:
        svc.stop()


@pytest.mark.asyncio
async def test_a_monitor_past_its_runtime_budget_does_not_count(svc):
    await svc.start()
    try:
        _items_waiting_on_ci(1)
        await _watch_own_pull_request(svc, 0)
        loop = svc.get_by_slot(_worker(0))
        assert loop is not None and loop.monitor is not None
        assert ledger_wake.worker_looping(svc, _worker(0)) is True
        # Created at the epoch's first second: any wall clock has spent its budget.
        loop.monitor.created_ts = 1.0
        assert ledger_wake.worker_looping(svc, _worker(0)) is False
    finally:
        svc.stop()


@pytest.mark.asyncio
async def test_a_settled_monitor_does_not_count(svc):
    await svc.start()
    try:
        _items_waiting_on_ci(1)
        await _watch_own_pull_request(svc, 0)
        loop = svc.get_by_slot(_worker(0))
        assert loop is not None and loop.monitor is not None
        loop.monitor.outcome = MonitorOutcome.SUCCESS
        assert ledger_wake.worker_looping(svc, _worker(0)) is False
    finally:
        svc.stop()
