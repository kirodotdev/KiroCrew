"""Binding a released item to a worker clears the ``wake_at`` its deleted worker left.

A local worker may say it is idle until a ``wake_at``; staleness counts from there.
Deleting that worker's chat releases its open item with the ``wake_at`` still set.
The worker that gets the item next, local or on a crew, has made no report yet, so
the old ``wake_at`` would start its quiet window hours out and a worker that never
reports could not read stale until the deleted worker's resume time.

The stored record and the rebuild from the crew log both drop it at the bind.
Real routes, store, release, bound create and fold; only the crew is a stub.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import test_remote_dispatch_hub_ingest as hub
import test_remote_dispatch_released_wake_at as released
from test_remote_dispatch_hub_ingest import StubCrew
from work_ledger_projection_helpers import (
    _SLOTS,
    ACCEPTANCE,
    CONDUCTOR,
    WORKER,
    _record,
    _report,
    _Slot,
)

from kiro_crew import work_ledger
from kiro_crew.dashboard.handlers import work_ledger as routes

_isolated = released._isolated
recorded = hub.recorded
peer = hub.peer
_no_background_puller = hub._no_background_puller

SECOND_WORKER = "chat-9-worker-two"


async def _released_local(monkeypatch, wake: datetime) -> str:
    """A local worker reports with *wake*, then its chat is deleted: the item is unbound."""
    status, body = await _record(CONDUCTOR, {"action": "goal", "goal": "ship it", "round": 1})
    assert status == 200, body
    status, body = await _record(
        CONDUCTOR, {"action": "create", "title": "item one", "acceptance": ACCEPTANCE}
    )
    assert status == 200, body
    item_id = body["item"]["item_id"]
    for worker in (WORKER, SECOND_WORKER):
        _SLOTS[worker] = _Slot(created_by=CONDUCTOR)
    status, body = await _record(
        CONDUCTOR, {"action": "bind", "item_id": item_id, "worker_session_key": WORKER}
    )
    assert status == 200, body
    status, body = await _report(
        WORKER,
        {
            "status": "progress",
            "summary": "waiting on CI",
            "wake_at": released._iso(wake),
        },
    )
    assert status == 200, body
    monkeypatch.setattr(routes, "_conductor_unit", lambda state, board, **_kw: f"unit:{board}")
    assert await routes.release_deleted_worker(hub._state(None), f"dashboard_{WORKER}") is None
    held = work_ledger.read_work_item(CONDUCTOR, item_id)
    assert held is not None and not held.worker_session_key and held.wake_at
    return item_id


def _stale_after_quiet(item) -> bool:
    later = datetime.now(timezone.utc) + timedelta(minutes=45)
    return work_ledger.is_stale(item, worker_running=False, now=later)


def test_binding_a_released_item_to_a_crew_clears_the_old_wake_at(
    recorded, peer: StubCrew, monkeypatch
):
    now = datetime.now(timezone.utc)

    async def go() -> str:
        return await released._released_to_crew(peer, monkeypatch, now + timedelta(hours=3))

    item_id = asyncio.run(go())
    item = work_ledger.read_work_item(CONDUCTOR, item_id)
    assert item is not None and item.worker_instance_id
    assert item.wake_at is None, f"the bind kept the released worker's wake_at {item.wake_at}"
    # The crew has not reported: 45 quiet minutes is past the window and before the old
    # wake_at.
    assert _stale_after_quiet(item)


def test_the_rebuild_agrees_after_a_crew_bind(recorded, peer: StubCrew, monkeypatch):
    now = datetime.now(timezone.utc)

    async def go() -> str:
        return await released._released_to_crew(peer, monkeypatch, now + timedelta(hours=3))

    item_id = asyncio.run(go())
    stored = work_ledger.read_work_item(CONDUCTOR, item_id)
    folded = hub.fold_recorded(recorded)["items"][item_id]
    assert folded.get("worker_instance_id") == stored.worker_instance_id
    assert folded.get("wake_at") == stored.wake_at is None, folded


def test_binding_a_released_item_to_a_new_local_worker_clears_the_old_wake_at(
    recorded, monkeypatch
):
    now = datetime.now(timezone.utc)

    async def go() -> str:
        item_id = await _released_local(monkeypatch, now + timedelta(hours=3))
        status, body = await _record(
            CONDUCTOR,
            {"action": "bind", "item_id": item_id, "worker_session_key": SECOND_WORKER},
        )
        assert status == 200, body
        return item_id

    item_id = asyncio.run(go())
    stored = work_ledger.read_work_item(CONDUCTOR, item_id)
    assert stored is not None and stored.worker_session_key == SECOND_WORKER
    assert stored.wake_at is None, f"the bind kept the released worker's wake_at {stored.wake_at}"
    assert _stale_after_quiet(stored)
    folded = hub.fold_recorded(recorded)["items"][item_id]
    assert folded.get("wake_at") is None, folded


def test_a_report_still_replaces_wake_at_in_the_rebuild(recorded, monkeypatch):
    now = datetime.now(timezone.utc)

    async def go() -> str:
        item_id = await _released_local(monkeypatch, now + timedelta(hours=3))
        status, body = await _record(
            CONDUCTOR,
            {"action": "bind", "item_id": item_id, "worker_session_key": SECOND_WORKER},
        )
        assert status == 200, body
        later = released._iso(now + timedelta(hours=2))
        status, body = await _report(
            SECOND_WORKER, {"status": "progress", "summary": "waiting", "wake_at": later}
        )
        assert status == 200, body
        assert hub.fold_recorded(recorded)["items"][item_id].get("wake_at") == later
        status, body = await _report(
            SECOND_WORKER, {"status": "progress", "summary": "running again"}
        )
        assert status == 200, body
        return item_id

    item_id = asyncio.run(go())
    folded = hub.fold_recorded(recorded)["items"][item_id]
    assert folded.get("summary") == "running again" and folded.get("wake_at") is None, folded
