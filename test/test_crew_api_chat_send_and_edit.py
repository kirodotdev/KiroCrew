"""``PATCH /v1/crew/chats/{chat_id}`` and ``POST /v1/crew/chats/{chat_id}/messages`` on
one chat at the same time.

``crew`` is the world of ``test_crew_api_chat_send``: a real dashboard state, ``api_chat``
and turn runner, with an engine double held mid-turn. The language model the PATCH sets
while a sent message's turn runs waits for that turn to end; the turn is neither cut nor
held up, and a message sent after the change still joins it.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import Mock

import pytest
from aiohttp import web
from aiohttp.streams import StreamReader
from aiohttp.test_utils import make_mocked_request
from test_crew_api_chat_send import OWNER, crew  # noqa: F401 - the fixture

from kiro_crew.dashboard import crew_api_chat_edit as edit_mod
from kiro_crew.dashboard import crew_api_chat_names as names
from kiro_crew.dashboard import crew_api_chat_stream as stream
from kiro_crew.dashboard import crew_api_conversations, crew_api_models, session_control
from kiro_crew.dashboard.chat_turn import steer_queue
from kiro_crew.dashboard.chat_utils_slots import slot_history_key
from kiro_crew.testing.wait import await_until

_AGENTS = [{"id": "kirocrew", "crew": {"kind": "agent"}}]


def _request(made: Any, chat: str, body: dict[str, Any]) -> web.Request:
    app = web.Application()
    app["state"] = made.state
    raw = json.dumps(body).encode()
    payload = StreamReader(Mock(_reading_paused=False), 2**16, loop=asyncio.get_running_loop())
    payload.feed_data(raw)
    payload.feed_eof()
    request = make_mocked_request(
        "PATCH",
        names.CHAT_PATH.replace("{chat_id}", chat),
        headers={"Content-Type": "application/json", "Content-Length": str(len(raw))},
        app=app,
        match_info={"chat_id": chat},
        payload=payload,
    )
    request["app"] = ""
    request["user"] = OWNER
    return request


@pytest.mark.asyncio
@pytest.mark.parametrize("edited", [False, True])
async def test_a_model_set_during_a_sent_messages_turn_waits_for_that_turn(
    crew, monkeypatch, edited  # noqa: F811 - the fixture
) -> None:
    monkeypatch.setattr(crew_api_models, "usable_models", lambda: list(_AGENTS))
    monkeypatch.setattr(session_control, "_unserved_model_reason", lambda model, backend: "")
    monkeypatch.setattr(crew_api_conversations, "sel", lambda: Mock(spec=["log_api_access"]))
    slot, chat = crew.chat()
    slot.agent, slot.agent_kind = "kirocrew", "template"
    crew.state.conversation_log.append(slot_history_key(slot), "user", "earlier")
    crew.engine.go.clear()
    sent = await crew.post(chat, {"text": "first"})
    assert sent["status"] == "started"
    record = stream.running(crew.state, slot.key)
    assert record is not None and record.response_id == sent["response_id"]

    if edited:
        await _edited(crew, chat)
    assert slot.running and stream.running(crew.state, slot.key) is record

    crew.takes_steers(slot)

    async def _steer(text: str) -> bool:
        crew.engine.steers.append(text)
        steer_queue._settle_consumed_steers(slot, text, crew.state)
        return True

    slot._acp_client.steer = _steer
    joined = await crew.post(chat, {"text": "then this"})
    assert (joined["status"], joined["response_id"]) == ("steered", record.response_id)
    assert crew.engine.steers == ["then this"]

    await crew.settle(slot)
    assert slot.model == ("model-a" if edited else "")
    texts = [m["content"] for m in slot.messages if m["role"] == "user"]
    assert (texts.count("first"), texts.count("then this")) == (1, 1), texts
    assert crew.engine.prompts == [crew.engine.prompts[0]] and "first" in crew.engine.prompts[0]


async def _edited(made: Any, chat: str) -> None:
    """The PATCH answers at once, with the model kept for the next turn."""
    response = await await_until(
        asyncio.ensure_future(edit_mod.api_chat_edit(_request(made, chat, {"llm": "model-a"}))),
        what="the PATCH answer while the turn runs",
    )
    answer = json.loads(response.body)
    assert (response.status, answer.get("crew")) == (
        200,
        {"llm": "model-a", "deferred": True},
    ), answer
