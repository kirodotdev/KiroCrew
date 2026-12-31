"""An answer sends the words on its button, and nothing a Bot words beside them.

A Bot that still words a reply (``send``) or asks for a Later button (``later``,
``later_send``) opens its card, and what it asked goes nowhere. A card stored with such words
shows with no Later, answers with its buttons' words, and one whose worded answer was already
in the chat still settles.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from aiohttp.test_utils import TestClient, TestServer
from decision_cards_helpers import (  # noqa: F401 - ``env`` is a fixture
    OPEN,
    _answer,
    _fields,
    _locked,
    _store,
    _stored_status,
    _user_rows,
    env,
)

from kiro_crew import mcp_mate_decision_cards
from kiro_crew.dashboard import decision_cards
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.validation_parts.field_engine import validate_tool_args
from kiro_crew.validation_parts.opt_in_server_schemas import MCP_MATE_SCHEMAS

#: What a card of a Bot that words its replies holds.
WORDED = {
    "answers": [
        {"id": "a", "label": "Use A", "send": "Keep the old page", "recommended": False},
        {"id": "b", "label": "Use B", "send": "Go with B, and tell Sam", "recommended": True},
    ],
    "later_send": "Ask me again on Monday",
}


async def _stored(state, slot, tmp_path):
    """A card stored with its own words to send, read back as after a restart."""
    store = decision_cards.store_for(state)
    rec, _ = await store.open_saved(
        slot_key=slot.key,
        owner_kind="bot",
        owner_name=slot.agent,
        session_key=slot_history_key(slot),
        fields={**_fields(), **WORDED},
    )
    state._decision_card_store = again = _store(tmp_path)
    await again.warm()
    return again.get(rec["card_id"])


def _open_tool():
    dc = mcp_mate_decision_cards
    (tool,) = [t for t in dc.definitions() if t["name"] == dc.OPEN]
    return tool


@pytest.mark.parametrize("words", ["Ship it tonight", "x" * 5000, "two\nlines", "", None, 7])
def test_a_reply_a_bot_still_words_is_ignored_and_never_refused(words):
    jsonschema = pytest.importorskip("jsonschema")
    args = {**OPEN, "answers": [{"id": "yes", "label": "Ship it", "send": words}]}
    jsonschema.validate(args, _open_tool()["inputSchema"])
    taken = validate_tool_args(args, MCP_MATE_SCHEMAS[mcp_mate_decision_cards.OPEN])
    (answer,) = decision_cards.validate_open(taken)["answers"]
    assert answer == {"id": "yes", "label": "Ship it", "send": "Ship it", "recommended": False}


@pytest.mark.parametrize("name", ["later", "later_send"])
@pytest.mark.parametrize(
    "asked", [True, False, None, "yes", "", "x" * 5000, 1, 2.5, ["soon"], {"label": "Later"}]
)
def test_a_later_a_bot_still_asks_for_is_ignored_and_never_refused(name, asked):
    jsonschema = pytest.importorskip("jsonschema")
    args = {**OPEN, name: asked}
    jsonschema.validate(args, _open_tool()["inputSchema"])
    taken = validate_tool_args(args, MCP_MATE_SCHEMAS[mcp_mate_decision_cards.OPEN])
    assert decision_cards.validate_open(taken) == decision_cards.validate_open(dict(OPEN))


def test_the_tool_asks_for_no_words_to_send_and_offers_no_later():
    tool = _open_tool()
    shape = tool["inputSchema"]["properties"]
    asked = {"id", "label", "effect", "hint", "picture", "final", "recommended"}
    assert set(shape["answers"]["items"]["properties"]) == asked
    assert "Later" not in json.dumps(tool) and '"send"' not in json.dumps(tool)
    assert not {"later", "later_send"} & set(shape)


@pytest.mark.asyncio
@pytest.mark.parametrize(("answer_id", "sent"), [("a", "Use A"), ("b", "Use B")])
async def test_a_card_stored_with_other_words_shows_and_sends_its_buttons(
    env, tmp_path, answer_id, sent  # noqa: F811
):
    state, slot, _, turns, _, app = env
    rec = await _stored(state, slot, tmp_path)
    async with TestClient(TestServer(app)) as http:
        (shown,) = (await (await http.get("/api/decision-cards")).json())["cards"]
        assert [(a["label"], a["send"]) for a in shown["answers"]] == [
            ("Use A", "Use A"),
            ("Use B", "Use B"),
        ]
        assert not {"has_later", "later_send"} & set(shown)
        # An old tab still draws Later: its press is refused, and the card stays.
        pressed = await http.post(
            "/api/chat?ws=1", json=_answer(slot, rec, "later", message="Later")
        )
        assert (pressed.status, (await pressed.json())["code"]) == (400, "decision_answer_invalid")
        (still,) = decision_cards.open_cards(state)
        body = _answer(slot, still, answer_id)
        assert (await http.post("/api/chat?ws=1", json=body)).status == 200
        await asyncio.sleep(0)
    (row,) = _user_rows(slot)
    assert row["content"] == turns[0][0] == f"[Decision card: Which page?] {sent}"
    assert state.flush_slot_now(slot)
    assert await decision_cards.settle_sending(state) is False
    assert _stored_status(tmp_path) == {}


@pytest.mark.asyncio
async def test_an_answer_already_in_the_chat_under_the_old_words_still_settles(
    env, tmp_path  # noqa: F811
):
    """The gateway stopped after it wrote the answer and before it finished the card."""
    state, slot, *_ = env
    rec = await _stored(state, slot, tmp_path)
    store = decision_cards.store_for(state)
    await _locked(store, store.reserve, rec["card_id"])
    await store.flush(strict=True)
    ids = {
        decision_cards.CARD_ID_META_KEY: rec["card_id"],
        decision_cards.CARD_OPEN_META_KEY: rec["open_id"],
    }
    words = "[Decision card: Which page?] Go with B, and tell Sam"
    state.conversation_log.append(slot_history_key(slot), "user", words, extra_meta=ids)
    state._decision_card_store = _store(tmp_path)
    assert await decision_cards.settle_sending(state) is False
    assert _stored_status(tmp_path) == {}
