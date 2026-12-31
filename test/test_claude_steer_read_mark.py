"""A steer Claude has read is reported consumed while its turn still runs.

``ClaudeSteerRuns`` holds the proof that a model cycle runs on a steer: its ``injected``
answer, a cycle result, then the session's own output. Both clients report the steer at
that output, ahead of it, and once over the whole turn whatever ends the turn. Each case
runs on ``AcpClient`` and on the shared session handle, over a real stdout stream.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
from dashboard_approval_helpers import _make_slot, _make_state, _patch_stats
from test_acp_client_agent_started_turns import _steering_client, _steering_ids
from test_codex_steering_request import _runtime_with_fake_process, _until_routed

from kiro_crew.acp import (
    failure_text_hold,
    raw_sdk_tasks,
    session_handle_dispatch,
    workflow_steer,
)
from kiro_crew.acp.claude_shared_session import ClaudeSharedSession
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.steering_wire import INVALID_TEXT_ID, ClaudeSteerRuns, claude_steer_runs
from kiro_crew.acp.transport_errors import AcpError
from kiro_crew.acp.types import (
    ACP_BACKEND_CLAUDE,
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    EVENT_STEER_CONSUMED,
    EVENT_SUBAGENT_ACTIVITY,
    EVENT_SUBAGENT_LIST,
    EVENT_TEXT_CHUNK,
    EVENT_THINKING_CHUNK,
    EVENT_TOOL_CALL,
    EVENT_TOOL_CALL_UPDATE,
    AcpEvent,
    wrap_user_message,
)
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.chat_delivery import (
    STEER_STATE_REQUEUED,
    STEER_STEERED,
    steer_into_running_turn,
)
from kiro_crew.providers import acp_turns
from kiro_crew.testing.wait import (
    DEFAULT_INTERVAL_SECS,
    async_wait_until,
    await_until,
    default_timeout,
)

SID = "s1"
TEXT = "use the staging config"
READ = wrap_user_message(TEXT)


@pytest.fixture(autouse=True)
def _quick_queue_poll(_floor_monkeypatch) -> None:
    _floor_monkeypatch.setattr(session_handle_dispatch, "QUEUE_POLL_SECS", DEFAULT_INTERVAL_SECS)


def _update(update: dict[str, Any], sid: str = SID) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "method": "session/update",
        "params": {"sessionId": sid, "update": update},
    }


def _text(text: str, message_id: str = "") -> dict[str, Any]:
    update = {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}
    return _update({**update, "messageId": message_id} if message_id else update)


def _thought(text: str) -> dict[str, Any]:
    return _update(
        {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": text}}
    )


def _call(call: str, **extra: Any) -> dict[str, Any]:
    return _update(
        {
            "sessionUpdate": "tool_call",
            "toolCallId": call,
            "title": "Bash",
            "kind": "execute",
            "status": "in_progress",
            "rawInput": {"command": "sleep 5"},
            **extra,
        }
    )


def _call_end(call: str) -> dict[str, Any]:
    return _update({"sessionUpdate": "tool_call_update", "toolCallId": call, "status": "completed"})


def _task(subtype: str, task_id: str = "w1", **fields: Any) -> dict[str, Any]:
    """A ``_claude/sdkMessage`` task frame, which the client's reader takes."""
    return {
        "jsonrpc": "2.0",
        "method": raw_sdk_tasks.METHOD_CLAUDE_SDK_MESSAGE,
        "params": {
            "sessionId": SID,
            "message": {"type": "system", "subtype": subtype, "task_id": task_id, **fields},
        },
    }


def _workflow_starts(run_id: str = "run-1") -> dict[str, Any]:
    return _task(
        "task_started",
        task_type=raw_sdk_tasks.TASK_TYPE_WORKFLOW,
        description="audit",
        run_id=run_id,
    )


WORKFLOW_ENDS = _task("task_notification", status="completed")

#: What claude-agent-acp sends at a model cycle's result.
CYCLE_RESULT = _update(
    {
        "sessionUpdate": "usage_update",
        "used": 10,
        "size": 100,
        "cost": {"amount": 0.01, "currency": "USD"},
    }
)


class _Turn:
    """One running claude turn on either client, its stdout written by the test."""

    def __init__(self) -> None:
        self.events: list[Any] = []
        self.error: BaseException | None = None
        self.client: Any = None
        self.reader: Any = None
        self.proc: Any = None
        self.prompt_id = 0
        self.task: Any = None
        self._answered: set[int] = set()

    def connect(self) -> None:
        """Build the client over its fake process."""
        raise NotImplementedError

    def stream(self, message: str) -> Any:
        raise NotImplementedError

    async def running(self) -> None:
        """Wait until the prompt is out and takes steers."""
        raise NotImplementedError

    async def start(self) -> None:
        self.connect()
        self.task = asyncio.ensure_future(self._read(self.stream("first")))
        await self.running()

    def steering_ids(self) -> list[int]:
        raise NotImplementedError

    async def again(self) -> None:
        """End this turn cleanly and start the next one on the same client."""
        raise NotImplementedError

    async def aclose(self) -> None:
        raise NotImplementedError

    def feed(self, *frames: dict[str, Any]) -> None:
        self.reader.feed_data("".join(json.dumps(f) + "\n" for f in frames).encode())

    def end(self, reason: str = "end_turn") -> None:
        self.feed({"jsonrpc": "2.0", "id": self.prompt_id, "result": {"stopReason": reason}})

    async def _read(self, stream: Any) -> None:
        try:
            async for event in stream:
                self.events.append(event)
        except Exception as exc:
            self.error = exc

    async def sent(self, text: str) -> tuple[asyncio.Future[bool], dict[str, Any]]:
        """A steer written to the adapter, with the ``injected`` answer to feed."""
        steer = asyncio.ensure_future(self.client.steer(text))

        def written() -> list[int]:
            return [i for i in self.steering_ids() if i not in self._answered]

        [steer_id] = await async_wait_until(written)
        self._answered.add(steer_id)
        return steer, {"jsonrpc": "2.0", "id": steer_id, "result": {"outcome": "injected"}}

    async def steer(self, text: str = TEXT) -> None:
        steer, answer = await self.sent(text)
        self.feed(answer)
        assert await await_until(steer, what="the steer") is True

    async def seen(self, kind: str, count: int = 1) -> None:
        await async_wait_until(
            lambda: self.kinds().count(kind) >= count, describe=lambda: self.kinds()
        )

    async def ended(self) -> None:
        await await_until(self.task, what="the turn")

    def kinds(self) -> list[str]:
        return [e.kind for e in self.events]

    def consumed(self) -> list[str]:
        return [e.text for e in self.events if e.kind == EVENT_STEER_CONSUMED]


class _ClientTurn(_Turn):
    def connect(self) -> None:
        self.client, self.reader, self._sent = _steering_client()
        self.proc = self.client._process
        self.prompt_id = 8

    def stream(self, message: str) -> Any:
        return self.client.stream_events(message, timeout=default_timeout())

    async def running(self) -> None:
        await async_wait_until(lambda: self.client._steering_turn_req == 8)

    async def again(self) -> None:
        self.end()
        await self.ended()
        self.prompt_id = 50
        self.client._send_prompt = AsyncMock(return_value=self.prompt_id)
        self.task = asyncio.ensure_future(
            self._read(self.client.stream_events("second", timeout=default_timeout()))
        )
        await async_wait_until(lambda: self.client._steering_turn_req == self.prompt_id)

    def steering_ids(self) -> list[int]:
        return _steering_ids(self._sent)

    async def aclose(self) -> None:
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)
        await async_wait_until(lambda: self.client._stdout_claims == 0)
        await self.client._stop_idle_reader()


class _SharedTurn(_Turn):
    _loop: Any = None

    def connect(self) -> None:
        rt, self.reader, self.proc = _runtime_with_fake_process()
        rt._acp_backend = ACP_BACKEND_CLAUDE
        rt._initialize_result = {"_meta": {"steering": {"supported": True}}}
        state = ClaudeSharedSession(
            work_dir="/tmp", model="", agent=None, session_key="", channel_id=""
        )
        state._session_id, state._agent_version = SID, "0.115.0"
        rt._session_harness_states[SID] = state
        queue: asyncio.Queue = asyncio.Queue()
        rt._session_queues[SID] = queue
        self.rt = rt
        self.client = AcpSessionHandle(SID, queue, rt)
        self._loop = asyncio.ensure_future(rt._reader_loop())

    def stream(self, message: str) -> Any:
        return self.client.prompt(message, timeout=default_timeout())

    async def running(self) -> None:
        await _until_routed(self.rt)
        (self.prompt_id,) = self.rt._routed_requests

    async def again(self) -> None:
        self.end()
        await self.ended()
        self.task = asyncio.ensure_future(
            self._read(self.client.prompt("second", timeout=default_timeout()))
        )
        await _until_routed(self.rt)
        (self.prompt_id,) = self.rt._routed_requests

    def steering_ids(self) -> list[int]:
        return list(self.rt._pending_requests)

    async def aclose(self) -> None:
        for task in (self.task, self._loop):
            task.cancel()
        await asyncio.gather(self.task, self._loop, return_exceptions=True)


@pytest_asyncio.fixture(params=[_ClientTurn, _SharedTurn], ids=["client", "shared"])
async def turn(request):
    running = request.param()
    await running.start()
    try:
        yield running
    finally:
        await running.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("output", [_call("t1"), _text("On it."), _thought("Staging.")])
async def test_a_read_steer_is_reported_ahead_of_the_output_that_proves_it(turn, output) -> None:
    await turn.steer()
    turn.feed(CYCLE_RESULT, output)
    await async_wait_until(
        lambda: {EVENT_TOOL_CALL, EVENT_TEXT_CHUNK, EVENT_THINKING_CHUNK} & set(turn.kinds())
    )

    assert not turn.task.done()
    assert turn.consumed() == [READ]
    assert turn.kinds()[0] == EVENT_STEER_CONSUMED


@pytest.mark.asyncio
async def test_a_steer_that_ran_before_it_was_accepted_is_still_reported_first(turn) -> None:
    """The answer and the frames that prove it are read in one burst, so the task that
    accepts the steer has not run when the output is handled. The tool then runs on
    with no frame behind it."""
    steer, answer = await turn.sent(TEXT)
    turn.feed(answer, CYCLE_RESULT, _call("t1"))
    await turn.seen(EVENT_TOOL_CALL)

    assert await await_until(steer, what="the steer") is True
    assert not turn.task.done()
    assert turn.consumed() == [READ]
    assert turn.kinds().index(EVENT_STEER_CONSUMED) < turn.kinds().index(EVENT_TOOL_CALL)


@pytest_asyncio.fixture
async def client_turn():
    """The per-chat client alone: a shared session holds no steer, it refuses one."""
    running = _ClientTurn()
    await running.start()
    try:
        yield running
    finally:
        await running.aclose()


@pytest.mark.asyncio
async def test_the_next_held_steer_waits_for_the_call_that_proves_the_first_read(
    client_turn,
) -> None:
    """The report gives the sender of held steers the event loop, so the call it is
    reported for is already open there."""
    turn = client_turn
    turn.feed(_call("t1"))
    await turn.seen(EVENT_TOOL_CALL)
    assert await turn.client.steer("first") is True
    assert await turn.client.steer("second") is True
    assert turn.steering_ids() == []

    turn.feed(_call_end("t1"))
    [first_id] = await async_wait_until(turn.steering_ids)
    injected = {"jsonrpc": "2.0", "id": first_id, "result": {"outcome": "injected"}}
    turn.feed(injected, CYCLE_RESULT, _call("t2"))
    await turn.seen(EVENT_TOOL_CALL, 2)
    await await_until(turn.client._held_steer_task, what="the sender, stopped by the open call")
    assert turn.steering_ids() == [first_id]
    assert turn.consumed() == [wrap_user_message("first")]
    kinds = turn.kinds()
    assert kinds.index(EVENT_STEER_CONSUMED) == len(kinds) - 2  # then the call it is ahead of
    assert kinds[-1] == EVENT_TOOL_CALL

    turn.feed(_call_end("t2"))
    await async_wait_until(lambda: len(turn.steering_ids()) == 2)


@pytest.mark.asyncio
async def test_a_steer_sent_on_the_report_finds_the_call_behind_it_open(turn) -> None:
    """A consumer acts between the report and the call's own event. The per-chat client
    holds its steer for the open call; the shared session refuses it, to be queued."""
    await turn.steer()
    answers: list[bool] = []

    class _Events(list):
        def append(self, event: Any) -> None:
            super().append(event)
            if event.kind == EVENT_STEER_CONSUMED:
                nudge = turn.client.steer("and the tests")
                with pytest.raises(StopIteration) as done:
                    nudge.send(None)  # settled without a write, so without waiting
                answers.append(done.value.value)

    turn.events = _Events()
    written = turn.steering_ids()
    turn.feed(CYCLE_RESULT, _call("t1"))
    await turn.seen(EVENT_TOOL_CALL)

    assert turn.error is None
    assert answers == [isinstance(turn, _ClientTurn)]
    assert turn.steering_ids() == written
    assert turn.kinds() == [EVENT_STEER_CONSUMED, EVENT_TOOL_CALL]


@pytest.mark.asyncio
async def test_a_steer_accepted_late_is_kept_and_reported_on_a_later_look() -> None:
    runs = ClaudeSteerRuns()
    accepted: list[str] = []
    runs.landed(READ)
    runs.observe(CYCLE_RESULT["params"], SID)
    runs.observe(_text("On it.")["params"], SID)
    assert await runs.read(accepted) == []

    accepted.append(READ)
    assert await runs.read(accepted) == [READ]
    assert accepted == []
    accepted.append(READ)  # the same words again, not run yet
    assert await runs.read(accepted) == []
    assert accepted == [READ]


@pytest.mark.asyncio
async def test_identical_texts_are_each_reported_for_their_own_run(turn) -> None:
    await turn.steer()
    turn.feed(CYCLE_RESULT, _text("one"))
    await turn.seen(EVENT_TEXT_CHUNK)
    assert turn.consumed() == [READ]

    await turn.steer()
    turn.feed(_text("still one"))
    await turn.seen(EVENT_TEXT_CHUNK, 2)
    assert turn.consumed() == [READ]

    turn.feed(CYCLE_RESULT, _text("two"))
    await turn.seen(EVENT_TEXT_CHUNK, 3)
    assert turn.consumed() == [READ, READ]
    turn.end()
    await turn.ended()
    assert turn.consumed() == [READ, READ]


def _stop(turn: _Turn) -> None:
    turn.client._cancelled = True  # what cancel() sets
    turn.end("cancelled")


def _error(turn: _Turn) -> None:
    turn.feed(
        {"jsonrpc": "2.0", "id": turn.prompt_id, "error": {"code": -32000, "message": "broke"}}
    )


def _death(turn: _Turn) -> None:
    turn.proc.returncode = 1
    turn.reader.feed_eof()


ENDINGS = {
    "clean": lambda turn: turn.end(),
    "stop": _stop,
    "refusal": lambda turn: turn.end("refusal"),
    "max_tokens": lambda turn: turn.end("max_tokens"),
    "error": _error,
    "death": _death,
}


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ENDINGS)
async def test_a_read_steer_is_reported_once_whatever_ends_the_turn(turn, ending) -> None:
    await turn.steer()
    turn.feed(CYCLE_RESULT, _text("On it."))
    await turn.seen(EVENT_TEXT_CHUNK)
    ENDINGS[ending](turn)
    await turn.ended()

    assert turn.consumed() == [READ]
    assert (turn.error is not None) is (ending in ("error", "death"))


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ENDINGS)
async def test_a_steer_no_cycle_ran_is_reported_only_by_a_clean_end(turn, ending) -> None:
    """Beside a steer that was read, so each ending tells the two apart."""
    await turn.steer()
    turn.feed(CYCLE_RESULT, _text("On it."))
    await turn.seen(EVENT_TEXT_CHUNK)
    await turn.steer("and the tests")
    turn.feed(_text("Still on it."))  # the interrupted cycle's own output
    await turn.seen(EVENT_TEXT_CHUNK, 2)
    assert turn.consumed() == [READ]
    ENDINGS[ending](turn)
    await turn.ended()

    unread = [wrap_user_message("and the tests")] if ending == "clean" else []
    assert turn.consumed() == [READ, *unread]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "child",
    [
        _update(_text("child")["params"]["update"], sid="s-other"),
        _call("c1", _meta={"claudeCode": {"parentToolUseId": "toolu_agent"}}),
    ],
    ids=["other-session", "agent-stamped"],
)
async def test_a_childs_output_does_not_report_the_steer(turn, child) -> None:
    await turn.steer()
    turn.feed(CYCLE_RESULT, child, _update({"sessionUpdate": "plan", "entries": []}))
    turn.end("max_tokens")
    await turn.ended()
    assert turn.consumed() == []


@pytest.mark.asyncio
async def test_a_workflow_agents_call_does_not_report_the_steer(turn) -> None:
    """The call carries no mark of its agent, so in a turn in which a Workflow ran only
    text or a thought is Claude's own, also once the Workflow ended."""
    turn.feed(_workflow_starts())
    await turn.steer()
    turn.feed(CYCLE_RESULT, _call("agent-call"))
    await turn.seen(EVENT_TOOL_CALL)
    assert turn.consumed() == []

    turn.feed(_call_end("agent-call"), _text("On it."))
    await turn.seen(EVENT_TEXT_CHUNK)
    assert turn.consumed() == [READ]

    turn.feed(WORKFLOW_ENDS)
    await turn.steer("and the tests")
    turn.feed(CYCLE_RESULT, _call("some-call"))
    await turn.seen(EVENT_TOOL_CALL, 2)
    assert turn.consumed() == [READ]

    turn.feed(_call_end("some-call"), _thought("The tests."))
    await turn.seen(EVENT_THINKING_CHUNK)
    assert turn.consumed() == [READ, wrap_user_message("and the tests")]


@pytest.mark.asyncio
async def test_a_workflows_end_read_with_its_agents_call_does_not_report_the_steer(turn) -> None:
    """The shared reader applies the Workflow's end when it reads it, before the turn
    handles the agent's call queued ahead of it. A Stop then queues the steer."""
    turn.feed(_workflow_starts())
    await turn.steer()
    turn.feed(CYCLE_RESULT, _call("agent-call"), WORKFLOW_ENDS)
    await turn.seen(EVENT_TOOL_CALL)
    await async_wait_until(lambda: turn.client._raw_sdk.tasks["w1"].ended)
    _stop(turn)
    await turn.ended()
    assert turn.consumed() == []


#: What can become of a Workflow's record in the turn it ran in, after its end.
RECORD_FATES = {
    "kept": [],
    "resumed": [
        _workflow_starts("run-2"),
        _task("task_notification", run_id="run-2", status="completed"),
    ],
    "evicted": [
        _task("task_started", f"b{n}", task_type=raw_sdk_tasks.TASK_TYPE_SHELL)
        for n in range(raw_sdk_tasks.MAX_TRACKED_TASKS)
    ],
    "forgotten": None,
}


@pytest.mark.asyncio
@pytest.mark.parametrize("fate", RECORD_FATES)
async def test_a_workflow_that_ran_in_the_turn_counts_whatever_became_of_its_record(
    turn, fate
) -> None:
    turn.feed(_workflow_starts(), WORKFLOW_ENDS, *(RECORD_FATES[fate] or []))
    await turn.steer()
    if RECORD_FATES[fate] is None:
        raw_sdk_tasks.forget_tasks(turn.client)
    assert ("w1" in turn.client._raw_sdk.tasks) is (fate in ("kept", "resumed"))
    turn.feed(CYCLE_RESULT, _call("agent-call"))
    await turn.seen(EVENT_TOOL_CALL)
    assert turn.consumed() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("then", ["ended", "running", "resumed"])
async def test_only_a_workflow_of_this_turn_weakens_a_tool_call(turn, then) -> None:
    """One that ended before the turn leaves a tool call its proof; one still running at
    its start, or resumed in it, does not, though it ends before the call is read."""
    turn.feed(_workflow_starts(), *([] if then == "running" else [WORKFLOW_ENDS]))
    await turn.again()
    if then == "running":
        turn.feed(WORKFLOW_ENDS)
    elif then == "resumed":
        turn.feed(*RECORD_FATES["resumed"])
    await turn.steer()
    assert turn.client._raw_sdk.tasks["w1"].ended
    turn.feed(CYCLE_RESULT, _call("a-call"))
    await turn.seen(EVENT_TOOL_CALL)
    assert turn.consumed() == ([READ] if then == "ended" else [])


@pytest.mark.asyncio
async def test_read_steers_free_their_place_in_the_turns_bound(turn, monkeypatch) -> None:
    """A long turn takes a new steer however many it has already read."""
    from kiro_crew.acp import client, session_handle

    monkeypatch.setattr(client, "MAX_STEERING_ANSWERS", 1)
    monkeypatch.setattr(session_handle, "MAX_STEERING_ANSWERS", 1)
    for count in range(1, 4):
        await turn.steer(f"step {count}")
        turn.feed(CYCLE_RESULT, _text("ok"))
        await turn.seen(EVENT_TEXT_CHUNK, count)
    assert len(turn.consumed()) == 3


#: What a prompt whose model request failed is answered with, after the failure's text.
FAILURES = {
    "auth": {"code": -32000, "message": "Authentication required"},
    "auth-kind": {
        "code": -32603,
        "message": "Internal error: API Error: 403",
        "data": {"errorKind": "authentication_failed"},
    },
    "login": {"code": -32000, "message": "Authentication required"},
    "usage-limit": {
        "code": -32603,
        "message": "Internal error: You've hit your limit",
        "data": {"errorKind": "rate_limit"},
    },
    "overload": {
        "code": -32603,
        "message": "Internal error: API Error: 529 Overloaded",
        "data": {"errorKind": "overloaded"},
    },
    "api-error": {"code": -32603, "message": "Internal error: API Error: 500"},
}


def _failed_request(turn: _Turn, failure: str, *between: dict[str, Any]) -> list[dict[str, Any]]:
    text = "Not logged in \u00b7 Please run /login" if failure == "login" else "API Error: failed"
    error = {"jsonrpc": "2.0", "id": turn.prompt_id, "error": FAILURES[failure]}
    return [_text(text, "m-failed"), *between, error]


#: Frames that can come between a failed request's text and its error.
BETWEEN = {
    "nothing": [],
    "usage": [CYCLE_RESULT],
    "notice": [_update({"sessionUpdate": "notice", "severity": "info", "title": "A notice"})],
}


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", FAILURES)
async def test_a_failed_requests_text_does_not_report_the_steer(turn, failure) -> None:
    """Claude never acted on it, so no receipt is out when the turn fails."""
    await turn.steer()
    turn.feed(CYCLE_RESULT, *_failed_request(turn, failure))
    await turn.ended()
    assert turn.error is not None
    assert turn.consumed() == []


@pytest.mark.asyncio
async def test_a_receipt_held_when_the_turn_is_cancelled_counts_as_a_waiting_message(
    turn,
) -> None:
    """Only the first text of Claude's reply was read: the caller queues the steer, and a
    turn that a Workflow's agents start next has to end for it."""
    await turn.steer()
    turn.feed(CYCLE_RESULT, _text("On it.", "m1"))
    await async_wait_until(lambda: claude_steer_runs(turn.client).proof_text_id)
    steer = workflow_steer._state(turn.client)
    assert steer is not None and steer.asked_at is None
    turn.task.cancel()
    await asyncio.gather(turn.task, return_exceptions=True)
    assert turn.consumed() == []
    assert steer.asked_at is not None


@pytest.mark.asyncio
async def test_a_receipt_held_when_a_shared_stream_is_closed_counts_at_once() -> None:
    """The consumer stops reading at an event that left the receipt held: the mark is
    there when the close returns, before the turn's end is noted."""
    running = _SharedTurn()
    running.connect()
    stream = running.client.prompt("first", timeout=default_timeout())
    first = asyncio.ensure_future(anext(stream))
    try:
        await running.running()
        await running.steer()
        child = _call("c1", _meta={"claudeCode": {"parentToolUseId": "toolu_agent"}})
        running.feed(CYCLE_RESULT, _text("On it.", "m1"), child)
        event = await await_until(first, what="the first event")
        while event.kind != EVENT_TEXT_CHUNK:
            event = await await_until(asyncio.ensure_future(anext(stream)), what="the text")
        steer = workflow_steer._state(running.client)
        assert steer is not None and steer.asked_at is None
        await stream.aclose()
        assert steer.asked_at is not None
    finally:
        first.cancel()
        running._loop.cancel()
        await asyncio.gather(first, running._loop, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("message_id", ["m" * 257, 7], ids=["too-long", "no-string"])
async def test_a_text_with_an_invalid_id_keeps_its_receipt_held_and_the_id_out(
    turn, message_id
) -> None:
    await turn.steer()
    text = _update(
        {
            "sessionUpdate": "agent_message_chunk",
            "content": {"type": "text", "text": "API Error: failed"},
            "messageId": message_id,
        }
    )
    turn.feed(CYCLE_RESULT, text)
    await async_wait_until(lambda: claude_steer_runs(turn.client).proof_text_id)
    assert claude_steer_runs(turn.client).proof_text_id == INVALID_TEXT_ID
    assert turn.consumed() == []
    turn.feed({"jsonrpc": "2.0", "id": turn.prompt_id, "error": FAILURES["overload"]})
    await turn.ended()
    assert turn.error is not None and turn.consumed() == []


def test_a_turns_end_forgets_the_id_of_the_text_that_proved_a_steer() -> None:
    runs = ClaudeSteerRuns()
    runs.landed(READ)
    for frame in (CYCLE_RESULT, _text("On it.", "m1")):
        runs.observe(frame["params"], SID)
    assert runs.proof_text_id == "m1"
    runs.reset()
    assert runs.proof_text_id == ""


@pytest.mark.asyncio
async def test_a_failed_requests_text_reports_none_of_the_steers_it_carried(turn) -> None:
    await turn.steer()
    await turn.steer("and the tests")
    turn.feed(CYCLE_RESULT, *_failed_request(turn, "overload"))
    await turn.ended()
    assert turn.error is not None
    assert turn.consumed() == []
    # The caller queues them, so a turn that only a Workflow's agents work in ends for them.
    assert turn.client._raw_sdk.agent_calls.steer.asked_at is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("between", BETWEEN)
async def test_what_comes_ahead_of_the_error_does_not_make_the_text_a_reply(turn, between) -> None:
    await turn.steer()
    turn.feed(CYCLE_RESULT, *_failed_request(turn, "overload", *BETWEEN[between]))
    await turn.ended()
    assert turn.error is not None
    assert turn.consumed() == []
    texts = [e.text for e in turn.events if e.kind == EVENT_TEXT_CHUNK]
    assert texts.count("API Error: failed") == 1  # still said, as before the steer


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "other",
    [
        AcpEvent(kind=EVENT_SUBAGENT_ACTIVITY, sub_session_id="child", text="working"),
        AcpEvent(kind=EVENT_SUBAGENT_LIST, subagents=[]),
        AcpEvent(kind=EVENT_TEXT_CHUNK, runtime_global=True, text="a co-tenant's"),
    ],
    ids=["child", "roster", "co-tenant"],
)
async def test_another_sessions_event_leaves_the_receipt_held(other) -> None:
    receipt = AcpEvent(kind=EVENT_STEER_CONSUMED, text=READ, message_id="m1")
    text = AcpEvent(kind=EVENT_TEXT_CHUNK, text="API Error: failed", message_id="m1")

    async def turn_events(error: bool) -> Any:
        for event in (receipt, text, other):
            yield event
        if error:
            raise AcpError("overloaded")

    failed: list[AcpEvent] = []
    with pytest.raises(AcpError):
        async for event in failure_text_hold.hold_read_receipts(
            turn_events(True), SimpleNamespace()
        ):
            failed.append(event)
    assert failed == [other, text]
    whole = failure_text_hold.hold_read_receipts(turn_events(False), SimpleNamespace())
    assert [e async for e in whole] == [other, receipt, text]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("released", "ending"),
    [(None, "cancelled"), (None, "closed"), (1, "closed"), (2, "closed")],
    ids=["held-cancelled", "held-closed", "one-passed-on", "all-passed-on"],
)
async def test_a_receipt_not_passed_on_at_a_cancel_counts_as_a_waiting_message(
    released: int | None, ending: str
) -> None:
    """The caller queues its steer, so an agent-started turn has to end for it. *released*
    receipts go out on Claude's next output before the reader stops."""
    steer = workflow_steer.WorkflowSteer()
    raw_sdk = SimpleNamespace(agent_calls=SimpleNamespace(steer=steer))
    reader = SimpleNamespace(backend=ACP_BACKEND_CLAUDE, _raw_sdk=raw_sdk)
    receipts = [AcpEvent(kind=EVENT_STEER_CONSUMED, text=t, message_id="m1") for t in "ab"]
    other = AcpEvent(kind=EVENT_SUBAGENT_LIST, subagents=[])
    idle = asyncio.Event()

    async def turn_events() -> Any:
        for event in receipts:
            yield event
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="On it", message_id="m1")
        yield other
        if released is None:
            await idle.wait()
        yield AcpEvent(kind=EVENT_THINKING_CHUNK, text="next")

    held = failure_text_hold.hold_read_receipts(turn_events(), reader)
    assert await anext(held) is other
    for receipt in receipts[: released or 0]:
        assert await anext(held) is receipt
    assert steer.asked_at is None
    if ending == "cancelled":
        reading = asyncio.ensure_future(anext(held))
        await asyncio.sleep(0)
        reading.cancel()
        with pytest.raises(asyncio.CancelledError):
            await reading
    await held.aclose()
    assert (steer.asked_at is not None) is (released != 2)


#: What a Workflow's agent can send between a failed request's text and its error.
AGENT_BETWEEN = {
    "call": [_call("agent-call")],
    "call-and-end": [_call("agent-call"), _call_end("agent-call")],
    "workflow-ended": [_call("agent-call"), WORKFLOW_ENDS],
}


@pytest.mark.asyncio
@pytest.mark.parametrize("between", AGENT_BETWEEN)
async def test_a_workflow_agents_call_does_not_make_a_failed_requests_text_a_reply(
    turn, between
) -> None:
    turn.feed(_workflow_starts())
    await turn.steer()
    turn.feed(CYCLE_RESULT, *_failed_request(turn, "overload", *AGENT_BETWEEN[between]))
    await turn.ended()
    assert turn.error is not None
    assert turn.consumed() == []
    texts = [e.text for e in turn.events if e.kind == EVENT_TEXT_CHUNK]
    assert texts.count("API Error: failed") == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("then", [_text(" Staging.", "m1"), _thought("Next.")])
async def test_claudes_next_output_behind_an_agents_call_reports_the_steer(turn, then) -> None:
    """The agent's call shows at once, and so does the reply's first text."""
    turn.feed(_workflow_starts())
    await turn.steer()
    turn.feed(CYCLE_RESULT, _text("On it.", "m1"), _call("agent-call"))
    await turn.seen(EVENT_TOOL_CALL)
    assert turn.consumed() == []
    assert [e.text for e in turn.events if e.kind == EVENT_TEXT_CHUNK] == ["On it."]
    turn.feed(then)
    await turn.seen(EVENT_STEER_CONSUMED)
    assert turn.consumed() == [READ]
    assert not turn.task.done()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind", [EVENT_PERMISSION_REQUEST, EVENT_TOOL_CALL, EVENT_TOOL_CALL_UPDATE]
)
@pytest.mark.parametrize("whose", ["claude", "sub-agent", "workflow-agent"])
async def test_only_a_call_of_claudes_own_releases_the_receipt(kind, whose) -> None:
    reader = SimpleNamespace()
    runs = claude_steer_runs(reader)
    runs.start_turn(raw_sdk_tasks.TurnWorkflows(ran=whose == "workflow-agent"))
    stamp = {"_meta": {"claudeCode": {"parentToolUseId": "toolu_agent"}}}
    call = _call("t1", **(stamp if whose == "sub-agent" else {}))
    receipt = AcpEvent(kind=EVENT_STEER_CONSUMED, text=READ, message_id="m1")
    text = AcpEvent(kind=EVENT_TEXT_CHUNK, text="API Error: failed", message_id="m1")
    other = AcpEvent(kind=kind)

    async def turn_events() -> Any:
        yield receipt
        yield text
        if kind == EVENT_TOOL_CALL:
            runs.observe(call["params"], SID)
        yield other
        raise AcpError("overloaded")

    out: list[AcpEvent] = []
    with pytest.raises(AcpError):
        async for event in failure_text_hold.hold_read_receipts(turn_events(), reader):
            out.append(event)
    released = whose == "claude" and kind == EVENT_TOOL_CALL
    assert out == ([receipt, text, other] if released else [text, other])


COMPACTION_NOTICES = [
    "Compacting...",
    "\n\nCompacting completed.",
    "\n\nCompacting failed: too long.",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("notice", COMPACTION_NOTICES)
async def test_a_compaction_notice_does_not_report_the_steer(turn, notice) -> None:
    """The adapter wrote it, not Claude: a Stop then queues the steer."""
    await turn.steer()
    turn.feed(CYCLE_RESULT, _text(notice))
    await turn.seen(EVENT_TEXT_CHUNK)
    _stop(turn)
    await turn.ended()
    assert turn.consumed() == []


@pytest.mark.asyncio
async def test_claudes_output_after_a_compaction_reports_the_steer(turn) -> None:
    await turn.steer()
    turn.feed(CYCLE_RESULT, _text("Compacting..."), _thought("Staging."))
    await turn.seen(EVENT_THINKING_CHUNK)
    assert turn.consumed() == [READ]
    assert turn.kinds()[-2:] == [EVENT_STEER_CONSUMED, EVENT_THINKING_CHUNK]


@pytest.mark.asyncio
@pytest.mark.parametrize("notice", COMPACTION_NOTICES)
async def test_a_compaction_notice_does_not_make_a_failed_requests_text_a_reply(
    turn, notice
) -> None:
    await turn.steer()
    turn.feed(CYCLE_RESULT, *_failed_request(turn, "overload", _text(notice)))
    await turn.ended()
    assert turn.error is not None
    assert turn.consumed() == []
    texts = [e.text for e in turn.events if e.kind == EVENT_TEXT_CHUNK]
    assert texts[:2] == ["API Error: failed", notice]


@pytest.mark.asyncio
async def test_a_sub_agents_call_does_not_make_a_failed_requests_text_a_reply(turn) -> None:
    await turn.steer()
    call = _call("c1", _meta={"claudeCode": {"parentToolUseId": "toolu_agent"}})
    turn.feed(CYCLE_RESULT, *_failed_request(turn, "overload", call, _call_end("c1")))
    await turn.ended()
    assert turn.error is not None
    assert turn.consumed() == []
    texts = [e.text for e in turn.events if e.kind == EVENT_TEXT_CHUNK]
    assert texts.count("API Error: failed") == 1


@pytest.mark.asyncio
async def test_a_failed_request_after_a_reply_keeps_the_steer_reported(turn) -> None:
    await turn.steer()
    turn.feed(CYCLE_RESULT, _text("On it.", "m1"), _call("t1"))
    await turn.seen(EVENT_TOOL_CALL)
    turn.feed(_call_end("t1"), *_failed_request(turn, "overload"))
    await turn.ended()
    assert turn.error is not None
    assert turn.consumed() == [READ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "then",
    [_text(" Staging.", "m1"), _thought("Next."), _call("t1"), None],
    ids=["text", "thought", "tool", "end"],
)
async def test_a_genuine_first_chunk_goes_out_behind_the_report(turn, then) -> None:
    await turn.steer()
    turn.feed(CYCLE_RESULT, _text("On it.", "m1"))
    if then is None:
        turn.end("max_tokens")
        await turn.ended()
    else:
        turn.feed(then)
        await async_wait_until(lambda: len(turn.events) >= 3, describe=lambda: turn.kinds())
        assert not turn.task.done()
    assert turn.consumed() == [READ]
    assert turn.kinds()[:2] == [EVENT_STEER_CONSUMED, EVENT_TEXT_CHUNK]
    assert turn.events[1].text == "On it."


@pytest.mark.asyncio
async def test_a_late_answer_to_a_refused_steer_does_not_prove_its_resend(
    turn, monkeypatch
) -> None:
    """The first copy's caller was told no and queued it; the resend waits for its own."""
    from kiro_crew.acp import client, session_handle

    for module in (client, session_handle):
        monkeypatch.setattr(module, "STEERING_ANSWER_WAIT_SECS", 0.0)
    first, late = await turn.sent(TEXT)
    assert await await_until(first, what="the timed-out steer") is False
    for module in (client, session_handle):
        monkeypatch.setattr(module, "STEERING_ANSWER_WAIT_SECS", default_timeout())
    resend, answer = await turn.sent(TEXT)
    turn.feed(late, CYCLE_RESULT, answer, _text("The first copy."))
    assert await await_until(resend, what="the resend") is True
    await turn.seen(EVENT_TEXT_CHUNK)
    assert turn.consumed() == []

    turn.feed(CYCLE_RESULT, _text("The resend."))
    await turn.seen(EVENT_TEXT_CHUNK, 2)
    assert turn.consumed() == [READ]


@pytest_asyncio.fixture(params=[_ClientTurn, _SharedTurn], ids=["client", "shared"])
async def chat(request, tmp_path):
    """A dashboard slot whose turn runs over a real client, and that turn's wire."""
    state, session = _make_state(tmp_path)
    slot = _make_slot()
    wire = request.param()
    wire.connect()

    async def stream(message: str, *_a: Any, **_k: Any) -> Any:
        async for event in wire.stream(message):
            wire.events.append(event)
            yield acp_turns._to_llm_event(event)

    session._client = session.client = wire.client
    session.last_prompt_stats = None
    session.context_usage_pct = MagicMock(return_value=0.0)
    session.agent_turn_pending = MagicMock(return_value=False)
    session.stream = MagicMock(side_effect=stream)
    session.cancel = AsyncMock()
    state._slots[slot.key] = slot
    state.sessions.get_provider = MagicMock(return_value=session)
    with _patch_stats():
        wire.task = slot.task = asyncio.ensure_future(chat_runner._run_chat(state, slot, "go"))
        await wire.running()
        try:
            yield SimpleNamespace(state=state, slot=slot, wire=wire)
        finally:
            await wire.aclose()


def _steer_row(slot: Any) -> dict[str, Any]:
    [row] = [m for m in slot.messages if (m.get("meta") or {}).get("steerState")]
    return row


async def _steer_from_composer(chat: Any) -> None:
    send = asyncio.ensure_future(
        steer_into_running_turn(chat.state, chat.slot, TEXT, user_origin=True)
    )
    [steer_id] = await async_wait_until(chat.wire.steering_ids)
    chat.wire.feed({"jsonrpc": "2.0", "id": steer_id, "result": {"outcome": "injected"}})
    assert await await_until(send, what="the send") == STEER_STEERED


@pytest.mark.asyncio
async def test_the_message_reads_consumed_while_the_turn_runs_a_later_tool(chat) -> None:
    chat.wire.feed(_text("Before."))
    await chat.wire.seen(EVENT_TEXT_CHUNK)
    await _steer_from_composer(chat)
    assert _steer_row(chat.slot)["meta"]["steerState"] == "written"

    chat.wire.feed(CYCLE_RESULT, _text("After."), _call("t1"), _call_end("t1"), _call("t2"))
    await async_wait_until(
        lambda: any((m.get("meta") or {}).get("tool_call_id") == "t2" for m in chat.slot.messages)
    )
    assert not chat.wire.task.done()
    assert _steer_row(chat.slot)["meta"]["steerState"] == "consumed"
    assert chat.slot._pending_steers == []

    chat.wire.feed(_call_end("t2"))
    chat.wire.end()
    await async_wait_until(lambda: EVENT_COMPLETE in chat.wire.kinds())
    await await_until(chat.wire.task, what="the turn")
    contents = [str(m.get("content")) for m in chat.slot.messages]
    [before], [steer], [after] = (
        [i for i, c in enumerate(contents) if word in c] for word in ("Before.", TEXT, "After.")
    )
    assert before < steer < after


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["refusal", "stop", "error"])
async def test_a_read_message_is_not_queued_again_by_a_bad_ending(chat, ending) -> None:
    """Claude has the message in its conversation, so queueing it would run it twice."""
    await _steer_from_composer(chat)
    chat.wire.feed(CYCLE_RESULT, _text("On it."))
    await chat.wire.seen(EVENT_TEXT_CHUNK)
    ENDINGS[ending](chat.wire)
    await await_until(chat.wire.task, what="the turn")

    assert _steer_row(chat.slot)["meta"]["steerState"] == "consumed"
    assert [q for q in chat.slot._queue if TEXT in str(q.get("content"))] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["auth", "overload"])
async def test_a_message_behind_a_failed_request_is_queued_again(chat, failure) -> None:
    await _steer_from_composer(chat)
    chat.wire.feed(CYCLE_RESULT, *_failed_request(chat.wire, failure))
    await await_until(chat.wire.task, what="the turn")

    assert EVENT_STEER_CONSUMED not in chat.wire.kinds()
    assert _steer_row(chat.slot)["meta"]["steerState"] == STEER_STATE_REQUEUED


@pytest.mark.asyncio
async def test_a_question_asked_after_the_message_was_read_stays_open(chat) -> None:
    """The report retires the cards the message answered, so it must not come later
    than a card the model opens once it has read the message."""
    await _steer_from_composer(chat)
    chat.wire.feed(CYCLE_RESULT, _text("One thing first."))
    await chat.wire.seen(EVENT_TEXT_CHUNK)
    chat.state.clear_question_pending = MagicMock(wraps=chat.state.clear_question_pending)
    chat.wire.end()
    await await_until(chat.wire.task, what="the turn")
    assert [
        c
        for c in chat.state.clear_question_pending.call_args_list
        if c.kwargs == {"blocking": False}
    ] == []


@pytest.mark.asyncio
async def test_a_decision_cards_steered_answer_reads_consumed_and_counts_as_delivered(chat) -> None:
    """A card's answer steered on claude reaches ``consumed``, the one state that settles a card."""
    from kiro_crew.dashboard.decision_cards_delivery import _reached_the_turn

    marks = {"decisionCardId": "c" * 32, "decisionCardOpen": "o1"}
    send = asyncio.ensure_future(
        steer_into_running_turn(chat.state, chat.slot, TEXT, user_origin=True, card_meta=marks)
    )
    [steer_id] = await async_wait_until(chat.wire.steering_ids)
    chat.wire.feed({"jsonrpc": "2.0", "id": steer_id, "result": {"outcome": "injected"}})
    assert await await_until(send, what="the send") == STEER_STEERED
    assert not _reached_the_turn(_steer_row(chat.slot)["meta"])

    chat.wire.feed(CYCLE_RESULT, _text("On it."))
    await chat.wire.seen(EVENT_TEXT_CHUNK)
    await async_wait_until(lambda: _steer_row(chat.slot)["meta"]["steerState"] == "consumed")
    meta = _steer_row(chat.slot)["meta"]
    assert {k: meta.get(k) for k in marks} == marks
    assert _reached_the_turn(meta)
