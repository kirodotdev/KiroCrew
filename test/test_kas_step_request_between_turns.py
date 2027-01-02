"""A KAS workflow step's permission request after its parent's turn ended.

The step keeps running once the parent's turn is over, and its request is routed to
the parent (``_kiro/workflow/node_start``). A parent whose chat watches its queue
(``ACP_BACKENDS_REQUEST_STARTED_TURNS``) has the request opened as an agent-started
turn, where the chat's mode decides it; one nothing watches answers it fail-closed.
Only a permission request opens such a turn, and the turn ends on a quiet poll.
That is with the runtime fabric on, which learns the step; off, the step is not learned
and these inputs take main's path (pinned in ``test_kas_workflow_step_routing.py``).
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import json
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from acp_runtime_helpers import _fast_no_report_ceiling  # noqa: F401
from acp_runtime_helpers import _stub_sel_for_permission_tests  # noqa: F401
from acp_runtime_helpers import (
    _bounded,
    _drain,
    _drain_audits,
    _feed,
    _last_written_frame,
    _make_runtime,
    _start_reader,
    _stop_reader,
)
from test_acp_observe_turn import _info
from test_kas_workflow_step_routing import PARENT, STEP, _node_start, _step_permission

from kiro_crew.acp import session_handle_dispatch
from kiro_crew.acp.kas_wire import KIND_TURN_END, KIND_TURN_START
from kiro_crew.acp.liveness import VERDICT_UNKNOWN, ToolCallState
from kiro_crew.acp.runtime import AcpSessionHandle
from kiro_crew.acp.session_frame_queue import SessionFrameQueue
from kiro_crew.acp.session_handle_agent_turns import (
    AgentTurnQueue,
    frame_queue_for,
    new_session_queue,
)
from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    STOP_REASON_TOOL_STALL,
    AcpEvent,
    JsonRpcMessage,
)
from kiro_crew.dashboard import chat_runner  # noqa: F401  (imports tool_approval's cycle)
from kiro_crew.dashboard.chat_turn import tool_approval
from kiro_crew.hooks import TOOL_ALLOW, ToolHookResult
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, finished

#: A KAS session's requests-only queue is the runtime fabric's own behaviour
#: (``conftest_limits_on``); a test that pins the off answer sets the switch itself.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


def _switch(monkeypatch, switch: str) -> None:
    if switch == "off":
        monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)


def _step_update(update: dict) -> dict:
    return {
        "jsonrpc": "2.0",
        "method": "session/update",
        "params": {"sessionId": STEP, "update": update},
    }


def _step_tool_call() -> dict:
    return _step_update(
        {
            "sessionUpdate": "tool_call",
            "toolCallId": "run_command_1",
            "title": "echo hi",
            "kind": "execute",
            "status": "pending",
            "rawInput": {"command": "echo hi"},
        }
    )


def _step_text() -> dict:
    return _step_update(
        {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "working"}}
    )


def _kas_parent(*, watched: bool):
    rt, reader, proc = _make_runtime()
    rt._acp_backend = ACP_BACKEND_KAS
    queue = new_session_queue(rt, False, frame_queue_for(False, False))
    rt._session_queues[PARENT] = queue
    handle = AcpSessionHandle(PARENT, queue, rt)
    calls: list[str] = []
    if watched:
        assert handle.watch_agent_turns(lambda: calls.append("turn")) is True
    return rt, reader, proc, queue, handle, calls


def test_a_kas_session_gets_a_requests_only_queue_and_kiro_a_plain_one():
    rt, _reader, _proc = _make_runtime()
    rt._acp_backend = ACP_BACKEND_KAS
    queue = new_session_queue(rt, False, frame_queue_for(False, False))
    assert isinstance(queue, AgentTurnQueue) and queue.requests_only
    # Main's parkable frame queue too, so an idle KAS session drops superseded state.
    assert isinstance(queue, SessionFrameQueue)
    rt._acp_backend = ACP_BACKEND_KIRO
    assert type(new_session_queue(rt, False, frame_queue_for(False, False))) is SessionFrameQueue


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.asyncio
async def test_a_step_request_to_a_watched_idle_parent_opens_its_turn():
    rt, reader, proc, queue, handle, calls = _kas_parent(watched=True)
    task = await _start_reader(rt)
    try:
        for frame in (_node_start(), _step_text(), _step_tool_call(), _step_permission(51)):
            _feed(reader, frame)
        await _drain(reader)
        await _drain_audits(rt)
        await asyncio.sleep(0)
        # The step's text between turns is dropped; its tool call and request are
        # queued, and the turn starts at the tool call.
        assert calls == ["turn"] and handle.agent_turn_pending()
        queued = [queue.get_nowait() for _ in range(queue.qsize())]
        assert [m.id for m in queued] == [None, 51]
        assert queued[0] is handle._agent_turn_start
        assert proc.stdin.write.call_count == 0
    finally:
        await _drain_audits(rt)
        await _stop_reader(task)


@pytest.mark.asyncio
async def test_an_unwatched_idle_parent_still_refuses_the_step_request():
    rt, reader, proc, queue, _handle, calls = _kas_parent(watched=False)
    task = await _start_reader(rt)
    try:
        for frame in (_node_start(), _step_permission(52)):
            _feed(reader, frame)
        await _drain(reader)
        await _drain_audits(rt)
        frame = _last_written_frame(proc)
        assert frame["id"] == 52
        assert frame["result"]["outcome"] == {"outcome": "selected", "optionId": "reject_once"}
        assert queue.qsize() == 0 and calls == []
    finally:
        await _drain_audits(rt)
        await _stop_reader(task)


def test_only_a_permission_request_opens_a_turn_on_the_parent_s_own_session():
    async def scenario():
        _rt, _reader, _proc, queue, handle, calls = _kas_parent(watched=True)
        queue.put_nowait(
            JsonRpcMessage.from_dict(
                {
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {
                        "sessionId": PARENT,
                        "update": {
                            "sessionUpdate": "agent_message_chunk",
                            "content": {"type": "text", "text": "background output"},
                        },
                    },
                }
            )
        )
        await asyncio.sleep(0)
        assert calls == [] and not handle.agent_turn_pending()

    asyncio.run(scenario())


@pytest.mark.asyncio
async def test_the_turn_a_request_opened_ends_on_a_quiet_poll(monkeypatch):
    monkeypatch.setattr(
        session_handle_dispatch, "QUEUE_POLL_SECS", 0.05
    )  # flake-ok: a poll interval shortened so the test runs fast; no assertion rides on it
    rt, _reader, _proc, queue, handle, calls = _kas_parent(watched=True)
    _start_engine_turn(queue, 53)
    await asyncio.sleep(0)
    assert calls == ["turn"]
    kinds: list[str] = []

    async def read() -> None:
        async for event in handle.stream_unsolicited(timeout=FALLBACK_TIMEOUT_SECS):
            kinds.append(event.kind)

    await finished(read(), "read()")
    assert EVENT_PERMISSION_REQUEST in kinds and kinds[-1] == EVENT_COMPLETE
    assert not handle.is_turn_active


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.asyncio
async def test_the_step_request_reaches_the_turn_with_its_tool_call(monkeypatch):
    """The turn reads the request after the call it is for, so the consumer judges it."""
    monkeypatch.setattr(
        session_handle_dispatch, "QUEUE_POLL_SECS", 0.05
    )  # flake-ok: a poll interval shortened so the test runs fast; no assertion rides on it
    rt, reader, proc, _queue, handle, _calls = _kas_parent(watched=True)
    handle.child_fidelity_aware = True
    task = await _start_reader(rt)
    try:
        for frame in (_node_start(), _step_tool_call(), _step_permission(54)):
            _feed(reader, frame)
        await _drain(reader)
        await _drain_audits(rt)
        await asyncio.sleep(0)
        events = []

        async def read() -> None:
            async for event in handle.stream_unsolicited(timeout=FALLBACK_TIMEOUT_SECS):
                events.append(event)

        await finished(read(), "read()")
        asks = [e for e in events if e.kind == EVENT_PERMISSION_REQUEST]
        assert len(asks) == 1 and asks[0].sub_session_id == STEP
        assert not asks[0].child_low_fidelity
        assert events[-1].kind == EVENT_COMPLETE
    finally:
        await _drain_audits(rt)
        await _stop_reader(task)


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.asyncio
async def test_a_step_call_that_finished_with_no_request_leaves_nothing_queued():
    """Only a call still waiting keeps its frames between turns: a finished one can
    open no request, so its frames would sit in gateway memory until the next turn."""
    rt, reader, _proc, queue, handle, calls = _kas_parent(watched=True)
    task = await _start_reader(rt)
    done = _step_update(
        {"sessionUpdate": "tool_call_update", "toolCallId": "run_command_1", "status": "completed"}
    )
    waiting = _step_tool_call()
    waiting["params"]["update"]["toolCallId"] = "run_command_2"
    try:
        for frame in (_node_start(), _step_tool_call(), waiting, done):
            _feed(reader, frame)
        await _drain(reader)
        await _drain_audits(rt)
        queued = [queue.get_nowait() for _ in range(queue.qsize())]
        assert [m.params["update"]["toolCallId"] for m in queued] == ["run_command_2"]
        assert calls == [] and not handle.agent_turn_pending()
    finally:
        await _drain_audits(rt)
        await _stop_reader(task)


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.asyncio
async def test_a_call_that_finishes_behind_a_queued_request_keeps_every_frame():
    """A queued request opens a turn that starts at the oldest frame and reads them all,
    so a call finishing then removes nothing: the turn's first frame stays queued."""
    rt, reader, _proc, queue, handle, calls = _kas_parent(watched=True)
    task = await _start_reader(rt)
    done = _step_update(
        {"sessionUpdate": "tool_call_update", "toolCallId": "run_command_1", "status": "completed"}
    )
    try:
        for frame in (_node_start(), _step_tool_call(), _step_permission(55), done):
            _feed(reader, frame)
        await _drain(reader)
        await _drain_audits(rt)
        await asyncio.sleep(0)
        assert calls == ["turn"] and handle.agent_turn_pending()
        queued = [queue.get_nowait() for _ in range(queue.qsize())]
        assert [m.id for m in queued] == [None, 55, None]
        assert queued[0] is handle._agent_turn_start
    finally:
        await _drain_audits(rt)
        await _stop_reader(task)


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.asyncio
@pytest.mark.parametrize("status", [[], {}, [["completed"]]], ids=["list", "object", "nested"])
async def test_a_step_call_whose_status_is_not_a_string_leaves_the_reader_serving(status):
    """The peer's ``status`` is unvalidated: an odd one is kept like any non-terminal
    call, and the request after it still opens the parent's turn."""
    rt, reader, _proc, queue, handle, calls = _kas_parent(watched=True)
    task = await _start_reader(rt)
    odd = _step_update(
        {"sessionUpdate": "tool_call_update", "toolCallId": "run_command_1", "status": status}
    )
    try:
        for frame in (_node_start(), odd, _step_permission(56)):
            _feed(reader, frame)
        await _drain(reader)
        await _drain_audits(rt)
        await asyncio.sleep(0)
        assert not rt._dead
        assert calls == ["turn"] and handle.agent_turn_pending()
        assert [m.id for m in [queue.get_nowait() for _ in range(queue.qsize())]] == [None, 56]
    finally:
        await _drain_audits(rt)
        await _stop_reader(task)


@pytest.mark.asyncio
async def test_a_stalled_turn_s_request_read_in_the_cancel_wait_opens_no_turn_after_it():
    """A tool stall waits for the cancel's answer, and the stalled turn's own permission
    request can arrive inside that wait. The wait puts it back before the turn ends,
    and on KAS nothing looks at the queue again once the turn has ended, so no turn
    opens for it and no card asks about a call that was cancelled: the next prompt's
    drain answers it fail-closed, as main does with a stranded request."""
    rt, _reader, proc, queue, handle, calls = _kas_parent(watched=True)
    request = _step_permission(61)
    request["params"]["sessionId"] = PARENT

    async def cancel(**_how: object) -> None:
        queue.put_nowait(JsonRpcMessage.from_dict(request))
        queue.put_nowait(JsonRpcMessage(id=1, result={"stopReason": "cancelled"}))

    handle.cancel = cancel  # type: ignore[method-assign]
    handle._turn_done.clear()
    handle._inflight_tool = ToolCallState(title="read", dispatch_ts=0.0, is_shell=False)

    ended = [
        ev async for ev in handle._end_stalled_tool(VERDICT_UNKNOWN, "no frame", 1.0, req_id=1)
    ]
    await asyncio.sleep(0)

    assert ended[-1].stop_reason == STOP_REASON_TOOL_STALL
    assert calls == [] and not handle.agent_turn_pending()
    assert [m.id for m in queue._queue] == [61]  # type: ignore[attr-defined]

    async def answered_prompt(*_args, **_kwargs) -> int:
        queue.put_nowait(JsonRpcMessage(id=9, result={"stopReason": "end_turn"}))
        return 9

    rt.send_request = AsyncMock(side_effect=answered_prompt)
    events = []
    turn = handle.prompt("recover", timeout=FALLBACK_TIMEOUT_SECS)
    with contextlib.suppress(StopAsyncIteration, asyncio.TimeoutError):
        events.append(await _bounded(turn.__anext__(), what="the next prompt's first event"))
    await turn.aclose()
    await _drain_audits(rt)

    assert EVENT_PERMISSION_REQUEST not in {e.kind for e in events}
    written = [json.loads(c.args[0].decode()) for c in proc.stdin.write.call_args_list]
    assert [(f["id"], f["result"]["outcome"]) for f in written] == [
        (61, {"outcome": "selected", "optionId": "reject_once"})
    ]
    assert calls == []


@pytest.mark.asyncio
async def test_a_request_left_by_an_ended_turn_never_heads_a_later_turn():
    """A stalled turn's own request (61) is read inside the cancel wait and is still
    queued when the turn ends. A new request (62) then opens an agent-started
    turn, which starts at the frames no cancelled turn left, never at 61:
    the next prompt answers 61 fail-closed, as main does, so no mode can approve a
    call of the cancelled turn, and it reads 62 as our queue always did."""
    rt, _reader, proc, queue, handle, calls = _kas_parent(watched=True)
    stranded = _step_permission(61)
    stranded["params"]["sessionId"] = PARENT

    async def cancel(**_how: object) -> None:
        queue.put_nowait(JsonRpcMessage.from_dict(stranded))
        queue.put_nowait(JsonRpcMessage(id=1, result={"stopReason": "cancelled"}))

    async def stall(req_id, *_args, **_kwargs):
        async for event in handle._end_stalled_tool(
            VERDICT_UNKNOWN, "no frame", 1.0, req_id=req_id
        ):
            yield event

    handle.cancel = cancel  # type: ignore[method-assign]
    handle._inflight_tool = ToolCallState(title="read", dispatch_ts=0.0, is_shell=False)
    rt.send_request = AsyncMock(return_value=1)
    with patch.object(handle, "_dispatch_events", stall):
        stalled = [ev async for ev in handle.prompt("work", timeout=FALLBACK_TIMEOUT_SECS)]
    assert stalled[-1].stop_reason == STOP_REASON_TOOL_STALL
    assert calls == [] and [m.id for m in queue._queue] == [61]  # type: ignore[attr-defined]

    fresh = _start_engine_turn(queue, 62)
    await asyncio.sleep(0)
    assert calls == ["turn"] and handle._agent_turn_start is fresh

    async def answered_prompt(*_args, **_kwargs) -> int:
        return 9

    rt.send_request = AsyncMock(side_effect=answered_prompt)
    events = []
    turn = handle.prompt("recover", timeout=FALLBACK_TIMEOUT_SECS)
    with contextlib.suppress(StopAsyncIteration, asyncio.TimeoutError):
        events.append(await _bounded(turn.__anext__(), what="the next prompt's first event"))
    await turn.aclose()
    await _drain_audits(rt)

    asks = [e.request_id for e in events if e.kind == EVENT_PERMISSION_REQUEST]
    assert asks == [62]
    written = [json.loads(c.args[0].decode()) for c in proc.stdin.write.call_args_list]
    assert [(f["id"], f["result"]["outcome"]) for f in written] == [
        (61, {"outcome": "selected", "optionId": "reject_once"})
    ]


MODES = ["yolo", "slot_trust", "none"]


def _own_call() -> JsonRpcMessage:
    frame = _step_tool_call()
    frame["params"]["sessionId"] = PARENT
    return JsonRpcMessage.from_dict(frame)


def _own_turn_start(**fields) -> JsonRpcMessage:
    frame = _info(KIND_TURN_START, **fields)
    frame["params"]["sessionId"] = PARENT
    return JsonRpcMessage.from_dict(frame)


def _start_engine_turn(queue, rid: int) -> JsonRpcMessage:
    """Queue a turn KAS starts by itself, up to its request *rid*; its first frame."""
    start = _own_turn_start()
    queue.put_nowait(start)
    queue.put_nowait(_parent_request(rid))
    return start


def _step_request(rid: int) -> JsonRpcMessage:
    """A workflow step's request: it opens a turn by itself."""
    return JsonRpcMessage.from_dict(_step_permission(rid))


def _parent_request(rid: int) -> JsonRpcMessage:
    """A request on the chat's own session: it opens a turn only behind a ``turn_start``."""
    frame = _step_permission(rid)
    frame["params"]["sessionId"] = PARENT
    return JsonRpcMessage.from_dict(frame)


def _outcomes(proc) -> list[tuple[int, str]]:
    """Each answered request's id with the option picked, or the outcome that picks none."""
    written = [json.loads(c.args[0].decode()) for c in proc.stdin.write.call_args_list]
    answers = [(f["id"], f["result"]["outcome"]) for f in written if "result" in f]
    return [(i, o.get("optionId") or o["outcome"]) for i, o in answers]


async def _stall_leaving(handle, queue, rt, left: JsonRpcMessage, *, on_terminal=None):
    """Run a prompt whose tool stalls; *left* arrives inside the cancel wait, and
    *on_terminal* runs while the consumer holds the stall's terminal."""

    async def cancel(**_how: object) -> None:
        queue.put_nowait(left)
        queue.put_nowait(JsonRpcMessage(id=1, result={"stopReason": "cancelled"}))

    async def stall(req_id, *_args, **_kwargs):
        async for event in handle._end_stalled_tool(
            VERDICT_UNKNOWN, "no frame", 1.0, req_id=req_id
        ):
            yield event

    handle.cancel = cancel  # type: ignore[method-assign]
    handle._inflight_tool = ToolCallState(title="read", dispatch_ts=0.0, is_shell=False)
    rt.send_request = AsyncMock(return_value=1)
    with patch.object(handle, "_dispatch_events", stall):
        async for event in handle.prompt("work", timeout=FALLBACK_TIMEOUT_SECS):
            if event.kind == EVENT_COMPLETE and on_terminal is not None:
                on_terminal()
                await asyncio.sleep(0)


async def _decide(rt, handle, event: AcpEvent, mode: str) -> None:
    """The dashboard's own decision on *event* under *mode*. A request it leaves to a
    person's card is answered nothing here."""
    state = MagicMock()
    state.context_builder.hooks.on_tool_call = lambda *a, **k: ToolHookResult(action=TOOL_ALLOW)
    state.is_yolo_active = lambda: mode == "yolo"
    state.yolo_reaches = lambda *a, **k: True
    state.broadcast_ws = lambda *a, **k: None
    slot = MagicMock(key="tab", agent="kirocrew", _app="", _trust=(mode == "slot_trust"))
    slot._trust_reads, slot._trust_scope, slot._trusted_patterns = False, None, []
    slot.linked_session_key = ""
    turn = MagicMock(client=handle, slot=slot, state=state, session_key="dashboard:tab")
    turn._native_tracker, turn._native_child_tc = {}, set()
    turn._refusal_notices, turn._refusal_reasons = [], []
    turn._wt_pending_coding, turn.assistant_text = set(), ""
    turn._card_origin, turn._directive_channel_origin = False, ""
    decide = tool_approval._decide_permission_request
    names = {"_broadcast_auto_tool": lambda *a: "x", "_fire": AsyncMock(return_value=[])}
    with patch.dict(decide.__globals__, names):
        await _bounded(decide(turn, event), what="the dashboard's decision")
    await _drain_audits(rt)


async def _read_and_decide(rt, handle, events, mode: str) -> list[int | None]:
    """Read a turn to its end, deciding each request as the dashboard would; the ids
    of the requests the turn showed."""
    asks = []
    with contextlib.suppress(StopAsyncIteration, asyncio.TimeoutError):
        for _ in range(4):
            event = await _bounded(events.__anext__(), what="the turn's next event")
            if event.kind == EVENT_PERMISSION_REQUEST:
                asks.append(event.request_id)
                await _decide(rt, handle, event, mode)
            if event.kind == EVENT_COMPLETE:
                break
    await events.aclose()
    await _drain_audits(rt)
    return asks


async def _next_turns(rt, handle, calls, mode: str) -> list[int | None]:
    """The agent-started turn, if one was opened, then a person's prompt."""
    asks = []
    if calls:
        events = handle.stream_unsolicited(timeout=FALLBACK_TIMEOUT_SECS)
        asks += await _read_and_decide(rt, handle, events, mode)

    async def answered(*_args, **_kwargs) -> int:
        handle._queue.put_nowait(JsonRpcMessage(id=9, result={"stopReason": "end_turn"}))
        return 9

    rt.send_request = AsyncMock(side_effect=answered)
    events = handle.prompt("recover", timeout=FALLBACK_TIMEOUT_SECS)
    asks += await _read_and_decide(rt, handle, events, mode)
    return asks


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", MODES)
async def test_a_left_request_a_between_turns_wait_puts_back_heads_no_turn(mode):
    """A command between turns (``/tools``) reads the left request 61 while it waits
    for its own answer and puts it back. That put-back opens no turn at 61, so in no
    mode is 61 approved or shown: the next drain rejects it, as main does."""
    rt, _reader, proc, queue, handle, calls = _kas_parent(watched=True)
    await _stall_leaving(handle, queue, rt, _parent_request(61))

    async def send(_method, _params, on_reserved=None, **_kwargs) -> int:
        if on_reserved is not None:
            on_reserved(5)
        queue.put_nowait(JsonRpcMessage(id=5, result={"data": {}}))
        return 5

    rt.send_request = AsyncMock(side_effect=send)
    await handle.command_result("/tools")
    await asyncio.sleep(0)
    assert calls == [] and not handle.agent_turn_pending()

    asks = await _next_turns(rt, handle, calls, mode)
    assert asks == [] and _outcomes(proc) == [(61, "reject_once")]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", MODES)
async def test_a_request_landing_while_the_stall_s_terminal_is_held_opens_its_own_turn(
    mode, monkeypatch
):
    """A new request 62 lands while the consumer still holds the stall's terminal.
    Its turn starts at 62, never at the left 61, which the turn's drain rejects in
    every mode; 62 is decided by the mode, as before."""
    monkeypatch.setattr(
        session_handle_dispatch, "QUEUE_POLL_SECS", 0.05
    )  # flake-ok: a poll interval shortened so the test runs fast; no assertion rides on it
    rt, _reader, proc, queue, handle, calls = _kas_parent(watched=True)
    fresh: list[JsonRpcMessage] = []

    def land() -> None:
        fresh.append(_start_engine_turn(queue, 62))

    await _stall_leaving(handle, queue, rt, _parent_request(61), on_terminal=land)
    assert calls == ["turn"] and handle._agent_turn_start is fresh[0]

    asks = await _next_turns(rt, handle, calls, mode)
    assert asks == [62]
    if mode == "none":
        # 62 waits on its card; 61 never reached one.
        assert _outcomes(proc) == [(61, "reject_once")]
    else:
        assert _outcomes(proc) == [(61, "reject_once"), (62, "allow_once")]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["yolo", "slot_trust"])
async def test_a_step_call_landing_while_a_normal_terminal_is_held_keeps_its_turn(
    mode, monkeypatch
):
    """A turn that ends normally leaves nothing as a cancelled turn's. A step's
    ``tool_call`` landing while the consumer holds the terminal still starts its
    request's turn, so the request reaches it with its call input and the mode
    approves it."""
    monkeypatch.setattr(
        session_handle_dispatch, "QUEUE_POLL_SECS", 0.05
    )  # flake-ok: a poll interval shortened so the test runs fast; no assertion rides on it
    rt, _reader, proc, queue, handle, calls = _kas_parent(watched=True)
    handle.child_fidelity_aware = True
    rt.send_request = AsyncMock(return_value=3)
    call = JsonRpcMessage.from_dict(_step_tool_call())

    async def dispatch(_req_id, *_args, **_kwargs):
        handle._turn_done.set()
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

    with patch.object(handle, "_dispatch_events", dispatch):
        async for event in handle.prompt("hi", timeout=FALLBACK_TIMEOUT_SECS):
            if event.kind == EVENT_COMPLETE:
                queue.put_nowait(call)
                await asyncio.sleep(0)
    queue.put_nowait(JsonRpcMessage.from_dict(_step_permission(71)))
    await asyncio.sleep(0)
    assert calls == ["turn"] and handle._agent_turn_start is call

    seen = []

    async def read() -> None:
        async for event in handle.stream_unsolicited(timeout=FALLBACK_TIMEOUT_SECS):
            if event.kind == EVENT_PERMISSION_REQUEST:
                seen.append(event)
                await _decide(rt, handle, event, mode)

    await finished(read(), "read()")
    assert [e.request_id for e in seen] == [71] and not seen[0].child_low_fidelity
    assert _outcomes(proc) == [(71, "allow_once")]


def test_a_frame_a_cancelled_turn_left_starts_no_turn_whatever_puts_it_back():
    """The hook, not one caller: any put-back of a left frame (a request and the
    ``tool_call`` before it) opens nothing, and a new frame behind them starts its
    own turn at itself."""

    async def scenario():
        _rt, _reader, _proc, queue, handle, calls = _kas_parent(watched=True)
        call = JsonRpcMessage.from_dict(_step_tool_call())
        left = _parent_request(61)
        queue.note_left([call, left])
        for frame in (call, left, left):
            queue.put_nowait(frame)
            await asyncio.sleep(0)
        assert calls == [] and not handle.agent_turn_pending()
        fresh = _step_request(62)
        queue.put_nowait(fresh)
        await asyncio.sleep(0)
        assert calls == ["turn"] and handle._agent_turn_start is fresh

    asyncio.run(scenario())


@pytest.mark.asyncio
@pytest.mark.parametrize("ahead", ["tool_call", "request"])
@pytest.mark.parametrize("mode", MODES)
async def test_a_left_request_put_back_behind_a_new_frame_never_reaches_the_decider(
    mode, ahead, monkeypatch
):
    """A between-turns wait takes the left request 61, its own answer comes, and a
    new frame (a step's ``tool_call``, or a request 63) lands behind that answer
    while 61 is still held. The wait then puts 61 back BEHIND the new frame. In no
    mode does 61 reach the decider: the next drain rejects it, as main does."""
    monkeypatch.setattr(
        session_handle_dispatch, "QUEUE_POLL_SECS", 0.05
    )  # flake-ok: a poll interval shortened so the test runs fast; no assertion rides on it
    rt, _reader, proc, queue, handle, calls = _kas_parent(watched=True)
    await _stall_leaving(handle, queue, rt, _parent_request(61))
    new = JsonRpcMessage.from_dict(_step_tool_call()) if ahead == "tool_call" else None
    new = new or _parent_request(63)

    async def send(_method, _params, on_reserved=None, **_kwargs) -> int:
        if on_reserved is not None:
            on_reserved(5)
        queue.put_nowait(JsonRpcMessage(id=5, result={"data": {}}))
        queue.put_nowait(new)
        return 5

    rt.send_request = AsyncMock(side_effect=send)
    await handle.command_result("/tools")
    await asyncio.sleep(0)
    assert [m.id for m in queue._queue] == [new.id, 61]  # type: ignore[attr-defined]
    # The new frame opened no turn and is not answered until the next drain.
    assert calls == [] and _outcomes(proc) == []

    asks = await _next_turns(rt, handle, calls, mode)
    assert 61 not in asks
    assert (61, "reject_once") in _outcomes(proc)
    assert (61, "allow_once") not in _outcomes(proc)
    if ahead == "request":
        # 63 was queued before a left frame, so no turn starts at it: rejected, as on main.
        assert 63 not in asks and (63, "reject_once") in _outcomes(proc)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", MODES)
async def test_a_step_request_after_a_left_request_put_back_behind_its_call_is_rejected(
    mode, monkeypatch
):
    """The tool_call case, then the step's own request 71 arrives behind 61. The turn
    starts after the last frame a cancelled turn left, so 61 never reads as the
    turn's own: the drain rejects 61, and 71, cut off from its tool_call, is
    rejected too, as on main. Nothing is allowed."""
    monkeypatch.setattr(
        session_handle_dispatch, "QUEUE_POLL_SECS", 0.05
    )  # flake-ok: a poll interval shortened so the test runs fast; no assertion rides on it
    rt, _reader, proc, queue, handle, calls = _kas_parent(watched=True)
    await _stall_leaving(handle, queue, rt, _parent_request(61))
    call = JsonRpcMessage.from_dict(_step_tool_call())

    async def send(_method, _params, on_reserved=None, **_kwargs) -> int:
        if on_reserved is not None:
            on_reserved(5)
        queue.put_nowait(JsonRpcMessage(id=5, result={"data": {}}))
        queue.put_nowait(call)
        return 5

    rt.send_request = AsyncMock(side_effect=send)
    await handle.command_result("/tools")
    await asyncio.sleep(0)
    assert calls == []
    queue.put_nowait(JsonRpcMessage.from_dict(_step_permission(71)))
    await asyncio.sleep(0)

    asks = await _next_turns(rt, handle, calls, mode)
    assert 61 not in asks
    assert sorted(_outcomes(proc)) == [(61, "reject_once"), (71, "reject_once")]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["yolo", "slot_trust"])
async def test_a_request_after_the_left_one_was_answered_opens_its_own_turn(mode, monkeypatch):
    """Once the drain answered 61 the record names no queued frame, so a new request
    62 starts its own turn at itself and the mode decides it, as before."""
    monkeypatch.setattr(
        session_handle_dispatch, "QUEUE_POLL_SECS", 0.05
    )  # flake-ok: a poll interval shortened so the test runs fast; no assertion rides on it
    rt, _reader, proc, queue, handle, calls = _kas_parent(watched=True)
    await _stall_leaving(handle, queue, rt, _parent_request(61))
    assert await _next_turns(rt, handle, calls, mode) == []
    fresh = _start_engine_turn(queue, 62)
    await asyncio.sleep(0)
    assert calls == ["turn"] and handle._agent_turn_start is fresh
    assert await _next_turns(rt, handle, calls, mode) == [62]
    assert _outcomes(proc) == [(61, "reject_once"), (62, "allow_once")]


def test_with_nothing_left_the_oldest_frame_is_found_without_a_scan():
    """The hook asks on every queued frame, so an empty record reads the head only."""

    class _NoScan(collections.deque):
        def __iter__(self):
            raise AssertionError("oldest() scanned the queue")

    queue = AgentTurnQueue(requests_only=True)
    frame = _step_request(62)
    queue.put_nowait(frame)
    queue._queue = _NoScan(queue._queue)  # type: ignore[attr-defined]
    assert queue.oldest() is frame


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", MODES)
async def test_a_request_an_agent_started_turn_s_stall_left_is_rejected(mode, monkeypatch):
    """A turn a request (62) opened stalls; it waits for no answer, and its own next
    request 66 is queued inside the cancel. 66 never heads a turn: the drain of the
    turn a new request 67 opens rejects it in every mode, and 67 keeps its turn."""
    monkeypatch.setattr(
        session_handle_dispatch, "QUEUE_POLL_SECS", 0.05
    )  # flake-ok: a poll interval shortened so the test runs fast; no assertion rides on it
    rt, _reader, proc, queue, handle, calls = _kas_parent(watched=True)
    _start_engine_turn(queue, 62)
    await asyncio.sleep(0)

    async def cancel(**_how: object) -> None:
        queue.put_nowait(_parent_request(66))

    async def stall(req_id, *_args, **_kwargs):
        while queue.qsize():  # the turn read 62
            queue.get_nowait()
        async for event in handle._end_stalled_tool(
            VERDICT_UNKNOWN, "no frame", 1.0, req_id=req_id
        ):
            yield event

    handle.cancel = cancel  # type: ignore[method-assign]
    handle._inflight_tool = ToolCallState(title="read", dispatch_ts=0.0, is_shell=False)
    with patch.object(handle, "_dispatch_events", stall):
        ended = [e async for e in handle.stream_unsolicited(timeout=FALLBACK_TIMEOUT_SECS)]
    assert ended[-1].stop_reason == STOP_REASON_TOOL_STALL
    fresh = _start_engine_turn(queue, 67)
    await asyncio.sleep(0)
    assert handle._agent_turn_start is fresh

    asks = await _next_turns(rt, handle, calls, mode)
    assert asks == [67]
    if mode == "none":
        assert _outcomes(proc) == [(66, "reject_once")]
    else:
        assert _outcomes(proc) == [(66, "reject_once"), (67, "allow_once")]


@pytest.mark.asyncio
@pytest.mark.parametrize("late", ["after_the_cancel_answer", "after_the_grace"])
@pytest.mark.parametrize("mode", MODES)
async def test_a_stalled_turn_s_late_request_opens_no_turn_and_is_rejected(mode, late, monkeypatch):
    """The stalled turn's request 63 reaches the queue after the engine answered the
    cancel, or after the cancel grace ran out with no answer. No turn the engine started
    is ahead of it, so it opens none, and the next drain rejects it in every mode, as on
    main."""
    monkeypatch.setattr(
        session_handle_dispatch, "QUEUE_POLL_SECS", 0.05
    )  # flake-ok: a poll interval shortened so the test runs fast; no assertion rides on it
    rt, _reader, proc, queue, handle, calls = _kas_parent(watched=True)
    if late == "after_the_grace":
        handle._cancel_grace_secs = 0.05
        cancel_frames = [_parent_request(61)]
    else:
        cancel_frames = [JsonRpcMessage(id=1, result={"stopReason": "cancelled"})]

    async def cancel(**_how: object) -> None:
        for frame in cancel_frames:
            queue.put_nowait(frame)

    async def stall(req_id, *_args, **_kwargs):
        async for event in handle._end_stalled_tool(
            VERDICT_UNKNOWN, "no frame", 1.0, req_id=req_id
        ):
            yield event

    handle.cancel = cancel  # type: ignore[method-assign]
    handle._inflight_tool = ToolCallState(title="read", dispatch_ts=0.0, is_shell=False)
    rt.send_request = AsyncMock(return_value=1)
    with patch.object(handle, "_dispatch_events", stall):
        [e async for e in handle.prompt("work", timeout=FALLBACK_TIMEOUT_SECS)]
    late_request = _parent_request(63)
    queue.put_nowait(late_request)
    await asyncio.sleep(0)
    assert calls == [] and not handle.agent_turn_pending()

    assert await _next_turns(rt, handle, calls, mode) == []
    before = [(61, "reject_once")] if late == "after_the_grace" else []
    assert _outcomes(proc) == before + [(63, "reject_once")]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", MODES)
async def test_a_request_read_before_a_stop_s_answer_is_refused_in_the_stopped_turn(
    mode, monkeypatch
):
    """A person's Stop: the turn reads every frame until the engine answers the
    cancel, so a request 64 queued before that answer is answered ``cancelled`` there in
    every mode (shown, it would hold that answer), and nothing is left queued for a later
    turn to start at."""
    monkeypatch.setattr(
        session_handle_dispatch, "QUEUE_POLL_SECS", 0.05
    )  # flake-ok: a poll interval shortened so the test runs fast; no assertion rides on it
    rt, _reader, proc, queue, handle, calls = _kas_parent(watched=True)

    async def sent(*_args, **_kwargs) -> int:
        handle._cancelled = True
        queue.put_nowait(_parent_request(64))
        queue.put_nowait(JsonRpcMessage(id=1, result={"stopReason": "cancelled"}))
        return 1

    rt.send_request = AsyncMock(side_effect=sent)
    asks = await _read_and_decide(
        rt, handle, handle.prompt("work", timeout=FALLBACK_TIMEOUT_SECS), mode
    )
    assert asks == [] and queue.qsize() == 0 and calls == []
    assert _outcomes(proc) == [(64, "cancelled")]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", MODES)
async def test_a_request_of_a_prompt_its_reader_left_opens_no_turn(mode, monkeypatch):
    """A prompt whose reader left before its terminal is closed only by the next
    prompt, so its request 68 opens no turn meanwhile; that prompt's drain rejects 68."""
    monkeypatch.setattr(
        session_handle_dispatch, "QUEUE_POLL_SECS", 0.05
    )  # flake-ok: a poll interval shortened so the test runs fast; no assertion rides on it
    rt, _reader, proc, queue, handle, calls = _kas_parent(watched=True)
    sent = asyncio.Event()

    async def send(*_args, **_kwargs) -> int:
        sent.set()
        return 1

    rt.send_request = AsyncMock(side_effect=send)
    turn = handle.prompt("work", timeout=FALLBACK_TIMEOUT_SECS)
    pending = asyncio.ensure_future(turn.__anext__())
    await _bounded(sent.wait(), what="the prompt's send")
    pending.cancel()
    with contextlib.suppress(asyncio.CancelledError, StopAsyncIteration):
        await pending
    assert handle._abandoned_prompt_id == 1
    queue.put_nowait(_parent_request(68))
    await asyncio.sleep(0)
    assert calls == [] and not handle.agent_turn_pending()

    async def cancel_answered(*_args, **_kwargs) -> None:
        queue.put_nowait(JsonRpcMessage(id=1, result={"stopReason": "cancelled"}))

    rt.send_notification = AsyncMock(side_effect=cancel_answered)
    assert await _next_turns(rt, handle, calls, mode) == []
    assert _outcomes(proc) == [(68, "reject_once")]


@pytest.mark.asyncio
@pytest.mark.parametrize("probe", ["stop", "stale_probe"])
@pytest.mark.parametrize("mode", MODES)
async def test_a_request_left_unread_by_an_unanswered_cancel_is_rejected(mode, probe, monkeypatch):
    """A cancel (a person's Stop, or the stale probe) goes unanswered past its grace, so
    the turn ends with its request 64 still unread. It opens no turn, and the turn
    the engine starts for request 65 starts behind it: 64 is rejected in every mode, as on
    main, and the mode decides 65."""
    monkeypatch.setattr(
        session_handle_dispatch, "QUEUE_POLL_SECS", 0.05
    )  # flake-ok: a poll interval shortened so the test runs fast; no assertion rides on it
    rt, _reader, proc, queue, handle, calls = _kas_parent(watched=True)
    handle._cancel_grace_secs = 0.05

    async def sent(*_args, **_kwargs) -> int:
        # The cancel was sent long before: its grace has already run out.
        handle._cancelled = True
        handle._stale_probe = probe == "stale_probe"
        handle._cancel_ts = time.monotonic() - 10.0
        queue.put_nowait(_parent_request(64))
        return 1

    rt.send_request = AsyncMock(side_effect=sent)
    turn = handle.prompt("work", timeout=FALLBACK_TIMEOUT_SECS)
    assert await _read_and_decide(rt, handle, turn, mode) == []
    assert [m.id for m in queue._queue] == [64]  # type: ignore[attr-defined]
    assert calls == []
    fresh = _start_engine_turn(queue, 65)
    await asyncio.sleep(0)
    assert handle._agent_turn_start is fresh

    assert await _next_turns(rt, handle, calls, mode) == [65]
    allowed = [] if mode == "none" else [(65, "allow_once")]
    assert _outcomes(proc) == [(64, "reject_once"), *allowed]


ENDINGS = ["answered_stop", "acked_stale_probe", "timeout", "agent_stop", "agent_stall"]


async def _end_a_turn(rt, handle, queue, calls, ending: str, mode: str) -> list[int | None]:
    """End one turn on the parent by *ending*; the requests that turn showed."""
    rt.send_notification = AsyncMock()
    if ending in ("answered_stop", "acked_stale_probe", "timeout"):

        async def sent(*_args, **_kwargs) -> int:
            if ending != "timeout":
                await handle.cancel(_stale_probe=ending == "acked_stale_probe")
                queue.put_nowait(JsonRpcMessage(id=1, result={"stopReason": "cancelled"}))
            return 1

        rt.send_request = AsyncMock(side_effect=sent)
        # An already-passed deadline ends the turn as a timeout without a wait.
        timeout = 0.0 if ending == "timeout" else FALLBACK_TIMEOUT_SECS
        events = handle.prompt("work", timeout=timeout)  # flake-ok: a passed deadline, no wait
        return await _read_and_decide(rt, handle, events, mode)
    _start_engine_turn(queue, 62)
    await asyncio.sleep(0)
    assert calls == ["turn"]
    if ending == "agent_stop":
        asks = []
        async for event in handle.stream_unsolicited(timeout=FALLBACK_TIMEOUT_SECS):
            if event.kind == EVENT_PERMISSION_REQUEST:
                asks.append(event.request_id)
                await _decide(rt, handle, event, mode)
                await handle.cancel()
        await _drain_audits(rt)
        return asks

    async def nothing_queued() -> None:
        return None

    async def stall(req_id, *_args, **_kwargs):
        while queue.qsize():  # the turn read 62
            queue.get_nowait()
        async for event in handle._end_stalled_tool(
            VERDICT_UNKNOWN, "no frame", 1.0, req_id=req_id
        ):
            yield event

    handle.cancel = nothing_queued  # type: ignore[method-assign]
    handle._inflight_tool = ToolCallState(title="read", dispatch_ts=0.0, is_shell=False)
    with patch.object(handle, "_dispatch_events", stall):
        [e async for e in handle.stream_unsolicited(timeout=FALLBACK_TIMEOUT_SECS)]
    return []


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ENDINGS)
@pytest.mark.parametrize("tail", ["alone", "behind_its_call", "behind_a_prompt_start"])
@pytest.mark.parametrize("mode", MODES)
async def test_a_late_request_of_an_ended_turn_is_rejected_in_every_mode(
    mode, ending, tail, monkeypatch
):
    """A request 64 of a turn that ended (a Stop the engine answered, an acked stale
    probe, a turn timeout, a Stop of a turn the agent started, or that turn's stall)
    reaches the queue after the turn's terminal. Neither its own ``tool_call``, which the
    engine sends first, nor a prompt's ``turn_start`` makes it a new turn's: it opens
    none, and the next drain rejects it in every mode, as on main."""
    monkeypatch.setattr(
        session_handle_dispatch, "QUEUE_POLL_SECS", 0.05
    )  # flake-ok: a poll interval shortened so the test runs fast; no assertion rides on it
    rt, _reader, proc, queue, handle, calls = _kas_parent(watched=True)
    first = await _end_a_turn(rt, handle, queue, calls, ending, mode)
    assert first == ([62] if ending == "agent_stop" else [])
    calls.clear()
    if tail == "behind_its_call":
        queue.put_nowait(_own_call())
    elif tail == "behind_a_prompt_start":
        queue.put_nowait(_own_turn_start(userMessageTag="prompt_1"))
    queue.put_nowait(_parent_request(64))
    await asyncio.sleep(0)
    assert calls == [] and not handle.agent_turn_pending()

    assert await _next_turns(rt, handle, calls, mode) == []
    ahead = [(62, "allow_once")] if ending == "agent_stop" and mode != "none" else []
    assert _outcomes(proc) == ahead + [(64, "reject_once")]


@pytest.mark.asyncio
@pytest.mark.parametrize("ended", [False, True], ids=["running", "ended"])
async def test_a_turn_the_engine_starts_after_a_stop_opens_until_it_ends(ended, monkeypatch):
    """KAS sends its own untagged ``turn_start`` first, so that turn's request opens it,
    from that frame on; one arriving after that turn's ``turn_end`` is late again."""
    monkeypatch.setattr(
        session_handle_dispatch, "QUEUE_POLL_SECS", 0.05
    )  # flake-ok: a poll interval shortened so the test runs fast; no assertion rides on it
    rt, _reader, proc, queue, handle, calls = _kas_parent(watched=True)
    await _end_a_turn(rt, handle, queue, calls, "answered_stop", "yolo")
    queue.put_nowait(_parent_request(64))  # the stopped turn's, late
    start = _own_turn_start()
    queue.put_nowait(start)
    queue.put_nowait(_own_call())
    if ended:
        end = _info(KIND_TURN_END, stopReason="end_turn")
        end["params"]["sessionId"] = PARENT
        queue.put_nowait(JsonRpcMessage.from_dict(end))
    queue.put_nowait(_parent_request(65))
    await asyncio.sleep(0)
    assert calls == ([] if ended else ["turn"])
    assert handle._agent_turn_start is (None if ended else start)

    assert await _next_turns(rt, handle, calls, "yolo") == ([] if ended else [65])
    assert _outcomes(proc) == [
        (64, "reject_once"),
        (65, "reject_once" if ended else "allow_once"),
    ]


#: The idle window of a case its own turn end closes: no pause of the host reaches it.
_NO_IDLE_END = 3600.0

#: An observed KAS turn (``observe_turn``) on the queue a KAS session gets: what main
#: MAIN_BASE answers for each input, from a run of main with the poll at 0.5 s
#: (/tmp/c1207/r4/obs-f2-main4-off.txt). A turn a request opened ends on a quiet poll;
#: an observed turn does not, whatever its request id.
_OBSERVED = {
    "gap_longer_than_poll": (_NO_IDLE_END, "part one; part two.", [("end_turn", False)]),
    "no_frames": (1.6, "", [("end_turn", True)]),
    "gap_shorter_than_poll": (_NO_IDLE_END, "part one; part two.", [("end_turn", False)]),
    "turn_end_before_text": (_NO_IDLE_END, "", [("end_turn", False)]),
    "stop_in_gap": (_NO_IDLE_END, "part one; ", [("cancelled", False)]),
    "idle_shorter_than_poll": (0.2, "", [("end_turn", True)]),
}


#: The observer's own bound: no case reaches it, and no pause of the host does.
_OBSERVE_BOUND_S = 3600.0


@pytest.mark.asyncio
@pytest.mark.parametrize("switch", ["off", "on"])
@pytest.mark.parametrize("case", list(_OBSERVED))
async def test_an_observed_turn_on_a_kas_queue_ends_as_on_main(case, switch, monkeypatch):
    from test_acp_observe_turn import _feed as _obs_feed
    from test_acp_observe_turn import _kas_runtime
    from test_acp_observe_turn import _stop as _obs_stop
    from test_acp_observe_turn import _text

    from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK

    monkeypatch.setattr(
        session_handle_dispatch, "QUEUE_POLL_SECS", 0.5
    )  # flake-ok: the scaled poll is the input
    _switch(monkeypatch, switch)
    idle, want_text, want_completes = _OBSERVED[case]
    bound = _OBSERVE_BOUND_S
    rt, reader, _proc = _kas_runtime()
    queue = new_session_queue(rt, False, frame_queue_for(False, False))
    rt._session_queues["sA"] = queue
    reads: list[int] = []
    real_get = queue.get

    async def counted_get():
        reads.append(1)
        return await real_get()

    monkeypatch.setattr(queue, "get", counted_get)
    handle = AcpSessionHandle("sA", queue, rt)
    task = asyncio.ensure_future(rt._reader_loop())
    await asyncio.sleep(0)
    events: list = []
    try:
        if case in ("gap_longer_than_poll", "gap_shorter_than_poll", "stop_in_gap"):
            _obs_feed(reader, _info(KIND_TURN_START))
            _obs_feed(reader, _text("part one; "))
        if case == "turn_end_before_text":
            _obs_feed(reader, _info(KIND_TURN_START))
            _obs_feed(reader, _info(KIND_TURN_END, stopReason="end_turn"))

        async def drive() -> None:
            observed = handle.observe_turn(timeout=bound, idle_window=idle)  # flake-ok: case inputs
            async for event in observed:
                events.append(event)

        driven = asyncio.ensure_future(drive())
        gap = 0.65 if case == "gap_longer_than_poll" else 0.2
        if case in ("gap_longer_than_poll", "gap_shorter_than_poll"):
            await asyncio.sleep(gap)  # flake-ok: the gap against the 0.5 s poll is the input
            _obs_feed(reader, _text("part two."))
            _obs_feed(reader, _info(KIND_TURN_END, stopReason="end_turn"))
        if case == "stop_in_gap":
            # The first text is read, so the Stop lands in the gap after it.
            await async_wait_until(
                lambda: any(e.kind == EVENT_TEXT_CHUNK for e in events), describe=lambda: events
            )
            await finished(handle.cancel(), "the cancel")
            # The grace for an unanswered Stop is not this case's: it never runs out.
            handle._cancel_grace_secs = _NO_IDLE_END
            polled = len(reads)
            await async_wait_until(  # a quiet poll ends and the next begins
                lambda: len(reads) > polled, describe=lambda: f"{len(reads)} reads of the queue"
            )
            _obs_feed(reader, _info(KIND_TURN_END, stopReason="cancelled"))
        await finished(driven, "the observed turn")
    finally:
        await _obs_stop(task)
    text = "".join(e.text for e in events if e.kind == EVENT_TEXT_CHUNK)
    completes = [
        (e.stop_reason, e.synthetic_completion) for e in events if e.kind == EVENT_COMPLETE
    ]
    assert (text, completes) == (want_text, want_completes)


#: What a step's permission request does to a KAS parent no turn reads, from the
#: real create and load paths: main at MAIN_BASE off, and the runtime fabric on.
#: Off it is main's: a plain queue, nothing watched, no turn, the request refused.
_REFUSED = [
    {
        "error": None,
        "id": 51,
        "result": {"outcome": {"optionId": "reject_once", "outcome": "selected"}},
    }
]
_GATE = {
    "off": ("SessionFrameQueue", False, [], 0, _REFUSED),
    "on": ("RequestsOnlyTurnQueue", True, ["turn"], 2, []),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["create", "load"])
@pytest.mark.parametrize("switch", ["off", "on"])
async def test_a_step_request_to_an_idle_kas_parent_is_mains_with_the_switch_off(
    switch, path, monkeypatch
):
    from kiro_crew.acp.runtime import AcpRuntime

    _switch(monkeypatch, switch)
    rt, reader, proc = _make_runtime()
    rt._acp_backend = ACP_BACKEND_KAS
    rt._can_load_session = True

    async def _fake_send(method, params, timeout=None):
        if method == "session/new":
            return {"sessionId": PARENT}
        if method == "session/load":
            return {"modes": {"currentModeId": "kirocrew"}, "models": []}
        return {}

    async def _no_wait(*_a, **_k):
        return None

    monkeypatch.setattr(rt, "_send_and_await", _fake_send)
    monkeypatch.setattr(AcpRuntime, "_wait_managed_mcp", _no_wait)
    if path == "create":
        handle = await rt.create_session(cwd="/w", agent="kirocrew")
    else:
        handle = await rt.load_session(f"/s/{PARENT}.json", PARENT, cwd="/w", agent="kirocrew")
    calls: list[str] = []
    watched = handle.watch_agent_turns(lambda: calls.append("turn"))
    before = proc.stdin.write.call_count
    task = await _start_reader(rt)
    try:
        for frame in (_node_start(), _step_tool_call(), _step_permission(51)):
            _feed(reader, frame)
        await _drain(reader)
        await _drain_audits(rt)
        await asyncio.sleep(0)
        written = [
            {k: d.get(k) for k in ("id", "result", "error")}
            for c in proc.stdin.write.call_args_list[before:]
            for d in map(json.loads, c.args[0].decode().splitlines())
        ]
        # main sends its own reason with the refusal (deny_notice.host_reject_reason).
        reasons = [answer["result"].pop("_meta") for answer in written]
        got = (type(handle._queue).__name__, watched, calls, handle._queue.qsize(), written)
        assert got == _GATE[switch]
        assert all(r["kiro"]["rejectionReason"].startswith("Not the user:") for r in reasons)
    finally:
        await _drain_audits(rt)
        await _stop_reader(task)
