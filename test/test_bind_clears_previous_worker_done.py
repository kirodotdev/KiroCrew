from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
import test_remote_dispatch_hub_ingest as hub
import test_remote_dispatch_released_wake_at as released
import work_ledger_helpers
from test_remote_dispatch_hub_ingest import CREW, PEER_SLOT, StubCrew
from test_workstreams_fold import NOON, _board, _fold, _opened, _task, _work
from work_ledger_helpers import CONDUCTOR, _new_item
from work_ledger_projection_helpers import _SLOTS, ACCEPTANCE, WORKER, _record, _report, _Slot

from kiro_crew import ledger_wake
from kiro_crew import work_ledger as wl
from kiro_crew import work_verify
from kiro_crew.crew_log import projection
from kiro_crew.dashboard.handlers import remote_ingest
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.dashboard.handlers import work_ledger_recording
from kiro_crew.probes.work_ledger import worker_report_revision

_isolated_home = work_ledger_helpers._isolated_home
_isolated = released._isolated
recorded = hub.recorded
peer = hub.peer
_no_background_puller = hub._no_background_puller

SECOND_WORKER = "chat-9-worker-two"
CREW_BAR = {"kind": "file", "path": "/srv/crew-test/handover.md"}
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


def test_a_local_bind_leaves_the_worker_report_revision_alone():
    item = _crew_reported_then_retired()
    before = worker_report_revision(wl.list_work_items(CONDUCTOR))
    wl.apply_conductor_action(CONDUCTOR, "bind", item_id=item, worker_session_key="chat-local")
    assert worker_report_revision(wl.list_work_items(CONDUCTOR)) == before
    wl.apply_worker_report(CONDUCTOR, item, status="done", summary="wrote it on the crew")
    assert worker_report_revision(wl.list_work_items(CONDUCTOR)) != before


def test_a_crew_bind_leaves_the_worker_report_revision_alone():
    item = _crew_reported_then_retired("blocked", "needs_human", "wrong_crew")
    before = worker_report_revision(wl.list_work_items(CONDUCTOR))
    wl.apply_remote_bind(
        CONDUCTOR, item, worker_session_key="peer-slot-2", worker_instance_id="inst_other_crew"
    )
    assert worker_report_revision(wl.list_work_items(CONDUCTOR)) == before
    wl.apply_remote_report(
        CONDUCTOR,
        item,
        status="blocked",
        reason="needs_human",
        summary="wrote it on the crew",
        reported_at="2026-11-20T06:00:00+00:00",
    )
    assert worker_report_revision(wl.list_work_items(CONDUCTOR)) != before


def test_a_same_second_status_change_moves_the_worker_report_revision():
    item = _new_item(acceptance=CREW_BAR)
    wl.apply_remote_bind(
        CONDUCTOR, item, worker_session_key="peer-slot", worker_instance_id="inst_linux_crew"
    )
    wl.apply_remote_report(
        CONDUCTOR, item, status="blocked", summary="same words", reported_at=CREW_STAMP
    )
    before = worker_report_revision(wl.list_work_items(CONDUCTOR))
    wl.apply_remote_report(
        CONDUCTOR, item, status="progress", summary="same words", reported_at=CREW_STAMP
    )
    stored = wl.read_work_item(CONDUCTOR, item)
    assert stored is not None and stored.last_report_at == CREW_STAMP
    assert stored.status == stored.last_report_status == "progress"
    assert worker_report_revision(wl.list_work_items(CONDUCTOR)) != before


def test_a_guard_report_is_the_status_a_later_bind_keeps():
    item = _crew_reported_then_retired("progress")
    assert wl.apply_guard_report(CONDUCTOR, item, summary="stopped a process tree") is not None
    before = worker_report_revision(wl.list_work_items(CONDUCTOR))
    wl.apply_conductor_action(CONDUCTOR, "bind", item_id=item, worker_session_key="chat-local")
    stored = wl.read_work_item(CONDUCTOR, item)
    assert stored is not None and stored.status is None
    assert stored.last_report_status == "question"
    assert worker_report_revision(wl.list_work_items(CONDUCTOR)) == before


def test_an_item_stored_before_the_upgrade_keeps_its_worker_report_revision():
    item = _crew_reported_then_retired("blocked", "needs_human", "wrong_crew")
    path = wl.item_path(CONDUCTOR, item)
    record = json.loads(path.read_text(encoding="utf-8"))
    assert record.pop("last_report_status") == "blocked"
    path.write_text(json.dumps(record), encoding="utf-8")
    saved = ledger_wake.revision(
        {item: json.dumps([CREW_STAMP, "blocked", "wrote it on the crew"], default=str)}
    )
    assert worker_report_revision(wl.list_work_items(CONDUCTOR)) == saved
    wl.apply_conductor_action(CONDUCTOR, "bind", item_id=item, worker_session_key="chat-local")
    stored = wl.read_work_item(CONDUCTOR, item)
    assert stored is not None and stored.status is None
    assert worker_report_revision(wl.list_work_items(CONDUCTOR)) == saved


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
    assert folded.get("last_report_status") == stored.last_report_status == "blocked", folded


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
    assert folded.get("last_report_status") == stored.last_report_status == "done", folded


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


def test_an_earlier_workers_log_report_does_not_restore_the_workstreams_status():
    first, second = "chat-2-worker-a", "chat-3-worker-b"
    board = [
        _opened(CONDUCTOR),
        _work("goal", goal="rebind", round=1),
        _work("create", item_id="it_1", title="the item", round=1, time=NOON),
        _work("bind", item_id="it_1", worker_session_key=first, time=NOON + 1),
        _work("release", item_id="it_1", worker_session_key="", time=NOON + 3),
        _work("bind", item_id="it_1", worker_session_key=second, time=NOON + 4),
    ]

    def status(*reports: Any) -> Any:
        return _task(_board(_fold([*board, *reports]), "rebind"), "the item")["status"]

    def report(by: str, status: str, time: int) -> Any:
        return _work("report", actor="worker", by=by, item_id="it_1", status=status, time=time)

    assert status(report(first, "done", NOON + 2)) is None
    assert status(report(first, "done", NOON + 4)) is None
    assert status(report(second, "done", NOON + 4)) == "done"
    assert status(report(second, "progress", NOON + 5), report(first, "done", NOON + 2)) == (
        "progress"
    )
    newer = _work(
        "report", actor="worker", by=second, item_id="it_1", summary="second", time=NOON + 5
    )
    late = _work("report", actor="worker", by=first, item_id="it_1", summary="first", time=NOON + 2)
    row = _task(_board(_fold([*board, newer, late]), "rebind"), "the item")
    assert row["summary"] == "second"
    asked = _work("ask", item_id="it_1", time=NOON + 5)
    late = _work("report", actor="worker", by=first, item_id="it_1", status="done", time=NOON + 2)
    row = _task(_board(_fold([*board, asked, late]), "rebind"), "the item")
    assert row["awaits_person"] is True and row["status"] is None


def test_a_workers_report_in_its_own_binds_millisecond_still_applies_after_a_release():
    worker = "chat-2-worker-a"
    board = [
        _opened(CONDUCTOR),
        _work("goal", goal="rebind", round=1),
        _work("create", item_id="it_1", title="the item", round=1, time=NOON),
        _work("bind", item_id="it_1", worker_session_key=worker, time=NOON + 1),
        _work("release", item_id="it_1", worker_session_key="", time=NOON + 3),
    ]
    own = _work("report", actor="worker", by=worker, item_id="it_1", status="done", time=NOON + 1)
    row = _work_fold([*board, own])["it_1"]
    assert row["status"] == "done" and "_bound_by" not in row
    assert _task(_board(_fold([*board, own]), "rebind"), "the item")["status"] == "done"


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
    tied_earlier = _work(
        "report", actor="worker", by=first, item_id="it_1", status="done", time=NOON + 4
    )
    assert _work_fold([*board, tied_earlier])["it_1"]["status"] is None

    newer = _work(
        "report",
        actor="worker",
        by=second,
        item_id="it_1",
        status="progress",
        summary="second worker",
        last_report_at="2026-12-26T11:00:00+00:00",
        event_kind="report",
        event="second worker",
        time=NOON + 5,
    )
    late_earlier = _work(
        "report",
        actor="worker",
        by=first,
        item_id="it_1",
        status="done",
        summary="first worker",
        artifacts={"commit": "abc123"},
        last_report_at="2026-12-26T09:00:00+00:00",
        event_kind="report",
        event="first worker",
        time=NOON + 2,
    )
    item = _work_fold([*board, newer, late_earlier])["it_1"]
    assert item["status"] == "progress" and item["summary"] == "second worker"
    assert item["last_report_at"] == "2026-12-26T11:00:00+00:00" and not item.get("artifacts")
    assert [event["kind"] for event in item["events"]] == ["report", "report"]
    assert "_bound_reported" not in item


def test_a_baseline_bind_keeps_the_items_last_report_status():
    opened = _opened("chat-1-lead")
    baseline = _work(
        "bind",
        actor="conductor",
        item_id="it_1",
        baseline=True,
        title="the item",
        worker_session_key="chat-2-worker-a",
        status=None,
        last_report_status="blocked",
        summary="first worker",
        last_report_at="2026-12-26T09:00:00+00:00",
        event_kind="bind",
        event="chat-2-worker-a",
        time=NOON,
    )
    item = _work_fold([opened, baseline])["it_1"]
    assert item["status"] is None and item["last_report_status"] == "blocked"
    assert wl.WorkItem.from_dict(item).last_report_status == "blocked"
    held = wl.WorkItem(status=None, last_report_status="blocked")
    assert work_ledger_recording._baseline_fields(held, None)["last_report_status"] == "blocked"


def test_a_baseline_from_before_the_field_keeps_its_status_across_a_bind():
    opened = _opened("chat-1-lead")
    baseline = _work(
        "decide",
        actor="conductor",
        item_id="it_1",
        baseline=True,
        title="the item",
        status="done",
        summary="first worker",
        last_report_at="2026-12-26T09:00:00+00:00",
        decision="look again",
        event_kind="decide",
        event="look again",
        time=NOON,
    )
    bind = _work(
        "bind",
        actor="conductor",
        item_id="it_1",
        worker_session_key="chat-2-worker-a",
        event_kind="bind",
        event="chat-2-worker-a",
        time=NOON + 1,
    )
    item = _work_fold([opened, baseline, bind])["it_1"]
    assert item["status"] is None and item["last_report_status"] == "done"


def test_an_unknown_last_report_status_reads_the_items_status():
    record = {"status": "done", "last_report_at": CREW_STAMP, "last_report_status": "bogus"}
    assert wl.WorkItem.from_dict(record).last_report_status == "done"
    assert wl.WorkItem.from_dict({"status": "done"}).last_report_status is None


def test_a_log_report_is_an_earlier_workers_only_before_the_bind_or_by_another_worker():
    from kiro_crew.crew_log.projection_work import _work_report_predates_bind

    bound = {"_bound_ms": NOON + 4, "_bound_by": "chat-3-worker-b"}
    by_second = {"by": "chat-3-worker-b"}
    by_first = {"by": "chat-2-worker-a"}
    assert _work_report_predates_bind(by_second, NOON + 2, bound)
    assert not _work_report_predates_bind(by_first, NOON + 5, bound)
    assert not _work_report_predates_bind(by_second, NOON + 4, bound)
    assert _work_report_predates_bind(by_first, NOON + 4, bound)
    assert not _work_report_predates_bind({**by_first, "board_copy": True}, NOON + 2, bound)
    assert not _work_report_predates_bind(by_first, NOON + 2, {})


def test_the_work_and_workstreams_savepoints_from_before_the_bind_clear_retire():
    base = projection._FOLD_STATE_VERSION_BASE
    assert projection._FOLDS["work"].state_version == base + 7
    assert projection._FOLDS["workstreams"].state_version == base + 10
