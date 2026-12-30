"""A card the owner will not answer: it leaves as an answered one does, and is never a yes."""

from __future__ import annotations

import asyncio
from pathlib import Path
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

from kiro_crew import decision_cards_note, mcp_mate_decision_cards
from kiro_crew.dashboard import card_send, decision_cards
from kiro_crew.dashboard.chat_utils_injected_rows import DECISION_CARD_FACE_META_KEY
from kiro_crew.dashboard.decision_cards_delivery import DECLINED_WORDS
from kiro_crew.dashboard.decision_cards_gate import DECLINED_ANSWER_ID
from kiro_crew.history import HUMAN_TURN_META_KEY

TURN = "[Decision card: Which page?] " + DECLINED_WORDS


def _declined(slot, rec, **extra):
    return _answer(slot, rec, DECLINED_ANSWER_ID, **extra)


@pytest.mark.asyncio
@pytest.mark.parametrize("said", [None, "Go with B", "yes"])
async def test_the_bot_reads_that_it_was_not_answered_whatever_the_send_says(
    env,  # noqa: F811
    said,
):
    state, slot, other, turns, _, app = env
    rec = await _open(state, slot)
    kept = await _open(state, other)
    extra = {} if said is None else {"message": said}
    async with TestClient(TestServer(app)) as client:
        assert (
            await client.post("/api/chat?ws=1", json=_declined(slot, rec, **extra))
        ).status == 200
        await asyncio.sleep(0)
    (row,) = _user_rows(slot)
    ((text, kwargs),) = turns
    assert row["content"] == text == TURN
    # No answer's label, the recommended one's included, is in what the Bot reads.
    assert not any(a["label"] in text for a in rec["answers"])
    assert kwargs["_card_origin"] is True
    assert row["meta"][card_send.CARD_ORIGIN_META_KEY] is True
    assert HUMAN_TURN_META_KEY not in row["meta"]
    # The chat keeps the question alone.
    assert row["meta"][DECISION_CARD_FACE_META_KEY] == {
        "title": "Which page?",
        "owner_name": "ada",
        "answers": [],
        "chosen": DECLINED_ANSWER_ID,
    }
    assert [c["card_id"] for c in decision_cards.open_cards(state)] == [kept["card_id"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("headers", [{"X-Test-User": "someone-else"}, {"X-Test-App": "some-app"}])
async def test_only_the_owners_dashboard_may_leave_a_card_unanswered(env, headers):  # noqa: F811
    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat?ws=1", json=_declined(slot, rec), headers=headers)
        assert resp.status in (403, 404)
    assert turns == [] and _user_rows(slot) == []
    assert len(decision_cards.open_cards(state)) == 1


@pytest.mark.asyncio
async def test_a_card_is_left_unanswered_once_and_not_answered_after(env):  # noqa: F811
    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    async with TestClient(TestServer(app)) as client:
        assert (await client.post("/api/chat?ws=1", json=_declined(slot, rec))).status == 200
        again = await client.post("/api/chat?ws=1", json=_declined(slot, rec))
        assert (again.status, await again.json()) == (200, {"ok": True, "already": True})
        late = await client.post("/api/chat?ws=1", json=_answer(slot, rec))
        assert (late.status, (await late.json())["code"]) == (409, "decision_card_answered")
    assert len(turns) == 1 and len(_decision_rows(slot)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("steer", [True, False])
async def test_a_working_bot_hears_of_it_as_of_any_answer(env, steer):  # noqa: F811
    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    slot.task = MagicMock()
    slot.task.done.return_value = False
    engine = MagicMock(supports_steer=True, awaiting_permission=False)
    engine.has_active_turn = lambda: True
    engine.steer = AsyncMock(return_value=True)
    slot._acp_client = engine
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat?ws=1", json=_declined(slot, rec, steer=steer))
        assert resp.status == 200
    if steer:
        engine.steer.assert_awaited_once_with(TURN)
        (kept,) = _user_rows(slot)
    else:
        engine.steer.assert_not_awaited()
        (kept,) = slot._queue
    assert kept["content"] == TURN
    assert kept["meta"][decision_cards.CARD_ID_META_KEY] == rec["card_id"]
    assert turns == []


@pytest.mark.asyncio
async def test_a_restart_finds_it_in_the_chat_and_settles_its_card(
    env, tmp_path, monkeypatch  # noqa: F811
):
    state, slot, _, _, _, app = env
    rec = await _open(state, slot)
    await decision_cards.store_for(state).flush()

    async def stopped(request, resp):
        return None

    async with TestClient(TestServer(app)) as client:
        with monkeypatch.context() as mp:
            mp.setattr(decision_cards, "after_chat_send", stopped)
            assert (await client.post("/api/chat?ws=1", json=_declined(slot, rec))).status == 200
            await asyncio.sleep(0)
        state.flush_slot_now(slot)
        assert _stored_status(tmp_path) == {rec["card_id"]: decision_cards.STATUS_SENDING}
        state._decision_card_store = _store(tmp_path)
        assert await decision_cards.settle_sending(state) is False
    assert _stored_status(tmp_path) == {}
    assert decision_cards.open_cards(state) == []


def test_a_bot_cannot_name_an_answer_as_the_unanswered_one():
    with pytest.raises(decision_cards.CardError):
        decision_cards.validate_open(
            {
                "kind": "go",
                "title": "Ship it?",
                "answers": [{"id": DECLINED_ANSWER_ID, "label": "Ship"}],
            }
        )


def test_every_place_a_bot_learns_of_cards_tells_it_apart_from_a_yes_and_names_no_later():
    package = Path(mcp_mate_decision_cards.__file__).parent
    skill = (package / "builtin_skills/decision-cards/SKILL.md").read_text(encoding="utf-8")
    (tool,) = [
        d["description"]
        for d in mcp_mate_decision_cards.definitions()
        if d["name"] == mcp_mate_decision_cards.OPEN
    ]
    for told in (skill, tool, decision_cards_note.GUIDANCE):
        words = " ".join(told.split())
        assert "Not answered" in words
        assert "your recommended answer" in words
        assert "do not open that card again" in words
        assert "Later" not in words and "you may ask again" not in words
