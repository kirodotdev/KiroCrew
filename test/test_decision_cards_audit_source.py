"""A decision card's answer is logged under its own ``source``.

Every SEL record an answer leaves, admitted or refused, early or after the gate, says
``source="decision_card"``, so an operator can tell it from a send made from a Bot's
Dashboard page (``source="dashboard_card"``, pinned by ``test_dashboard_card_send.py``).
"""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from decision_cards_helpers import _answer, _open, env  # noqa: F401 - ``env`` is a fixture

from kiro_crew.dashboard import card_send, chat_handlers, decision_cards, decision_cards_gate


def _records(audit: MagicMock) -> list[dict]:
    return [
        c.kwargs
        for c in audit.log_api_access.call_args_list
        if c.kwargs.get("operation") == "chat_send"
    ]


@pytest.fixture
def audit(monkeypatch):
    sel = MagicMock()
    monkeypatch.setattr(chat_handlers, "sel", lambda: sel)
    return sel


@pytest.mark.asyncio
async def test_an_admitted_answer_is_logged_as_a_decision_card(env, audit):  # noqa: F811
    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    async with TestClient(TestServer(app)) as client:
        assert (await client.post("/api/chat?ws=1", json=_answer(slot, rec))).status == 200
        await asyncio.sleep(0)
    assert [(r["outcome"], r["source"]) for r in _records(audit)] == [
        ("allowed", decision_cards.ANSWER_ORIGIN)
    ]
    assert len(turns) == 1


@pytest.mark.asyncio
async def test_every_refused_answer_is_logged_as_a_decision_card(
    env, audit, monkeypatch  # noqa: F811
):
    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    async with TestClient(TestServer(app)) as client:
        # The caller check, before the thread is read.
        stranger = await client.post(
            "/api/chat?ws=1", json=_answer(slot, rec), headers={"X-Test-User": "someone-else"}
        )
        assert stranger.status == 403
        # An answer sent under an Idempotency-Key.
        keyed = await client.post(
            "/api/chat?ws=1", json=_answer(slot, rec), headers={"Idempotency-Key": "k-1"}
        )
        assert keyed.status == 400
        # An answer the card does not offer.
        unknown = await client.post("/api/chat?ws=1", json=_answer(slot, rec, "zzz"))
        assert unknown.status == 400
        # The preview switched off.
        monkeypatch.setattr(decision_cards_gate, "enabled", lambda cfg=None: False)
        off = await client.post("/api/chat?ws=1", json=_answer(slot, rec))
        assert (await off.json())["code"] == decision_cards.CODE_PREVIEW_OFF
    records = _records(audit)
    assert [r["outcome"] for r in records] == ["denied"] * 4
    assert {r["source"] for r in records} == {decision_cards.ANSWER_ORIGIN}
    assert turns == []


@pytest.mark.asyncio
async def test_an_answer_a_turn_overtook_after_the_gate_is_queued_not_refused(
    env, audit, monkeypatch  # noqa: F811
):
    """The gate admitted the answer; a turn took the thread before its row was added."""
    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    real_gate = decision_cards_gate.card_gate

    async def gate_then_change(*args, **kwargs):
        result = await real_gate(*args, **kwargs)
        slot._turn_admission_reserved = True
        return result

    monkeypatch.setattr(decision_cards_gate, "card_gate", gate_then_change)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat?ws=1", json=_answer(slot, rec))
        assert resp.status == 200
    slot._turn_admission_reserved = False
    records = _records(audit)
    assert records[0]["outcome"] == "allowed"
    assert {r["source"] for r in records} == {decision_cards.ANSWER_ORIGIN}
    assert "denied" not in {r["outcome"] for r in records}
    assert [e["content"] for e in slot._queue] == ["[Decision card: Which page?] Go with B"]
    assert turns == []


def test_a_dashboard_cards_late_refusals_keep_their_own_source(audit):
    slot = MagicMock(key="member-ada")
    request = MagicMock(remote="127.0.0.1")
    card_send.busy_refusal(request, slot)
    assert _records(audit)[-1]["source"] == card_send.CARD_ORIGIN
    assert decision_cards_gate.audit_source({}) == card_send.CARD_ORIGIN
    answer = {decision_cards.ANSWER_REQUEST_KEY: "c" * 32}
    assert decision_cards_gate.audit_source(answer) == decision_cards.ANSWER_ORIGIN
