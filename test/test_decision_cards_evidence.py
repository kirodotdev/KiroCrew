"""Decision cards leave ``sending`` only on evidence, and reads write nothing.

An answer's card is open again only when chat admission refused it before its row was
written, and finished only once that row is in the thread's transcript on disk. Each
test drives the real ``POST /api/chat`` or the real list route.
"""

from __future__ import annotations

import asyncio

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from test_decision_cards import (  # noqa: F401 - ``env`` is a fixture
    _answer,
    _decision_rows,
    _fields,
    _open,
    _store,
    _stored_status,
    env,
)

from kiro_crew.dashboard import decision_cards, decision_cards_gate
from kiro_crew.dashboard.chat_utils_slots import slot_history_key
from kiro_crew.testing.clock import ManualClock


def _rows_on_disk(state, slot):
    return state.conversation_log.read_messages(slot_history_key(slot))


def _answer_rows_on_disk(state, slot, card_id):
    return [
        r
        for r in _rows_on_disk(state, slot)
        if (r.get("meta") or {}).get(decision_cards.CARD_ID_META_KEY) == card_id
    ]


@pytest.mark.asyncio
async def test_an_accepted_answer_keeps_its_card_until_its_row_is_on_disk(
    env, tmp_path  # noqa: F811
):
    """A crash after the receipt but before the row is saved must not lose both."""
    state, slot, _, turns, _, app = env
    rec = _open(state, slot)
    async with TestClient(TestServer(app)) as client:
        assert (await client.post("/api/chat?ws=1", json=_answer(slot, rec))).status == 200
        await asyncio.sleep(0)
    assert len(turns) == 1 and len(_decision_rows(slot)) == 1
    # The receipt went out; the row is still only in memory.
    assert _answer_rows_on_disk(state, slot, rec["card_id"]) == []
    assert _stored_status(tmp_path) == {rec["card_id"]: decision_cards.STATUS_SENDING}
    assert decision_cards.open_cards(state) == []
    # Nothing on disk yet: the settle keeps it and reads again later.
    assert await decision_cards.settle_sending(state) is True
    state.flush_slot_now(slot)
    assert len(_answer_rows_on_disk(state, slot, rec["card_id"])) == 1
    assert await decision_cards.settle_sending(state) is False
    assert _stored_status(tmp_path) == {}


@pytest.mark.asyncio
async def test_a_stopped_receipt_after_the_row_keeps_the_card_sending_until_it_settles(
    env, tmp_path, monkeypatch  # noqa: F811
):
    """A Stop or Pause all answers ``stopped`` only after the answer's row is written."""
    state, slot, _, turns, _, app = env
    rec = _open(state, slot)
    after = decision_cards.after_chat_send

    async def held(request, send):  # the real send, then the receipt a held turn gets
        await send(request)
        receipt = web.json_response({"ok": True, "slot": slot.key, "stopped": True})
        await after(request, receipt)
        return receipt

    async with TestClient(TestServer(app)) as client:
        with monkeypatch.context() as mp:
            mp.setattr(decision_cards_gate, "settle_after", held)
            resp = await client.post("/api/chat?ws=1", json=_answer(slot, rec))
            assert (await resp.json())["stopped"] is True
            await asyncio.sleep(0)
        assert len(_decision_rows(slot)) == 1
        assert decision_cards.open_cards(state) == []
        assert _stored_status(tmp_path) == {rec["card_id"]: decision_cards.STATUS_SENDING}
        again = await client.post("/api/chat?ws=1", json=_answer(slot, rec, "a"))
        assert again.status == 409
    state.flush_slot_now(slot)
    assert await decision_cards.settle_sending(state) is False
    assert _stored_status(tmp_path) == {}
    assert len(_decision_rows(slot)) == 1


@pytest.mark.asyncio
async def test_a_replayed_send_leaves_a_card_opened_after_it_open(env, tmp_path):  # noqa: F811
    """A retry under an accepted Idempotency-Key answers the old send and touches no card."""
    state, slot, _, turns, _, app = env
    send = {"slot": slot.key, "message": "B, thanks"}
    key = {"Idempotency-Key": "retry-key-0001"}
    async with TestClient(TestServer(app)) as client:
        assert (await client.post("/api/chat?ws=1", json=send, headers=key)).status == 200
        await asyncio.sleep(0)
        rec = _open(state, slot)
        await decision_cards.store_for(state).flush()
        replay = await client.post("/api/chat?ws=1", json=send, headers=key)
        assert replay.status == 200
        await asyncio.sleep(0)
    assert len(turns) == 1
    assert [c["card_id"] for c in decision_cards.open_cards(state)] == [rec["card_id"]]
    assert _stored_status(tmp_path) == {rec["card_id"]: decision_cards.STATUS_OPEN}


@pytest.mark.asyncio
async def test_a_stream_that_breaks_after_the_row_never_opens_the_card_again(
    env, monkeypatch  # noqa: F811
):
    """The SSE path appends and starts the turn, then its ``prepare`` fails."""
    state, slot, _, turns, _, app = env
    rec = _open(state, slot)
    prepare = web.StreamResponse.prepare

    async def broken(self, request):
        if self.content_type == "text/event-stream":
            raise ConnectionResetError("the tab went away")
        return await prepare(self, request)

    async with TestClient(TestServer(app)) as client:
        with monkeypatch.context() as mp:
            mp.setattr(web.StreamResponse, "prepare", broken)
            try:
                await client.post("/api/chat", json=_answer(slot, rec))
            except Exception:
                pass
            await asyncio.sleep(0)
        assert len(turns) == 1
        assert decision_cards.open_cards(state) == []
        again = await client.post("/api/chat?ws=1", json=_answer(slot, rec, "a"))
        assert again.status == 409
        await asyncio.sleep(0)
    assert len(turns) == 1 and len(_decision_rows(slot)) == 1


@pytest.mark.asyncio
async def test_a_restart_whose_bot_thread_is_deferred_never_reopens_an_answered_card(
    env, tmp_path  # noqa: F811
):
    """The restore deferred the Bot's thread: the transcript on disk still settles it."""
    state, slot, _, _, _, app = env
    store = decision_cards.store_for(state)
    rec = store.open_card(
        slot_key=slot.key,
        owner_kind="bot",
        owner_name=slot.agent,
        session_key=slot_history_key(slot),
        fields=_fields(),
    )[0]
    store.reserve(rec["card_id"])
    await store.flush(strict=True)
    slot.append(
        "user",
        "[Decision card: Which page?] Go with B",
        "msg msg-u",
        meta={decision_cards.CARD_ID_META_KEY: rec["card_id"]},
    )
    state.flush_slot_now(slot)
    # The restart: the thread's tab is not built, and the tabs report rebuilt.
    del state._slots[slot.key]
    state.startup_tabs_rebuilt.set()
    state._decision_card_store = _store(tmp_path)
    async with TestClient(TestServer(app)) as client:
        listed = await client.get("/api/decision-cards")
        assert (await listed.json())["cards"] == []
    assert _stored_status(tmp_path) == {rec["card_id"]: decision_cards.STATUS_SENDING}
    assert await decision_cards.settle_sending(state) is False
    assert _stored_status(tmp_path) == {}


@pytest.mark.asyncio
async def test_a_deferred_thread_with_no_transcript_keeps_the_card_sending(
    env, tmp_path  # noqa: F811
):
    state, slot, _, _, _, _ = env
    rec = _open(state, slot)
    store = decision_cards.store_for(state)
    store.reserve(rec["card_id"])
    await store.flush(strict=True)
    del state._slots[slot.key]
    state._decision_card_store = _store(tmp_path)
    assert await decision_cards.settle_sending(state) is True
    assert _stored_status(tmp_path) == {rec["card_id"]: decision_cards.STATUS_SENDING}


@pytest.mark.asyncio
async def test_listing_the_cards_writes_nothing(env, tmp_path, monkeypatch):  # noqa: F811
    """GET /api/decision-cards is a read: no file write and no broadcast."""
    state, slot, _, _, frames, app = env
    rec = _open(state, slot)
    await decision_cards.store_for(state).flush()

    async def stopped(request, resp):  # the process ended before the send settled
        return None

    async with TestClient(TestServer(app)) as client:
        with monkeypatch.context() as mp:
            mp.setattr(decision_cards, "after_chat_send", stopped)
            assert (await client.post("/api/chat?ws=1", json=_answer(slot, rec))).status == 200
            await asyncio.sleep(0)
        state._decision_card_store = _store(tmp_path)
        path = tmp_path / "decision_cards.json"
        before = path.read_bytes()
        frames.clear()
        listed = await client.get("/api/decision-cards")
        assert listed.status == 200
        assert (await listed.json())["cards"] == []
        await asyncio.sleep(0)
    assert path.read_bytes() == before
    assert frames == []


def test_a_send_is_measured_after_its_redaction():
    """A reply a redaction makes longer than the limit could never be sent: refused at open."""
    from kiro_crew.dashboard.card_send import CARD_MAX_CHARS

    secret = " password=hunter2"
    text = "a" * (CARD_MAX_CHARS - len(secret)) + secret
    assert len(text) == CARD_MAX_CHARS
    with pytest.raises(decision_cards.CardError) as err:
        _fields(answers=[{"id": "a", "label": "A", "send": text}])
    assert err.value.code == "invalid_card" and "send" in err.value.message


@pytest.mark.asyncio
async def test_an_expired_sending_card_is_dropped_and_arms_no_timer(env, tmp_path):  # noqa: F811
    state, slot, _, _, _, _ = env
    clock = ManualClock()
    state._decision_card_store = _store(tmp_path, clock)
    rec = _open(state, slot)
    store = decision_cards.store_for(state)
    store.reserve(rec["card_id"])
    await store.flush(strict=True)
    clock.advance(decision_cards.CARD_TTL_SECS)
    await decision_cards.publish(state)
    assert _stored_status(tmp_path) == {}
    assert store.next_expiry() is None
    assert getattr(state, "_decision_card_expiry_timer", None) is None
