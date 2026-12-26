from __future__ import annotations

import asyncio
from typing import Any

import pytest
import test_remote_dispatch_hub_ingest as hub
import test_remote_dispatch_released_wake_at as released
import work_ledger_helpers
from test_remote_dispatch_hub_ingest import CREW, PEER_SLOT, StubCrew
from test_workstreams_fold import NOON, _board, _fold, _opened, _task, _work
from work_ledger_helpers import CONDUCTOR, _new_item
from work_ledger_projection_helpers import _SLOTS, ACCEPTANCE, WORKER, _record, _report, _Slot

from kiro_crew import work_ledger as wl
from kiro_crew import work_verify
from kiro_crew.crew_log import projection
from kiro_crew.dashboard.handlers import remote_ingest
from kiro_crew.dashboard.handlers import work_ledger as routes

_isolated_home = work_ledger_helpers._isolated_home
_isolated = released._isolated
recorded = hub.recorded
peer = hub.peer
_no_background_puller = hub._no_background_puller

SECOND_WORKER = "chat-9-worker-two"
CREW_BAR = {"kind": "file", "path": "/home/crewuser/crew-test/handover.md"}
CREW_STAMP = "2026-11-20T05:00:00+00:00"


def _board_now() -> dict[str, Any]:
    items = wl.list_work_items(CONDUCTOR)
    return {"items": [i.to_dict() for i in items], "accept_batch": wl.accept_batch(items)}


def _crew_reported_then_retired(
    status: str = "done", report_reason: str | None = None, reason: str = "crew_unreachable"
) -> str:
    item = _new_item(acceptance=CREW_BAR)
    wl.apply_remote_bind(
        CONDUCTOR, item, worker_session_key="peer-slot", worker_instance_id="inst_linux_crew"
    )
    wl.apply_remote_report(
        CONDUCTOR,
        item,
        status=status,
        reason=report_reason,
        summary="wrote it on the crew",
        reported_at=CREW_STAMP,
    )
    wl.apply_remote_retire(
        CONDUCTOR,
        item,
        worker_session_key="peer-slot",
        worker_instance_id="inst_linux_crew",
        reason=reason,
    )
    held = wl.read_work_item(CONDUCTOR, item)
    assert held is not None and not held.worker_session_key
    assert held.status == status and held.reason == report_reason
    return item


def test_a_local_bind_after_a_retire_drops_the_crew_workers_done():
    item = _crew_reported_then_retired()
    wl.apply_conductor_action(CONDUCTOR, "bind", item_id=item, worker_session_key="chat-local")
    stored = wl.read_work_item(CONDUCTOR, item)
    assert stored is not None and stored.worker_session_key == "chat-local"
    assert stored.status is None and stored.reason is None
    assert stored.summary == "wrote it on the crew" and stored.last_report_at == CREW_STAMP
    assert work_verify.select_done(_board_now()) == ([], [])


def test_a_crew_bind_after_a_retire_drops_the_earlier_crew_workers_report():
    item = _crew_reported_then_retired("blocked", "needs_human", "wrong_crew")
    wl.apply_remote_bind(
        CONDUCTOR, item, worker_session_key="peer-slot-2", worker_instance_id="inst_other_crew"
    )
    stored = wl.read_work_item(CONDUCTOR, item)
    assert stored is not None and stored.worker_instance_id == "inst_other_crew"
    assert stored.status is None and stored.reason is None


def test_a_bind_back_to_the_same_crew_drops_its_earlier_done():
    item = _crew_reported_then_retired()
    wl.apply_remote_bind(
        CONDUCTOR, item, worker_session_key="peer-slot-3", worker_instance_id="inst_linux_crew"
    )
    stored = wl.read_work_item(CONDUCTOR, item)
    assert stored is not None and stored.status is None
    assert work_verify.select_done(_board_now()) == ([], [])


def test_the_new_workers_own_done_is_evaluated():
    item = _crew_reported_then_retired()
    wl.apply_conductor_action(CONDUCTOR, "bind", item_id=item, worker_session_key="chat-local")
    wl.apply_worker_report(CONDUCTOR, item, status="done", summary="wrote it here")
    entries, _skipped = work_verify.select_done(_board_now())
    assert [entry["id"] for entry in entries] == [item]


def test_a_failed_done_retried_by_the_new_worker_is_evaluated():
    item = _new_item(acceptance=CREW_BAR)
    wl.apply_conductor_action(CONDUCTOR, "bind", item_id=item, worker_session_key=WORKER)
    wl.apply_worker_report(CONDUCTOR, item, status="done", summary="first worker")
    wl.apply_conductor_action(CONDUCTOR, "verdict", item_id=item, verdict="fail")
    wl.apply_local_release(CONDUCTOR, item, worker_session_key=WORKER)
    wl.apply_conductor_action(CONDUCTOR, "bind", item_id=item, worker_session_key=SECOND_WORKER)
    assert work_verify.select_done(_board_now()) == ([], [])
    wl.apply_worker_report(CONDUCTOR, item, status="done", summary="second worker")
    retried = wl.read_work_item(CONDUCTOR, item)
    assert retried is not None and retried.verdict is None
    entries, _skipped = work_verify.select_done(_board_now())
    assert [entry["id"] for entry in entries] == [item]


def test_a_bind_after_a_local_release_drops_the_released_workers_done():
    item = _new_item(acceptance=CREW_BAR)
    wl.apply_conductor_action(CONDUCTOR, "bind", item_id=item, worker_session_key=WORKER)
    wl.apply_worker_report(CONDUCTOR, item, status="done", summary="first worker")
    wl.apply_local_release(CONDUCTOR, item, worker_session_key=WORKER)
    wl.apply_conductor_action(CONDUCTOR, "bind", item_id=item, worker_session_key=SECOND_WORKER)
    stored = wl.read_work_item(CONDUCTOR, item)
    assert stored is not None and stored.status is None
    assert work_verify.select_done(_board_now()) == ([], [])


def test_a_bind_after_a_local_release_drops_the_released_workers_reason():
    item = _new_item()
    wl.apply_conductor_action(CONDUCTOR, "bind", item_id=item, worker_session_key=WORKER)
    wl.apply_worker_report(
        CONDUCTOR, item, status="blocked", reason="needs_human", summary="first worker"
    )
    wl.apply_local_release(CONDUCTOR, item, worker_session_key=WORKER)
    wl.apply_conductor_action(CONDUCTOR, "bind", item_id=item, worker_session_key=SECOND_WORKER)
    stored = wl.read_work_item(CONDUCTOR, item)
    assert stored is not None and stored.status is None and stored.reason is None


async def _released(monkeypatch, report: dict[str, Any]) -> str:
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
    status, body = await _report(WORKER, report)
    assert status == 200, body
    monkeypatch.setattr(routes, "_conductor_unit", lambda state, board, **_kw: f"unit:{board}")
    assert await routes.release_deleted_worker(hub._state(None), f"dashboard_{WORKER}") is None
    held = wl.read_work_item(CONDUCTOR, item_id)
    assert held is not None and not held.worker_session_key and held.status == report["status"]
    assert held.reason == report.get("reason")
    return item_id


DONE = {"status": "done", "summary": "first worker", "artifacts": {"commit": "abc123"}}
BLOCKED = {"status": "blocked", "reason": "needs_human", "summary": "first worker"}


def test_the_rebuild_agrees_after_a_local_rebind(recorded, monkeypatch):
    async def go() -> str:
        item_id = await _released(monkeypatch, BLOCKED)
        status, body = await _record(
            CONDUCTOR,
            {"action": "bind", "item_id": item_id, "worker_session_key": SECOND_WORKER},
        )
        assert status == 200, body
        return item_id

    item_id = asyncio.run(go())
    stored = wl.read_work_item(CONDUCTOR, item_id)
    assert stored is not None and stored.status is None and stored.reason is None
    folded = hub.fold_recorded(recorded)["items"][item_id]
    assert folded.get("status") is None and folded.get("reason") is None, folded
    assert folded.get("summary") == stored.summary == "first worker", folded


def test_the_rebuild_agrees_after_a_crew_bind(recorded, peer: StubCrew, monkeypatch):
    async def go() -> str:
        item_id = await _released(monkeypatch, DONE)
        slot, _payload, _item = await remote_ingest.create_bound(
            hub._state(peer), peer, CONDUCTOR, CREW, item_id, {"memory_mode": "persistent"}
        )
        assert slot == PEER_SLOT
        return item_id

    item_id = asyncio.run(go())
    stored = wl.read_work_item(CONDUCTOR, item_id)
    assert stored is not None and stored.worker_instance_id and stored.status is None
    folded = hub.fold_recorded(recorded)["items"][item_id]
    assert folded.get("status") is None, folded
    assert folded.get("artifacts") == stored.artifacts == {"commit": "abc123"}, folded


def test_the_workstreams_row_drops_the_earlier_workers_status():
    value = _fold(
        [
            _opened(CONDUCTOR),
            _work("goal", goal="rebind", round=1),
            _work("create", item_id="it_1", title="the item", round=1),
            _work("bind", item_id="it_1", worker_session_key="chat-2-worker-a"),
            _work("report", actor="worker", item_id="it_1", status="blocked", reason="needs_human"),
            _work("release", item_id="it_1", worker_session_key=""),
            _work("bind", item_id="it_1", worker_session_key="chat-3-worker-b"),
        ]
    )
    task = _task(_board(value, "rebind"), "the item")
    assert task["status"] is None


def test_a_bind_over_a_bound_item_keeps_the_current_workers_done():
    item = _new_item(acceptance=CREW_BAR)
    wl.apply_conductor_action(CONDUCTOR, "bind", item_id=item, worker_session_key=WORKER)
    wl.apply_worker_report(CONDUCTOR, item, status="done", summary="current worker")
    with pytest.raises(wl.WorkLedgerError) as local:
        wl.apply_conductor_action(CONDUCTOR, "bind", item_id=item, worker_session_key=SECOND_WORKER)
    with pytest.raises(wl.WorkLedgerError) as crew:
        wl.apply_remote_bind(
            CONDUCTOR, item, worker_session_key="peer-slot", worker_instance_id="inst_linux_crew"
        )
    assert local.value.code == crew.value.code == "already_bound"
    stored = wl.read_work_item(CONDUCTOR, item)
    assert stored is not None and stored.worker_session_key == WORKER
    assert stored.status == "done"


def _work_fold(entries: list[Any]) -> dict[str, Any]:
    state = projection.initial("work")
    bind = projection._FOLDS["work"].bind_slot
    assert bind is not None
    bind(state.state, "chat-1-lead")
    folded = projection.projection_of(projection.advance(state, entries)).value
    return {row["item_id"]: row for row in folded["items"]}


def test_an_earlier_workers_log_report_does_not_restore_its_done_after_a_rebind():
    first, second = "chat-2-worker-a", "chat-3-worker-b"
    board = [
        _opened("chat-1-lead"),
        _work("create", actor="conductor", item_id="it_1", title="the item", time=NOON),
        _work("bind", actor="conductor", item_id="it_1", worker_session_key=first, time=NOON + 1),
        _work("release", actor="conductor", item_id="it_1", worker_session_key="", time=NOON + 3),
        _work("bind", actor="conductor", item_id="it_1", worker_session_key=second, time=NOON + 4),
    ]
    earlier = _work(
        "report",
        actor="worker",
        by=first,
        item_id="it_1",
        status="done",
        reason="approval",
        wake_at="2026-12-26T12:00:00+00:00",
        summary="first worker",
        artifacts={"commit": "abc123"},
        last_report_at="2026-12-26T09:00:00+00:00",
        event_kind="report",
        event="first worker",
        time=NOON + 2,
    )
    item = _work_fold([*board, earlier])["it_1"]
    assert item["status"] is None and item["reason"] is None and "wake_at" not in item
    assert item["summary"] == "first worker" and item["artifacts"] == {"commit": "abc123"}
    assert item["last_report_at"] == "2026-12-26T09:00:00+00:00"
    assert [event["kind"] for event in item["events"]] == ["report"]
    assert "_bound_ms" not in item

    current = _work(
        "report", actor="worker", by=second, item_id="it_1", status="progress", time=NOON + 5
    )
    assert _work_fold([*board, earlier, current])["it_1"]["status"] == "progress"
    resume = "2026-12-26T13:00:00+00:00"
    waiting = _work(
        "report",
        actor="worker",
        by=second,
        item_id="it_1",
        status="progress",
        wake_at=resume,
        time=NOON + 5,
    )
    late = _work("report", actor="worker", by=first, item_id="it_1", status="done", time=NOON + 2)
    item = _work_fold([*board, waiting, late])["it_1"]
    assert item["status"] == "progress" and item["wake_at"] == resume

    asking = _work(
        "report",
        actor="worker",
        by=second,
        item_id="it_1",
        status="blocked",
        reason="needs_human",
        time=NOON + 6,
    )
    stale = _work("report", actor="worker", by=first, item_id="it_1", status="done", time=NOON + 2)
    item = _work_fold([*board, asking, stale])["it_1"]
    assert item["status"] == "blocked" and item["reason"] == "needs_human"

    tied = _work("report", actor="worker", by=second, item_id="it_1", status="done", time=NOON + 4)
    assert _work_fold([*board, tied])["it_1"]["status"] == "done"


def test_the_work_and_workstreams_savepoints_from_before_the_bind_clear_retire():
    base = projection._FOLD_STATE_VERSION_BASE
    assert projection._FOLDS["work"].state_version == base + 6
    assert projection._FOLDS["workstreams"].state_version == base + 9
