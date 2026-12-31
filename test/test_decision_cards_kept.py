"""A waiting answer is kept on its card's record, and a stopped gateway's comes back once.

The chat's file is not written for it: these tests ask what is on disk at each moment, start
a new card store and an empty queue on those files, and look at what the chat then holds.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from decision_cards_helpers import (  # noqa: F401 - ``env`` is a fixture
    _answer,
    _filed_cards,
    _open,
    _store,
    _stored_status,
    _user_rows,
    env,
)

from kiro_crew.config import KiroCrewConfig
from kiro_crew.dashboard import (
    chat_delivery,
    chat_persistence,
    chat_runner,
    decision_card_face,
    decision_cards,
    decision_cards_busy,
    decision_cards_gate,
    decision_cards_kept,
    member_slot_retry,
    session_control_queue,
)
from kiro_crew.dashboard.chat_api.handover_drain import _persist_handover_tail
from kiro_crew.dashboard.chat_api.prompt_queue import api_chat_slot_queue_reorder
from kiro_crew.dashboard.chat_turn.steer_queue import _settle_consumed_steers
from kiro_crew.dashboard.chat_utils_slots import slot_history_key
from kiro_crew.dashboard.slot_queue_repository import holds_sendable_entry, is_held_queue_entry
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import async_wait_until

TEXT = "[Decision card: Which page?] Go with B"
CARD = decision_cards.CARD_ID_META_KEY
KEPT = decision_cards_kept.KEPT_KEY
#: Long in bytes and low on the card: a tall page is refused.
LONG = '<svg role="img" aria-label="' + "Measured on Monday. " * 5000 + '"></svg>'
_START_PERSIST = chat_delivery.start_queue_persist


@pytest.fixture(autouse=True)
def _real_writes(env, _floor_monkeypatch):  # noqa: F811
    """``env`` stubs the queue write; the chat is on disk before its first answer."""
    _floor_monkeypatch.setattr(chat_delivery, "start_queue_persist", _START_PERSIST)
    env[1].append("assistant", "On it.")
    assert env[0].flush_slot_now(env[1])


def _busy(slot):
    slot.task = MagicMock()
    slot.task.done.return_value = False
    client = slot._acp_client = MagicMock()
    client.supports_steer, client.awaiting_permission = True, False
    client.has_active_turn = lambda: True
    client.steer = AsyncMock(return_value=True)
    return client


async def _press(app, slot, rec, **extra):
    async with TestClient(TestServer(app)) as http:
        resp = await http.post("/api/chat?ws=1", json=_answer(slot, rec, **extra))
        return resp.status


def _file(state, slot):
    return state.conversation_log._path(slot_history_key(slot)).read_bytes()


def _line(state, slot):
    """The answers on the chat's first line, which is all an older gateway reads."""
    meta = state.conversation_log.get_metadata(slot_history_key(slot))
    return [e["meta"][CARD] for e in meta.get("queued_prompts") or [] if CARD in e.get("meta", {})]


def _on_record(tmp_path):
    cards = _filed_cards(tmp_path / "decision_cards.json")
    return [cid for cid, rec in cards.items() if KEPT in rec]


def _waits(slot):
    return [e["meta"][CARD] for e in slot._queue if CARD in (e.get("meta") or {})]


def _preview(on):
    KiroCrewConfig.load().dashboard.feature_previews = {decision_cards.PREVIEW: on}


def _unfinished():
    return [t for t in (*decision_cards_kept._keep, *decision_cards_busy._keep) if not t.done()]


async def _settled():
    # Only unfinished ones: a gather of done tasks does not yield, so a task that has just
    # finished would never get to leave its set.
    while tasks := _unfinished():
        await asyncio.gather(*tasks)


async def _start_again(state, slot, tmp_path, clock=None, queue=()):
    """A gateway started on these files: a new card store, and no memory of the last run."""
    await _settled()
    state._decision_card_store = _store(tmp_path, clock)
    slot.task = slot._acp_client = None
    slot._pending_steers.clear()
    slot._answers_kept = {}
    slot._queue[:] = list(queue)
    await decision_cards_kept.give_back_now(state)


@pytest.mark.asyncio
@pytest.mark.timeout(30)
async def test_the_wait_ends_when_a_task_has_just_finished():
    async def work():
        return None

    before = set(decision_cards_kept._keep)
    decision_cards_kept._spawn(work())
    (task,) = decision_cards_kept._keep - before
    await asyncio.sleep(0)
    # Finished in this pass of the loop; it leaves the set in the next one.
    assert task.done() and task in decision_cards_kept._keep
    await _settled()


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", ["queued", "held", "steered"])
async def test_a_taken_answer_is_on_disk_and_the_chats_file_is_not_written(
    env, tmp_path, arm  # noqa: F811
):
    state, slot, _, _, _, app = env
    rec = dict(await _open(state, slot))
    if arm == "held":
        state.subagents = MagicMock()
        state.subagents.running_agents_for.return_value = [{"id": "child-1"}]
    else:
        _busy(slot)
    before = _file(state, slot)
    assert await _press(app, slot, rec, **({"steer": True} if arm == "steered" else {})) == 200
    assert _on_record(tmp_path) == [rec["card_id"]]
    assert _file(state, slot) == before and slot.queue_persist_pending is False


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", ["queued", "steered"])
async def test_a_restart_gives_it_back_once_and_it_waits_for_the_owner(
    env, tmp_path, arm  # noqa: F811
):
    state, slot, _, _, _, app = env
    rec = dict(await _open(state, slot))
    _busy(slot)
    assert await _press(app, slot, rec, **({"steer": True} if arm == "steered" else {})) == 200
    for _ in range(2):  # stopped again before the owner looked
        await _start_again(state, slot, tmp_path)
        assert await decision_cards.settle_sending(state) is True
        (entry,) = slot._queue
        assert entry["content"] == TEXT and entry["meta"][CARD] == rec["card_id"]
        assert is_held_queue_entry(entry) and holds_sendable_entry(slot._queue) is False
        assert decision_cards.open_cards(state) == []
    # The row a steer was drawn as says that it waits, and the entry names it.
    rows = [r["meta"] for r in _user_rows(slot) if CARD in r["meta"]]
    assert [m["steerState"] for m in rows] == (["requeued"] if arm == "steered" else [])
    assert entry["meta"].get("requeued_steer_row_mid") == (rows[0]["mid"] if rows else None)


@pytest.mark.asyncio
async def test_an_answer_whose_row_is_in_the_chat_is_not_given_back(env, tmp_path):  # noqa: F811
    """The gateway stopped after the row was written and before the card was settled."""
    state, slot, _, _, _, app = env
    rec = dict(await _open(state, slot))
    _busy(slot)
    assert await _press(app, slot, rec) == 200
    entry = slot._queue.pop()
    slot.append("user", entry["content"], "msg msg-u", meta=dict(entry["meta"]))
    assert state.flush_slot_now(slot)
    assert _on_record(tmp_path) == [rec["card_id"]]
    await _start_again(state, slot, tmp_path)
    assert slot._queue == []
    assert await decision_cards.settle_sending(state) is False
    assert _stored_status(tmp_path) == {}


@pytest.mark.asyncio
async def test_a_read_steer_is_not_sent_again_though_its_row_was_not_written(
    env, monkeypatch, tmp_path  # noqa: F811
):
    """No later row may come for a long time, and the chat's file may refuse every write."""
    state, slot, _, _, _, app = env
    rec = dict(await _open(state, slot))
    _busy(slot)
    assert await _press(app, slot, rec, steer=True) == 200
    monkeypatch.setattr(state, "flush_slot_now", lambda slot: False)
    _settle_consumed_steers(slot, TEXT, state)
    await _settled()
    assert _on_record(tmp_path) == []
    await _start_again(state, slot, tmp_path)
    assert slot._queue == [] and decision_cards.open_cards(state) == []


@pytest.mark.asyncio
async def test_an_answer_given_back_goes_behind_what_it_waited_behind(
    env, monkeypatch, tmp_path  # noqa: F811
):
    state, slot, _, _, _, app = env
    _busy(slot)
    for n in range(3):
        slot.queue_append(f"typed {n}")
    first, second = [dict(await _open(state, slot, title=t)) for t in ("One?", "Two?")]
    assert await _press(app, slot, first) == 200
    slot.queue_append("typed later")
    assert await _press(app, slot, second) == 200
    typed = [e for e in slot._queue if CARD not in (e.get("meta") or {})]
    # The message right before the answer had no room in the chat's file.
    await _start_again(state, slot, tmp_path, queue=[e for e in typed if e["content"] != "typed 2"])
    name = {first["card_id"]: "One", second["card_id"]: "Two"}
    order = [name.get((e.get("meta") or {}).get(CARD), e["content"]) for e in slot._queue]
    assert order == ["typed 0", "typed 1", "One", "typed later", "Two"]


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["planned", "closed"])
async def test_a_stop_and_a_close_put_it_on_the_chats_first_line(env, tmp_path, stop):  # noqa: F811
    """There an older gateway finds it, and this one does not hand it back beside it."""
    state, slot, _, _, _, app = env
    rec = dict(await _open(state, slot))
    _busy(slot)
    assert await _press(app, slot, rec) == 200
    assert _line(state, slot) == []
    if stop == "planned":
        await asyncio.to_thread(chat_persistence.save_all_slots_to_history, state)
    else:
        await asyncio.to_thread(chat_persistence._save_slot_to_history, state, slot, closed=True)
    assert _line(state, slot) == [rec["card_id"]]
    meta = state.conversation_log.get_metadata(slot_history_key(slot))
    from kiro_crew.dashboard.slot_queue_repository import sanitize_restored_queue

    restored = sanitize_restored_queue(meta["queued_prompts"])
    await _start_again(state, slot, tmp_path, queue=restored)
    assert _waits(slot) == [rec["card_id"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["private", "no room"])
async def test_an_answer_the_record_cannot_hold_is_in_the_chats_file(
    env, monkeypatch, tmp_path, why  # noqa: F811
):
    state, slot, _, _, _, app = env
    rec = dict(await _open(state, slot))
    _busy(slot)
    if why == "private":
        slot.memory_mode = "incognito"
    else:
        store = decision_cards.store_for(state)
        size = store._size_with_room(store._cards.values())
        monkeypatch.setattr(decision_cards, "STORE_FILE_MAX", size + 200)
    assert await _press(app, slot, rec) == 200
    assert _on_record(tmp_path) == [] and _waits(slot) == [rec["card_id"]]
    assert _line(state, slot) == [rec["card_id"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("way", ["withdrawn", "expired"])
@pytest.mark.parametrize("works", [True, False])
async def test_a_card_that_leaves_first_leaves_its_answer_in_the_chats_file(
    env, monkeypatch, tmp_path, way, works  # noqa: F811
):
    state, slot, _, _, _, app = env
    clock = ManualClock()
    state._decision_card_store = store = _store(tmp_path, clock)
    store.hand_over = lambda rec: decision_cards_kept.hand_over(state, rec)
    rec = dict(await _open(state, slot))
    _busy(slot)
    assert await _press(app, slot, rec) == 200
    if not works:
        monkeypatch.setattr(state, "flush_slot_now", lambda slot: False)
    if way == "expired":
        clock.advance(decision_cards.CARD_TTL_SECS)
        await decision_cards.publish(state)
    elif works:
        assert await store.withdraw_saved(rec["card_id"], slot.key)
    else:
        with pytest.raises(decision_cards.CardError):
            await store.withdraw_saved(rec["card_id"], slot.key)
    assert _waits(slot) == [rec["card_id"]]
    # In one of the two files at every moment, and never dropped from both.
    assert (_line(state, slot), _on_record(tmp_path)) == (
        ([rec["card_id"]], []) if works else ([], [rec["card_id"]])
    )
    assert (rec["card_id"] in _stored_status(tmp_path)) is not works


@pytest.mark.asyncio
async def test_a_dropped_answer_opens_its_card_though_the_chat_cannot_be_saved(
    env, monkeypatch, tmp_path  # noqa: F811
):
    state, slot, _, _, _, app = env
    rec = dict(await _open(state, slot))
    _busy(slot)
    assert await _press(app, slot, rec) == 200
    monkeypatch.setattr(state, "flush_slot_now", lambda slot: False)
    decision_cards_busy.reopen_discarded(state, [slot._queue.pop()["meta"]])
    await _settled()
    assert _on_record(tmp_path) == [] and _stored_status(tmp_path) == {rec["card_id"]: "open"}
    await _start_again(state, slot, tmp_path)
    assert slot._queue == [] and len(decision_cards.open_cards(state)) == 1


@pytest.mark.asyncio
async def test_a_save_that_lands_after_its_refusal_leaves_no_answer(
    env, monkeypatch, tmp_path  # noqa: F811
):
    state, slot, _, _, _, app = env
    rec = dict(await _open(state, slot))
    _busy(slot)
    with monkeypatch.context() as slow:
        slow.setattr(decision_cards_busy, "ANSWER_SAVE_SECS", 0.0)
        assert await _press(app, slot, rec) == 503

    async def back():
        await decision_cards.settle_sending(state)
        return bool(decision_cards.open_cards(state))

    await async_wait_until(back)
    assert _on_record(tmp_path) == [] and not any(slot._answers_kept.values())
    (card,) = decision_cards.open_cards(state)
    assert card["open_id"] != rec["open_id"]
    await _start_again(state, slot, tmp_path)
    assert slot._queue == []


@pytest.mark.asyncio
async def test_a_deleted_chats_answer_leaves_the_log_and_another_chats_stays(
    env, tmp_path  # noqa: F811
):
    state, slot, other, _, _, app = env
    gone, stays = dict(await _open(state, slot)), dict(await _open(state, other, title="Other?"))
    for chat, rec in ((slot, gone), (other, stays)):
        _busy(chat)
        assert await _press(app, chat, rec) == 200
    state._slots.clear()  # neither is built: only the deleted one's key says it is gone
    await decision_cards_kept.chat_deleted(state, [slot.key, slot_history_key(slot)])
    assert _on_record(tmp_path) == [stays["card_id"]]
    text = "".join(p.read_text(encoding="utf-8") for p in tmp_path.glob("decision_cards.*"))
    assert TEXT not in text and "Other?] Go with B" in text


@pytest.mark.asyncio
async def test_the_whole_page_of_a_restored_answer_is_read_from_its_card(
    env, tmp_path  # noqa: F811
):
    state, slot, _, _, _, app = env
    app.router.add_get(
        "/api/chat/slots/{slot}/answered-card/{card_id}/page",
        decision_card_face.api_chat_slot_answered_card_page,
    )
    rec = dict(await _open(state, slot, body_html=LONG))
    _busy(slot)
    assert await _press(app, slot, rec) == 200
    await _start_again(state, slot, tmp_path)
    assert "Measured" not in json.dumps(slot._queue)
    async with TestClient(TestServer(app)) as http:
        url = f"/api/chat/slots/{slot.key}/answered-card/{rec['card_id']}/page"
        resp = await http.get(url)
        assert resp.status == 200 and (await resp.json())["html"] == LONG
        # The record of a later open is not this answer's page.
        decision_cards.store_for(state)._cards[rec["card_id"]]["open_id"] = "another-open"
        assert (await http.get(url)).status == 404


@pytest.mark.asyncio
async def test_a_chat_built_after_the_start_asks_for_its_answer(
    env, monkeypatch, tmp_path  # noqa: F811
):
    state, slot, other, _, _, app = env
    rec = dict(await _open(state, slot))
    _busy(slot)
    assert await _press(app, slot, rec) == 200
    asked: list[float] = []
    monkeypatch.setattr(decision_cards, "schedule_settle", lambda state, after: asked.append(after))
    decision_cards_gate.chat_built(state, other)
    assert asked == []
    decision_cards_gate.chat_built(state, slot)
    assert asked == [0.0]


@pytest.mark.asyncio
async def test_a_steer_put_back_after_the_save_stays_on_its_record(env, tmp_path):  # noqa: F811
    state, slot, _, _, _, app = env
    rec = dict(await _open(state, slot))
    _busy(slot)
    assert await _press(app, slot, rec, steer=True) == 200
    chat_runner._requeue_unconsumed_steers(state, slot)
    await _settled()
    assert _on_record(tmp_path) == [rec["card_id"]] and _waits(slot) == [rec["card_id"]]
    assert _line(state, slot) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("trouble", ["unreadable", "not read yet"])
async def test_deleting_a_chat_never_writes_over_cards_that_were_not_read(
    env, monkeypatch, tmp_path, trouble  # noqa: F811
):
    state, slot, other, _, _, app = env
    kept, asked = dict(await _open(state, slot)), dict(await _open(state, other, title="Other?"))
    _busy(slot)
    assert await _press(app, slot, kept) == 200
    await _settled()
    state._decision_card_store = _store(tmp_path)
    before = _stored_status(tmp_path)
    assert before == {kept["card_id"]: "sending", asked["card_id"]: "open"}
    if trouble == "unreadable":
        monkeypatch.setattr(decision_cards, "_read_store", MagicMock(side_effect=OSError("disk")))
    await decision_cards_kept.chat_deleted(state, ["another-chat"])
    assert _stored_status(tmp_path) == before
    if trouble == "unreadable":  # nor does any other write
        store = state._decision_card_store
        assert await store.flush(fold=True) is False
        assert _stored_status(tmp_path) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("settled", [True, False])
@pytest.mark.parametrize("arm", ["queued", "steered"])
async def test_an_answer_put_back_after_a_turn_had_it_is_in_the_chats_file(
    env, tmp_path, arm, settled  # noqa: F811
):
    """A sign-out or a failed wake puts it in the queue again when its card may be gone."""
    state, slot, _, _, _, app = env
    rec = dict(await _open(state, slot))
    _busy(slot)
    assert await _press(app, slot, rec, **({"steer": True} if arm == "steered" else {})) == 200
    if arm == "steered":
        (entry,) = decision_cards_busy.saved_ahead(slot)
        entry.pop("_room")
        _settle_consumed_steers(slot, TEXT, state)
    else:
        entry = slot._queue.pop()
        slot.append("user", entry["content"], "msg msg-u", meta=dict(entry["meta"]))
        decision_cards_kept.answer_read(state, slot, [entry], steered=False)
    if settled:
        await _settled()
        assert _on_record(tmp_path) == []
    slot.queue_restore([entry])
    assert slot.queue_persist_pending is True
    await _settled()
    assert await asyncio.to_thread(state.flush_slot_now, slot)
    assert _line(state, slot) == [rec["card_id"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["cancelled", "dropped after the turn may have read it", "read"])
async def test_an_answer_that_leaves_while_the_preview_is_off_never_comes_back(
    env, tmp_path, how  # noqa: F811
):
    state, slot, _, _, _, app = env
    rec = dict(await _open(state, slot))
    _busy(slot)
    assert await _press(app, slot, rec, **({} if how == "cancelled" else {"steer": True})) == 200
    _preview(False)
    if how == "read":
        _settle_consumed_steers(slot, TEXT, state)
    elif how == "cancelled":
        decision_cards_busy.reopen_discarded(state, [slot._queue.pop()["meta"]])
    else:
        slot._pending_steers.clear()
        meta = {CARD: rec["card_id"], decision_cards.CARD_OPEN_META_KEY: rec["open_id"]}
        meta["steer_possibly_delivered"] = True
        decision_cards_busy.reopen_discarded(state, [meta])
    await _settled()
    assert _on_record(tmp_path) == []
    _preview(True)
    await _start_again(state, slot, tmp_path)
    assert slot._queue == []


@pytest.mark.asyncio
async def test_with_the_preview_off_only_an_answer_that_leaves_is_written(
    env, tmp_path  # noqa: F811
):
    state, slot, _, _, frames, _ = env
    store = await decision_cards.ready(state)
    rec = dict(await _open(state, slot))
    assert await store.flush()
    _preview(False)
    await decision_cards.publish(state, lambda: store.finish(rec["card_id"]))
    assert _stored_status(tmp_path) == {rec["card_id"]: "open"} and frames == []


@pytest.mark.asyncio
@pytest.mark.parametrize("chat", ["closed", "deleted", "its name taken"])
async def test_the_record_of_a_chat_that_is_gone_lets_its_answer_go(
    env, tmp_path, chat  # noqa: F811
):
    state, slot, _, _, _, app = env
    clock = ManualClock()
    state._decision_card_store = store = _store(tmp_path, clock)
    rec = dict(await _open(state, slot))
    created = state.conversation_log.get_metadata(slot_history_key(slot))["created_at"]
    _busy(slot)
    assert await _press(app, slot, rec) == 200
    store._cards[rec["card_id"]]["transcript"] = "older" if chat == "its name taken" else created
    if chat == "closed":
        await asyncio.to_thread(chat_persistence._save_slot_to_history, state, slot, closed=True)
    if chat != "its name taken":
        state._slots.pop(slot.key)
    if chat == "deleted":
        state.conversation_log._path(slot_history_key(slot)).unlink()
    slot._answers_kept = {}
    slot._queue.clear()
    assert await decision_cards.settle_sending(state) is True
    assert _on_record(tmp_path) == []
    clock.advance(decision_cards.CARD_TTL_SECS)
    assert await decision_cards.settle_sending(state) is False
    assert _stored_status(tmp_path) == {}
    if chat == "closed":
        assert _line(state, slot) == [rec["card_id"]]


@pytest.mark.asyncio
async def test_the_only_copy_of_an_answer_stays_past_its_cards_expiry(env, tmp_path):  # noqa: F811
    """Its chat was not built since a kill, and its file does not have the answer."""
    state, slot, _, _, _, app = env
    clock = ManualClock()
    state._decision_card_store = _store(tmp_path, clock)
    rec = dict(await _open(state, slot))
    _busy(slot)
    assert await _press(app, slot, rec) == 200
    state._slots.pop(slot.key)
    clock.advance(decision_cards.CARD_TTL_SECS)
    assert await decision_cards.settle_sending(state) is True
    assert _on_record(tmp_path) == [rec["card_id"]]
    state._slots[slot.key] = slot
    await _start_again(state, slot, tmp_path, clock)
    assert _waits(slot) == [rec["card_id"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("older", ["opened it again", "took another press"])
async def test_an_answer_an_older_gateway_left_on_the_record_is_not_this_opens(
    env, tmp_path, older  # noqa: F811
):
    state, slot, _, _, _, app = env
    rec = dict(await _open(state, slot))
    _busy(slot)
    assert await _press(app, slot, rec) == 200
    store = decision_cards.store_for(state)
    async with store.changing():
        card = store._cards[rec["card_id"]]
        card["open_id"] = "a-later-open"
        card["status"] = "open" if older == "opened it again" else "sending"
        store._change(rec["card_id"])
        await store.flush()
    await _start_again(state, slot, tmp_path)
    assert slot._queue == []
    assert decision_cards.store_for(state).keeps(rec["card_id"], "a-later-open") is False


@pytest.mark.asyncio
@pytest.mark.parametrize("way", ["owner", "run now", "steer put back"])
async def test_the_order_the_queue_was_left_in_is_the_order_after_a_kill(
    env, tmp_path, way  # noqa: F811
):
    state, slot, _, _, _, app = env
    app.router.add_put("/api/chat/slots/{slot}/queue/order", api_chat_slot_queue_reorder)
    client = _busy(slot)
    slot.queue_append("typed 0")
    slot.queue_append("typed 1")
    rec = dict(await _open(state, slot))
    assert await _press(app, slot, rec) == 200
    zero, one, answer = slot._queue
    if way == "owner":
        async with TestClient(TestServer(app)) as http:
            order = [one["id"], answer["id"], zero["id"]]
            url = f"/api/chat/slots/{slot.key}/queue/order"
            assert (await http.put(url, json={"order": order})).status == 200
    elif way == "run now":
        slot._queue[:] = [answer, zero, one]
        session_control_queue.announce_queue_order(state, slot)
    else:
        assert client.steer is not None
        slot._pending_steers.append("typed as a steer")
        chat_runner._requeue_unconsumed_steers(state, slot)
    left = [e["content"] for e in slot._queue]
    typed = [e for e in slot._queue if CARD not in (e.get("meta") or {})]
    await _start_again(state, slot, tmp_path, queue=typed)
    assert [e["content"] for e in slot._queue] == left


@pytest.mark.asyncio
async def test_a_chat_handed_over_has_its_answer_in_its_file(env, tmp_path):  # noqa: F811
    state, slot, _, _, _, app = env
    rec = dict(await _open(state, slot))
    _busy(slot)
    assert await _press(app, slot, rec) == 200
    state._slots.pop(slot.key)
    await _persist_handover_tail(state, slot.key, slot)
    assert _line(state, slot) == [rec["card_id"]]


@pytest.mark.asyncio
async def test_a_bots_chat_built_late_has_its_answer_before_the_parked_sends(
    env, monkeypatch, tmp_path  # noqa: F811
):
    state, slot, _, _, _, app = env
    rec = dict(await _open(state, slot))
    _busy(slot)
    assert await _press(app, slot, rec) == 200
    state._slots.pop(slot.key)
    await _start_again(state, slot, tmp_path)
    assert slot._queue == []

    async def build(state, key):
        state._slots[key] = slot
        return slot

    seen: list[list[str]] = []

    async def parked(state):
        seen.append(_waits(slot))

    present = MagicMock(return_value=object())
    monkeypatch.setattr(chat_persistence, "rehydrate_slot_from_history_async", build)
    monkeypatch.setattr(member_slot_retry, "resume_parked_sends", parked)
    monkeypatch.setattr(member_slot_retry, "deferred_member_slot_keys", lambda state: [slot.key])
    monkeypatch.setattr("kiro_crew.members.resolve_dm_binding_outcome", present)
    assert await member_slot_retry.retry_deferred_member_slots(state, delay=0) == 1
    assert seen == [[rec["card_id"]]]
