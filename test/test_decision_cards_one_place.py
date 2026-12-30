"""One place answers for a waiting answer: its card's record, the chat's first line, or its row.

Each test puts an answer in some of the three, starts a gateway on those files (the chat is
built from its own file, as a start does) and asks how many times it waits. The rest ask that
each path that moves an answer from one place to the next is the one the gateway really runs.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from decision_cards_helpers import _open, _store, _stored_status, env  # noqa: F401 - a fixture
from test_chat_trust_restart_notice import _cfg
from test_decision_cards_kept import (  # noqa: F401 - ``_real_writes`` is a fixture
    CARD,
    KEPT,
    TEXT,
    _busy,
    _line,
    _on_record,
    _press,
    _preview,
    _real_writes,
    _settled,
    _start_again,
    _waits,
)

from kiro_crew.dashboard import (
    chat_handlers,
    chat_persistence,
    chat_runner,
    decision_cards,
    decision_cards_busy,
    decision_cards_kept,
    server,
)
from kiro_crew.dashboard.chat_api.handover_drain import (
    _owed_prompts_lost_on_line,
    _persist_handover_tail,
)
from kiro_crew.dashboard.chat_handlers import stop_slot_turn
from kiro_crew.dashboard.chat_rewind import api_chat_slot_rewind
from kiro_crew.dashboard.chat_turn.steer_queue import _settle_consumed_steers
from kiro_crew.dashboard.chat_utils_slots import slot_history_key
from kiro_crew.dashboard.handlers.sessions import api_session_delete
from kiro_crew.shared_crew.admission_entry import QUEUED_WORK_META_KEY
from kiro_crew.testing.clock import ManualClock

#: On the record, on the first line, as a row: every mix a kill can leave.
PLACES = [(r, line, row) for r in (0, 1) for line in (0, 1) for row in (0, 1)]


def _rows(state, slot):
    """The answers that are rows of the chat's file."""
    path = state.conversation_log._path(slot_history_key(slot))
    rows = [json.loads(text) for text in path.read_text(encoding="utf-8").splitlines()]
    return [r["meta"][CARD] for r in rows if r.get("role") == "user" and CARD in r.get("meta", {})]


async def _answered(env, **how):  # noqa: F811
    """A chat with a message and, while its Bot was busy, an answer."""
    state, slot, _, _, _, app = env
    slot.append("user", "Start.", "msg msg-u")
    assert state.flush_slot_now(slot)
    rec = dict(await _open(state, slot))
    _busy(slot)
    assert await _press(app, slot, rec, **how) == 200
    return rec


async def _left_in(env, tmp_path, places):  # noqa: F811
    """The answer is in *places* on disk, and nowhere else."""
    state, slot, *_ = env
    on_record, on_line, as_row = places
    rec = await _answered(env)
    (entry,) = slot._queue
    if as_row:
        slot.append("user", entry["content"], "msg msg-u", meta=dict(entry["meta"]))
    if on_line:
        decision_cards_kept.hand_to_line(slot)
    else:
        slot._queue.clear()
    assert await asyncio.to_thread(state.flush_slot_now, slot)
    if not on_record:
        store = decision_cards.store_for(state)
        async with store.changing():
            store.drop_kept(rec["card_id"], rec["open_id"])
            assert await store.flush()
    here = tuple(
        int(bool(x)) for x in (_on_record(tmp_path), _line(state, slot), _rows(state, slot))
    )
    assert here == places
    return rec


async def _gateway(state, name, tmp_path, clock=None, *, on=True):
    """A gateway started on the files as they are; the chat it built from its own."""
    await _settled()
    state._slots.pop(name, None)
    state._decision_card_store = _store(tmp_path, clock)
    slot = chat_persistence._rehydrate_slot_from_history(state, name)
    assert slot is not None and state._slots[name] is slot
    if on:
        await decision_cards_kept.give_back_now(state)
    return slot


async def _run_it(monkeypatch, state, slot):
    """The owner sends the waiting answer: the real drain, with no engine behind it."""
    slot.task = slot._acp_client = None
    state.subagents = None
    monkeypatch.setattr(chat_runner, "spawn_guarded_turn", MagicMock(return_value=MagicMock()))
    monkeypatch.setattr(chat_runner, "_run_chat", MagicMock(return_value=None))
    (entry,) = [e for e in slot._queue if CARD in (e.get("meta") or {})]
    await chat_runner._start_next_queued_turn(state, slot, required_queue_id=entry["id"])
    assert _waits(slot) == []
    slot.task = None
    await _settled()


async def _edit_the_first(monkeypatch, state, app, slot):
    """The owner edits a message above the answer, which takes the answer's row away."""
    monkeypatch.setattr("kiro_crew.dashboard.chat_rewind._run_chat", AsyncMock(return_value=None))
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_rewind.reject_if_kiro_unverified", AsyncMock(return_value=None)
    )
    state.sessions._session_map.get = MagicMock(return_value="")
    ts = next(m["ts"] for m in slot.messages if m["role"] == "user")
    async with TestClient(TestServer(app)) as http:
        url = f"/api/chat/slots/{slot.key}/rewind"
        resp = await http.post(url, json={"ts": ts, "content": "Start again."})
        assert resp.status == 200, await resp.text()
    if slot.task:
        await slot.task
    assert _rows(state, slot) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("places", PLACES, ids=lambda p: "".join(map(str, p)))
async def test_a_restart_reads_each_place_once(env, tmp_path, places):  # noqa: F811
    state, slot, *_ = env
    on_record, on_line, as_row = places
    rec = await _left_in(env, tmp_path, places)
    waits = [rec["card_id"]] if on_line or (on_record and not as_row) else []
    keeps = [rec["card_id"]] if on_record and not (on_line or as_row) else []
    for _ in range(2):  # and killed again after it settled
        slot = await _gateway(state, slot.key, tmp_path)
        assert _waits(slot) == waits
        await decision_cards.settle_sending(state)
        assert _waits(slot) == waits and _on_record(tmp_path) == keeps
        # Its row says a turn had it: the card is done.
        assert _stored_status(tmp_path) == ({} if as_row else {rec["card_id"]: "sending"})


@pytest.mark.asyncio
@pytest.mark.parametrize("preview", [True, False], ids=["on", "off"])
@pytest.mark.parametrize(
    "places", [p for p in PLACES if p[1] or p == (1, 0, 0)], ids=lambda p: "".join(map(str, p))
)
async def test_an_answer_run_after_a_restart_and_edited_away_does_not_wait_again(
    env, monkeypatch, tmp_path, places, preview  # noqa: F811
):
    """No settle runs between the start and the edit: the answer's row is there and gone."""
    state, slot, _, _, _, app = env
    app.router.add_post("/api/chat/slots/{slot}/rewind", api_chat_slot_rewind)
    await _left_in(env, tmp_path, places)
    slot = await _gateway(state, slot.key, tmp_path, on=preview or not places[1])
    _preview(preview)
    await _run_it(monkeypatch, state, slot)
    assert _on_record(tmp_path) == []
    await _edit_the_first(monkeypatch, state, app, slot)
    _preview(True)
    await decision_cards.settle_sending(state)
    assert _waits(slot) == []
    slot = await _gateway(state, slot.key, tmp_path)
    await decision_cards.settle_sending(state)
    assert _waits(slot) == []


@pytest.mark.asyncio
async def test_a_turn_that_began_unsaved_leaves_the_answer_on_its_record(
    env, monkeypatch, tmp_path  # noqa: F811
):
    state, slot, *_ = env
    rec = await _answered(env)
    with monkeypatch.context() as full:
        full.setattr(state, "flush_slot_now", lambda slot: False)
        await _run_it(monkeypatch, state, slot)
    assert _on_record(tmp_path) == [rec["card_id"]] and _rows(state, slot) == []
    slot = await _gateway(state, slot.key, tmp_path)
    assert _waits(slot) == [rec["card_id"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["the disk is full", "another save of the chat is under way"])
@pytest.mark.parametrize("way", ["withdrawn", "expired"])
async def test_a_card_that_leaves_needs_the_chats_save_to_land(
    env, monkeypatch, tmp_path, way, why  # noqa: F811
):
    """A turn took the answer and its row is not on disk: only the record has it."""
    state, slot, *_ = env
    clock = ManualClock()
    state._decision_card_store = store = _store(tmp_path, clock)
    store.hand_over = lambda rec: decision_cards_kept.hand_over(state, rec)
    rec = await _answered(env)
    entry = slot._queue.pop()
    slot.append("user", entry["content"], "msg msg-u", meta=dict(entry["meta"]))
    with monkeypatch.context() as stuck:
        if why == "the disk is full":
            stuck.setattr(state, "flush_slot_now", lambda slot: False)
        else:
            slot._metadata_persist_inflight = True
        if way == "expired":
            clock.advance(decision_cards.CARD_TTL_SECS)
            await decision_cards.publish(state)
        else:
            with pytest.raises(decision_cards.CardError):
                await store.withdraw_saved(rec["card_id"], slot.key)
    assert _rows(state, slot) == [] and _on_record(tmp_path) == [rec["card_id"]]
    slot = await _gateway(state, slot.key, tmp_path, clock)
    assert _waits(slot) == [rec["card_id"]]


@pytest.mark.asyncio
async def test_an_answer_cancelled_after_its_cards_expiry_does_not_come_back(
    env, tmp_path  # noqa: F811
):
    state, slot, *_ = env
    clock = ManualClock()
    state._decision_card_store = _store(tmp_path, clock)
    await _answered(env)
    clock.advance(decision_cards.CARD_TTL_SECS)
    decision_cards_busy.reopen_discarded(state, [slot._queue.pop()["meta"]])
    await _settled()
    assert _on_record(tmp_path) == []
    slot = await _gateway(state, slot.key, tmp_path, clock)
    assert _waits(slot) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("step", ["the row's save", "the settle"])
async def test_a_read_steer_leaves_its_record_whatever_fails(
    env, monkeypatch, tmp_path, step  # noqa: F811
):
    state, slot, *_ = env
    await _answered(env, steer=True)
    fails = MagicMock(side_effect=OSError("disk"))
    with monkeypatch.context() as broken:
        if step == "the settle":
            broken.setattr(decision_cards, "settle_sending", fails)
        else:
            broken.setattr(state, "flush_slot_now", fails)
        _settle_consumed_steers(slot, TEXT, state)
        await _settled()
    assert fails.called and _on_record(tmp_path) == []
    await _start_again(state, slot, tmp_path)
    assert slot._queue == []


@pytest.mark.asyncio
async def test_a_read_steer_finishes_its_card_though_the_file_has_its_old_row(
    env, monkeypatch, tmp_path  # noqa: F811
):
    state, slot, *_ = env
    await _answered(env, steer=True)
    assert await asyncio.to_thread(state.flush_slot_now, slot)
    monkeypatch.setattr(state, "flush_slot_now", lambda slot: False)
    _settle_consumed_steers(slot, TEXT, state)
    await _settled()
    assert _stored_status(tmp_path) == {}


@pytest.mark.asyncio
async def test_the_record_follows_a_steer_that_falls_back_to_the_queue(
    env, monkeypatch, tmp_path  # noqa: F811
):
    """It gains the id of its parked work there, which the start's drain matches it by."""
    state, slot, _, _, _, app = env
    rec = dict(await _open(state, slot))
    _busy(slot).steer = AsyncMock(return_value=False)
    save = decision_cards_busy.save_answer
    saves: list[dict] = []

    async def with_work(request, state, slot, message, meta):
        if saves:
            meta[QUEUED_WORK_META_KEY] = "work-1"
        saves.append(meta)
        return await save(request, state, slot, message, meta)

    monkeypatch.setattr(decision_cards_busy, "save_answer", with_work)
    assert await _press(app, slot, rec, steer=True) == 200
    await _settled()
    assert len(saves) == 2 and _on_record(tmp_path) == [rec["card_id"]]
    (waiting,) = slot._queue
    slot = await _gateway(state, slot.key, tmp_path)
    (back,) = slot._queue
    assert waiting["meta"].get(QUEUED_WORK_META_KEY) == "work-1"
    assert back["meta"].get(QUEUED_WORK_META_KEY) == "work-1"


@pytest.mark.asyncio
async def test_a_hard_stop_takes_a_steer_that_may_have_run_off_its_record(
    env, tmp_path  # noqa: F811
):
    state, slot, *_ = env
    rec = await _answered(env, steer=True)
    slot._steer_possibly_delivered.update(slot._pending_steers)
    state.sessions.stop_turn = AsyncMock(return_value="hard")
    slot._stop_state = "soft_pending"  # the second press
    await stop_slot_turn(state, slot)
    await _settled()
    assert _on_record(tmp_path) == []
    # Nor is the card opened for a second answer: a turn may have read this one.
    assert _stored_status(tmp_path) == {rec["card_id"]: "sending"}
    slot = await _gateway(state, slot.key, tmp_path)
    assert _waits(slot) == []


@pytest.mark.asyncio
async def test_deleting_a_chat_by_its_route_leaves_no_answer_in_the_log(
    env, tmp_path  # noqa: F811
):
    state, slot, _, _, _, app = env
    app.router.add_delete("/api/sessions/{key}", api_session_delete)
    await _answered(env)
    await asyncio.to_thread(chat_persistence._save_slot_to_history, state, slot, closed=True)
    state._slots.pop(slot.key)
    async with TestClient(TestServer(app)) as http:
        resp = await http.delete(f"/api/sessions/{slot_history_key(slot)}")
        assert resp.status == 200 and (await resp.json())["ok"] is True
    await _settled()
    text = "".join(p.read_text(encoding="utf-8") for p in tmp_path.glob("decision_cards.*"))
    assert TEXT not in text


@pytest.mark.asyncio
async def test_a_chat_built_from_its_file_asks_for_its_answer(
    env, monkeypatch, tmp_path  # noqa: F811
):
    state, slot, *_ = env
    await _answered(env)
    asked: list[float] = []
    monkeypatch.setattr(decision_cards, "schedule_settle", lambda state, after: asked.append(after))
    state._slots.pop(slot.key)
    assert chat_persistence._rehydrate_slot_from_history(state, slot.key) is not None
    assert asked == [0.0]


@pytest.mark.asyncio
async def test_the_start_puts_the_answer_back_before_the_parked_sends_run(
    env, monkeypatch, tmp_path  # noqa: F811
):
    old, slot, *_ = env
    rec = await _answered(env)
    await _settled()
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    (tmp_path / "open_slots.json").write_text(
        json.dumps({"keys": [slot.key], "ts": 0.0}), encoding="utf-8"
    )
    state = _make_state(tmp_path)
    state._decision_card_store = _store(tmp_path)
    seen: list[list[str]] = []

    async def parked(state):
        seen.append(_waits(state._slots[slot.key]))

    monkeypatch.setattr(
        "kiro_crew.dashboard.slot_queue_repository.drain_restored_parked_sends", parked
    )
    await server._restore_dashboard_sessions(state, _cfg())
    assert seen == [[rec["card_id"]]]


@pytest.mark.asyncio
async def test_a_card_that_only_waits_for_its_chat_sets_no_expiry_timer(
    env, tmp_path  # noqa: F811
):
    """Past its expiry it would ask for a sweep again and again, and none may drop it."""
    state, slot, *_ = env
    clock = ManualClock()
    state._decision_card_store = store = _store(tmp_path, clock)
    rec = await _answered(env)
    assert KEPT in store._cards[rec["card_id"]] and store.next_expiry() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", ["queued", "requeued"])
@pytest.mark.parametrize("settled", [True, False])
async def test_a_tab_hand_over_does_not_call_a_waiting_answer_lost(
    env, monkeypatch, arm, settled  # noqa: F811
):
    """The tab was made again before its close ended: the answer waits in the new one, once."""
    state, slot, *_ = env
    rec = await _answered(env, **({"steer": True} if arm == "requeued" else {}))
    if arm == "requeued":
        chat_runner._requeue_unconsumed_steers(state, slot)
    await _settled()
    assert await asyncio.to_thread(state.flush_slot_now, slot)
    notices = MagicMock()
    monkeypatch.setattr(chat_handlers, "_report_lost_queued_prompts", notices)
    state._slots.pop(slot.key)
    new = chat_persistence._rehydrate_slot_from_history(state, slot.key)
    if settled:
        await decision_cards.settle_sending(state)
    result = await _persist_handover_tail(state, slot.key, slot)
    assert result.prompts_lost == 0 and not notices.called
    await decision_cards.settle_sending(state)
    assert _waits(new) == [rec["card_id"]]


@pytest.mark.asyncio
async def test_the_record_stays_while_the_chats_save_is_older_than_its_queue(
    env, monkeypatch, tmp_path  # noqa: F811
):
    """The save landed, but it was read before the answer was handed to the first line."""
    state, slot, *_ = env
    clock = ManualClock()
    state._decision_card_store = _store(tmp_path, clock)
    rec = await _answered(env)
    clock.advance(decision_cards.CARD_TTL_SECS)
    with monkeypatch.context() as early:
        early.setattr(state, "flush_slot_now", lambda slot: True)
        await decision_cards.settle_sending(state)
    assert _line(state, slot) == [] and _on_record(tmp_path) == [rec["card_id"]]
    await decision_cards.settle_sending(state)
    assert _line(state, slot) == [rec["card_id"]] and _on_record(tmp_path) == []


@pytest.mark.asyncio
async def test_a_new_chat_of_the_same_name_gets_no_old_answer(env, tmp_path):  # noqa: F811
    state, slot, *_ = env
    rec = await _answered(env)
    await _settled()
    store = state._decision_card_store = _store(tmp_path)
    await store.warm()
    store._cards[rec["card_id"]]["transcript"] = "an older chat"
    slot._queue.clear()
    slot._answers_kept = {}
    await decision_cards_kept.give_back(state, store)
    assert _waits(slot) == []


@pytest.mark.asyncio
async def test_an_answer_waits_behind_a_steer_put_back_before_it(env, tmp_path):  # noqa: F811
    state, slot, *_ = env
    rec = await _answered(env)
    slot._pending_steers.append("typed as a steer")
    chat_runner._requeue_unconsumed_steers(state, slot)
    typed = [e for e in slot._queue if CARD not in (e.get("meta") or {})]
    await _start_again(state, slot, tmp_path, queue=typed)
    assert [e["content"] for e in slot._queue] == ["typed as a steer", TEXT]
    assert _waits(slot) == [rec["card_id"]]


@pytest.mark.asyncio
async def test_a_card_is_not_done_while_its_answer_waits_again_unsaved(
    env, monkeypatch, tmp_path  # noqa: F811
):
    """Its row is in the file, but a failed wake put it back and the first line has it not."""
    state, slot, *_ = env
    rec = await _left_in(env, tmp_path, (1, 0, 1))
    row = next(r for r in slot.messages if r["role"] == "user" and CARD in r["meta"])
    slot.queue_append(row["content"], meta=dict(row["meta"]))
    decision_cards_kept.chat_answers_for(slot, [(rec["card_id"], rec["open_id"])])
    with monkeypatch.context() as full:
        full.setattr(state, "flush_slot_now", lambda slot: False)
        await decision_cards.settle_sending(state)
    assert _on_record(tmp_path) == [rec["card_id"]]
    await decision_cards.settle_sending(state)
    assert _line(state, slot) == [rec["card_id"]] and _on_record(tmp_path) == []


@pytest.mark.asyncio
async def test_an_order_that_was_not_written_is_tried_again(env, monkeypatch):  # noqa: F811
    state, slot, *_ = env
    await _answered(env)
    slot.queue_append("typed later")
    slot._queue.reverse()
    again = MagicMock()
    monkeypatch.setattr(decision_cards, "_retry_flush", again)
    monkeypatch.setattr(decision_cards, "_write_locked", MagicMock(side_effect=OSError("disk")))
    decision_cards_kept.queue_changed(state, slot)
    await _settled()
    again.assert_called_once_with(state)


@pytest.mark.asyncio
@pytest.mark.parametrize("held_by", ["its record", "the new tab", "its row", "nothing"])
async def test_a_tab_hand_over_counts_an_answer_that_nothing_holds(env, held_by):  # noqa: F811
    """The new tab has it under another queue id, as an answer that was put back has.

    One put back after its turn's row was added does not come back from its record.
    """
    state, slot, *_ = env
    rec = await _answered(env)
    await _settled()
    decision_cards_kept.hand_to_line(slot)
    if held_by == "its row":
        (entry,) = slot._queue
        slot.append("user", entry["content"], "msg msg-u", meta=dict(entry["meta"]))
    elif held_by != "its record":
        store = decision_cards.store_for(state)
        async with store.changing():
            store.drop_kept(rec["card_id"], rec["open_id"])
    state._slots.pop(slot.key)
    new = chat_persistence._rehydrate_slot_from_history(state, slot.key)
    assert new._queue == []
    if held_by == "the new tab":
        new._queue.append({**slot._queue[0], "id": "another"})
    lost = await _owed_prompts_lost_on_line(state, slot.key, slot, slot_history_key(slot))
    assert lost == (held_by in ("its row", "nothing"))
