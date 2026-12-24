"""Where a claude steer goes when its turn ends without a receipt for it.

A real ``AcpClient`` runs the turn over the stub wire of
``test_claude_queued_prompt_steer``, and the dashboard's own teardown reads that client.
A steer comes from a person, typed into the chat, or from a peer chat.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock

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
    _hold_writes,
    _open_tool,
    _read_all,
    _start,
    _Tasks,
    _text,
    _Turn,
    _Wire,
)

from kiro_crew.acp.client import AcpError, AcpProcessDied
from kiro_crew.acp.types import JsonRpcMessage
from kiro_crew.dashboard import deferred_steer
from kiro_crew.dashboard.chat_delivery import (
    STEER_REQUEUED,
    STEER_UNAVAILABLE,
    steer_into_running_turn,
)
from kiro_crew.dashboard.chat_turn.steer_queue import (
    _mark_held_steers_possibly_delivered,
    _requeue_unconsumed_steers,
    _settle_consumed_steers,
)
from kiro_crew.dashboard.chat_utils import STEER_POSSIBLY_DELIVERED_META
from kiro_crew.testing.wait import async_wait_until, default_timeout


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
            for text in ("first", "second", "third")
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


#: How the steer Claude works on ends. A stop reason this build does not know is one of
#: them: it must fall on the safe side.
_ENDS = [
    "end_turn",
    "max_tokens",
    "max_turn_requests",
    "refusal",
    "a_new_reason",
    "cancelled",
    "error",
    "sign-in",
    "died",
    "closed",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("sender", ["person", "peer"])
@pytest.mark.parametrize("behind", [False, True], ids=["alone", "one-behind"])
@pytest.mark.parametrize("tool", [False, True], ids=["no-tool", "tool"])
@pytest.mark.parametrize("workflow", [False, True], ids=["plain", "workflow"])
@pytest.mark.parametrize("end", _ENDS)
async def test_where_each_steer_goes_after_the_hand_off(
    tmp_path: Any, end: str, workflow: bool, tool: bool, behind: bool, sender: str
):
    """Read, may have run a tool, or ran none; the last two by what the turn shows, never
    by the stop reason. Only a steer shown to have run no tool is sent again as new."""
    async with _Tasks() as spawned:
        chat = _Chat(tmp_path)
        turn = await _start(chat.client, spawned)
        chat.client._raw_sdk.turn_workflows.ran = workflow
        first, *later = [
            await chat.steer(sender, text) for text in ("first", "second")[: 1 + behind]
        ]
        _cancel_answers(chat.client, chat.wire, later)
        chat.wire.answer(PROMPT_ID)
        if tool:
            chat.wire.put(_open_tool("tc-1"))
        await _read_all(chat.wire)
        if end == "died":
            chat.wire.put(AcpProcessDied("agent died"))
        elif end == "closed":
            turn.task.cancel()
        elif end in ("error", "sign-in"):
            text = "Authentication required" if end == "sign-in" else "boom"
            code = -32000 if end == "sign-in" else -32603
            chat.wire.put(JsonRpcMessage(id=first, error={"code": code, "message": text}))
        else:
            chat.client._cancelled = end == "cancelled"
            for rid in later if end == "cancelled" else []:
                chat.wire.answer(rid, "cancelled")
            chat.wire.answer(first, end)
        goes_on = end not in ("cancelled", "sign-in", "died", "closed")
        for rid in later if goes_on else []:
            chat.wire.answer(rid)
        await asyncio.wait([turn.task], timeout=default_timeout())
        assert turn.task.done()
        chat.tear_down(turn)

        unanswered = end in ("died", "closed")
        state = {}
        if end == "end_turn" or (tool and not workflow):
            state["first"] = "read"
        else:
            state["first"] = "may have run" if workflow or unanswered else "no tool ran"
        if behind:
            # Behind a failed steer it can have started before its cancel; behind a cancelled
            # one it cannot.
            started = unanswered or (end == "sign-in" and workflow)
            state["second"] = "read" if goes_on else "may have run" if started else "no tool ran"
        told = [text for text in state if state[text] == "may have run"]
        assert chat.queued() == [
            (text, state[text] == "may have run")
            for text in state
            if state[text] == "no tool ran" or (sender == "person" and text in told)
        ]
        notices = "\n".join(chat.notices())
        assert len(chat.notices()) == (len(told) if sender == "peer" else 0)
        assert all(text in notices for text in told if sender == "peer")


@pytest.mark.asyncio
@pytest.mark.parametrize("sender", ["person", "peer"])
async def test_a_failed_requests_text_does_not_hide_the_tool_before_it(tmp_path: Any, sender: str):
    """The receipt rests on that text and is dropped with it; the tool call stays unproven."""
    async with _Tasks() as spawned:
        chat = _Chat(tmp_path)
        turn = await _start(chat.client, spawned)
        chat.client._raw_sdk.turn_workflows.ran = True
        first = await chat.steer(sender, "first")
        chat.wire.answer(PROMPT_ID)
        chat.wire.put(_open_tool("tc-1"), _text("API Error: 500 boom", "msg-err"))
        chat.wire.put(JsonRpcMessage(id=first, error={"code": -32603, "message": "boom"}))
        with pytest.raises(AcpError, match="boom"):
            await turn.done()
        chat.tear_down(turn)
        assert turn.consumed() == []
        assert chat.queued() == ([("first", True)] if sender == "person" else [])
        assert len(chat.notices()) == (sender == "peer")


@pytest.mark.asyncio
@pytest.mark.parametrize("sender", ["person", "peer"])
async def test_a_steer_whose_receipt_is_held_at_a_cancel_waits(tmp_path: Any, sender: str):
    """Only the first text behind the hand-off was read: a turn that a Workflow's agents
    start next has to end for the queued message."""
    async with _Tasks() as spawned:
        chat = _Chat(tmp_path)
        turn = await _start(chat.client, spawned)
        await chat.steer(sender, "first")
        chat.wire.answer(PROMPT_ID)
        chat.wire.put(_text("On it", "msg-1"))
        await _read_all(chat.wire)
        turn.task.cancel()
        await asyncio.wait([turn.task], timeout=default_timeout())
        assert turn.task.cancelled()
        assert chat.client._raw_sdk.agent_calls.steer.asked_at is not None
        chat.tear_down(turn)
        assert turn.consumed() == []
        assert chat.queued() == ([("first", True)] if sender == "person" else [])
        assert len(chat.notices()) == (sender == "peer")


@pytest.mark.asyncio
@pytest.mark.parametrize("sender", ["person", "peer"])
@pytest.mark.parametrize("own_end", ["error", "refusal", "max_turn_requests"])
async def test_a_tool_called_while_a_failed_turn_reads_its_steers_is_not_missed(
    tmp_path: Any, own_end: str, sender: str
):
    """The adapter can start the first steer before the cancel comes. The one behind it is
    cancelled in the queue, so it is sent as new."""
    async with _Tasks() as spawned:
        chat = _Chat(tmp_path)
        turn = await _start(chat.client, spawned)
        ids = [await chat.steer(sender, text) for text in ("first", "second")]
        if own_end == "error":
            boom = {"code": -32603, "message": "boom"}
            chat.wire.put(JsonRpcMessage(id=PROMPT_ID, error=boom))
        else:
            chat.wire.answer(PROMPT_ID, own_end)
        chat.wire.put(_open_tool("tc-1"))
        for rid in reversed(ids):
            chat.wire.answer(rid, "cancelled")
        await asyncio.wait([turn.task], timeout=default_timeout())
        assert turn.task.done()
        chat.tear_down(turn)
        flagged = [("first", True)] if sender == "person" else []
        assert chat.queued() == [*flagged, ("second", False)]
        assert len(chat.notices()) == (sender == "peer")


@pytest.mark.asyncio
@pytest.mark.parametrize("sender", ["person", "peer"])
@pytest.mark.parametrize("own_end", ["error", "refusal", "max_turn_requests"])
async def test_a_steer_that_started_behind_a_finished_one_may_have_run(
    tmp_path: Any, own_end: str, sender: str
):
    """The first steer finishes while the ended turn reads its answers, so the second one
    runs and calls a tool before its cancel. The third is cancelled in the queue."""
    async with _Tasks() as spawned:
        chat = _Chat(tmp_path)
        turn = await _start(chat.client, spawned)
        ids = [await chat.steer(sender, text) for text in ("first", "second", "third")]
        if own_end == "error":
            boom = {"code": -32603, "message": "boom"}
            chat.wire.put(JsonRpcMessage(id=PROMPT_ID, error=boom))
        else:
            chat.wire.answer(PROMPT_ID, own_end)
        chat.wire.answer(ids[0], "end_turn")
        chat.wire.put(_open_tool("tc-1"))
        for rid in reversed(ids[1:]):
            chat.wire.answer(rid, "cancelled")
        await asyncio.wait([turn.task], timeout=default_timeout())
        assert turn.task.done()
        chat.tear_down(turn)
        flagged = [("first", True), ("second", True)] if sender == "person" else []
        assert chat.queued() == [*flagged, ("third", False)]
        assert len(chat.notices()) == (2 if sender == "peer" else 0)


async def _steer_in_its_write(
    chat: _Chat, spawned: list[Any], sender: str
) -> tuple[asyncio.Future[None], asyncio.Future[Any], int]:
    """A steer whose frame is with the adapter and whose write has not returned: that
    write, the sender's own call and the steer's id."""
    drained = _hold_writes(chat.client, chat.wire)
    if sender == "person":
        call = asyncio.ensure_future(
            steer_into_running_turn(chat.state, chat.slot, "first", user_origin=True, admission={})
        )
    else:
        assert (await _send(chat.state, chat.peer, message="first")).get("pending_steer") is True
        call = asyncio.ensure_future(deferred_steer.flush_at_boundary(chat.state, chat.slot))
    spawned.append(call)
    await async_wait_until(lambda: len(chat.wire.prompts()) == 1)
    return drained, call, int(chat.wire.prompts()[0]["id"])


@pytest.mark.asyncio
@pytest.mark.parametrize("sender", ["person", "peer"])
@pytest.mark.parametrize("returns", ["before-the-turn-ends", "after-the-turn-ended"])
@pytest.mark.parametrize(
    "end", ["stopped", "stopped-with-no-answer", "stopped-after-a-workflow", "died", "closed"]
)
async def test_a_steer_still_being_written_when_its_turn_ends_is_never_sent_as_unwritten(
    tmp_path: Any, end: str, returns: str, sender: str
):
    """The adapter has the frame. Only an answer that shows it ran no tool sends it as new."""
    async with _Tasks() as spawned:
        chat = _Chat(tmp_path)
        turn = await _start(chat.client, spawned)
        chat.client._cancel_unanswered_steers = AsyncMock()  # type: ignore[method-assign]
        drained, call, rid = await _steer_in_its_write(chat, spawned, sender)
        if end == "stopped-after-a-workflow":
            chat.client._raw_sdk.turn_workflows.ran = True
            chat.client._steer_turn.handed_off = True
        chat.client._cancelled = end.startswith("stopped")

        async def _return() -> None:
            drained.set_result(None)
            await asyncio.wait([call], timeout=default_timeout())

        if returns == "before-the-turn-ends":
            await _return()
        if end == "died":
            chat.wire.put(AcpProcessDied("agent died"))
        elif end == "closed":
            turn.task.cancel()
        else:
            chat.wire.answer(PROMPT_ID, "cancelled")
            if end != "stopped-with-no-answer":
                chat.wire.answer(rid, "cancelled")
            else:
                chat.client._read_steer_answers = AsyncMock()  # type: ignore[method-assign]
        await asyncio.wait([turn.task], timeout=default_timeout())
        assert turn.task.done()
        chat.tear_down(turn)
        if returns == "after-the-turn-ended":
            await _return()
        ran_none = end == "stopped"
        # The dashboard itself marks a steer whose call has not returned.
        marked = not ran_none or returns == "after-the-turn-ended"
        assert chat.queued() == ([("first", marked)] if ran_none or sender == "person" else [])
        assert len(chat.notices()) == (sender == "peer" and not ran_none)
        if sender == "person":
            assert call.result() != STEER_UNAVAILABLE


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["write-fails", "caller-cancelled"])
async def test_a_persons_steer_whose_call_fails_after_its_write_may_have_run(
    tmp_path: Any, how: str
):
    async with _Tasks() as spawned:
        chat = _Chat(tmp_path)
        turn = await _start(chat.client, spawned)
        drained, call, _rid = await _steer_in_its_write(chat, spawned, "person")
        if how == "write-fails":
            drained.set_exception(AcpProcessDied("pipe broken"))
        else:
            call.cancel()
        await asyncio.wait([call], timeout=default_timeout())
        chat.wire.put(AcpProcessDied("agent died"))
        await asyncio.wait([turn.task], timeout=default_timeout())
        chat.tear_down(turn)
        assert chat.queued() == [("first", True)]
        if how == "write-fails":
            assert call.result() == STEER_REQUEUED


@pytest.mark.asyncio
@pytest.mark.parametrize("meanwhile", ["stopped", "ending", "full"])
async def test_a_steer_that_waits_for_the_write_lock_is_not_written_into_a_turn_that_takes_none(
    tmp_path: Any, meanwhile: str
):
    """Claude runs a prompt that comes after the cancel, so this one is never written and
    its caller sends it as new."""
    async with _Tasks() as spawned:
        chat = _Chat(tmp_path)
        turn = await _start(chat.client, spawned)
        del chat.client._write_request_bounded  # the real one, over a fake pipe
        pipe = chat.client._process.stdin
        pipe.drain = AsyncMock()
        pipe.transport.get_write_buffer_size = lambda: 0
        lock = chat.client._stdin_write_lock()
        await lock.acquire()
        call = asyncio.ensure_future(
            steer_into_running_turn(chat.state, chat.slot, "first", user_origin=True, admission={})
        )
        spawned.append(call)
        await async_wait_until(lambda: bool(chat.client._steer_turn.writing))
        record = chat.client._steer_turn
        chat.client._cancelled = meanwhile == "stopped"
        record.ending = meanwhile == "ending"
        others = dict.fromkeys(range(16), "other") if meanwhile == "full" else {}
        record.steers.update(others)
        lock.release()
        await asyncio.wait([call], timeout=default_timeout())
        assert call.result() == STEER_UNAVAILABLE
        pipe.write.assert_not_called()
        assert record.steers == others and not record.raw
        record.steers.clear()
        chat.wire.answer(PROMPT_ID, "cancelled")
        await turn.done()
        chat.tear_down(turn)
        assert chat.queued() == [] and not getattr(chat.client, "_orphan_steers", None)
