"""A released item sent to a crew files every crew report on its first pull.

Deleting a local worker's chat releases its open item, which keeps that worker's
``last_report_at``. The bound create that then sends the item to a crew starts the
new binding from a fresh remote record, so its first pull has no report floor: every
crew report since the bind is filed, in order, whatever the crew's clock reads.
Drives the real ledger routes, store, release, bound create and ingest; only the
crew is a stub.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from typing import Any

import pytest
import test_remote_dispatch_hub_ingest as hub
import work_ledger_projection_helpers as helpers
from test_remote_dispatch_hub_ingest import CREW, PEER_SLOT, StubCrew, _read, _state
from work_ledger_projection_helpers import CONDUCTOR, WORKER, _board, _report

from kiro_crew import work_ledger
from kiro_crew.dashboard.handlers import remote_ingest
from kiro_crew.dashboard.handlers import work_ledger as routes

_isolated = helpers._isolated
recorded = hub.recorded

#: The crew worker's reports between the bind and the hub's first pull.
_CREW_REPORTS = [
    ("question", "which branch?"),
    ("progress", "step 1"),
    ("blocked", "need a login"),
    ("progress", "step 2"),
]


@pytest.fixture(autouse=True)
def _no_background_puller(_floor_monkeypatch):
    """These tests drive the read path's own pull, as the hub ingest tests do."""
    from kiro_crew.dashboard.handlers import remote_puller

    _floor_monkeypatch.setattr(remote_puller, "ensure_running", lambda state: None)


@pytest.fixture
def peer(monkeypatch) -> StubCrew:
    monkeypatch.setattr("kiro_crew.remote_dispatch.remote_dispatch_enabled", lambda: True)
    return StubCrew()


async def _released_then_sent_to_the_crew(peer: StubCrew) -> tuple[str, datetime]:
    """A local worker reports, its chat is deleted, and the conductor sends the
    released item to a crew. ``(item id, the released worker's report stamp)``."""
    item_id = await _board()
    status, body = await _report(WORKER, {"status": "progress", "summary": "local start"})
    assert status == 200, body
    assert await routes.release_deleted_worker(_state(peer), f"dashboard_{WORKER}") is None
    released = work_ledger.read_work_item(CONDUCTOR, item_id)
    assert released is not None and released.worker_session_key is None
    assert released.last_report_at
    slot, _payload, item = await remote_ingest.create_bound(
        _state(peer), peer, CONDUCTOR, CREW, item_id, {"memory_mode": "persistent"}
    )
    assert slot == PEER_SLOT and item.worker_instance_id == CREW
    peer.work_item["item_id"] = item_id
    return item_id, datetime.fromisoformat(released.last_report_at)


def _filed(recorded: list[tuple[str, dict[str, Any]]]) -> list[str]:
    """The crew worker's reports the hub filed, oldest first."""
    return [
        d["event"] for _u, d in recorded if d.get("by") == PEER_SLOT and d.get("action") == "report"
    ]


@pytest.mark.parametrize("count", [2, 4])
def test_the_first_pull_files_every_crew_report_since_the_bind(recorded, peer, count):
    async def go() -> None:
        item_id, released_at = await _released_then_sent_to_the_crew(peer)
        reports = _CREW_REPORTS[:count]
        for n, (status, text) in enumerate(reports, start=1):
            peer.report(status, text, (released_at + timedelta(seconds=n)).isoformat())
        await _read(peer)
        assert _filed(recorded) == [text for _status, text in reports]
        assert work_ledger.read_work_item(CONDUCTOR, item_id).summary == reports[-1][1]

    asyncio.run(go())


def test_a_crew_report_stamped_before_the_released_workers_is_filed(recorded, peer):
    async def go() -> None:
        item_id, released_at = await _released_then_sent_to_the_crew(peer)
        # The crew's clock runs a minute behind the hub's.
        stamp = (released_at - timedelta(seconds=60)).isoformat()
        peer.report("question", "which branch?", stamp)
        await _read(peer)
        assert _filed(recorded) == ["which branch?"]
        assert work_ledger.read_work_item(CONDUCTOR, item_id).summary == "which branch?"

    asyncio.run(go())
