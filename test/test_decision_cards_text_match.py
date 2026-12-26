"""A delivered answer always reads as one of its card's answers.

A row settles its card only when its text is one the card offered
(``decision_cards_delivery._sent_texts``). If anything between the press and the
transcript changed the words, a delivered answer would stay ``sending`` until the
card expires. Each case here runs a card whose words a write path could alter
(spaces, line ends, Unicode forms, credentials, the length limit, brackets and
markup in the title) through every path that writes the answer row: an idle send,
a steer that each engine's read echo marks ``consumed``, and a queued answer the
drain writes. Every one must settle its card once and never open it again.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from decision_cards_helpers import (  # noqa: F401 - ``env`` is a fixture
    _answer,
    _open,
    _user_rows,
    env,
)

from kiro_crew.acp.types import wrap_user_message
from kiro_crew.dashboard import card_send, chat_runner, decision_cards
from kiro_crew.dashboard.chat_turn.steer_queue import _settle_consumed_steers
from kiro_crew.testing.synthetic_credentials import SAMPLE_SLACK_BOT_TOKEN

_CASES = {
    "plain": {},
    "spaces-and-line-ends": {"send": "  Go with B  \n  then\u00a0C   \n\n\nok  "},
    "unicode-forms": {"send": "Cafe\u0301 or caf\u00e9, \uff21 and \u212b"},
    "credential": {
        "send": f"Use https://x.example/?token={SAMPLE_SLACK_BOT_TOKEN} or {SAMPLE_SLACK_BOT_TOKEN}"
    },
    "at-the-limit": {"send": "b" * card_send.CARD_MAX_CHARS},
    "markup": {"send": "**B** <b>x</b> `$(id)` \\n [Decision card: x] \U0001f600"},
    "title-marks": {"title": 'Pick [A] or [B]? <x> & "q" `c` \U0001f600 $(id)'},
    "title-long": {"title": "x" * decision_cards.TITLE_MAX_CHARS},
    "title-wide": {"title": "\u957f" * (decision_cards.TITLE_MAX_CHARS // 2)},
    "title-spaces": {"title": "   Spaced   title   "},
}


def _card(case):
    over = dict(_CASES[case])
    send = over.pop("send", None)
    if send is not None:
        over["answers"] = [
            {"id": "a", "label": "Use A", "send": "Go with A"},
            {"id": "b", "label": "Use B", "send": send},
        ]
    return over


@web.middleware
async def _from_the_dashboard(request, handler):
    request["is_dashboard_user"] = True
    return await handler(request)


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


def _idle(slot, state):
    slot.task = None
    slot._acp_client = None
    state.subagents = None


async def _settled_once(state, slot, rec):
    assert state.flush_slot_now(slot)
    await decision_cards.settle_sending(state)
    store = decision_cards.store_for(state)
    assert store.sending() == [] and decision_cards.open_cards(state) == []
    (row,) = _user_rows(slot)
    assert row["meta"][decision_cards.CARD_ID_META_KEY] == rec["card_id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_CASES))
async def test_an_idle_answer_settles_its_card(env, case):  # noqa: F811
    state, slot, _, _, _, app = env
    rec = await _open(state, slot, **_card(case))
    async with TestClient(TestServer(app)) as http:
        assert (await http.post("/api/chat?ws=1", json=_answer(slot, rec))).status == 200
    await _settled_once(state, slot, rec)


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["kas-wrapped", "kas-bare", "claude"])
@pytest.mark.parametrize("case", list(_CASES))
async def test_a_steered_answer_each_engine_reads_settles_its_card(env, case, engine):  # noqa: F811
    state, slot, _, _, _, app = env
    app.middlewares.append(_from_the_dashboard)
    rec = await _open(state, slot, **_card(case))
    _busy(slot)
    async with TestClient(TestServer(app)) as http:
        resp = await http.post("/api/chat?ws=1", json=_answer(slot, rec, steer=True))
        assert resp.status == 200
    (row,) = _user_rows(slot)
    sent = row["content"]
    # KAS echoes the wrapped text or the bare text; claude's receipt is its own wrap.
    echo = sent if engine == "kas-bare" else wrap_user_message(sent)
    _settle_consumed_steers(slot, echo, state)
    assert row["meta"]["steerState"] == "consumed"
    await _settled_once(state, slot, rec)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_CASES))
async def test_a_queued_answer_the_drain_writes_settles_its_card(env, case):  # noqa: F811
    state, slot, _, _, _, app = env
    rec = await _open(state, slot, **_card(case))
    _busy(slot)
    async with TestClient(TestServer(app)) as http:
        assert (await http.post("/api/chat?ws=1", json=_answer(slot, rec))).status == 200
    _idle(slot, state)
    with (
        patch.object(chat_runner, "spawn_guarded_turn", return_value=MagicMock()),
        patch.object(chat_runner, "_run_chat", return_value=MagicMock()),
    ):
        assert await chat_runner._start_next_queued_turn(state, slot) is True
    await _settled_once(state, slot, rec)
