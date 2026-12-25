"""A delivered decision card's answer row is the gateway's words, never the owner's.

Neither door that hands a sent row back for a second send serves it: the composer's
↑ recall reads none, and edit-resend refuses it before any mutation, so a card that
was answered is never sent a second answer.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state

from kiro_crew.dashboard import chat_history_prompts, decision_cards, decision_cards_busy
from kiro_crew.dashboard.chat_regenerate import (
    api_chat_slot_edit_resend,
    api_chat_slot_regenerate,
)
from kiro_crew.dashboard.chat_rewind import api_chat_slot_rewind
from kiro_crew.dashboard.chat_utils_injected_rows import DECISION_CARD_ID_META_KEY

ANSWER = "[Decision card: Ship it?] Ship it"


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    st = _make_state(tmp_path)
    st.broadcast_ws = MagicMock()
    st.push_slots_update = MagicMock()
    st.sessions.discard_conversation = AsyncMock(return_value=True)
    st.sessions.aflush = AsyncMock()
    st.sessions._session_map.get = MagicMock(return_value="")
    return st


def test_recall_reads_no_card_answer() -> None:
    rows = [
        {"role": "user", "content": "my own words", "meta": {"mid": "m1"}},
        {"role": "user", "content": ANSWER, "meta": {DECISION_CARD_ID_META_KEY: "c" * 32}},
    ]
    assert [m["content"] for m in chat_history_prompts._user_rows(rows, False)] == ["my own words"]


def _app(state) -> web.Application:
    app = web.Application()
    app["state"] = state
    app.router.add_post("/api/chat/slots/{slot}/edit-resend", api_chat_slot_edit_resend)
    app.router.add_post("/api/chat/slots/{slot}/rewind", api_chat_slot_rewind)
    app.router.add_post("/api/chat/slots/{slot}/regenerate", api_chat_slot_regenerate)
    return app


def _answered(state):
    slot = state.get_or_create_slot("s1")
    slot.append("user", ANSWER, meta={DECISION_CARD_ID_META_KEY: "c" * 32})
    slot.append("assistant", "shipping")
    slot.drain()
    return slot


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["edit-resend", "rewind"])
async def test_a_rewrite_refuses_a_card_answer_before_any_change(state, route) -> None:
    slot = _answered(state)
    run_chat = AsyncMock()
    with (
        patch("kiro_crew.dashboard.chat_regenerate._run_chat", new=run_chat),
        patch("kiro_crew.dashboard.chat_rewind._run_chat", new=run_chat),
    ):
        async with TestClient(TestServer(_app(state))) as client:
            resp = await client.post(
                f"/api/chat/slots/s1/{route}", json={"index": 0, "content": "Hold it"}
            )
            assert resp.status == 409
            assert (await resp.json())["code"] == "user_message_card_answer"

    assert [m["content"] for m in slot.messages] == [ANSWER, "shipping"]
    run_chat.assert_not_called()
    state.sessions.discard_conversation.assert_not_called()


@pytest.mark.asyncio
async def test_regenerate_runs_the_answer_again_unchanged_and_leaves_its_card(state) -> None:
    slot = _answered(state)
    run_chat = AsyncMock()
    with (
        patch("kiro_crew.dashboard.chat_regenerate._run_chat", new=run_chat),
        patch.object(decision_cards_busy, "reopen_discarded", side_effect=AssertionError),
        patch.object(decision_cards, "settle_sending", side_effect=AssertionError),
    ):
        async with TestClient(TestServer(_app(state))) as client:
            resp = await client.post("/api/chat/slots/s1/regenerate", json={})
            assert resp.status == 200, await resp.text()

    row = slot.messages[0]
    assert (row["content"], row["meta"][DECISION_CARD_ID_META_KEY]) == (ANSWER, "c" * 32)
    # The turn is dispatched at once, with the answer's own words.
    assert run_chat.call_args.args[2] == ANSWER
