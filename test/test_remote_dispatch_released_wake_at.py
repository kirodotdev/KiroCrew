"""A crew worker's report replaces the ``wake_at`` a released local worker left.

A local worker may say it is idle until a ``wake_at``; staleness counts from there.
Deleting that worker's chat releases its open item with the ``wake_at`` still set,
and the conductor may then hand the item to a crew. Every report replaces
``wake_at`` (the local write and the crew-log fold both do), so the crew worker's
report must clear it on the hub's record too, or the crew worker cannot read stale
until the deleted worker's resume time.

Real routes, store, release, bound create, ingest and fold; only the crew is a stub.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
import test_remote_dispatch_hub_ingest as hub
import work_ledger_projection_helpers as helpers
from test_remote_dispatch_hub_ingest import CREW, PEER_SLOT, StubCrew, _read, _state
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
from kiro_crew.dashboard.handlers import remote_ingest
from kiro_crew.dashboard.handlers import work_ledger as routes

_isolated = helpers._isolated
recorded = hub.recorded
peer = hub.peer
_no_background_puller = hub._no_background_puller


def _iso(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


async def _released_to_crew(peer: StubCrew, monkeypatch, wake: datetime) -> str:
    """A local worker reports with *wake*, its chat is deleted, the item goes to a crew."""
    status, body = await _record(CONDUCTOR, {"action": "goal", "goal": "ship it", "round": 1})
    assert status == 200, body
    status, body = await _record(
        CONDUCTOR, {"action": "create", "title": "item one", "acceptance": ACCEPTANCE}
    )
    assert status == 200, body
    item_id = body["item"]["item_id"]
    _SLOTS[WORKER] = _Slot(created_by=CONDUCTOR)
    status, body = await _record(
        CONDUCTOR, {"action": "bind", "item_id": item_id, "worker_session_key": WORKER}
    )
    assert status == 200, body
    status, body = await _report(
        WORKER, {"status": "progress", "summary": "waiting on CI", "wake_at": _iso(wake)}
    )
    assert status == 200, body
    monkeypatch.setattr(routes, "_conductor_unit", lambda state, board, **_kw: f"unit:{board}")
    assert await routes.release_deleted_worker(_state(None), f"dashboard_{WORKER}") is None
    released = work_ledger.read_work_item(CONDUCTOR, item_id)
    assert released is not None and not released.worker_session_key and released.wake_at
    slot, _payload, _item = await remote_ingest.create_bound(
        _state(peer), peer, CONDUCTOR, CREW, item_id, {"memory_mode": "persistent"}
    )
    assert slot == PEER_SLOT
    peer.work_item["item_id"] = item_id
    return item_id


@pytest.mark.parametrize("hours_out", [3, 20])
def test_a_crew_report_on_a_released_item_clears_the_old_wake_at(
    recorded, peer: StubCrew, monkeypatch, hours_out
):
    now = datetime.now(timezone.utc)
    reported = now + timedelta(seconds=2)

    async def go() -> str:
        item_id = await _released_to_crew(peer, monkeypatch, now + timedelta(hours=hours_out))
        peer.report("progress", "cloned the repo", _iso(reported))
        await _read(peer)
        return item_id

    item_id = asyncio.run(go())
    item = work_ledger.read_work_item(CONDUCTOR, item_id)
    assert item is not None and item.summary == "cloned the repo"
    folded = hub.fold_recorded(recorded)["items"][item_id]
    assert folded.get("wake_at") is None, folded
    assert item.wake_at is None, f"the store kept the released worker's wake_at {item.wake_at}"
    # Quiet for 45 minutes after its report: past the window, well before the old wake_at.
    assert work_ledger.is_stale(item, worker_running=False, now=reported + timedelta(minutes=45))
