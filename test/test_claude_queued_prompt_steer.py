"""claude user steer as a queued ``session/prompt`` (``acp.claude_queued_steer``).

claude-agent-acp advertises ``promptQueueing``: a ``session/prompt`` sent while a
turn runs is queued for Claude Code at priority ``next``, which Claude Code reads
at its next step without cutting the running tool. When it takes the message in,
the adapter answers the running turn's prompt ``end_turn`` and the steer's prompt
owns the rest of the work. These tests drive a real ``AcpClient`` read loop over a
stub wire and pin what the client does: the steer goes out at once, even with a
tool call open, the turn goes on past its own answer until the steer's answer,
and the steer is reported consumed once, as soon as the turn has read it.
"""

from __future__ import annotations

import asyncio
import gc
import json
import weakref
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.acp import claude_queued_steer
from kiro_crew.acp import client as acp_client
from kiro_crew.acp.client import AcpClient, AcpError, AcpProcessDied
from kiro_crew.acp.steering_wire import claude_steer_runs, prompt_queueing_advertised
from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_STEER_CONSUMED,
    EVENT_TEXT_CHUNK,
    METHOD_PROMPT,
    METHOD_SESSION_STEERING,
    AcpEvent,
    JsonRpcMessage,
)
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_KIRO
from kiro_crew.testing.wait import async_wait_until, await_until, default_timeout

PROMPT_ID = 1000
_SID = "sess-1"
_QUEUEING = {"agentCapabilities": {"_meta": {"claudeCode": {"promptQueueing": True}}}}


class _Wire:
    """A claude session's stdio: frames Crew wrote, and frames the adapter sends."""

    def __init__(self, client: AcpClient) -> None:
        self.inbound: asyncio.Queue[JsonRpcMessage | AcpError] = asyncio.Queue()
        self.sent: list[dict[str, Any]] = []

        async def _write(data: bytes, request_id: int, method: str, before_write: Any = None):
            if before_write is not None:
                before_write()
            self.sent.append(json.loads(data))

        async def _read(timeout: float = 0.0) -> JsonRpcMessage | None:
            # Every test ends its turn with a terminal frame.
            frame = await self.inbound.get()
            if isinstance(frame, AcpError):
                raise frame
            return frame

        client._write_request_bounded = _write  # type: ignore[method-assign]
        client._read_message = _read  # type: ignore[method-assign]

    def prompts(self) -> list[dict[str, Any]]:
        return [f for f in self.sent if f.get("method") == METHOD_PROMPT]

    def steering_frames(self) -> list[dict[str, Any]]:
        return [f for f in self.sent if f.get("method") == METHOD_SESSION_STEERING]

    def put(self, *frames: JsonRpcMessage | AcpError) -> None:
        for frame in frames:
            self.inbound.put_nowait(frame)

    def answer(self, request_id: int, stop_reason: str = "end_turn", **usage: int) -> None:
        self.put(JsonRpcMessage(id=request_id, result={"stopReason": stop_reason, **usage}))


def _client(*, queueing: bool = True) -> AcpClient:
    client = AcpClient(acp_backend=ACP_BACKEND_CLAUDE)
    client._session_id = _SID
    client._agent_version = "0.101.0"
    client._agent_version_read = True
    client._steering_advertised = True
    client._initialize_result = _QUEUEING if queueing else {"agentCapabilities": {}}
    client._process = MagicMock()
    client._process.returncode = None
    client.ensure_ready = AsyncMock()  # type: ignore[method-assign]
    client._send_prompt = AsyncMock(return_value=PROMPT_ID)  # type: ignore[method-assign]
    client._is_process_alive = lambda: True  # type: ignore[method-assign]
    return client


class _Tasks:
    """Tasks a test starts; any still running when it exits are cancelled."""

    def __init__(self) -> None:
        self.tasks: list[asyncio.Future[Any]] = []

    async def __aenter__(self) -> list[asyncio.Future[Any]]:
        return self.tasks

    async def __aexit__(self, *exc: object) -> None:
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)


class _Turn:
    """A streaming turn run in the background, its events collected as they come."""

    def __init__(self, client: AcpClient, spawned: list[asyncio.Future[Any]]) -> None:
        self.events: list[Any] = []

        async def _drain() -> list[Any]:
            async for event in client.stream_events("first", timeout=default_timeout()):
                self.events.append(event)
            return self.events

        self.task = asyncio.ensure_future(_drain())
        spawned.append(self.task)

    def kinds(self) -> list[str]:
        return [e.kind for e in self.events]

    def consumed(self) -> list[str]:
        return [e.text for e in self.events if e.kind == EVENT_STEER_CONSUMED]

    async def done(self) -> list[Any]:
        return await await_until(self.task, what="the turn")


async def _start(client: AcpClient, spawned: list[asyncio.Future[Any]]) -> _Turn:
    turn = _Turn(client, spawned)
    await async_wait_until(
        lambda: client._steer_turn is not None or turn.task.done(), describe=lambda: turn.task
    )
    if turn.task.done():
        turn.task.result()
    return turn


async def _steer(client: AcpClient, wire: _Wire, text: str) -> int:
    """Steer the running turn and return the id of the prompt it was sent as."""
    before = len(wire.prompts())
    assert await await_until(asyncio.ensure_future(client.steer(text)), what="the steer") is True
    prompts = wire.prompts()
    assert len(prompts) == before + 1
    return int(prompts[-1]["id"])


def _cancel_answers(client: AcpClient, wire: _Wire, steers: list[int]) -> list[str]:
    """Have the adapter answer *steers* ``cancelled`` when Crew cancels; each cancel is noted."""
    cancels: list[str] = []

    async def _cancel() -> None:
        cancels.append("cancel")
        wire.put(_text("late output of the first one"))
        for steer_id in steers:
            wire.answer(steer_id, "cancelled")

    client._write_steer_cancel = _cancel  # type: ignore[method-assign]
    return cancels


async def _read_all(wire: _Wire) -> None:
    """Until the read loop has taken every frame put so far."""
    await async_wait_until(wire.inbound.empty)
    # The last frame taken is handled before the loop reads again.
    await asyncio.sleep(0)


def _update(update: dict[str, Any], sid: str = _SID) -> JsonRpcMessage:
    return JsonRpcMessage(method="session/update", params={"sessionId": sid, "update": update})


def _open_tool(tool_call_id: str) -> JsonRpcMessage:
    return _update(
        {
            "sessionUpdate": "tool_call",
            "toolCallId": tool_call_id,
            "title": "Bash",
            "kind": "execute",
            "status": "in_progress",
        }
    )


def _close_tool(tool_call_id: str) -> JsonRpcMessage:
    return _update(
        {"sessionUpdate": "tool_call_update", "toolCallId": tool_call_id, "status": "completed"}
    )


def _text(text: str, message_id: str | None = None) -> JsonRpcMessage:
    update: dict[str, Any] = {
        "sessionUpdate": "agent_message_chunk",
        "content": {"type": "text", "text": text},
    }
    if message_id is not None:
        update["messageId"] = message_id
    return _update(update)


def _child_tool_call() -> JsonRpcMessage:
    """A native sub-agent's ``tool_call``, stamped with its Agent call."""
    return _update(
        {
            "sessionUpdate": "tool_call",
            "toolCallId": "child-tc",
            "title": "Read",
            "kind": "read",
            "status": "in_progress",
            "_meta": {"claudeCode": {"parentToolUseId": "toolu_agent"}},
        }
    )


def _wrapped(text: str) -> str:
    return f"<user_message>\n{text}\n</user_message>"


@pytest.mark.asyncio
async def test_a_steer_behind_a_call_that_never_closes_reaches_the_turn():
    """A call that never gets a terminal update does not hold the steer: it goes
    out at once as a queued prompt, the turn goes on past its own answer, and the
    steer is reported where the model reads it."""
    async with _Tasks() as spawned:
        client = _client()
        wire = _Wire(client)
        turn = await _start(client, spawned)
        wire.put(_open_tool("stuck"))
        await async_wait_until(lambda: client._active_tool_calls.possibly_open)

        steer_id = await _steer(client, wire, "please change course")
        assert wire.prompts()[-1]["params"] == {
            "sessionId": _SID,
            "prompt": [{"type": "text", "text": "please change course"}],
        }
        assert wire.steering_frames() == []
        assert client._held_steers() == []

        for n in range(734):
            wire.put(_open_tool(f"tc{n}"), _close_tool(f"tc{n}"))
        # Claude Code takes the steer in at its next step: the adapter answers the
        # running prompt at the steer's echo, and the model goes on with it.
        wire.answer(PROMPT_ID)
        await _read_all(wire)
        assert not turn.task.done()
        assert client.has_active_turn()
        wire.put(_text("Changing"), _text(" course."))
        await async_wait_until(lambda: turn.consumed())
        wire.answer(steer_id)
        await turn.done()

        assert list(client._active_tool_calls) == ["stuck"]
        assert turn.consumed() == [_wrapped("please change course")]
        assert turn.kinds()[-4:] == [
            EVENT_STEER_CONSUMED,
            EVENT_TEXT_CHUNK,
            EVENT_TEXT_CHUNK,
            EVENT_COMPLETE,
        ]
        assert turn.events[-1].stop_reason == "end_turn"


@pytest.mark.asyncio
async def test_the_turn_ends_on_the_steers_answer_and_counts_both_answers_usage():
    async with _Tasks() as spawned:
        client = _client()
        wire = _Wire(client)
        turn = await _start(client, spawned)
        steer_id = await _steer(client, wire, "also run the tests")
        wire.answer(PROMPT_ID, inputTokens=10, outputTokens=2)
        await _read_all(wire)
        assert turn.kinds() == []
        wire.answer(steer_id, "max_tokens", inputTokens=30, outputTokens=5)
        await turn.done()

        assert turn.kinds() == [EVENT_COMPLETE]
        assert turn.events[-1].stop_reason == "max_tokens"
        assert (client.last_prompt_stats.input_tokens, client.last_prompt_stats.output_tokens) == (
            40,
            7,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("middle", "last", "unbilled"),
    [
        pytest.param({"inputTokens": 30}, ("end_turn", {"inputTokens": 7}), 0, id="all counted"),
        pytest.param({"inputTokens": 0}, ("end_turn", {"inputTokens": 7}), 0, id="taken in"),
        pytest.param({"inputTokens": 0}, ("cancelled", {"inputTokens": 0}), 1, id="then a Stop"),
        pytest.param(None, ("end_turn", {"inputTokens": 7}), 1, id="one failed"),
        pytest.param({"inputTokens": 30}, ("cancelled", {"inputTokens": 0}), 1, id="a Stop"),
        pytest.param({}, ("end_turn", {}), 2, id="no counts at all"),
        # The adapter's answer when Claude Code's stream closed before the result.
        pytest.param({"inputTokens": 30}, ("end_turn", {"inputTokens": 0}), 1, id="cut off"),
    ],
)
async def test_an_answer_without_token_counts_is_counted_as_unbilled(middle, last, unbilled):
    """The counts of the other answers then read as the whole turn's and are too low."""
    client = _client()
    wire = _Wire(client)
    async with _Tasks() as spawned:
        turn = await _start(client, spawned)
        first, second = [await _steer(client, wire, text) for text in ("one", "two")]
        wire.answer(PROMPT_ID, inputTokens=10, outputTokens=2)
        if middle is None:
            wire.put(JsonRpcMessage(id=first, error={"code": -32603, "message": "overloaded"}))
        else:
            wire.answer(first, **middle)
        wire.answer(second, last[0], **last[1])
        end = (await turn.done())[-1]
    assert end.kind == EVENT_COMPLETE
    assert end.usage.unbilled_answers == unbilled


@pytest.mark.asyncio
@pytest.mark.parametrize(("ended_as", "unbilled"), [("end_turn", 1), ("cancelled", 0)])
async def test_a_stop_as_the_prompt_ends_leaves_the_queued_answer_uncounted(ended_as, unbilled):
    """After its normal end the adapter starts the queued prompt; after a cancel it does not."""
    client = _client()
    wire = _Wire(client)
    async with _Tasks() as spawned:
        turn = await _start(client, spawned)
        queued = await _steer(client, wire, "one")
        client._cancelled = True
        wire.answer(PROMPT_ID, ended_as, inputTokens=10, outputTokens=2)
        wire.answer(queued, "cancelled", inputTokens=0)
        end = (await turn.done())[-1]
    assert end.kind == EVENT_COMPLETE and end.usage.input_tokens == 10
    assert end.usage.unbilled_answers == unbilled


@pytest.mark.asyncio
async def test_a_steer_answered_end_turn_is_reported_once():
    """No cycle output came after the hand-off: the steer's own clean answer is
    the evidence, and the turn's clean end does not report it again."""
    async with _Tasks() as spawned:
        client = _client()
        wire = _Wire(client)
        turn = await _start(client, spawned)
        steer_id = await _steer(client, wire, "stop after this")
        wire.answer(PROMPT_ID)
        wire.answer(steer_id)
        await turn.done()
        assert turn.kinds() == [EVENT_STEER_CONSUMED, EVENT_COMPLETE]
        assert turn.consumed() == [_wrapped("stop after this")]


@pytest.mark.asyncio
async def test_a_stop_after_the_model_started_on_the_steer_keeps_it_out_of_the_queue():
    """``session/cancel`` keeps a steer Claude Code already took in, so a Stop
    after its cycle output must not have the caller run it a second time."""
    async with _Tasks() as spawned:
        client = _client()
        wire = _Wire(client)
        turn = await _start(client, spawned)
        steer_id = await _steer(client, wire, "use the staging config")
        wire.answer(PROMPT_ID)
        wire.put(_text("Switching"), _text(" to staging."))
        await async_wait_until(lambda: turn.consumed())
        client._cancelled = True
        wire.answer(steer_id, "cancelled")
        await turn.done()
        assert turn.consumed() == [_wrapped("use the staging config")]
        assert turn.events[-1].stop_reason == "cancelled"


@pytest.mark.asyncio
async def test_a_stop_before_the_hand_off_reports_nothing(monkeypatch):
    """Claude Code never took the steer in, and the adapter's cancel drops it, so
    the caller's pending entry is queued instead."""
    monkeypatch.setattr(acp_client, "_CONCURRENT_STEER_GRACE_SECS", default_timeout())
    async with _Tasks() as spawned:
        client = _client()
        wire = _Wire(client)
        turn = await _start(client, spawned)
        steer_id = await _steer(client, wire, "never mind")
        client._cancelled = True
        wire.answer(PROMPT_ID, "cancelled")
        wire.answer(steer_id, "cancelled")
        await turn.done()
        assert turn.kinds() == [EVENT_COMPLETE]
        assert turn.events[-1].stop_reason == "cancelled"


@pytest.mark.asyncio
async def test_a_childs_frame_after_the_hand_off_does_not_report_the_steer():
    async with _Tasks() as spawned:
        client = _client()
        wire = _Wire(client)
        turn = await _start(client, spawned)
        steer_id = await _steer(client, wire, "check the logs")
        wire.answer(PROMPT_ID)
        wire.put(_child_tool_call(), _update({"sessionUpdate": "tool_call"}, sid="child-1"))
        await _read_all(wire)
        assert turn.consumed() == []
        wire.answer(steer_id)
        await turn.done()
        assert turn.consumed() == [_wrapped("check the logs")]


@pytest.mark.asyncio
@pytest.mark.parametrize("message_id", ["msg-err", None])
async def test_a_failed_last_steer_fails_the_turn_and_is_not_reported(message_id: str | None):
    """The adapter sends a failed request's text as a reply, then the error: the
    caller gets the error, and the steer no request acted on stays its to queue."""
    async with _Tasks() as spawned:
        client = _client()
        wire = _Wire(client)
        turn = await _start(client, spawned)
        steer_id = await _steer(client, wire, "refused")
        wire.answer(PROMPT_ID)
        wire.put(_text("API Error: boom", message_id))
        wire.put(JsonRpcMessage(id=steer_id, error={"code": -32603, "message": "boom"}))
        with pytest.raises(AcpError, match="boom"):
            await turn.done()
        assert turn.kinds() == [EVENT_TEXT_CHUNK]


@pytest.mark.asyncio
async def test_a_failed_steer_is_not_reported_when_a_later_one_goes_on():
    async with _Tasks() as spawned:
        client = _client()
        wire = _Wire(client)
        turn = await _start(client, spawned)
        first = await _steer(client, wire, "first change")
        second = await _steer(client, wire, "second change")
        wire.answer(PROMPT_ID)
        wire.put(_text("API Error: boom", "msg-err"))
        wire.put(JsonRpcMessage(id=first, error={"code": -32603, "message": "boom"}))
        wire.answer(second)
        await turn.done()
        assert turn.consumed() == [_wrapped("second change")]
        assert turn.events[-1].stop_reason == "end_turn"


@pytest.mark.asyncio
async def test_a_later_steer_is_reported_where_it_is_read_after_an_earlier_one_failed():
    """The later steer owns the turn from the earlier one's error on, so a Stop after
    its first tool call must not have the caller run it a second time."""
    async with _Tasks() as spawned:
        client = _client()
        wire = _Wire(client)
        turn = await _start(client, spawned)
        first = await _steer(client, wire, "first change")
        second = await _steer(client, wire, "second change")
        wire.answer(PROMPT_ID)
        wire.put(_text("API Error: boom", "msg-err"))
        wire.put(JsonRpcMessage(id=first, error={"code": -32603, "message": "boom"}))
        wire.put(_open_tool("tc"))
        await async_wait_until(lambda: turn.consumed())
        client._cancelled = True
        wire.answer(second, "cancelled")
        await turn.done()
        assert turn.consumed() == [_wrapped("second change")]
        assert turn.events[-1].stop_reason == "cancelled"


@pytest.mark.asyncio
async def test_a_steer_with_only_a_background_agents_calls_unfinished_ends_the_turn_cleanly():
    async with _Tasks() as spawned:
        client = _client()
        wire = _Wire(client)
        turn = await _start(client, spawned)
        steer_id = await _steer(client, wire, "carry on")
        ended = JsonRpcMessage(id=steer_id, result={"stopReason": "end_turn"})
        settle = AsyncMock(return_value=ended)
        client._settle_background_only = settle  # type: ignore[method-assign]
        wire.answer(PROMPT_ID)
        error = JsonRpcMessage(id=steer_id, error={"code": -32603, "message": "unfinished"})
        wire.put(error)
        await turn.done()
        settle.assert_awaited_once_with(error)
        assert turn.kinds() == [EVENT_STEER_CONSUMED, EVENT_COMPLETE]
        assert turn.events[-1].stop_reason == "end_turn"


@pytest.mark.asyncio
async def test_a_credential_failure_of_an_earlier_steer_fails_the_turn_with_its_text():
    """The text the adapter sent for it goes on the error, never into the reply, and
    neither steer is reported read, so the caller queues both."""
    async with _Tasks() as spawned:
        client = _client()
        wire = _Wire(client)
        turn = await _start(client, spawned)
        first = await _steer(client, wire, "first change")
        second = await _steer(client, wire, "second change")
        cancels = _cancel_answers(client, wire, [second])
        wire.answer(PROMPT_ID)
        wire.put(_text("API Error: 403 The security token has expired", "msg-err"))
        error = {"code": -32000, "message": "Authentication required"}
        wire.put(JsonRpcMessage(id=first, error=error))
        with pytest.raises(AcpError) as caught:
            await turn.done()
        assert "token has expired" in caught.value.harness_failure_text
        assert turn.kinds() == []
        assert cancels == ["cancel"]


@pytest.mark.asyncio
@pytest.mark.parametrize("late", ["end_turn", "error"])
async def test_a_late_answer_to_a_steer_already_settled_changes_nothing(late: str):
    """Its record is gone, so a repeat neither reports it again nor ends the turn, which
    goes on as the steer still outstanding."""
    async with _Tasks() as spawned:
        client = _client()
        wire = _Wire(client)
        turn = await _start(client, spawned)
        first = await _steer(client, wire, "first change")
        second = await _steer(client, wire, "second change")
        wire.answer(PROMPT_ID)
        wire.put(_text("First done.", "msg-1"))
        wire.answer(first)
        await async_wait_until(lambda: len(turn.consumed()) == 1)
        record = client._steer_turn
        assert record is not None and set(record.steers) == {second}
        if late == "error":
            wire.put(JsonRpcMessage(id=first, error=_BOOM))
        else:
            wire.answer(first)
        await _read_all(wire)
        assert not turn.task.done()
        assert set(record.steers) == {second} and record.answers == {}
        wire.put(_text("Second done.", "msg-2"))
        wire.answer(second)
        await turn.done()
        assert turn.consumed() == [_wrapped("first change"), _wrapped("second change")]
        texts = [e.text for e in turn.events if e.kind == EVENT_TEXT_CHUNK]
        assert texts == ["First done.", "Second done."]
        assert turn.events[-1].stop_reason == "end_turn"
        assert not _waits(client)


def _hold_writes(client: AcpClient, wire: _Wire) -> asyncio.Future[None]:
    """Hold each later write in its drain, its frame already with the adapter, until the
    returned future is done; an exception set on it fails the write."""
    drained: asyncio.Future[None] = asyncio.get_running_loop().create_future()

    async def _write(data: bytes, request_id: int, method: str, before_write: Any = None):
        if before_write is not None:
            before_write()
        wire.sent.append(json.loads(data))
        await asyncio.shield(drained)

    client._write_request_bounded = _write  # type: ignore[method-assign]
    return drained


@pytest.mark.asyncio
@pytest.mark.parametrize("ended_by", ["own answer", "steer's answer"])
@pytest.mark.parametrize("failed", [False, True], ids=["Stop", "failed write"])
@pytest.mark.parametrize("ended_as", ["end_turn", "max_tokens", "refusal", "cancelled"])
async def test_a_steer_whose_write_has_not_returned_leaves_the_usage_short(
    ended_by: str, failed: bool, ended_as: str
):
    """The adapter has the frame, so it can run it after the answer that ends this turn."""
    async with _Tasks() as spawned:
        client = _client()
        wire = _Wire(client)
        turn = await _start(client, spawned)
        last = PROMPT_ID
        if ended_by == "steer's answer":
            last = await _steer(client, wire, "first change")
            wire.answer(PROMPT_ID, inputTokens=30)
            await _read_all(wire)
        before = len(wire.prompts())
        drained = _hold_writes(client, wire)
        steering = asyncio.ensure_future(client.steer("late change"))
        spawned.append(steering)
        await async_wait_until(lambda: len(wire.prompts()) == before + 1)
        if failed:
            drained.set_exception(AcpError("the adapter stopped reading"))
            with pytest.raises(AcpError):
                await await_until(steering, what="the steer")
        else:
            client._cancelled = True
        wire.answer(last, ended_as, inputTokens=10)
        wire.answer(int(wire.prompts()[-1]["id"]), "cancelled", inputTokens=0)
        end = (await turn.done())[-1]
        if not failed:
            drained.set_result(None)
            await await_until(steering, what="the steer")
    assert end.kind == EVENT_COMPLETE and end.usage.input_tokens >= 10
    # Only a Stop's cancel takes the queued prompt with it.
    dropped = ended_as == "cancelled" and not failed
    assert end.usage.unbilled_answers == (0 if dropped else 1)


@pytest.mark.asyncio
async def test_a_refused_prompt_leaves_the_queued_answer_uncounted():
    """The refusal settles the running prompt alone, and the adapter goes on to the next."""
    client = _client()
    wire = _Wire(client)
    async with _Tasks() as spawned:
        turn = await _start(client, spawned)
        queued = await _steer(client, wire, "one")
        wire.answer(PROMPT_ID, "refusal", inputTokens=10, outputTokens=2)
        wire.answer(queued, inputTokens=20)
        end = (await turn.done())[-1]
    assert end.kind == EVENT_COMPLETE and end.usage.input_tokens == 10
    assert end.usage.unbilled_answers == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("earlier", [False, True], ids=["own-answer", "earlier-steers-answer"])
async def test_the_turn_goes_on_as_a_steer_still_being_written_when_it_would_end(earlier: bool):
    """Claude has the frame before its write returns, so the answer that would end the
    turn can come first. The steer's reply still belongs to this turn."""
    async with _Tasks() as spawned:
        client = _client()
        wire = _Wire(client)
        turn = await _start(client, spawned)
        last = PROMPT_ID
        if earlier:
            last = await _steer(client, wire, "first change")
            wire.answer(PROMPT_ID)
            await _read_all(wire)
        before = len(wire.prompts())
        drained = _hold_writes(client, wire)
        steering = asyncio.ensure_future(client.steer("late change"))
        spawned.append(steering)
        await async_wait_until(lambda: len(wire.prompts()) == before + 1)
        late = int(wire.prompts()[-1]["id"])
        wire.answer(last)
        await _read_all(wire)
        wire.put(_text("Changed.", "msg-1"))
        wire.answer(late)
        drained.set_result(None)
        assert await await_until(steering, what="the steer") is True
        events = await turn.done()
        assert [e.text for e in events if e.kind == EVENT_TEXT_CHUNK] == ["Changed."]
        assert turn.consumed()[-1] == _wrapped("late change")
        assert turn.kinds().count(EVENT_COMPLETE) == 1
        assert not getattr(client, "_orphan_steers", None)


@pytest.mark.asyncio
async def test_a_steer_sent_during_the_look_at_a_background_agents_calls_keeps_the_turn_open():
    """The last steer's answer waits for that look, and the new steer's write outlasts it."""
    async with _Tasks() as spawned:
        client = _client()
        wire = _Wire(client)
        turn = await _start(client, spawned)
        first = await _steer(client, wire, "first change")
        steering: list[asyncio.Future[bool]] = []
        drained = _hold_writes(client, wire)

        async def _look(msg: JsonRpcMessage) -> JsonRpcMessage:
            steering.append(asyncio.ensure_future(client.steer("late change")))
            spawned.append(steering[0])
            await async_wait_until(lambda: len(wire.prompts()) == 2)
            wire.put(_text("Changed.", "msg-1"))
            wire.answer(int(wire.prompts()[-1]["id"]))
            # Runs once the read loop awaits again: after a decision that did not wait.
            asyncio.get_running_loop().call_soon(drained.set_result, None)
            return JsonRpcMessage(id=first, result={"stopReason": "end_turn"})

        client._settle_background_only = _look  # type: ignore[method-assign]
        wire.answer(PROMPT_ID)
        wire.put(JsonRpcMessage(id=first, error={"code": -32603, "message": "unfinished"}))
        events = await turn.done()
        assert await await_until(steering[0], what="the steer") is True
        assert [e.text for e in events if e.kind == EVENT_TEXT_CHUNK] == ["Changed."]
        assert turn.consumed() == [_wrapped("first change"), _wrapped("late change")]


@pytest.mark.asyncio
@pytest.mark.parametrize("steered", [False, True], ids=["own-answer", "last-steers-answer"])
async def test_a_turn_that_is_ending_takes_no_more_steers(steered: bool):
    """Claude would run it as a turn of its own that nothing reads, so it is queued."""
    async with _Tasks() as spawned:
        client = _client()
        wire = _Wire(client)
        late: list[bool] = []

        async def _results() -> list[Any]:
            # The turn's end is decided, and its last tool results are still being read.
            late.append(await client.steer("late change"))
            return []

        client._read_new_tool_results = _results  # type: ignore[method-assign]
        turn = await _start(client, spawned)
        last = await _steer(client, wire, "first change") if steered else PROMPT_ID
        sent = len(wire.prompts())
        if steered:
            wire.answer(PROMPT_ID)
        wire.answer(last)
        events = await turn.done()
        assert late == [False]
        assert len(wire.prompts()) == sent
        assert events[-1].kind == EVENT_COMPLETE


@pytest.mark.asyncio
async def test_a_steer_whose_write_fails_as_the_turn_ends_does_not_keep_the_turn_open():
    async with _Tasks() as spawned:
        client = _client()
        wire = _Wire(client)
        turn = await _start(client, spawned)
        drained = _hold_writes(client, wire)
        steering = asyncio.ensure_future(client.steer("late change"))
        spawned.append(steering)
        await async_wait_until(lambda: len(wire.prompts()) == 1)
        wire.answer(PROMPT_ID)
        await _read_all(wire)
        drained.set_exception(AcpError("write failed"))
        await asyncio.wait({steering})
        events = await turn.done()
        assert events[-1].kind == EVENT_COMPLETE
        assert turn.consumed() == []


@pytest.mark.asyncio
async def test_a_steer_answered_cleanly_stays_reported_when_the_next_one_fails():
    """Its text was the last output before the later steer's error, and its own answer
    says that text was a reply, so the caller must not run it a second time."""
    async with _Tasks() as spawned:
        client = _client()
        wire = _Wire(client)
        turn = await _start(client, spawned)
        first = await _steer(client, wire, "first change")
        second = await _steer(client, wire, "second change")
        wire.answer(PROMPT_ID)
        wire.put(_text("Done.", "msg-1"))
        wire.answer(first)
        wire.put(JsonRpcMessage(id=second, error={"code": -32603, "message": "boom"}))
        with pytest.raises(AcpError, match="boom"):
            await turn.done()
        assert turn.consumed() == [_wrapped("first change")]


@pytest.mark.asyncio
async def test_two_steers_are_each_reported_where_the_turn_moves_on_to_them():
    async with _Tasks() as spawned:
        client = _client()
        wire = _Wire(client)
        turn = await _start(client, spawned)
        first = await _steer(client, wire, "first change")
        second = await _steer(client, wire, "second change")
        wire.answer(PROMPT_ID)
        wire.put(_text("On the"), _text(" first."))
        await async_wait_until(lambda: turn.consumed())
        assert turn.consumed() == [_wrapped("first change")]
        # Output of the cycle still on the first steer reports nothing more.
        wire.put(_text(" Still on it."))
        await _read_all(wire)
        assert turn.consumed() == [_wrapped("first change")]
        wire.answer(first)
        wire.put(_text("On the"), _text(" second."))
        await async_wait_until(lambda: len(turn.consumed()) == 2)
        wire.answer(second)
        await turn.done()
        assert turn.consumed() == [_wrapped("first change"), _wrapped("second change")]


@pytest.mark.asyncio
async def test_a_turn_with_no_steer_ends_at_its_own_answer():
    async with _Tasks() as spawned:
        client = _client()
        wire = _Wire(client)
        turn = await _start(client, spawned)
        wire.answer(PROMPT_ID)
        await turn.done()
        assert turn.kinds() == [EVENT_COMPLETE]


@pytest.mark.asyncio
async def test_without_the_prompt_queue_the_steering_request_still_holds_the_steer():
    async with _Tasks() as spawned:
        client = _client(queueing=False)
        wire = _Wire(client)
        turn = await _start(client, spawned)
        wire.put(_open_tool("tc1"))
        await async_wait_until(lambda: client._active_tool_calls.possibly_open)
        assert await client.steer("change course") is True
        assert wire.prompts() == [] and wire.steering_frames() == []
        assert client._held_steers() == [(PROMPT_ID, "change course", "user")]
        wire.answer(PROMPT_ID)
        await turn.done()
        assert turn.kinds()[-1] == EVENT_COMPLETE
        assert turn.consumed() == []


@pytest.mark.parametrize(
    ("init_resp", "expected"),
    [
        (_QUEUEING, True),
        ({"agentCapabilities": {"_meta": {"claudeCode": {"promptQueueing": "true"}}}}, False),
        ({"agentCapabilities": {"_meta": {"claudeCode": {}}}}, False),
        ({"agentCapabilities": {}}, False),
        ({"_meta": {"claudeCode": {"promptQueueing": True}}}, False),
        (None, False),
    ],
)
def test_the_prompt_queue_is_read_from_the_agent_capabilities_meta(init_resp, expected):
    assert prompt_queueing_advertised(init_resp) is expected


@pytest.mark.parametrize(
    ("queueing", "advertised", "version", "expected"),
    [
        (True, True, "0.101.0", True),
        (False, True, "0.101.0", False),
        (True, False, "0.101.0", False),
        (True, True, "0.64.2", False),
    ],
)
def test_a_steer_reaches_the_next_step_only_on_the_queued_prompt_path(
    queueing, advertised, version, expected
):
    client = _client(queueing=queueing)
    client._steering_advertised = advertised
    client._agent_version = version
    assert claude_queued_steer.ready(client) is expected
    assert client.steer_reaches_next_step is expected


def test_no_other_backend_takes_the_queued_prompt_path():
    client = AcpClient(acp_backend=ACP_BACKEND_KIRO)
    client._initialize_result = _QUEUEING
    assert claude_queued_steer.ready(client) is False
    assert getattr(client, "steer_reaches_next_step", False) is False


@pytest.mark.asyncio
@pytest.mark.parametrize("proof_of_nothing", ["workflow agent's call", "compaction notice"])
async def test_what_claude_did_not_write_after_the_hand_off_does_not_report_the_steer(
    proof_of_nothing: str,
):
    """A Workflow agent's tool call comes on the session with no stamp, and the adapter
    writes its compaction notice as text. Neither shows that Claude read the steer; the
    text Claude writes next does."""
    async with _Tasks() as spawned:
        client = _client()
        wire = _Wire(client)
        turn = await _start(client, spawned)
        steer_id = await _steer(client, wire, "please change course")
        if proof_of_nothing == "compaction notice":
            frame = _text("Compacting...")
        else:
            claude_steer_runs(client)._workflows.ran = True  # type: ignore[union-attr]
            frame = _open_tool("agents-call")
        wire.answer(PROMPT_ID)
        wire.put(frame)
        await _read_all(wire)
        # A second frame read proves the turn handled the first one.
        wire.put(_child_tool_call())
        await _read_all(wire)
        assert turn.consumed() == []

        wire.put(_text("On"), _text(" it."))
        await async_wait_until(lambda: turn.consumed() == [_wrapped("please change course")])
        wire.answer(steer_id)
        await turn.done()
        assert turn.consumed() == [_wrapped("please change course")]


@pytest.mark.asyncio
async def test_a_refused_queued_steer_counts_as_a_waiting_message():
    """No prompt turn takes it, so a turn the agent started may end for it."""
    client = _client()
    _Wire(client)
    state = client._raw_sdk.agent_calls.steer
    assert claude_queued_steer.ready(client)
    assert await client.steer("change course") is False
    assert state.asked_at is not None

    client.forget_refused_steer()
    assert state.asked_at is None


def _waits(client: AcpClient) -> bool:
    """Whether a turn the agent started would end for a waiting message."""
    return client._raw_sdk.agent_calls.steer.asked_at is not None


_BOOM = {"code": -32603, "message": "boom"}


@pytest.mark.asyncio
@pytest.mark.parametrize("sent_text", [False, True], ids=["silent", "failure-text"])
@pytest.mark.parametrize("end", ["max_tokens", "error", "middle-error", "clean"])
async def test_a_steer_handed_back_unread_counts_as_a_waiting_message(end: str, sent_text: bool):
    """The caller queues it, so a turn that only a Workflow's agents work in ends for it."""
    async with _Tasks() as spawned:
        client = _client()
        wire = _Wire(client)
        turn = await _start(client, spawned)
        steer_id = await _steer(client, wire, "first change")
        later = await _steer(client, wire, "second change") if end == "middle-error" else None
        wire.answer(PROMPT_ID)
        failed = end in ("error", "middle-error")
        if sent_text:
            wire.put(_text("API Error: boom" if failed else "Done.", "msg-1"))
        if failed:
            wire.put(JsonRpcMessage(id=steer_id, error=_BOOM))
        else:
            wire.answer(steer_id, "end_turn" if end == "clean" else end)
        if later is not None:
            wire.answer(later)
        if end == "error":
            with pytest.raises(AcpError, match="boom"):
                await turn.done()
        else:
            await turn.done()
        # Text ahead of an answer that is no error was a reply: the steer was read.
        read = end == "clean" or (sent_text and not failed)
        assert (_wrapped("first change") in turn.consumed()) is read
        assert _waits(client) is not read


@pytest.mark.asyncio
async def test_a_steer_the_turn_left_behind_when_it_failed_counts_as_a_waiting_message():
    async with _Tasks() as spawned:
        client = _client()
        wire = _Wire(client)
        turn = await _start(client, spawned)
        _cancel_answers(client, wire, [await _steer(client, wire, "change course")])
        wire.put(JsonRpcMessage(id=PROMPT_ID, error=_BOOM))
        with pytest.raises(AcpError, match="boom"):
            await turn.done()
        assert turn.consumed() == []
        assert _waits(client)


@pytest.mark.asyncio
async def test_a_turn_cut_at_its_token_limit_goes_on_as_the_steer_it_queued():
    """The adapter runs the queued prompt after that answer too, so its reply is shown
    and the caller does not run the steer again."""
    async with _Tasks() as spawned:
        client = _client()
        wire = _Wire(client)
        turn = await _start(client, spawned)
        steer_id = await _steer(client, wire, "shorter please")
        wire.answer(PROMPT_ID, "max_tokens")
        wire.put(_text("Short.", "msg-1"))
        wire.answer(steer_id)
        events = await turn.done()
        assert [e.text for e in events if e.kind == EVENT_TEXT_CHUNK] == ["Short."]
        assert turn.consumed() == [_wrapped("shorter please")]
        assert events[-1].stop_reason == "end_turn"
        assert not _waits(client)


@pytest.mark.asyncio
@pytest.mark.parametrize("message_id", ["msg-1", None])
async def test_a_finished_steers_receipt_and_reply_do_not_wait_for_the_next_one(message_id):
    async with _Tasks() as spawned:
        client = _client()
        wire = _Wire(client)
        turn = await _start(client, spawned)
        first = await _steer(client, wire, "first change")
        second = await _steer(client, wire, "second change")
        wire.answer(PROMPT_ID)
        wire.put(_text("Done.", message_id))
        wire.answer(first)
        # Nothing of the second one has come yet.
        await async_wait_until(lambda: turn.kinds() == [EVENT_STEER_CONSUMED, EVENT_TEXT_CHUNK])
        assert turn.consumed() == [_wrapped("first change")]
        wire.answer(second)
        await turn.done()
        assert turn.consumed() == [_wrapped("first change"), _wrapped("second change")]


@pytest.mark.asyncio
async def test_a_stop_with_two_steers_hands_both_back():
    """The adapter answers the prompts still in its queue first, then the running one."""
    async with _Tasks() as spawned:
        client = _client()
        wire = _Wire(client)
        turn = await _start(client, spawned)
        first = await _steer(client, wire, "first change")
        second = await _steer(client, wire, "second change")
        wire.answer(PROMPT_ID)
        await _read_all(wire)
        client._cancelled = True
        wire.answer(second, "cancelled")
        wire.answer(first, "cancelled")
        events = await turn.done()
        assert turn.consumed() == []
        assert events[-1].stop_reason == "cancelled"
        assert _waits(client)
        assert not getattr(client, "_orphan_steers", None)


@pytest.mark.asyncio
@pytest.mark.parametrize("shown", [False, True], ids=["unread", "behind-unproven-text"])
async def test_a_steer_is_handed_back_when_the_process_dies(shown: bool):
    async with _Tasks() as spawned:
        client = _client()
        wire = _Wire(client)
        turn = await _start(client, spawned)
        await _steer(client, wire, "change course")
        wire.answer(PROMPT_ID)
        if shown:
            wire.put(_text("API Error: gone", "msg-1"))
        wire.put(AcpProcessDied("agent died"))
        with pytest.raises(AcpProcessDied):
            await turn.done()
        assert turn.consumed() == []
        assert _waits(client)


@pytest.mark.asyncio
@pytest.mark.parametrize("proof", ["text", "answer", "unread"])
async def test_a_long_turn_holds_only_the_steers_it_still_waits_for(monkeypatch, proof: str):
    """A turn takes a new steer however many were answered, and keeps neither the record
    nor the receipt of an answered one."""
    monkeypatch.setattr(acp_client, "_MAX_CONCURRENT_STEERS", 2)
    async with _Tasks() as spawned:
        client = _client()
        wire = _Wire(client)
        read: list[str] = []
        receipts: list[weakref.ref[AcpEvent]] = []

        async def _drain() -> None:
            async for event in client.stream_events("first", timeout=default_timeout()):
                if event.kind == EVENT_STEER_CONSUMED:
                    read.append(event.text)
                    receipts.append(weakref.ref(event))

        task = asyncio.ensure_future(_drain())
        spawned.append(task)
        await async_wait_until(lambda: client._steer_turn is not None)
        record = client._steer_turn
        assert record is not None
        steer_id = await _steer(client, wire, "step 0")
        wire.answer(PROMPT_ID)
        for n in range(1, 20):
            # The next steer is on its way when this one is answered, as in a real turn.
            next_id = await _steer(client, wire, f"step {n}")
            if proof == "unread":
                # Refused, so it waits too; the other two cases must record no wait.
                assert await client.steer("one too many") is False
            if proof == "text":
                wire.put(_text(f"reply {n}", f"msg-{n}"))
            wire.answer(steer_id, "max_tokens" if proof == "unread" else "end_turn")
            await _read_all(wire)
            await async_wait_until(lambda: steer_id not in record.steers)
            steer_id = next_id
        for held in (record.steers, record.raw, record.answers, record.accepted, record.reported):
            assert set(held) <= {steer_id}
        await async_wait_until(lambda: proof == "unread" or len(read) == 19)
        gc.collect()
        assert sum(receipt() is not None for receipt in receipts) <= 1
        wire.answer(steer_id)
        await await_until(task, what="the turn")
        steps = range(19, 20) if proof == "unread" else range(20)
        assert read == [_wrapped(f"step {n}") for n in steps]
        assert _waits(client) is (proof == "unread")


@pytest.mark.asyncio
@pytest.mark.parametrize("failed", ["own-prompt", "earlier-steer"])
async def test_a_failed_turn_cancels_the_steers_behind_it_before_it_ends(failed: str):
    """The adapter would start the next queued prompt, whose output would then be read
    between turns as a turn of the agent's own, beside the caller's own retry of it."""
    async with _Tasks() as spawned:
        client = _client()
        wire = _Wire(client)
        turn = await _start(client, spawned)
        error = {"code": -32603, "message": "Internal error: API Error: 500"}
        failing = PROMPT_ID
        if failed == "earlier-steer":
            failing = await _steer(client, wire, "the one that fails")
            wire.answer(PROMPT_ID)
            error = {"code": -32000, "message": "Authentication required"}
        first = await _steer(client, wire, "first")
        second = await _steer(client, wire, "second")
        cancels = _cancel_answers(client, wire, [second, first])
        wire.put(JsonRpcMessage(id=failing, error=error))
        with pytest.raises(AcpError):
            await turn.done()

        assert cancels == ["cancel"]
        assert not getattr(client, "_orphan_steers", None)
        assert turn.consumed() == []
        assert EVENT_TEXT_CHUNK not in turn.kinds()
        # None of them ran a tool, the failed one included, so each is handed back.
        failed_one = {"the one that fails"} if failed == "earlier-steer" else set()
        assert client.held_steers_unsent == {"first", "second"} | failed_one
        assert client.held_steers_possibly_delivered == frozenset()


@pytest.mark.asyncio
@pytest.mark.parametrize("handed_off", [False, True], ids=["own-prompt-runs", "first-steer-runs"])
async def test_a_stop_hands_back_every_steer_without_a_receipt(handed_off: bool):
    """A peer's steer is marked delivered when it is sent, and the caller queues a marked
    one only when the client names it as unsent."""
    async with _Tasks() as spawned:
        client = _client()
        wire = _Wire(client)
        turn = await _start(client, spawned)
        first = await _steer(client, wire, "first <b>")
        second = await _steer(client, wire, "second <b>")
        if handed_off:
            wire.answer(PROMPT_ID)
            await _read_all(wire)
        client._cancelled = True
        # The adapter answers the queued prompts first, then the one that runs.
        for rid in [second, first] if handed_off else [first, second, PROMPT_ID]:
            wire.answer(rid, "cancelled")
        await turn.done()

        assert turn.consumed() == []
        assert turn.events[-1].stop_reason == "cancelled"
        assert client.held_steers_unsent == {"first <b>", "second <b>"}
        assert client.held_steers_possibly_delivered == frozenset()
