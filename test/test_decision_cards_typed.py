"""A reply the owner types on a decision card: one more answer, in the owner's own words."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from decision_cards_helpers import (  # noqa: F401
    _answer,
    _decision_rows,
    _open,
    _store,
    _stored_status,
    _user_rows,
    env,
)

from kiro_crew.dashboard import card_send, decision_cards
from kiro_crew.dashboard.chat_utils_injected_rows import DECISION_CARD_FACE_META_KEY
from kiro_crew.dashboard.decision_cards_gate import TYPED_ANSWER_ID
from kiro_crew.history import HUMAN_TURN_META_KEY

TAG = "[Decision card: Which page?] "
#: Longer than a card's own answer may be, with a tab, line breaks and spaces at its ends.
WORDS = "  Only to Ann first.\n\n\t1. she reads it\n" + "then the rest. " * 200


def _typed(slot, rec, words=WORDS, **extra):
    return _answer(slot, rec, TYPED_ANSWER_ID, message=words, **extra)


def _busy(slot, *, steers):
    task = MagicMock()
    task.done.return_value = False
    slot.task = task
    client = MagicMock()
    client.supports_steer = steers
    client.awaiting_permission = False
    client.has_active_turn = lambda: True
    client.steer = AsyncMock(return_value=True)
    slot._acp_client = client
    return client


@pytest.mark.asyncio
async def test_a_typed_reply_is_the_cards_answer_word_for_word(env):  # noqa: F811
    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    async with TestClient(TestServer(app)) as client:
        assert (await client.post("/api/chat?ws=1", json=_typed(slot, rec))).status == 200
        await asyncio.sleep(0)
    (row,) = _user_rows(slot)
    ((text, kwargs),) = turns
    assert row["content"] == text == TAG + WORDS
    # The same turn an answer pressed on the card is.
    assert row["meta"][card_send.CARD_ORIGIN_META_KEY] is True
    assert HUMAN_TURN_META_KEY not in row["meta"]
    assert kwargs["_card_origin"] is True
    face = row["meta"][DECISION_CARD_FACE_META_KEY]
    assert (face["chosen"], face["reply"]) == (TYPED_ANSWER_ID, WORDS)
    assert decision_cards.open_cards(state) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("words", ["", " \n\t ", None, ["x"]])
async def test_a_reply_with_no_words_is_refused_and_its_card_stays(env, words):  # noqa: F811
    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat?ws=1", json=_typed(slot, rec, words))
        assert resp.status == 400
    assert turns == [] and _user_rows(slot) == []
    assert len(decision_cards.open_cards(state)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("headers", [{"X-Test-User": "someone-else"}, {"X-Test-App": "some-app"}])
async def test_only_the_owners_dashboard_may_type_a_reply(env, headers):  # noqa: F811
    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat?ws=1", json=_typed(slot, rec), headers=headers)
        assert resp.status in (403, 404)
    assert turns == []
    assert len(decision_cards.open_cards(state)) == 1


@pytest.mark.asyncio
async def test_the_same_words_again_are_told_they_are_in_and_others_are_refused(
    env,  # noqa: F811
):
    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    async with TestClient(TestServer(app)) as client:
        assert (await client.post("/api/chat?ws=1", json=_typed(slot, rec))).status == 200
        again = await client.post("/api/chat?ws=1", json=_typed(slot, rec))
        assert (again.status, await again.json()) == (200, {"ok": True, "already": True})
        for other in (_typed(slot, rec, "Other words"), _answer(slot, rec)):
            resp = await client.post("/api/chat?ws=1", json=other)
            assert (resp.status, (await resp.json())["code"]) == (409, "decision_card_answered")
    assert len(turns) == 1 and len(_decision_rows(slot)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("steer", [True, False])
async def test_a_reply_typed_while_the_bot_works_is_steered_or_queued(env, steer):  # noqa: F811
    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    engine = _busy(slot, steers=True)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat?ws=1", json=_typed(slot, rec, steer=steer))
        assert resp.status == 200
    if steer:
        engine.steer.assert_awaited_once_with(TAG + WORDS)
        (kept,) = _user_rows(slot)
    else:
        engine.steer.assert_not_awaited()
        (kept,) = slot._queue
    assert kept["content"] == TAG + WORDS
    assert kept["meta"][decision_cards.CARD_ID_META_KEY] == rec["card_id"]
    assert kept["meta"][DECISION_CARD_FACE_META_KEY]["reply"] == WORDS
    assert turns == []


@pytest.mark.asyncio
async def test_a_restart_finds_the_typed_reply_in_the_chat_and_settles_its_card(
    env, tmp_path, monkeypatch  # noqa: F811
):
    """The gateway stops before the send settled: the words are the owner's, not the card's."""
    state, slot, _, _, _, app = env
    rec = await _open(state, slot)
    await decision_cards.store_for(state).flush()

    async def stopped(request, resp):
        return None

    async with TestClient(TestServer(app)) as client:
        with monkeypatch.context() as mp:
            mp.setattr(decision_cards, "after_chat_send", stopped)
            assert (await client.post("/api/chat?ws=1", json=_typed(slot, rec))).status == 200
            await asyncio.sleep(0)
        state.flush_slot_now(slot)
        assert _stored_status(tmp_path) == {rec["card_id"]: decision_cards.STATUS_SENDING}
        state._decision_card_store = _store(tmp_path)
        assert await decision_cards.settle_sending(state) is False
    assert _stored_status(tmp_path) == {}
    assert decision_cards.open_cards(state) == []
    assert len(_decision_rows(slot)) == 1


def test_a_bot_cannot_name_an_answer_as_the_typed_one():
    with pytest.raises(decision_cards.CardError) as refused:
        decision_cards.validate_open(
            {
                "kind": "go",
                "title": "Ship it?",
                "answers": [{"id": TYPED_ANSWER_ID, "label": "Ship"}],
            }
        )
    assert "id" in str(refused.value)
