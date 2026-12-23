"""Where a claude steer goes when its turn ends without a receipt for it.

A real ``AcpClient`` runs the turn over the stub wire of
``test_claude_queued_prompt_steer``, and the dashboard's own teardown reads that client.
A steer comes from a person, typed into the chat, or from a peer chat.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
from chat_test_helpers import _make_state
from pending_steer_helpers import _running, _send
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
    _peer_target,
    _slot,
)
from test_claude_queued_prompt_steer import (
    PROMPT_ID,
    _cancel_answers,
    _client,
    _open_tool,
    _read_all,
    _start,
    _Tasks,
    _text,
    _Turn,
    _Wire,
)

from kiro_crew.acp.client import AcpError
from kiro_crew.acp.types import JsonRpcMessage
from kiro_crew.dashboard import deferred_steer
from kiro_crew.dashboard.chat_delivery import steer_into_running_turn
from kiro_crew.dashboard.chat_turn.steer_queue import (
    _mark_held_steers_possibly_delivered,
    _requeue_unconsumed_steers,
    _settle_consumed_steers,
)
from kiro_crew.dashboard.chat_utils import STEER_POSSIBLY_DELIVERED_META


class _Chat:
    """A chat whose claude turn runs, and the peer chat that can steer it."""

    def __init__(self, tmp_path: Any) -> None:
        self.state = _make_state(tmp_path)
        self.state.broadcast_ws = MagicMock()
        self.peer = _slot(self.state, "chat-1")
        self.slot = _running(_peer_target(self.state, "chat-2", self.peer))
        self.client = _client()
        self.wire = _Wire(self.client)
        self.slot._acp_client = self.client

    async def steer(self, sender: str, text: str) -> int:
        if sender == "person":
            await steer_into_running_turn(
                self.state, self.slot, text, user_origin=True, admission={}
            )
        else:
            out = await _send(self.state, self.peer, message=text)
            assert out.get("pending_steer") is True, out
            await deferred_steer.flush_at_boundary(self.state, self.slot)
        return int(self.wire.prompts()[-1]["id"])

    def tear_down(self, turn: _Turn) -> None:
        for wrapped in turn.consumed():
            _settle_consumed_steers(self.slot, wrapped, self.state)
        _mark_held_steers_possibly_delivered(self.slot, self.client)
        self.slot._acp_client = None
        _requeue_unconsumed_steers(self.state, self.slot)
        self.slot.task.cancel()

    def queued(self) -> list[tuple[str, bool]]:
        """Each queued text, with whether Claude is told it may have had it already."""
        return [
            (text, bool((item.get("meta") or {}).get(STEER_POSSIBLY_DELIVERED_META)))
            for item in self.slot._queue
            for text in ("first", "second")
            if text in item["content"]
        ]

    def notices(self) -> list[str]:
        return [m["content"] for m in self.peer.messages if m.get("role") == "notice"]


@pytest.mark.asyncio
@pytest.mark.parametrize("sender", ["person", "peer"])
@pytest.mark.parametrize("texts", [["first"], ["first", "second"]], ids=["one", "several"])
@pytest.mark.parametrize("end", ["failed", "stopped", "stopped-after-hand-off"])
async def test_a_steer_without_a_receipt_is_queued_once(
    tmp_path: Any, end: str, texts: list[str], sender: str
):
    async with _Tasks() as spawned:
        chat = _Chat(tmp_path)
        turn = await _start(chat.client, spawned)
        # Before the hand-off Claude has not started a steer, so a Workflow changes nothing.
        chat.client._raw_sdk.turn_workflows.ran = end != "stopped-after-hand-off"
        ids = [await chat.steer(sender, text) for text in texts]
        if end == "failed":
            _cancel_answers(chat.client, chat.wire, ids)
            chat.wire.put(JsonRpcMessage(id=PROMPT_ID, error={"code": -32603, "message": "boom"}))
            with pytest.raises(AcpError, match="boom"):
                await turn.done()
        else:
            if end == "stopped-after-hand-off":
                chat.wire.answer(PROMPT_ID)
                await _read_all(chat.wire)
            chat.client._cancelled = True
            for rid in ids if end == "stopped-after-hand-off" else [*ids, PROMPT_ID]:
                chat.wire.answer(rid, "cancelled")
            await turn.done()
        chat.tear_down(turn)
        assert chat.queued() == [(text, False) for text in texts]
        assert chat.notices() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("sender", ["person", "peer"])
async def test_a_steer_with_a_receipt_is_not_sent_again(tmp_path: Any, sender: str):
    """Only the one behind it is, also in a turn that ran a Workflow."""
    async with _Tasks() as spawned:
        chat = _Chat(tmp_path)
        turn = await _start(chat.client, spawned)
        chat.client._raw_sdk.turn_workflows.ran = True
        first, second = [await chat.steer(sender, text) for text in ("first", "second")]
        chat.wire.answer(PROMPT_ID)
        chat.wire.put(_text("On it.", "msg-1"), _open_tool("tc-1"))
        await _read_all(chat.wire)
        chat.client._cancelled = True
        chat.wire.answer(second, "cancelled")
        chat.wire.answer(first, "cancelled")
        await turn.done()
        chat.tear_down(turn)
        assert chat.queued() == [("second", False)]
        assert chat.notices() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("sender", ["person", "peer"])
async def test_a_steer_that_may_have_run_a_tool_beside_a_workflow_says_so(
    tmp_path: Any, sender: str
):
    """In a turn that ran a Workflow a tool call proves no steer read, so the oldest one
    after the hand-off can have run a tool. A peer hears that it may not have run, and it
    is not queued. A person's is a card in the queue, and Claude is told to check first
    what was done. The one behind it was never started, so it is queued as it is."""
    async with _Tasks() as spawned:
        chat = _Chat(tmp_path)
        turn = await _start(chat.client, spawned)
        chat.client._raw_sdk.turn_workflows.ran = True
        first, second = [await chat.steer(sender, text) for text in ("first", "second")]
        chat.wire.answer(PROMPT_ID)
        chat.wire.put(_open_tool("tc-1"))
        await _read_all(chat.wire)
        chat.client._cancelled = True
        chat.wire.answer(second, "cancelled")
        chat.wire.answer(first, "cancelled")
        await turn.done()
        assert turn.consumed() == []
        chat.tear_down(turn)
        if sender == "peer":
            assert chat.queued() == [("second", False)]
            assert len(chat.notices()) == 1
            assert "may not have run" in chat.notices()[0] and "first" in chat.notices()[0]
        else:
            assert chat.queued() == [("first", True), ("second", False)]
