"""A deleted worker chat's work-board binding is released before its transcript goes.

A worker binding is keyed on the worker's slot key, and slot keys are recycled. The
history delete therefore releases the worker's OPEN local item before the unlink, as
a recorded ``release`` entry, so a later chat under the same key is not that item's
worker and a rebuild from the record does not bind it again. A release that cannot be
recorded refuses the delete. Driven through the real routes and a real crew log.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import work_ledger_projection_helpers
from aiohttp import web
from work_ledger_projection_helpers import (
    _SLOTS,
    ACCEPTANCE,
    CONDUCTOR,
    WORKER,
    _board,
    _real_units,
    _record,
    _report,
    _Slot,
)

from kiro_crew import work_ledger as wl
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.dashboard.handlers import work_ledger_conductor as conductor
from kiro_crew.dashboard.handlers.sessions_parts import delete_routes
from kiro_crew.history import ConversationLog
from kiro_crew.testing.wait import await_until, finished, until_parked

_isolated = work_ledger_projection_helpers._isolated

CODE_WORKER_RELEASE_UNRECORDED = routes.CODE_WORKER_RELEASE_UNRECORDED
release_deleted_worker = routes.release_deleted_worker

#: The worker chat's history key, as the history delete receives it.
HISTORY_KEY = f"dashboard_{WORKER}"


def _state() -> MagicMock:
    state = MagicMock()
    state.sessions = None
    return state


def _events(item_id: str) -> list[str]:
    return [event.kind for event in wl.read_events(CONDUCTOR, item_id)]


@pytest.mark.asyncio
async def test_a_deleted_workers_open_item_is_released_and_a_reused_key_is_not_its_worker(
    monkeypatch,
):
    _real_units(monkeypatch)
    item_id = await _board()
    assert wl.read_binding(WORKER) == (CONDUCTOR, item_id)

    assert await release_deleted_worker(_state(), HISTORY_KEY) is None

    assert wl.read_binding(WORKER) is None
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert item is not None and item.state == "open" and item.worker_session_key is None
    assert _events(item_id)[-1] == "release"
    # A later chat under the recycled key is nobody's worker.
    _SLOTS[WORKER] = _Slot(created_by="someone-else")
    status, body = await _report(WORKER, {"status": "progress", "summary": "new chat"})
    assert (status, body["code"]) == (403, "not_bound"), body
    assert wl.read_work_item(CONDUCTOR, item_id).summary != "new chat"


@pytest.mark.asyncio
async def test_a_release_ends_the_worker_keys_quiet_note(monkeypatch, runtime_fabric_on):
    _real_units(monkeypatch)
    await _board()
    state = _state()
    state._work_bound_slots = {WORKER}

    assert await release_deleted_worker(state, HISTORY_KEY) is None

    assert state._work_bound_slots == set()


@pytest.mark.asyncio
async def test_a_rebuild_after_the_release_does_not_bind_the_deleted_worker_again(monkeypatch):
    _real_units(monkeypatch)
    item_id = await _board()
    assert await release_deleted_worker(_state(), HISTORY_KEY) is None

    wl.rebuild_from_projection(CONDUCTOR)

    assert wl.read_binding(WORKER) is None
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert item is not None and item.state == "open" and item.worker_session_key is None
    # The conductor can bind the open item again; a new chat is then its worker.
    _SLOTS["chat-9-next"] = _Slot(created_by=CONDUCTOR)
    status, body = await _record(
        CONDUCTOR, {"action": "bind", "item_id": item_id, "worker_session_key": "chat-9-next"}
    )
    assert status == 200, body
    wl.rebuild_from_projection(CONDUCTOR)
    assert wl.read_binding("chat-9-next") == (CONDUCTOR, item_id)
    assert wl.read_binding(WORKER) is None


@pytest.mark.asyncio
async def test_a_release_that_is_not_recorded_refuses_and_leaves_the_binding(monkeypatch):
    _real_units(monkeypatch)
    item_id = await _board()
    real = routes.crew_log_emit.on_work_recorded

    def _refuse_release(unit, data):
        return False if data.get("action") == "release" else real(unit, data)

    monkeypatch.setattr(routes.crew_log_emit, "on_work_recorded", _refuse_release)

    resp = await release_deleted_worker(_state(), HISTORY_KEY)

    assert resp is not None and resp.status == 409
    assert json.loads(resp.text)["code"] == CODE_WORKER_RELEASE_UNRECORDED
    assert wl.read_binding(WORKER) == (CONDUCTOR, item_id)
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert item is not None and item.worker_session_key == WORKER
    assert "release" not in _events(item_id)


@pytest.mark.asyncio
async def test_a_corrupt_or_missing_item_file_refuses_the_delete_and_changes_nothing(monkeypatch):
    _real_units(monkeypatch)
    item_id = await _board()
    path = wl.item_path(CONDUCTOR, item_id)
    path.write_text("{not json", encoding="utf-8")

    resp = await release_deleted_worker(_state(), HISTORY_KEY)

    assert resp is not None and resp.status == 409
    assert json.loads(resp.text)["code"] == CODE_WORKER_RELEASE_UNRECORDED
    assert wl.read_binding(WORKER) == (CONDUCTOR, item_id)
    # A binding whose item file is gone is refused too: a rebuild would restore the item
    # and, unreleased, its binding for the next chat under this key.
    path.unlink()
    resp = await release_deleted_worker(_state(), HISTORY_KEY)
    assert resp is not None and resp.status == 409
    assert json.loads(resp.text)["code"] == CODE_WORKER_RELEASE_UNRECORDED
    assert "item record is missing" in json.loads(resp.text)["error"]
    assert wl.read_binding(WORKER) == (CONDUCTOR, item_id)
    assert "release" not in _events(item_id)


@pytest.mark.asyncio
async def test_a_missing_item_leaves_the_chat_transcript_and_binding_untouched(
    monkeypatch, tmp_path
):
    from kiro_crew.dashboard.handlers.sessions import api_session_delete

    _real_units(monkeypatch)
    item_id = await _board()
    wl.item_path(CONDUCTOR, item_id).unlink()
    log = ConversationLog(base_dir=tmp_path / "history")
    await asyncio.to_thread(log.append, HISTORY_KEY, "user", "hello")
    path = tmp_path / "history" / f"{HISTORY_KEY}.jsonl"
    before = path.read_bytes()

    with patch(
        "kiro_crew.dashboard.handlers.sessions._remove_slot_for_history_key",
        new_callable=AsyncMock,
    ) as remove_slot:
        resp = await api_session_delete(_delete_request(log, HISTORY_KEY))

    assert resp.status == 409
    assert json.loads(resp.text)["code"] == CODE_WORKER_RELEASE_UNRECORDED
    assert path.read_bytes() == before
    remove_slot.assert_not_awaited()
    assert wl.read_binding(WORKER) == (CONDUCTOR, item_id)


@pytest.mark.asyncio
async def test_overlapping_deletes_of_one_worker_release_one_at_a_time(monkeypatch):
    """A failed release puts the binding back; a second delete must not read the gap."""
    _real_units(monkeypatch)
    item_id = await _board()
    binding_file = wl.binding_path(WORKER)
    saved = binding_file.read_bytes()
    item_file = wl.item_path(CONDUCTOR, item_id)
    saved_item = item_file.read_bytes()
    started = asyncio.Event()
    proceed = asyncio.Event()
    reads: list[str] = []

    async def _release_that_fails_after_removing_the_binding(*args, **kwargs):
        reads.append("release")
        wl.apply_local_release(CONDUCTOR, item_id, worker_session_key=WORKER)
        started.set()
        await await_until(proceed, what="the test to let the release fail")
        # The rollback of an unconfirmed append puts both files back.
        binding_file.write_bytes(saved)
        item_file.write_bytes(saved_item)
        return web.json_response({}, status=409)

    monkeypatch.setattr(
        routes, "_record_conductor_write", _release_that_fails_after_removing_the_binding
    )

    first = asyncio.create_task(release_deleted_worker(_state(), HISTORY_KEY))
    second = None
    try:
        await await_until(started, what="the first release to start")
        second = asyncio.create_task(release_deleted_worker(_state(), HISTORY_KEY))
        # The second delete is observed parked on the worker's lock before the absence check.
        await until_parked(conductor._RELEASE_LOCKS[WORKER])
        # Without the lock the second reads no binding here and answers None: the delete goes ahead.
        assert not second.done()
        proceed.set()
        results = [
            await finished(first, "the first release"),
            await finished(second, "the second release"),
        ]
    finally:
        proceed.set()
        for task in (first, second):
            if task is not None and not task.done():
                task.cancel()

    assert all(r is not None and r.status == 409 for r in results)
    assert wl.read_binding(WORKER) == (CONDUCTOR, item_id)
    assert reads == ["release", "release"]


@pytest.mark.asyncio
async def test_a_release_with_the_crew_log_off_refuses(monkeypatch):
    _real_units(monkeypatch)
    item_id = await _board()
    monkeypatch.setattr(routes.crew_log_emit, "enabled", lambda: False)

    resp = await release_deleted_worker(_state(), HISTORY_KEY)

    assert resp is not None and json.loads(resp.text)["code"] == CODE_WORKER_RELEASE_UNRECORDED
    assert wl.read_binding(WORKER) == (CONDUCTOR, item_id)


@pytest.mark.asyncio
async def test_a_binding_to_a_terminal_item_is_left_alone(monkeypatch):
    _real_units(monkeypatch)
    item_id = await _board()
    status, body = await _record(
        CONDUCTOR, {"action": "close", "item_id": item_id, "state": "abandoned"}
    )
    assert status == 200, body
    events_before = _events(item_id)

    assert await release_deleted_worker(_state(), HISTORY_KEY) is None

    assert wl.read_binding(WORKER) == (CONDUCTOR, item_id)
    assert wl.read_work_item(CONDUCTOR, item_id).worker_session_key == WORKER
    assert _events(item_id) == events_before


@pytest.mark.asyncio
async def test_only_the_exact_ledger_key_is_released(monkeypatch):
    """A key that only another rule folds alike (``chat:9-worker`` and ``chat_9-worker``
    share a transcript-name fold) keeps its binding; the dashboard spellings of the
    worker's own key all release it."""
    _real_units(monkeypatch)
    item_id = await _board()
    alike = "chat_9-worker"
    _SLOTS[alike] = _Slot(created_by=CONDUCTOR)
    status, body = await _record(
        CONDUCTOR, {"action": "create", "title": "item two", "acceptance": ACCEPTANCE}
    )
    assert status == 200, body
    second = body["item"]["item_id"]
    status, body = await _record(
        CONDUCTOR, {"action": "bind", "item_id": second, "worker_session_key": alike}
    )
    assert status == 200, body

    assert await release_deleted_worker(_state(), "chat:9-worker") is None
    assert wl.read_binding(alike) == (CONDUCTOR, second)
    assert wl.read_binding(WORKER) == (CONDUCTOR, item_id)

    assert await release_deleted_worker(_state(), f"dashboard:{WORKER}") is None
    assert wl.read_binding(WORKER) is None
    assert wl.read_binding(alike) == (CONDUCTOR, second)


def _delete_request(log: ConversationLog, key: str) -> web.Request:
    state = MagicMock()
    state.conversation_log = log
    state._slots = {}
    state.crons = None
    request = MagicMock(spec=web.Request)
    request.get = {}.get
    request.app = {"state": state}
    request.query = {}
    request.match_info = {"key": key}
    return request


@pytest.mark.asyncio
async def test_the_delete_releases_before_the_unlink_and_a_refusal_keeps_the_transcript(
    tmp_path,
):
    from kiro_crew.dashboard.handlers.sessions import api_session_delete

    log = ConversationLog(base_dir=tmp_path / "history")
    await asyncio.to_thread(log.append, HISTORY_KEY, "user", "hello")
    path = tmp_path / "history" / f"{HISTORY_KEY}.jsonl"
    before = path.read_bytes()
    seen: list[bool] = []
    refusal = web.json_response({"code": CODE_WORKER_RELEASE_UNRECORDED}, status=409)

    async def _refused(state, key):
        seen.append(path.exists())
        return refusal

    with (
        patch(
            "kiro_crew.dashboard.handlers.work_ledger.release_deleted_worker",
            _refused,
        ),
        patch(
            "kiro_crew.dashboard.handlers.sessions._remove_slot_for_history_key",
            new_callable=AsyncMock,
        ) as remove_slot,
    ):
        resp = await api_session_delete(_delete_request(log, HISTORY_KEY))

    assert resp.status == 409
    assert json.loads(resp.text)["code"] == CODE_WORKER_RELEASE_UNRECORDED
    assert seen == [True]
    assert path.read_bytes() == before
    remove_slot.assert_not_awaited()

    async def _released(state, key):
        seen.append(path.exists())
        return None

    with (
        patch(
            "kiro_crew.dashboard.handlers.work_ledger.release_deleted_worker",
            _released,
        ),
        patch(
            "kiro_crew.dashboard.handlers.sessions._remove_slot_for_history_key",
            new_callable=AsyncMock,
        ),
    ):
        resp = await api_session_delete(_delete_request(log, HISTORY_KEY))

    assert resp.status == 200, resp.text
    assert seen == [True, True]
    assert not path.exists()


@pytest.mark.asyncio
async def test_a_bulk_clear_reports_a_row_it_could_not_release_and_keeps_it(tmp_path):
    from kiro_crew.dashboard.handlers import api_sessions_clear

    log = ConversationLog(base_dir=tmp_path / "history")
    await asyncio.to_thread(log.append, HISTORY_KEY, "user", "worker")
    await asyncio.to_thread(log.append, "dashboard_chat-9-other", "user", "other")
    worker_path = tmp_path / "history" / f"{HISTORY_KEY}.jsonl"
    other_path = tmp_path / "history" / "dashboard_chat-9-other.jsonl"
    before = worker_path.read_bytes()

    async def _refuse_the_worker(state, key):
        if key != HISTORY_KEY:
            return None
        return web.json_response({"code": CODE_WORKER_RELEASE_UNRECORDED}, status=409)

    with (
        patch(
            "kiro_crew.dashboard.handlers.work_ledger.release_deleted_worker", _refuse_the_worker
        ),
        patch(
            "kiro_crew.dashboard.handlers.sessions._remove_slot_for_history_key",
            new_callable=AsyncMock,
        ),
        patch("kiro_crew.dashboard.handlers.sel"),
    ):
        resp = await api_sessions_clear(_delete_request(log, ""))

    body = json.loads(resp.text)
    assert body["undeletable"] == [{"id": HISTORY_KEY, "code": CODE_WORKER_RELEASE_UNRECORDED}]
    assert body["cleared"] == 1 and body["ok"] is False
    assert worker_path.read_bytes() == before
    assert not other_path.exists()


@pytest.mark.asyncio
async def test_a_release_whose_snapshot_read_raises_refuses_instead_of_a_500(monkeypatch):
    _real_units(monkeypatch)
    item_id = await _board()
    binding = wl.binding_path(WORKER).read_bytes()

    def _unreadable_events(*args, **kwargs):
        raise OSError("events file unreadable")

    monkeypatch.setattr(wl, "snapshot_for_write", _unreadable_events)

    resp = await release_deleted_worker(_state(), HISTORY_KEY)

    assert resp is not None and resp.status == 409
    assert json.loads(resp.text)["code"] == CODE_WORKER_RELEASE_UNRECORDED
    assert wl.binding_path(WORKER).read_bytes() == binding
    assert "release" not in _events(item_id)


@pytest.mark.asyncio
async def test_a_bulk_clear_whose_release_raises_reports_the_row_and_cleans_up_the_rest(tmp_path):
    from kiro_crew.dashboard.handlers import api_sessions_clear

    log = ConversationLog(base_dir=tmp_path / "history")
    await asyncio.to_thread(log.append, HISTORY_KEY, "user", "worker")
    await asyncio.to_thread(log.append, "dashboard_chat-9-other", "user", "other")
    worker_path = tmp_path / "history" / f"{HISTORY_KEY}.jsonl"
    other_path = tmp_path / "history" / "dashboard_chat-9-other.jsonl"
    before = worker_path.read_bytes()

    async def _raise_for_the_worker(state, key):
        if key != HISTORY_KEY:
            return None
        raise OSError("events file unreadable")

    with (
        patch(
            "kiro_crew.dashboard.handlers.work_ledger.release_deleted_worker",
            _raise_for_the_worker,
        ),
        patch(
            "kiro_crew.dashboard.handlers.sessions._remove_slot_for_history_key",
            new_callable=AsyncMock,
        ) as remove_slot,
        patch("kiro_crew.dashboard.handlers.sel"),
    ):
        resp = await api_sessions_clear(_delete_request(log, ""))

    assert resp.status == 200, resp.text
    body = json.loads(resp.text)
    assert body["undeletable"] == [{"id": HISTORY_KEY, "code": CODE_WORKER_RELEASE_UNRECORDED}]
    assert body["cleared"] == 1 and body["ok"] is False
    assert worker_path.read_bytes() == before
    assert not other_path.exists()
    # The row that was deleted still had its slot cleanup run.
    assert [c.args[1] for c in remove_slot.await_args_list] == ["dashboard_chat-9-other"]


@pytest.mark.asyncio
async def test_a_slotless_delete_keeps_the_binding_while_another_transcript_shares_it(
    monkeypatch, tmp_path
):
    from dataclasses import replace

    _real_units(monkeypatch)
    item_id = await _board()
    log = ConversationLog(base_dir=tmp_path / "history")
    state = _state()
    state.conversation_log = log
    stacked = f"dashboard_{HISTORY_KEY}"
    await asyncio.to_thread(log.append, HISTORY_KEY, "user", "canonical")
    await asyncio.to_thread(log.append, stacked, "user", "stacked")
    slotless = replace(_claim(), registry_key=None, slot=None, path_match_verified=True)

    # The canonical transcript survives the stacked one's delete and keeps the binding.
    assert await delete_routes._release_work_binding(state, stacked, slotless) is None
    assert wl.read_binding(WORKER) == (CONDUCTOR, item_id)
    assert "release" not in _events(item_id)

    # With no other transcript left, deleting the last one releases it.
    (tmp_path / "history" / f"{HISTORY_KEY}.jsonl").unlink()
    assert await delete_routes._release_work_binding(state, stacked, slotless) is None
    assert wl.read_binding(WORKER) is None
    assert _events(item_id)[-1] == "release"


@pytest.mark.asyncio
async def test_a_slotless_delete_refuses_when_other_transcripts_cannot_be_looked_for(
    monkeypatch, tmp_path
):
    from dataclasses import replace

    _real_units(monkeypatch)
    item_id = await _board()
    log = ConversationLog(base_dir=tmp_path / "history")
    state = _state()
    state.conversation_log = log

    def _unreadable(key):
        raise OSError("history folder unreadable")

    monkeypatch.setattr(log, "has_log", _unreadable)
    slotless = replace(_claim(), registry_key=None, slot=None, path_match_verified=True)

    resp = await delete_routes._release_work_binding(state, HISTORY_KEY, slotless)

    assert resp is not None and resp.status == 409
    assert json.loads(resp.text)["code"] == CODE_WORKER_RELEASE_UNRECORDED
    assert wl.read_binding(WORKER) == (CONDUCTOR, item_id)


def test_the_delete_routes_spell_the_refusal_code_the_release_answers():
    assert delete_routes.WORKER_RELEASE_UNRECORDED_CODE == CODE_WORKER_RELEASE_UNRECORDED


@pytest.mark.asyncio
async def test_a_board_with_no_conductor_unit_releases_locally_instead_of_refusing(monkeypatch):
    _real_units(monkeypatch)
    item_id = await _board()
    monkeypatch.setattr(routes, "_conductor_unit", lambda state, board, **_kw: "")

    resp = await release_deleted_worker(_state(), HISTORY_KEY)

    assert resp is None
    assert wl.read_binding(WORKER) is None
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert item is not None and item.state == "open" and item.worker_session_key is None


@pytest.mark.asyncio
async def test_a_missing_item_on_a_board_nothing_can_rebuild_does_not_strand_the_delete(
    monkeypatch,
):
    _real_units(monkeypatch)
    item_id = await _board()
    wl.item_path(CONDUCTOR, item_id).unlink()
    monkeypatch.setattr(routes, "_conductor_unit", lambda state, board, **_kw: "")

    assert await release_deleted_worker(_state(), HISTORY_KEY) is None


@pytest.mark.asyncio
async def test_an_unreadable_conductor_log_refuses_instead_of_releasing_locally(monkeypatch):
    _real_units(monkeypatch)
    item_id = await _board()

    def _unreadable(state, board, *, strict=False):
        assert strict
        raise OSError("crew log tree unreadable")

    monkeypatch.setattr(routes, "_conductor_unit", _unreadable)

    resp = await release_deleted_worker(_state(), HISTORY_KEY)

    assert resp is not None and json.loads(resp.text)["code"] == CODE_WORKER_RELEASE_UNRECORDED
    assert wl.read_binding(WORKER) == (CONDUCTOR, item_id)
    assert "release" not in _events(item_id)


def _no_live_conductor(monkeypatch) -> None:
    """The conductor chat is not running, so its unit comes from the crew-log lookup."""
    units = {WORKER: "u-worker"}
    monkeypatch.setattr(routes, "unit_for_session_key", lambda sessions, key: units.get(key, ""))


def _crew_log_tree_unreadable(monkeypatch) -> None:
    from kiro_crew.crew_log import store

    def _unreadable(kind):
        raise OSError("crew log tree unreadable")

    monkeypatch.setattr(store, "_checked_crew_log_root", _unreadable)


@pytest.mark.asyncio
@pytest.mark.parametrize("item_gone", [False, True])
async def test_an_unreadable_crew_log_refuses_through_the_real_lookup_and_changes_nothing(
    monkeypatch, item_gone
):
    _real_units(monkeypatch)
    item_id = await _board()
    if item_gone:
        wl.item_path(CONDUCTOR, item_id).unlink()
    _no_live_conductor(monkeypatch)
    _crew_log_tree_unreadable(monkeypatch)
    binding = wl.binding_path(WORKER).read_bytes()
    item_file = wl.item_path(CONDUCTOR, item_id)
    item = None if item_gone else item_file.read_bytes()

    resp = await release_deleted_worker(_state(), HISTORY_KEY)

    assert resp is not None and resp.status == 409
    assert json.loads(resp.text)["code"] == CODE_WORKER_RELEASE_UNRECORDED
    assert wl.binding_path(WORKER).read_bytes() == binding
    assert (None if item_gone else item_file.read_bytes()) == item


@pytest.mark.asyncio
async def test_a_purged_conductor_unit_lets_the_delete_through_the_real_lookup(monkeypatch):
    import shutil

    from kiro_crew.crew_log import KIND_SESSION
    from kiro_crew.crew_log.store_units import unit_dir_for

    _real_units(monkeypatch)
    item_id = await _board()
    wl.item_path(CONDUCTOR, item_id).unlink()
    _no_live_conductor(monkeypatch)
    unit_dir = unit_dir_for(KIND_SESSION, "u-conductor")
    assert unit_dir is not None
    shutil.rmtree(unit_dir)

    assert await release_deleted_worker(_state(), HISTORY_KEY) is None


def test_a_non_strict_lookup_still_reads_an_unreadable_crew_log_as_empty(monkeypatch, tmp_path):
    from kiro_crew import session_ledger_control
    from kiro_crew.crew_log import projection_readers

    _crew_log_tree_unreadable(monkeypatch)
    assert projection_readers.units_in_succession(CONDUCTOR) == ()
    assert projection_readers.newest_unit_in_succession(CONDUCTOR) == ""
    assert session_ledger_control.newest_work_unit(CONDUCTOR) == ""
    with pytest.raises(OSError):
        session_ledger_control.newest_work_unit(CONDUCTOR, strict=True)

    unreadable = tmp_path / "order"
    unreadable.mkdir()  # a directory where the order file should be: open() raises
    from kiro_crew import session_ledger

    monkeypatch.setattr(session_ledger, "_control_file", lambda slot, name: unreadable)
    assert session_ledger_control._recorded_unit_order(CONDUCTOR) == ()
    with pytest.raises(OSError):
        session_ledger_control._recorded_unit_order(CONDUCTOR, strict=True)


def _claim(*, verified: bool = False, complete: bool = True):
    from kiro_crew.dashboard.handlers.sessions_parts.delete_claim import _HistoryDeleteClaim

    return _HistoryDeleteClaim(
        registry_key=WORKER,
        slot=object(),
        history_key=HISTORY_KEY,
        session_key=HISTORY_KEY,
        session_generation=0,
        path_match_verified=verified,
        complete=complete,
    )


@pytest.mark.asyncio
async def test_deleting_the_transcript_that_does_not_own_the_binding_releases_nothing(
    monkeypatch, tmp_path
):
    _real_units(monkeypatch)
    item_id = await _board()
    log = ConversationLog(base_dir=tmp_path / "history")
    state = _state()
    state.conversation_log = log
    stacked = f"dashboard_{HISTORY_KEY}"

    # Canonical and stacked transcripts coexist; the live slot owns the canonical one.
    assert await delete_routes._release_work_binding(state, stacked, _claim()) is None
    assert wl.read_binding(WORKER) == (CONDUCTOR, item_id)
    assert "release" not in _events(item_id)

    # Deleting the transcript the slot does own releases it.
    assert await delete_routes._release_work_binding(state, HISTORY_KEY, _claim()) is None
    assert wl.read_binding(WORKER) is None
    assert _events(item_id)[-1] == "release"


@pytest.mark.asyncio
async def test_unresolvable_transcript_ownership_refuses_the_release(monkeypatch, tmp_path):
    _real_units(monkeypatch)
    item_id = await _board()
    state = _state()
    state.conversation_log = ConversationLog(base_dir=tmp_path / "history")

    def _broken(self, key):
        raise OSError("unreadable")

    monkeypatch.setattr(ConversationLog, "_path", _broken)

    resp = await delete_routes._release_work_binding(state, f"dashboard_{HISTORY_KEY}", _claim())

    assert resp is not None and resp.status == 409
    assert json.loads(resp.text)["code"] == CODE_WORKER_RELEASE_UNRECORDED
    assert wl.read_binding(WORKER) == (CONDUCTOR, item_id)
