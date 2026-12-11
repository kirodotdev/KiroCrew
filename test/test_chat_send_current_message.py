"""A dashboard send's turn answers the row that send wrote.

Another person's row can land between the send's append and the turn's start
(a send queued behind the turn writes its row on arrival). The turn must not
take that later row as its own, nor lose its own when the texts differ.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

from kiro_crew.dashboard import chat_runner as cr
from kiro_crew.testing.wait import async_wait_until


@pytest.mark.asyncio
async def test_the_send_hands_the_turn_its_own_row(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    slot._titled = True
    seen: dict[str, Any] = {}

    async def fake_run_chat(st, sl, msg, **kwargs):
        seen.update(kwargs)
        sl.append("chunk", "ok", "chunk")

    with (
        patch("kiro_crew.dashboard.chat_handlers.sel", return_value=MagicMock()),
        patch("kiro_crew.dashboard.chat_handlers._run_chat", fake_run_chat),
    ):
        async with TestClient(TestServer(_make_app(state))) as client:

            async def _post_and_read_first_chunk() -> None:
                resp = await client.post("/api/chat", json={"slot": "s1", "message": "hi"})
                try:
                    await resp.content.readany()
                finally:
                    resp.close()

            await asyncio.wait_for(_post_and_read_first_chunk(), timeout=30)
            await async_wait_until(lambda: bool(seen), describe=lambda: "turn never started")

    own_row = next(m for m in slot.messages if m.get("role") == "user")
    assert seen["_current_message"] is own_row


@pytest.mark.asyncio
@pytest.mark.parametrize("later_text", ["hello", "something else"], ids=["same", "different"])
async def test_a_later_row_does_not_become_the_turns_own(tmp_path, later_text: str) -> None:
    from test_acp_tool_identity import _stub_state

    from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, AcpEvent

    state = _stub_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot._titled = True
    own_row = slot.append("user", "hello", "msg msg-u", meta={})
    slot.append("user", later_text, "msg msg-u", meta={})
    seen: list[Any] = []

    async def _stream(_msg):
        seen.append(slot._turn_row)
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="ok")
        yield AcpEvent(kind=EVENT_COMPLETE)

    client = MagicMock()
    client.stream = _stream
    client.stream_command = _stream
    client.context_usage_pct = MagicMock(return_value=1.0)
    client.client = None
    state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))

    await asyncio.wait_for(
        cr._run_chat(state, slot, "hello", _directive_user_origin=True, _current_message=own_row),
        timeout=30,
    )
    assert len(seen) == 1 and seen[0] is own_row
