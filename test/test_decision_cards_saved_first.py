"""A busy answer is on disk before anything takes it, and off disk before its card is back.

On disk is its card's own record, or the chat's saved queue where the record cannot hold it
(``decision_cards_kept``): each promise is asked of both.

The saved queue keeps a bounded number of entries. An answer it has no room for, or whose
save fails, is refused: told received, it would be lost by a restart with its card
``sending`` until it expired. Every way an answer can wait is here: steered, queued, held
behind sub-agents, a steer that goes back to the queue, and what a restart reads. A dropped
answer's card stays ``sending`` until the chat's file is read back without that answer, through a restart too: its record says
that no turn read the answer.
"""

from __future__ import annotations

import asyncio
import json
import threading
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from decision_cards_helpers import (  # noqa: F401 - ``env`` is a fixture
    _answer,
    _filed_cards,
    _open,
    _stored_status,
    env,
)

from kiro_crew.dashboard import (
    chat_delivery,
    chat_runner,
    decision_cards,
    decision_cards_busy,
    decision_cards_kept,
)
from kiro_crew.dashboard.chat_utils_slots import slot_history_key
from kiro_crew.dashboard.slot_queue_repository import (
    MAX_DURABLE_QUEUE_ENTRIES,
    sanitize_restored_queue,
)
from kiro_crew.dashboard.state import is_turn_interrupted
from kiro_crew.testing.wait import async_wait_until

TEXT = "[Decision card: Which page?] Go with B"
CARD = decision_cards.CARD_ID_META_KEY
KEPT = decision_cards_kept.KEPT_KEY
NOT_BACK = "decision_card_save_failed"
_START_PERSIST = chat_delivery.start_queue_persist


@pytest.fixture(autouse=True, params=["record", "file"])
def saved_in(request, env, _floor_monkeypatch):  # noqa: F811
    """Where a waiting answer is saved: its card's record, or the chat's file when the record
    cannot hold it. ``env`` stubs the queue write; here the files are what is asked about."""
    _floor_monkeypatch.setattr(chat_delivery, "start_queue_persist", _START_PERSIST)
    if request.param == "file":
        _floor_monkeypatch.setattr(
            decision_cards_kept, "save_to_record", AsyncMock(return_value=None)
        )
    return request.param


#: For what only the chat's file can do: hold an answer back while the chat cannot be saved.
in_the_file = pytest.mark.parametrize("saved_in", ["file"], indirect=True)


def _busy(slot):
    task = MagicMock()
    task.done.return_value = False
    slot.task = task
    client = MagicMock()
    client.supports_steer = True
    client.awaiting_permission = False
    client.has_active_turn = lambda: True
    client.steer = AsyncMock(return_value=True)
    slot._acp_client = client
    return client


def _children(state):
    state.subagents = MagicMock()
    state.subagents.running_agents_for.return_value = [{"id": "child-1"}]


def _fill(slot, count=MAX_DURABLE_QUEUE_ENTRIES):
    for n in range(count):
        slot.queue_append(f"typed {n}")


def _after_a_restart(state, slot):
    """The queue a gateway started now would hand back for this chat."""
    meta = state.conversation_log.get_metadata(slot_history_key(slot))
    queue = sanitize_restored_queue(meta.get("queued_prompts"))
    path = decision_cards.store_for(state)._path
    have = _cards_in(queue)
    for rec in _filed_cards(path).values() if path.exists() else ():
        if KEPT in rec and "reopen" not in rec and rec["card_id"] not in have:
            behind = rec[KEPT]["behind"]
            at = max((n for n, e in enumerate(queue, 1) if e["id"] in behind), default=0)
            queue[at:at] = sanitize_restored_queue([rec[KEPT]["entry"]])
    return queue


async def _written(state, slot):
    """What the periodic save does, once no write started before it is under way."""
    await async_wait_until(lambda: not slot._queue_persist_inflight)
    await asyncio.to_thread(state.flush_slot_now, slot)
    await async_wait_until(lambda: not slot.queue_persist_pending)


def _cards_in(entries):
    return [e["meta"][CARD] for e in entries if CARD in (e.get("meta") or {})]


async def _press(app, slot, rec, **extra):
    async with TestClient(TestServer(app)) as http:
        resp = await http.post("/api/chat?ws=1", json=_answer(slot, rec, **extra))
        return resp.status, await resp.json()


def _waiting(state):
    """The cards whose old answer is not known to be out of the file."""
    return list(getattr(decision_cards.store_for(state), "clearing", {}).values())


async def _back(state):
    """What the settle timer does, until no card waits for its old answer to leave the file."""

    async def tried():
        await decision_cards.settle_sending(state)
        return not _waiting(state)

    await async_wait_until(tried)


async def _assert_refused_and_open(state, slot, rec, tmp_path, answered):
    assert (answered[0], answered[1]["code"]) == (503, "checkpoint_failed")
    assert _cards_in(slot._queue) == [] and slot._pending_steers == []
    assert slot._answers_saving == []
    await _back(state)
    # The same card, open here and in the file a restart reads: it can be pressed again.
    (card,) = decision_cards.open_cards(state)
    assert card["card_id"] == rec["card_id"]
    assert _stored_status(tmp_path) == {rec["card_id"]: "open"}


def _one_try(monkeypatch):
    """One save and no retry: the stubbed save fails at once, and a late one counts as failed."""
    monkeypatch.setattr(decision_cards_busy, "ANSWER_SAVE_SECS", 0.05)  # flake-ok: no test waits


def _failing_saves(monkeypatch, state):
    monkeypatch.setattr(decision_cards_busy, "ANSWER_SAVE_SECS", 0.0, raising=False)
    monkeypatch.setattr(state, "flush_slot_now", lambda slot: False)


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", ["queued", "held"])
async def test_an_answer_the_saved_queue_has_no_room_for_is_refused(
    env, monkeypatch, tmp_path, arm  # noqa: F811
):
    state, slot, _, _, _, app = env
    rec = dict(await _open(state, slot))
    if arm == "queued":
        _busy(slot)
    else:
        _children(state)
    _fill(slot)
    told: list[str] = []
    monkeypatch.setattr(state, "broadcast_ws", lambda kind, *a, **k: told.append(kind))
    answered = await _press(app, slot, rec)
    await _assert_refused_and_open(state, slot, rec, tmp_path, answered)
    assert "queue_push" not in told
    assert len(slot._queue) == MAX_DURABLE_QUEUE_ENTRIES
    # Room again: the same press goes out, to the card as it is open now.
    slot._queue.pop()
    (back,) = decision_cards.open_cards(state)
    assert back["open_id"] != rec["open_id"]
    assert (await _press(app, slot, back))[0] == 200
    assert _cards_in(slot._queue) == [rec["card_id"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", ["steered", "queued", "held"])
async def test_an_answer_whose_save_fails_is_refused(env, monkeypatch, tmp_path, arm):  # noqa: F811
    state, slot, _, _, _, app = env
    rec = dict(await _open(state, slot))
    client = MagicMock()
    if arm == "held":
        _children(state)
    else:
        client = _busy(slot)
    _failing_saves(monkeypatch, state)
    answered = await _press(app, slot, rec, **({"steer": True} if arm == "steered" else {}))
    await _assert_refused_and_open(state, slot, rec, tmp_path, answered)
    client.steer.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", ["queued", "held"])
async def test_a_waiting_answer_is_in_the_file_when_it_is_told_received(
    env, monkeypatch, arm  # noqa: F811
):
    state, slot, _, _, _, app = env
    rec = dict(await _open(state, slot))
    if arm == "queued":
        _busy(slot)
    else:
        _children(state)
    in_file: list[list[str]] = []
    monkeypatch.setattr(
        state,
        "broadcast_ws",
        lambda kind, *a, **k: (
            in_file.append(_cards_in(_after_a_restart(state, slot)))
            if kind == "queue_push"
            else None
        ),
    )
    assert (await _press(app, slot, rec))[0] == 200
    assert in_file == [[rec["card_id"]]]
    (entry,) = _after_a_restart(state, slot)
    assert entry["content"] == TEXT


@pytest.mark.asyncio
async def test_a_steered_answer_is_in_the_file_until_the_turn_reads_it(env):  # noqa: F811
    """A gateway that stops before the turn read it hands the answer back as a queue card."""
    from kiro_crew.dashboard.chat_turn.steer_queue import _settle_consumed_steers

    state, slot, _, _, _, app = env
    rec = dict(await _open(state, slot))
    client = _busy(slot)
    at_the_steer: list[list[str]] = []

    async def steer(*_args, **_kwargs):
        at_the_steer.append(_cards_in(_after_a_restart(state, slot)))
        return True

    client.steer = steer
    status, body = await _press(app, slot, rec, steer=True)
    assert (status, body.get("steered")) == (200, True)
    assert at_the_steer == [[rec["card_id"]]]
    await _written(state, slot)
    assert _cards_in(_after_a_restart(state, slot)) == [rec["card_id"]]
    # Read: it leaves the file at once, not at the next periodic save, so a gateway that
    # stops now does not send it again. Its row settles the card.
    _settle_consumed_steers(slot, TEXT, state)
    await async_wait_until(lambda: _after_a_restart(state, slot) == [], off_loop=True)
    assert await decision_cards.settle_sending(state) is False


@pytest.mark.asyncio
async def test_a_steer_read_before_its_call_returns_leaves_the_file(env):  # noqa: F811
    from kiro_crew.dashboard.chat_turn.steer_queue import _settle_consumed_steers

    state, slot, _, _, _, app = env
    rec = dict(await _open(state, slot))
    client = _busy(slot)

    async def steer(*_args, **_kwargs):
        _settle_consumed_steers(slot, TEXT, state)
        return True

    client.steer = steer
    assert (await _press(app, slot, rec, steer=True))[0] == 200
    await async_wait_until(lambda: _after_a_restart(state, slot) == [], off_loop=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", ["steered", "queued"])
async def test_a_discarded_answer_is_out_of_the_file_before_its_card_opens(
    env, monkeypatch, arm  # noqa: F811
):
    """Otherwise a restart sends it beside the owner's next answer."""
    state, slot, _, _, _, app = env
    rec = dict(await _open(state, slot))
    _busy(slot)
    assert (await _press(app, slot, rec, **({"steer": True} if arm == "steered" else {})))[0] == 200
    await _written(state, slot)
    assert _cards_in(_after_a_restart(state, slot)) == [rec["card_id"]]
    in_file: list[list[str]] = []
    release = decision_cards.DecisionCardStore.release

    def released(store, *args, **kwargs):
        in_file.append(_cards_in(_after_a_restart(state, slot)))
        return release(store, *args, **kwargs)

    monkeypatch.setattr(decision_cards.DecisionCardStore, "release", released)
    if arm == "steered":
        metas, slot._pending_steers[:] = ([dict(slot._steer_attachment_meta[TEXT])], [])
    else:
        metas = [slot._queue.pop()["meta"]]
    decision_cards_busy.reopen_discarded(state, metas)
    await async_wait_until(lambda: bool(in_file) and bool(decision_cards.open_cards(state)))
    assert in_file == [[]]


@pytest.mark.asyncio
async def test_an_answer_refused_after_it_was_saved_is_out_of_the_file(
    env, monkeypatch, tmp_path  # noqa: F811
):
    from aiohttp import web

    from kiro_crew.shared_crew import admission_entry

    state, slot, _, _, _, app = env
    rec = dict(await _open(state, slot))
    client = _busy(slot)
    client.steer = AsyncMock(return_value=False)
    saved: list[list[str]] = []

    async def closed(*_args, **_kwargs):
        saved.append(_cards_in(_after_a_restart(state, slot)))
        return web.json_response({"error": "closed", "code": "slot_closed"}, status=409)

    monkeypatch.setattr(admission_entry, "refuse_if_slot_closed", closed)
    assert (await _press(app, slot, rec, steer=True))[0] == 409
    assert saved == [[rec["card_id"]]]
    assert _after_a_restart(state, slot) == [] and slot._answers_saving == []
    assert _stored_status(tmp_path) == {rec["card_id"]: "open"}


@pytest.mark.asyncio
@in_the_file
async def test_a_save_that_lands_after_its_refusal_is_written_over(env, monkeypatch):  # noqa: F811
    state, slot, _, _, _, app = env
    rec = dict(await _open(state, slot))
    _busy(slot)
    monkeypatch.setattr(decision_cards_busy, "ANSWER_SAVE_SECS", 0.0, raising=False)
    flush, go, started = state.flush_slot_now, threading.Event(), threading.Event()
    let_go = decision_cards_busy._let_go
    late: list[list[str]] = []

    def slow(target):
        if late:
            return flush(target)
        late.append([])
        # The write itself carries the answer, and ends only after the refusal.
        saving = list(target._answers_saving)
        started.set()
        assert go.wait(20)
        target._answers_saving[:] = saving
        done = flush(target)
        target._answers_saving[:] = []
        late[0] = _cards_in(_after_a_restart(state, target))
        return done

    in_file: list[list[str]] = []
    release = decision_cards.DecisionCardStore.release

    def released(store, *args, **kwargs):
        in_file.append(_cards_in(_after_a_restart(state, slot)))
        return release(store, *args, **kwargs)

    def refused(*args):
        # The write has taken its copy before the refusal takes the answer out.
        assert started.wait(20)
        let_go(*args)

    monkeypatch.setattr(state, "flush_slot_now", slow)
    monkeypatch.setattr(decision_cards_busy, "_let_go", refused)
    monkeypatch.setattr(decision_cards.DecisionCardStore, "release", released)
    try:
        status, _body = await _press(app, slot, rec)
        # That write may still put the answer there, so its card is not back yet.
        assert status == 503
        assert decision_cards.open_cards(state) == []
    finally:
        go.set()
    await async_wait_until(lambda: bool(late[0]))
    await _back(state)
    assert in_file == [[]]
    # A row of that write, had a restart sent it, is not this open's answer.
    (card,) = decision_cards.open_cards(state)
    assert card["open_id"] != rec["open_id"]


async def _dropped(state, slot, rec, app, arm):
    """An answer *arm* took, then dropped unread as a Cancel or a hard stop does."""
    status, _body = await _press(app, slot, rec, **({"steer": True} if arm == "steered" else {}))
    assert status == 200
    await _written(state, slot)
    assert _cards_in(_after_a_restart(state, slot)) == [rec["card_id"]]
    if arm == "steered":
        metas, slot._pending_steers[:] = ([dict(slot._steer_attachment_meta[TEXT])], [])
    else:
        metas = [slot._queue.pop()["meta"]]
    return metas


async def _reopen(state, metas):
    decision_cards_busy.reopen_discarded(state, metas)
    await asyncio.gather(*decision_cards_busy._keep, *decision_cards_kept._keep)


def _said(slot):
    return [m for m in slot.messages if (m.get("meta") or {}).get("notice") == NOT_BACK]


@pytest.mark.asyncio
@in_the_file
@pytest.mark.parametrize("arm", ["steered", "queued"])
async def test_a_dropped_answers_card_waits_until_the_answer_is_out_of_the_file(
    env, monkeypatch, tmp_path, arm  # noqa: F811
):
    state, slot, _, _, _, app = env
    rec = dict(await _open(state, slot))
    _busy(slot)
    metas = await _dropped(state, slot, rec, app, arm)
    flush = state.flush_slot_now
    with monkeypatch.context() as broken:
        _one_try(broken)
        broken.setattr(state, "flush_slot_now", lambda slot: False)
        await _reopen(state, metas)
        for _ in range(4):
            # Out of this process at once; not back while a restart would still send it. A
            # steer's own row, written before the stop, does not settle the card either.
            assert _cards_in(slot.durable_queue_entries()) == []
            assert _cards_in(_after_a_restart(state, slot)) == [rec["card_id"]]
            assert decision_cards.open_cards(state) == []
            assert _stored_status(tmp_path) == {rec["card_id"]: "sending"}
            assert await decision_cards.settle_sending(state) is True
    # The chat says it once, with the token its localized words are found by.
    (row,) = _said(slot)
    assert row["role"] == "error" and "free disk space" in row["content"]
    assert rec["title"] in row["content"] and row["meta"]["notice_args"] == {"title": rec["title"]}
    # It is news, not a turn that broke: a finished chat offers no Resume because of it.
    ended = [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}]
    assert is_turn_interrupted([*ended, row]) is False
    assert is_turn_interrupted([*ended, {"role": "error", "content": "boom"}, row]) is True
    # The answer is the only change held back: the save works again.
    monkeypatch.setattr(state, "flush_slot_now", flush)
    await _back(state)
    assert _cards_in(_after_a_restart(state, slot)) == []
    (card,) = decision_cards.open_cards(state)
    assert card["card_id"] == rec["card_id"] and card["open_id"] != rec["open_id"]
    assert len(_said(slot)) == 1


@pytest.mark.asyncio
async def test_a_file_that_cannot_be_read_does_not_say_the_answer_is_gone(
    env, monkeypatch  # noqa: F811
):
    state, slot, _, _, _, app = env
    rec = dict(await _open(state, slot))
    _busy(slot)
    metas = await _dropped(state, slot, rec, app, "queued")
    with monkeypatch.context() as broken:
        _one_try(broken)
        broken.setattr(state, "flush_slot_now", lambda slot: True)
        broken.setattr(state.conversation_log, "get_metadata_status", lambda key: ({}, False))
        broken.setattr(state.conversation_log, "get_metadata", lambda key: {})
        await _reopen(state, metas)
        assert decision_cards.open_cards(state) == []
    await _back(state)
    assert len(decision_cards.open_cards(state)) == 1


@pytest.mark.asyncio
@in_the_file
async def test_two_cards_that_wait_in_one_chat_are_each_named_once(env, monkeypatch):  # noqa: F811
    state, slot, _, _, _, app = env
    _busy(slot)
    metas = []
    for title in ("Which page?", "Which name?"):
        assert (await _press(app, slot, await _open(state, slot, title=title)))[0] == 200
    await _written(state, slot)
    metas = [entry["meta"] for entry in slot._queue]
    slot._queue.clear()
    _one_try(monkeypatch)
    monkeypatch.setattr(state, "flush_slot_now", lambda slot: False)
    await _reopen(state, metas)
    for _ in range(4):
        await decision_cards.settle_sending(state)
    assert len(_waiting(state)) == 2
    named = sorted(row["meta"]["notice_args"]["title"] for row in _said(slot))
    assert named == ["Which name?", "Which page?"]


@pytest.mark.asyncio
@in_the_file
async def test_a_save_slower_than_its_wait_still_opens_the_card(env, monkeypatch):  # noqa: F811
    """A disk that always takes longer than one try would otherwise never bring it back."""
    state, slot, _, _, _, app = env
    rec = dict(await _open(state, slot))
    _busy(slot)
    metas = await _dropped(state, slot, rec, app, "queued")
    monkeypatch.setattr(decision_cards_busy, "ANSWER_SAVE_SECS", 0.0)
    flush, saves = state.flush_slot_now, []
    monkeypatch.setattr(state, "flush_slot_now", lambda slot: saves.append(1) or flush(slot))
    await _reopen(state, metas)
    await _back(state)
    assert len(decision_cards.open_cards(state)) == 1
    assert saves == [1]


@pytest.mark.asyncio
@in_the_file
async def test_a_gateway_that_is_stopping_tries_no_more(env, monkeypatch):  # noqa: F811
    from kiro_crew.dashboard import mate_welcome

    state, slot, _, _, _, app = env
    rec = dict(await _open(state, slot))
    _busy(slot)
    metas = await _dropped(state, slot, rec, app, "queued")
    _one_try(monkeypatch)
    monkeypatch.setattr(state, "flush_slot_now", lambda slot: False)
    await _reopen(state, metas)
    (waiting,) = _waiting(state)
    tried = waiting.tries
    await decision_cards.settle_sending(state)
    assert waiting.tries == tried + 1
    monkeypatch.setattr(mate_welcome, "app_is_stopping", lambda state: True)
    await decision_cards.settle_sending(state)
    assert waiting.tries == tried + 1 and _said(slot) == []


@pytest.mark.asyncio
@in_the_file
async def test_a_restart_while_a_card_waits_leaves_one_way_to_answer(
    env, monkeypatch, tmp_path  # noqa: F811
):
    """The old answer comes back held for a click, and its card is not answerable beside it."""
    from decision_cards_helpers import _store

    from kiro_crew.dashboard.slot_queue_repository import holds_sendable_entry, is_held_queue_entry

    state, slot, _, _, _, app = env
    rec = dict(await _open(state, slot))
    _busy(slot)
    metas = await _dropped(state, slot, rec, app, "queued")
    _one_try(monkeypatch)
    monkeypatch.setattr(state, "flush_slot_now", lambda slot: False)
    await _reopen(state, metas)
    # What a gateway started now reads: the chat's file and the cards' file.
    restored = _after_a_restart(state, slot)
    state._decision_card_store = _store(tmp_path)
    await decision_cards.ready(state)
    slot.task = None
    slot._acp_client = None
    slot.queue_restore(restored)
    (entry,) = slot._queue
    assert entry["meta"][CARD] == rec["card_id"] and is_held_queue_entry(entry)
    assert holds_sendable_entry(slot._queue) is False
    assert decision_cards.open_cards(state) == []
    assert decision_cards.store_for(state).is_sending(rec["card_id"])
    status, body = await _press(app, slot, rec)
    assert (status, body["code"]) == (409, "decision_card_answering")


@pytest.mark.asyncio
@in_the_file
async def test_a_chat_that_holds_the_answer_again_keeps_it(env, monkeypatch):  # noqa: F811
    """The chat was built again from its file: the answer is its queue's, not to be opened."""
    state, slot, _, _, _, app = env
    rec = dict(await _open(state, slot))
    _busy(slot)
    metas = await _dropped(state, slot, rec, app, "queued")
    restored = _after_a_restart(state, slot)
    with monkeypatch.context() as broken:
        _one_try(broken)
        broken.setattr(state, "flush_slot_now", lambda slot: False)
        await _reopen(state, metas)
    slot.queue_restore(restored)
    assert await decision_cards.settle_sending(state) is True
    assert decision_cards.open_cards(state) == [] and _waiting(state) == []
    assert _cards_in(slot._queue) == [rec["card_id"]]


#: What the saved copy cannot know yet: how far a steer got before its turn ended.
_ADDED_LATER = {"requeued_steer_row_mid", "steer_possibly_delivered"}


def _size(entry):
    return len(json.dumps(entry))


@pytest.mark.asyncio
@pytest.mark.parametrize("way", ["queued", "decided", "held", "requeued", "not_steered"])
async def test_an_answer_is_saved_with_the_meta_and_the_room_it_is_delivered_with(
    env, monkeypatch, way, saved_in  # noqa: F811
):
    """Grown after it was told received, it would push a typed message out of the file."""
    state, slot, _, _, _, app = env
    rec = dict(await _open(state, slot))
    extra: dict = {}
    if way == "held":
        _children(state)
    else:
        _busy(slot).steer = AsyncMock(return_value=way == "requeued")
    if way in ("requeued", "not_steered"):
        extra["steer"] = True
    if way == "decided":
        extra["steer"] = "auto"
        strip = {"point": "message.steer", "choice": "queue", "why": "w" * 300}

        async def decided(_slot, _message):
            return True, strip

        monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.decided_message_handling", decided)
    first: list[tuple[dict, int]] = []
    flush = state.flush_slot_now

    def noted(target):
        """The first save, and the room its entry was found."""
        (held,) = list(target._answers_saving) or [{}]
        done = flush(target)
        if not first:
            (entry,) = _after_a_restart(state, target)
            first.append((entry, held.get("_room", 0)))
        return done

    async def noted_on_the_record(store, answer, kept):
        (held,) = slot._answers_saving
        done = await keep(store, answer, kept)
        (entry,) = _after_a_restart(state, slot)
        first.append((entry, held.get("_room", 0)))
        return done

    keep = decision_cards_kept.keep_on_record
    if saved_in == "file":
        monkeypatch.setattr(state, "flush_slot_now", noted)
    else:
        monkeypatch.setattr(decision_cards_kept, "keep_on_record", noted_on_the_record)
    assert (await _press(app, slot, rec, **extra))[0] == 200
    if way == "requeued":
        chat_runner._requeue_unconsumed_steers(state, slot)
    while decision_cards_kept._keep:  # the record follows the queue's entry
        await asyncio.gather(*decision_cards_kept._keep)
        # A gather of done tasks does not yield; let their discard callbacks run.
        await asyncio.sleep(0)
    await _written(state, slot)
    (entry,) = _after_a_restart(state, slot)
    saved, room = first[0]
    delivered = {k: v for k, v in entry["meta"].items() if k not in _ADDED_LATER}
    before = dict(saved["meta"])
    if way == "not_steered":
        # The queue has no use for a delivery id.
        before.pop("steer_delivery_id")
    elif way == "requeued":
        # It is on the row the steer was written as, which the entry names.
        assert before.pop("steer_delivery_id")
    assert delivered == before
    assert _size(entry) <= _size(saved) + room


@pytest.mark.asyncio
async def test_a_steer_that_falls_back_to_a_full_queue_keeps_its_room(env):  # noqa: F811
    """It was saved before the messages that came during the steer, so they do not push it out."""
    state, slot, _, _, _, app = env
    rec = dict(await _open(state, slot))
    client = _busy(slot)

    async def steer(*_args, **_kwargs):
        _fill(slot)
        return False

    client.steer = steer
    assert (await _press(app, slot, rec, steer=True))[0] == 200
    assert _cards_in(slot._queue) == [rec["card_id"]] and slot._answers_saving == []
    await _written(state, slot)
    saved = _after_a_restart(state, slot)
    assert len(saved) == MAX_DURABLE_QUEUE_ENTRIES
    assert _cards_in(saved) == [rec["card_id"]]
    # The last message typed is the one with no room.
    typed = [e["content"] for e in saved if e["content"].startswith("typed")]
    assert typed == [f"typed {n}" for n in range(MAX_DURABLE_QUEUE_ENTRIES - 1)]


@pytest.mark.asyncio
async def test_a_steer_that_falls_back_while_saves_fail_is_in_the_file_already(
    env, monkeypatch  # noqa: F811
):
    state, slot, _, _, _, app = env
    rec = dict(await _open(state, slot))
    client = _busy(slot)

    async def steer(*_args, **_kwargs):
        _failing_saves(monkeypatch, state)
        return False

    client.steer = steer
    assert (await _press(app, slot, rec, steer=True))[0] == 200
    assert _cards_in(slot._queue) == [rec["card_id"]]
    assert _cards_in(_after_a_restart(state, slot)) == [rec["card_id"]]


@pytest.mark.asyncio
async def test_a_hand_over_reports_no_steered_answer_as_a_lost_queued_prompt(env):  # noqa: F811
    from kiro_crew.dashboard.chat_api.handover_drain import _owed_prompts_lost_on_line

    state, slot, _, _, _, app = env
    rec = dict(await _open(state, slot))
    _busy(slot)
    assert (await _press(app, slot, rec, steer=True))[0] == 200
    assert _cards_in(slot.durable_queue_entries()) == [rec["card_id"]]
    slot._queue_persisted_sig = ""
    history_key = slot_history_key(slot)
    log = state.conversation_log
    await asyncio.to_thread(log.update_metadata, history_key, {"queued_prompts": []})
    assert await _owed_prompts_lost_on_line(state, "another", slot, history_key) == 0


@pytest.mark.asyncio
async def test_a_steer_put_back_at_the_head_pushes_no_taken_answer_out(env):  # noqa: F811
    """The turn ends before it reads a steer, and that steer goes before a full queue."""
    state, slot, _, _, _, app = env
    rec = dict(await _open(state, slot))
    _busy(slot)
    _fill(slot, MAX_DURABLE_QUEUE_ENTRIES - 1)
    assert (await _press(app, slot, rec))[0] == 200
    slot._pending_steers.append("typed as a steer")
    chat_runner._requeue_unconsumed_steers(state, slot)
    assert [e["content"] for e in slot._queue][0] == "typed as a steer"
    await _written(state, slot)
    saved = _after_a_restart(state, slot)
    assert len(saved) == MAX_DURABLE_QUEUE_ENTRIES
    assert _cards_in(saved) == [rec["card_id"]]
    # In the order they wait.
    waiting, kept = ([(_cards_in([e]) or [e["id"]])[0] for e in q] for q in (slot._queue, saved))
    assert kept == [name for name in waiting if name in kept]


@pytest.mark.asyncio
async def test_a_question_opened_during_the_save_queues_the_answer(
    env, monkeypatch, saved_in  # noqa: F811
):
    state, slot, _, _, _, app = env
    rec = dict(await _open(state, slot))
    client = _busy(slot)
    of, name = (state, "flush_slot_now")
    if saved_in == "record":
        of, name = (decision_cards_kept, "keep_on_record")
    save = getattr(of, name)

    def asks_meanwhile(*args):
        slot._question_pending = {"q-1": {"blocking": False, "questions": [{"question": "?"}]}}
        return save(*args)

    monkeypatch.setattr(of, name, asks_meanwhile)
    assert (await _press(app, slot, rec, steer=True))[0] == 200
    client.steer.assert_not_called()
    assert _cards_in(slot._queue) == [rec["card_id"]]
    assert set(slot._question_pending) == {"q-1"}


@pytest.mark.asyncio
async def test_a_typed_message_past_the_bound_is_taken_and_marked_as_before(
    env, monkeypatch  # noqa: F811
):
    state, slot, _, _, _, app = env
    _busy(slot)
    _fill(slot)
    frames: list[dict] = []
    monkeypatch.setattr(
        state,
        "broadcast_ws",
        lambda kind, data, *a, **k: frames.append(data) if kind == "queue_push" else None,
    )
    async with TestClient(TestServer(app)) as http:
        resp = await http.post("/api/chat?ws=1", json={"slot": slot.key, "message": "one more"})
        assert resp.status == 200
    (frame,) = frames
    assert frame["meta"]["durable"] is False
    assert slot._queue[-1]["content"] == "one more"


@pytest.mark.asyncio
@pytest.mark.parametrize("way", ["queued", "held", "requeued", "not_steered"])
async def test_a_banner_on_an_answer_pushes_no_earlier_message_out(
    env, monkeypatch, way  # noqa: F811
):
    """The answer is stored as it was measured, whatever else its request carried."""
    from kiro_crew.dashboard import slot_queue_repository as repo
    from kiro_crew.dashboard.chat_delivery import CHAT_BANNER_META_KEY

    state, slot, _, _, _, app = env
    rec = dict(await _open(state, slot))
    if way == "held":
        _children(state)
    else:
        _busy(slot).steer = AsyncMock(return_value=way == "requeued")
    extra = {"steer": True} if way in ("requeued", "not_steered") else {}
    measured: list[dict] = []
    save = decision_cards_busy.save_answer

    async def nearly_full(request, state, slot, message, meta):
        """A message typed first, and room for it and this answer with nothing to spare."""
        if not measured:
            slot.queue_append("typed first")
            entry = decision_cards_busy._entry(message, meta)
            both = repo.durable_queue_entries([*slot._queue, entry])
            room = sum(_size(e) for e in both) + entry.get("_room", 0)
            monkeypatch.setattr(repo, "MAX_DURABLE_QUEUE_BYTES", room)
        measured.append(meta)
        return await save(request, state, slot, message, meta)

    monkeypatch.setattr(decision_cards_busy, "save_answer", nearly_full)
    status, _body = await _press(app, slot, rec, banner="b" * 150, **extra)
    assert status == 200
    if way == "requeued":
        chat_runner._requeue_unconsumed_steers(state, slot)
    await _written(state, slot)
    after = _after_a_restart(state, slot)
    assert "typed first" in [e["content"] for e in after]
    assert _cards_in(after) == [rec["card_id"]]
    (entry,) = [e for e in slot._queue if CARD in (e.get("meta") or {})]
    assert CHAT_BANNER_META_KEY not in entry["meta"]
    if way != "requeued":
        # One object, not two built alike.
        assert entry["meta"] is measured[-1]


# ── a restart before a dropped answer's card is open again ──


def _record(tmp_path):
    (rec,) = _filed_cards(tmp_path / "decision_cards.json").values()
    return rec


async def _stops_before_the_card_opens(state, slot, rec, app, arm, monkeypatch):
    """Drop *arm*'s answer; the gateway stops with its card ``sending``. What it held then."""
    metas = await _dropped(state, slot, rec, app, arm)
    with monkeypatch.context() as broken:
        _one_try(broken)
        broken.setattr(state, "flush_slot_now", lambda slot: False)
        # An answer its record let go is not in the file, which has to be read to know it.
        broken.setattr(state.conversation_log, "get_metadata_status", lambda key: ({}, False))
        await _reopen(state, metas)
        # A try slower than its wait still runs, and would do a real save once this ends.
        late = {w.saving for w in _waiting(state) if w.saving is not None}
        if late:
            await asyncio.wait(late)
    return _after_a_restart(state, slot)


async def _start_again(state, slot, tmp_path, restored=()):
    """A gateway started on these files: a new card store, and the chat's queue from disk."""
    from decision_cards_helpers import _store

    state._decision_card_store = _store(tmp_path)
    slot.task = None
    slot._acp_client = None
    slot._pending_steers.clear()
    slot._queue[:] = list(restored)
    await decision_cards.ready(state)


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", ["steered", "queued"])
async def test_a_restart_after_a_dropped_answer_left_the_file_opens_its_card(
    env, monkeypatch, tmp_path, arm  # noqa: F811
):
    """Another save took the answer out, and the gateway stopped before the card was open."""
    state, slot, _, _, _, app = env
    rec = dict(await _open(state, slot))
    _busy(slot)
    await _stops_before_the_card_opens(state, slot, rec, app, arm, monkeypatch)
    await _written(state, slot)
    assert _after_a_restart(state, slot) == []
    assert _stored_status(tmp_path) == {rec["card_id"]: "sending"}
    await _start_again(state, slot, tmp_path)
    assert decision_cards.open_cards(state) == []
    assert await decision_cards.settle_sending(state) is False
    (card,) = decision_cards.open_cards(state)
    assert card["card_id"] == rec["card_id"] and card["open_id"] != rec["open_id"]
    assert "reopen" not in card and "reopen" not in _record(tmp_path)
    assert (await _press(app, slot, card))[0] == 200


@pytest.mark.asyncio
@in_the_file
async def test_a_restart_that_hands_a_dropped_answer_back_leaves_it_to_the_queue(
    env, monkeypatch, tmp_path  # noqa: F811
):
    """The file still held it: the owner runs or cancels it there, and it counts once."""
    state, slot, _, _, _, app = env
    rec = dict(await _open(state, slot))
    _busy(slot)
    restored = await _stops_before_the_card_opens(state, slot, rec, app, "queued", monkeypatch)
    await _start_again(state, slot, tmp_path, restored)
    assert await decision_cards.settle_sending(state) is True
    assert decision_cards.open_cards(state) == [] and _waiting(state) == []
    assert "reopen" not in _record(tmp_path)
    # Run: the row of its turn settles the card, which never comes back.
    entry = slot._queue.pop()
    slot.append("user", entry["content"], "msg msg-u", meta=dict(entry["meta"]))
    await _written(state, slot)
    assert await decision_cards.settle_sending(state) is False
    assert decision_cards.open_cards(state) == [] and _stored_status(tmp_path) == {}


@pytest.mark.asyncio
@in_the_file
@pytest.mark.parametrize("saved", [True, False])
async def test_a_dropped_answer_run_after_a_restart_never_opens_its_card(
    env, monkeypatch, tmp_path, saved  # noqa: F811
):
    """Run before the first look at the card, its row on disk or not: it was read."""
    state, slot, _, _, _, app = env
    rec = dict(await _open(state, slot))
    _busy(slot)
    (entry,) = await _stops_before_the_card_opens(state, slot, rec, app, "queued", monkeypatch)
    await _start_again(state, slot, tmp_path)
    if not saved:
        await _written(state, slot)
    slot.append("user", entry["content"], "msg msg-u", meta=dict(entry["meta"]))
    if saved:
        await _written(state, slot)
    await decision_cards.settle_sending(state)
    assert decision_cards.open_cards(state) == []
    await _written(state, slot)
    assert await decision_cards.settle_sending(state) is False
    assert decision_cards.open_cards(state) == [] and _stored_status(tmp_path) == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("part", ["queue", "rows"])
async def test_a_restart_on_a_chat_that_cannot_be_read_keeps_the_card_waiting(
    env, monkeypatch, tmp_path, part  # noqa: F811
):
    state, slot, _, _, _, app = env
    rec = dict(await _open(state, slot))
    _busy(slot)
    await _stops_before_the_card_opens(state, slot, rec, app, "queued", monkeypatch)
    await _written(state, slot)
    await _start_again(state, slot, tmp_path)
    with monkeypatch.context() as broken:
        _one_try(broken)
        if part == "queue":
            broken.setattr(state.conversation_log, "get_metadata_status", lambda key: ({}, False))
        else:

            def unreadable(*_args, **_kwargs):
                raise OSError("unreadable")

            broken.setattr(state.conversation_log, "read_newest_first", unreadable)
        assert await decision_cards.settle_sending(state) is True
        assert decision_cards.open_cards(state) == []
    await _back(state)
    assert len(decision_cards.open_cards(state)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("row", [True, False])
async def test_a_restart_never_opens_the_card_of_an_answer_the_turn_may_have_read(
    env, tmp_path, row  # noqa: F811
):
    """A steer call that stalled can leave no row at all, so what the files lack proves nothing."""
    state, slot, _, _, _, app = env
    rec = dict(await _open(state, slot))
    _busy(slot)
    (meta,) = await _dropped(state, slot, rec, app, "steered" if row else "queued")
    await _reopen(state, [{**meta, "steer_possibly_delivered": True}])
    await _written(state, slot)
    assert _after_a_restart(state, slot) == []
    assert [r["steer"] for r in (m["meta"] for m in slot.messages) if CARD in r] == [True] * row
    await _start_again(state, slot, tmp_path)
    assert await decision_cards.settle_sending(state) is True
    assert decision_cards.open_cards(state) == []
    assert _stored_status(tmp_path) == {rec["card_id"]: "sending"}


@pytest.mark.asyncio
async def test_a_restart_during_a_refusal_opens_the_card(env, monkeypatch, tmp_path):  # noqa: F811
    """The save failed, and the gateway stopped before it could read the file back."""
    state, slot, _, _, _, app = env
    rec = dict(await _open(state, slot))
    _busy(slot)
    with monkeypatch.context() as broken:
        _failing_saves(broken, state)
        broken.setattr(decision_cards_busy, "_on_file", lambda *_: None)
        assert (await _press(app, slot, rec))[0] == 503
    assert _stored_status(tmp_path) == {rec["card_id"]: "sending"}
    await _start_again(state, slot, tmp_path)
    assert await decision_cards.settle_sending(state) is False
    assert len(decision_cards.open_cards(state)) == 1


@pytest.mark.asyncio
async def test_a_dropped_answer_stays_in_the_file_until_its_card_says_so(
    env, monkeypatch, tmp_path  # noqa: F811
):
    """The card's record cannot be written: a restart must still find the answer."""
    state, slot, _, _, _, app = env
    rec = dict(await _open(state, slot))
    _busy(slot)
    metas = await _dropped(state, slot, rec, app, "queued")

    def full(*_args):
        raise OSError("disk full")

    with monkeypatch.context() as broken:
        _one_try(broken)
        broken.setattr(decision_cards, "_write_locked", full)
        await _reopen(state, metas)
        assert _cards_in(_after_a_restart(state, slot)) == [rec["card_id"]]
        assert decision_cards.open_cards(state) == []
    await decision_cards.publish(state)
    await _back(state)
    assert len(decision_cards.open_cards(state)) == 1


@pytest.mark.asyncio
async def test_a_dropped_answers_card_still_leaves_at_its_expiry(
    env, monkeypatch, tmp_path  # noqa: F811
):
    from decision_cards_helpers import _store

    from kiro_crew.testing.clock import ManualClock

    state, slot, _, _, _, app = env
    clock = ManualClock()
    state._decision_card_store = _store(tmp_path, clock)
    rec = dict(await _open(state, slot))
    _busy(slot)
    await _stops_before_the_card_opens(state, slot, rec, app, "queued", monkeypatch)
    state._decision_card_store = _store(tmp_path, clock)
    await decision_cards.ready(state)
    clock.advance(decision_cards.CARD_TTL_SECS)
    assert await decision_cards.settle_sending(state) is False
    assert _stored_status(tmp_path) == {} and _waiting(state) == []


@pytest.mark.asyncio
async def test_a_dropped_answers_card_opens_in_a_store_with_no_room_left(
    env, monkeypatch, tmp_path  # noqa: F811
):
    """An open keeps room for the record a dropped answer adds to its card."""
    from decision_cards_helpers import _store

    from kiro_crew.testing.clock import ManualClock

    state, slot, _, _, _, app = env
    clock = ManualClock()
    refused, limit = 0, 64 * 1024
    # The smallest store the card may open in.
    while limit - refused > 1:
        middle = (refused + limit) // 2
        monkeypatch.setattr(decision_cards, "STORE_FILE_MAX", middle)
        state._decision_card_store = _store(tmp_path / str(middle), clock)
        try:
            await _open(state, slot)
            limit = middle
        except decision_cards.CardError as err:
            assert err.code == "decision_card_limit"
            refused = middle
    assert 0 < refused < limit < 64 * 1024
    monkeypatch.setattr(decision_cards, "STORE_FILE_MAX", limit)
    state._decision_card_store = _store(tmp_path, clock)
    rec = dict(await _open(state, slot))
    _busy(slot)
    await _reopen(state, await _dropped(state, slot, rec, app, "queued"))
    assert len(decision_cards.open_cards(state)) == 1 and _waiting(state) == []
    assert _stored_status(tmp_path) == {rec["card_id"]: "open"}
