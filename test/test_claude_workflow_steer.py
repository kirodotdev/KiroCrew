"""A person's message, or their Stop, while a Workflow's agents work, on claude.

An agent's tool call arrives on the root session like one of Claude's own and runs in the
agent, so it must neither hold a steer (a turn a prompt started) nor keep the message
queued (a turn the agent started). A Stop in such a turn ends it once Claude Code reports
the Workflow's end, for no prompt is open to be answered. ``kiro_crew.acp.workflow_steer`` holds the rules, for
``AcpClient`` and the shared runtime's handle alike. Transcripts are written under
``tmp_path``; the frames have the shape claude-agent-acp sends, and no process runs.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from test_acp_client_agent_started_turns import (
    _AUTONOMOUS_END,
    _HUMAN_END,
    _PROMPT_END,
    _chunk,
    _feed,
    _handed_off,
    _steering_answer,
    _steering_client,
    _steering_ids,
    _stop_restarted_reader,
    _update,
    _user_turn,
)
from test_claude_shared_runtime import harness  # noqa: F401  (fixture, by name)
from test_claude_shared_surfaces import _run
from test_claude_workflow_agent_calls import CALL, LATE, _append, _call, _result_row

from kiro_crew.acp import client_transport, session_handle_dispatch
from kiro_crew.acp import workflow_agent_calls as wac
from kiro_crew.acp import workflow_steer as ws
from kiro_crew.acp._dispatch_parts.tool_call_provenance import InFlightIdSet
from kiro_crew.acp.client import AcpClient, AcpError, AcpProcessDied
from kiro_crew.acp.liveness_tool_state import InFlightToolTracker
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    EVENT_STEER_CONSUMED,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    EVENT_TOOL_RESULT,
    MAX_STEERING_TEXT_CHARS,
    METHOD_CANCEL,
    METHOD_SESSION_STEERING,
    STOP_REASON_CANCEL_UNACKED,
    UPDATE_TOOL_CALL,
    UPDATE_TOOL_CALL_UPDATE,
    JsonRpcMessage,
)
from kiro_crew.agent_sdk.steer_origin import STEER_ORIGIN_AUTOMATION, STEER_ORIGIN_USER
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import (
    DEFAULT_INTERVAL_SECS,
    async_wait_until,
    await_until,
    default_timeout,
)

ROOT = "toolu_bdrk_01ClaudesOwnBashCallC3"
TEXT = "change course"


@pytest.fixture(autouse=True)
def _session_files(tmp_path, _floor_monkeypatch) -> None:
    """Each session's transcripts live under ``tmp_path``, looked at without a wait."""
    _floor_monkeypatch.setattr(wac, "claude_session_dir", lambda sid, _cwd: tmp_path / sid)
    _floor_monkeypatch.setattr(wac, "POLL_SECS", DEFAULT_INTERVAL_SECS)


@pytest.fixture(autouse=True)
def clock(manual_clock, _floor_monkeypatch) -> ManualClock:
    """The time the rules read, which passes only when a test moves it."""
    manual_clock.install(_floor_monkeypatch, ws)
    return manual_clock


def _transcript(tmp_path: Path, sid: str = "s1") -> Path:
    return tmp_path / sid / "subagents" / "workflows" / "wf_1" / "agent-a1.jsonl"


def _use_row(call_id: str = CALL) -> dict[str, Any]:
    block = {"type": "tool_use", "id": call_id, "name": "Bash", "input": {"command": "ls"}}
    return {"type": "assistant", "message": {"role": "assistant", "content": [block]}}


def _done(call_id: str) -> dict[str, Any]:
    return {"sessionUpdate": "tool_call_update", "toolCallId": call_id, "status": "completed"}


def _permission(call_id: str, sid: str = "s1") -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": 501,
        "method": "session/request_permission",
        "params": {
            "sessionId": sid,
            "toolCall": {"toolCallId": call_id, "title": "ls", "kind": "execute"},
            "options": [
                {"optionId": "allow", "kind": "allow_once", "name": "Allow"},
                {"optionId": "reject", "kind": "reject_once", "name": "Reject"},
            ],
        },
    }


def _workflow_task() -> SimpleNamespace:
    return SimpleNamespace(task_type="local_workflow", workflow=object(), ended="")


def _ran_workflow(reader: Any) -> None:
    reader._raw_sdk.tasks["wtask1"] = _workflow_task()


def _calls(reader: Any) -> wac.WorkflowAgentCalls:
    return reader._raw_sdk.agent_calls


def _proven(reader: Any, call_id: str = CALL) -> bool:
    return ws.liveness_key(call_id) in _calls(reader).steer.agents


async def _looks(monkeypatch, count: int = 3) -> None:
    """Wait until the transcripts were looked at *count* more times."""
    seen: list[None] = []
    real = wac._look

    async def counted(*args: Any) -> None:
        await real(*args)
        seen.append(None)

    monkeypatch.setattr(wac, "_look", counted)
    await async_wait_until(lambda: len(seen) >= count)
    monkeypatch.setattr(wac, "_look", real)


async def _rounds(monkeypatch, count: int = 5) -> None:
    """Wait until the running turn asked *count* more times whether it may end."""
    seen: list[None] = []
    real = ws.may_end

    def counted(*args: Any) -> bool:
        seen.append(None)
        return real(*args)

    monkeypatch.setattr(ws, "may_end", counted)
    await async_wait_until(lambda: len(seen) >= count)
    monkeypatch.setattr(ws, "may_end", real)


# ── a turn a prompt started: AcpClient ──


@pytest.mark.asyncio
async def test_a_steer_goes_out_once_the_open_call_is_proven_an_agents(
    tmp_path, monkeypatch
) -> None:
    client, reader, sent = _steering_client()
    _ran_workflow(client)
    turn = await _user_turn(client)
    _feed(reader, _update(_call()))
    await async_wait_until(lambda: CALL in client._active_tool_calls)

    assert await client.steer(TEXT) is True
    await _looks(monkeypatch)
    # No row names the call yet, so it counts as Claude's own.
    assert _steering_ids(sent) == []

    _append(_transcript(tmp_path), _use_row())
    [steering_id] = await async_wait_until(lambda: _steering_ids(sent))
    # No result came: the agent's call still runs.
    assert CALL in client._active_tool_calls and CALL in _calls(client).open
    _feed(reader, _steering_answer(steering_id, "injected"), _HUMAN_END, _PROMPT_END)
    events = await await_until(turn, what="the user turn")
    assert [e.kind for e in events][-2:] == [EVENT_STEER_CONSUMED, EVENT_COMPLETE]
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
async def test_claudes_own_open_tool_still_holds_a_steer_beside_an_agents(
    tmp_path, monkeypatch
) -> None:
    client, reader, sent = _steering_client()
    _ran_workflow(client)
    _append(_transcript(tmp_path), _use_row())
    turn = await _user_turn(client)
    _feed(reader, _update(_call()), _update(_call(ROOT)))
    await async_wait_until(lambda: ROOT in client._active_tool_calls)

    assert await client.steer(TEXT) is True
    await _looks(monkeypatch)
    assert _steering_ids(sent) == []

    _feed(reader, _update(_done(ROOT)))
    [steering_id] = await async_wait_until(lambda: _steering_ids(sent))
    assert CALL in client._active_tool_calls
    _feed(reader, _steering_answer(steering_id, "injected"), _HUMAN_END, _PROMPT_END)
    await await_until(turn, what="the user turn")
    await _stop_restarted_reader(client)


# ── a turn the agent started: AcpClient ──


async def _agent_turn(
    client: AcpClient, reader: asyncio.StreamReader, *frames: dict, on_event: Any = None
) -> tuple[asyncio.Future[list], list]:
    """Read an agent-started turn of *frames* in the background; its events so far."""
    _ran_workflow(client)
    await _handed_off(client, reader, *frames)
    events: list = []

    async def read() -> list:
        async with contextlib.aclosing(
            client.stream_unsolicited(timeout=default_timeout())
        ) as stream:
            async for event in stream:
                events.append(event)
                if on_event is not None:
                    await on_event(event)
        return events

    turn = asyncio.ensure_future(read())
    await async_wait_until(lambda: bool(events) or turn.done())
    return turn, events


@pytest.mark.asyncio
async def test_a_message_ends_a_silent_turn_of_agents_calls_and_the_call_closes_later(
    tmp_path,
) -> None:
    client, reader, sent = _steering_client()
    turn, _ = await _agent_turn(client, reader, _update(_call()))
    _append(_transcript(tmp_path), _use_row())

    # Two messages in a row: both are queued by the caller, and the turn ends once.
    assert await client.steer(TEXT) is False
    assert await client.steer("and hurry") is False
    events = await await_until(turn, what="the agent-started turn")

    assert [e.kind for e in events].count(EVENT_COMPLETE) == 1
    assert (events[-1].kind, events[-1].stop_reason) == (EVENT_COMPLETE, "end_turn")
    # Nothing was sent: no cancel, no steer.
    assert sent == []
    assert CALL in _calls(client).open
    await async_wait_until(lambda: client._stdout_claims == 0)

    # The queued text's turn starts at once and shows the end of the same call.
    turn2 = await _user_turn(client)
    _append(_transcript(tmp_path), _result_row("a.txt"))
    await async_wait_until(lambda: CALL not in _calls(client).open)
    _feed(reader, _HUMAN_END, _PROMPT_END)
    events = await await_until(turn2, what="the message's turn")
    [result] = [e for e in events if e.kind == EVENT_TOOL_RESULT]
    assert (result.tool_call_id, result.tool_status) == (CALL, "completed")
    assert not any(e.kind == EVENT_TOOL_CALL for e in events)
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "frame",
    [
        pytest.param(_chunk("Two agents are done."), id="text"),
        pytest.param(_update(_call(ROOT)), id="its-own-call"),
        pytest.param(_update(_done(ROOT)), id="the-end-of-its-own-call"),
    ],
)
async def test_a_turn_claude_works_in_is_read_to_its_own_end(tmp_path, monkeypatch, frame) -> None:
    client, reader, sent = _steering_client()
    _append(_transcript(tmp_path), _use_row())
    turn, _ = await _agent_turn(client, reader, _update(_call()), frame)

    assert await client.steer(TEXT) is False
    await _rounds(monkeypatch)
    assert not turn.done()

    _feed(reader, _AUTONOMOUS_END)
    events = await await_until(turn, what="the agent-started turn")
    assert events[-1].kind == EVENT_COMPLETE
    assert sent == []
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
async def test_claude_starting_to_work_just_then_keeps_the_turn(tmp_path, monkeypatch) -> None:
    """The frame is on its way when the turn could end: it is read first."""
    client, reader, _sent = _steering_client()
    _append(_transcript(tmp_path), _use_row())
    turn, events = await _agent_turn(client, reader, _update(_call()))
    await async_wait_until(lambda: _proven(client))
    real = ws.may_end
    raced: list[bool] = []

    def root_starts(*args: Any) -> bool:
        ends = real(*args)
        if ends and not raced:
            raced.append(True)
            _feed(reader, _chunk("All agents are done."))
        return ends

    monkeypatch.setattr(ws, "may_end", root_starts)
    assert await client.steer(TEXT) is False
    await async_wait_until(lambda: any(e.kind == EVENT_TEXT_CHUNK for e in events))
    await _rounds(monkeypatch)
    assert raced and not turn.done()

    _feed(reader, _AUTONOMOUS_END)
    await await_until(turn, what="the agent-started turn")
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
async def test_an_open_approval_is_answered_before_the_turn_ends(tmp_path) -> None:
    client, reader, _sent = _steering_client()
    client._send_response = AsyncMock()
    _append(_transcript(tmp_path), _use_row())
    asked, answered = asyncio.Event(), asyncio.Event()

    async def on_event(event: Any) -> None:
        if event.kind == EVENT_PERMISSION_REQUEST:
            asked.set()
            await answered.wait()
            await client.approve_tool(event.request_id)

    turn, _ = await _agent_turn(
        client, reader, _update(_call()), _permission(CALL), on_event=on_event
    )
    await await_until(asked, what="the approval card")

    assert await client.steer(TEXT) is False
    assert not turn.done() and client._send_response.await_count == 0
    # Also when the loop reads on while the card is open.
    ws.prove(_calls(client).steer, [CALL])
    assert not ws.may_end(client, _calls(client).steer)

    answered.set()
    events = await await_until(turn, what="the agent-started turn")
    assert events[-1].stop_reason == "end_turn"
    [answer] = client._send_response.await_args_list
    assert "allow" in json.dumps(answer.args[1])
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
async def test_a_notice_of_crews_own_ends_no_turn(tmp_path, monkeypatch) -> None:
    client, reader, _sent = _steering_client()
    _append(_transcript(tmp_path), _use_row())
    turn, _ = await _agent_turn(client, reader, _update(_call()))

    assert await client.steer(TEXT, origin=STEER_ORIGIN_AUTOMATION) is False
    await _rounds(monkeypatch)
    assert not turn.done()

    _feed(reader, _AUTONOMOUS_END)
    await await_until(turn, what="the agent-started turn")
    await _stop_restarted_reader(client)


# ── a Stop in a turn the agent started: AcpClient ──


def _ended(reader: Any, how: str = "stopped") -> None:
    """Claude Code reported how the Workflow ended."""
    reader._raw_sdk.tasks["wtask1"].ended = how


def _written(client: AcpClient) -> list[str]:
    """The methods of the frames *client* writes straight to the process."""
    methods: list[str] = []

    def write(data: bytes) -> None:
        methods.append(json.loads(data)["method"])

    client._process.stdin = SimpleNamespace(write=write, drain=AsyncMock())
    return methods


@pytest.mark.asyncio
async def test_a_stop_ends_the_turn_once_the_workflow_and_its_calls_ended(
    tmp_path, monkeypatch
) -> None:
    client, reader, _sent = _steering_client()
    written = _written(client)
    turn, _ = await _agent_turn(client, reader, _update(_call()))
    _append(_transcript(tmp_path), _use_row())
    await async_wait_until(lambda: _proven(client))
    # A message was refused first: the Stop decides how the turn ends.
    client._raw_sdk.tasks["wtask1"].ended = ""
    await client.cancel_session()
    assert await client.steer(TEXT) is False
    assert written == [METHOD_CANCEL]
    await _rounds(monkeypatch)
    # Claude Code has not reported the Workflow's end.
    assert not turn.done()

    _ended(client)
    await _rounds(monkeypatch)
    # The agent's call has no result yet.
    assert not turn.done()

    _append(_transcript(tmp_path), _result_row("rejected", is_error=True))
    events = await await_until(turn, what="the stopped turn")
    assert (events[-1].kind, events[-1].stop_reason) == (EVENT_COMPLETE, "cancelled")
    [result] = [e for e in events if e.kind == EVENT_TOOL_RESULT]
    assert (result.tool_call_id, result.tool_status) == (CALL, "failed")

    # The same process and session take the next message.
    turn2 = await _user_turn(client)
    _feed(reader, _chunk("still here"), _HUMAN_END, _PROMPT_END)
    events = await await_until(turn2, what="the next turn")
    assert events[-1].stop_reason == "end_turn"
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
async def test_a_stopped_call_with_no_result_is_closed_and_the_turn_ends(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(ws, "STOP_SETTLE_SECS", 0.0)
    client, reader, _sent = _steering_client()
    _written(client)
    turn, _ = await _agent_turn(client, reader, _update(_call()))
    _append(_transcript(tmp_path), _use_row())
    await async_wait_until(lambda: _proven(client))
    await client.cancel_session()
    _ended(client)

    events = await await_until(turn, what="the stopped turn")
    assert events[-1].stop_reason == "cancelled"
    [result] = [e for e in events if e.kind == EVENT_TOOL_RESULT]
    assert (result.tool_call_id, result.tool_status) == (CALL, "failed")
    assert "Stopped" in result.tool_output
    assert not _calls(client).open
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
async def test_a_result_written_after_the_last_look_is_shown_and_not_a_failure(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(ws, "STOP_SETTLE_SECS", 0.0)
    client, reader, _sent = _steering_client()
    _written(client)
    turn, _ = await _agent_turn(client, reader, _update(_call()), _update(_call(LATE)))
    _append(_transcript(tmp_path), _use_row(), _use_row(LATE))
    await async_wait_until(lambda: _proven(client) and _proven(client, LATE))
    # The next look is due long after the turn stops waiting for results.
    monkeypatch.setattr(wac, "POLL_SECS", default_timeout())
    await async_wait_until(lambda: _calls(client).next_poll > time.monotonic() + 1)
    _append(_transcript(tmp_path), _result_row("a.txt"))
    await client.cancel_session()
    _ended(client)
    # A frame ends the read that began before the Stop.
    _feed(reader, _update(_call(LATE)))

    events = await await_until(turn, what="the stopped turn")
    assert events[-1].stop_reason == "cancelled"
    results = {e.tool_call_id: e for e in events if e.kind == EVENT_TOOL_RESULT}
    assert results[CALL].tool_status == "completed" and "a.txt" in results[CALL].tool_output
    assert results[LATE].tool_status == "failed" and "Stopped" in results[LATE].tool_output
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", ["the-workflows-end", "the-calls-owner"])
async def test_a_stop_with_no_proof_that_it_worked_runs_into_the_grace(
    tmp_path, monkeypatch, missing
) -> None:
    monkeypatch.setattr(ws, "STOP_SETTLE_SECS", 0.0)
    client, reader, _sent = _steering_client()
    _written(client)
    turn, _ = await _agent_turn(client, reader, _update(_call()))
    if missing == "the-workflows-end":
        _append(_transcript(tmp_path), _use_row(), _result_row("rejected", is_error=True))
        await async_wait_until(lambda: CALL not in _calls(client).open)
    await client.cancel_session()
    if missing == "the-calls-owner":
        _ended(client)
    await _rounds(monkeypatch)
    assert not turn.done()

    client._cancel_ts -= client._cancel_grace_secs
    with pytest.raises(AcpError, match="unresponsive"):
        await await_until(turn, what="the turn of a stuck process")


@pytest.mark.asyncio
async def test_a_stop_while_claude_works_waits_for_its_closing_frame(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(ws, "STOP_SETTLE_SECS", 0.0)
    client, reader, _sent = _steering_client()
    _written(client)
    turn, _ = await _agent_turn(client, reader, _chunk("One agent is done."))
    await client.cancel_session()
    _ended(client)
    await _rounds(monkeypatch)
    assert not turn.done()

    _feed(reader, _AUTONOMOUS_END)
    events = await await_until(turn, what="the stopped turn")
    assert events[-1].stop_reason == "cancelled"
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
async def test_a_workflow_that_finished_just_before_the_stop_gets_time_to_wake_claude(
    tmp_path, monkeypatch, clock
) -> None:
    client, reader, _sent = _steering_client()
    _written(client)
    turn, _ = await _agent_turn(client, reader, _update(_call()))
    _append(_transcript(tmp_path), _use_row(), _result_row("a.txt"))
    await async_wait_until(lambda: CALL not in _calls(client).open)
    await client.cancel_session()
    _ended(client, "completed")
    await _rounds(monkeypatch)
    assert not turn.done()

    # Claude stayed silent for the whole wait.
    clock.advance(ws.STOP_SETTLE_SECS)
    events = await await_until(turn, what="the stopped turn")
    assert events[-1].stop_reason == "cancelled"
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
async def test_one_workflow_that_finished_by_itself_makes_a_stopped_turn_wait(clock) -> None:
    client, _reader, _sent = _steering_client()
    _written(client)
    _ran_workflow(client)
    client._raw_sdk.tasks["wtask2"] = _workflow_task()
    await client.cancel_session()
    _ended(client)
    client._raw_sdk.tasks["wtask2"].ended = "completed"
    steer = _calls(client).steer
    # Its result can still wake Claude, whatever became of the other one.
    assert not ws.may_end(client, steer)
    clock.advance(ws.STOP_SETTLE_SECS)
    assert ws.may_end(client, steer)


@pytest.mark.asyncio
async def test_a_second_stop_keeps_what_the_first_one_found(tmp_path) -> None:
    client, _reader, _sent = _steering_client()
    _written(client)
    _ran_workflow(client)
    await client.cancel_session()
    _ended(client)
    await client.cancel_session()
    steer = _calls(client).steer
    assert steer.stopping == {"wtask1"}
    assert ws.may_end(client, steer)
    # A run resumed under the same task id is running again.
    _ended(client, "")
    assert not ws.may_end(client, steer)
    assert steer.stopped_at is None
    # The next turn starts with no Stop.
    ws.start_dispatch(steer, prompted=False)
    assert not steer.stopping and steer.stopped_at is None


@pytest.mark.asyncio
async def test_a_process_that_dies_then_is_a_death_and_no_normal_end(tmp_path, monkeypatch) -> None:
    client, reader, _sent = _steering_client()
    turn, _ = await _agent_turn(client, reader, _update(_call()))
    _append(_transcript(tmp_path), _use_row())
    await async_wait_until(lambda: _proven(client))
    # Longer than the read's own pause at the end of the stream, as the shipped one is.
    monkeypatch.setattr(wac, "POLL_SECS", default_timeout())
    client._is_process_alive = lambda: False
    reader.feed_eof()
    assert await client.steer(TEXT) is False

    with pytest.raises(AcpProcessDied):
        await await_until(turn, what="the agent-started turn")


# ── the rules themselves ──


def _frame(update: dict[str, Any], sid: str = "s1") -> JsonRpcMessage:
    return JsonRpcMessage(
        method="session/update",
        params={"sessionId": sid, "update": update},
        received_at=time.monotonic(),
    )


def test_every_activity_kind_is_a_call_or_claudes_own() -> None:
    calls = {UPDATE_TOOL_CALL, UPDATE_TOOL_CALL_UPDATE}
    assert ws.ROOT_ACTIVITY_KINDS | calls == client_transport._HARNESS_NOTICE_ACTIVITY_UPDATE_KINDS


@pytest.mark.parametrize(
    ("msg", "root_worked", "unproven"),
    [
        pytest.param(_frame(_call()), False, {CALL}, id="a-call"),
        pytest.param(_frame(_call(LATE)), False, set(), id="a-proven-call"),
        pytest.param(_frame(_call(), "other"), False, set(), id="another-session"),
        pytest.param(_frame({"sessionUpdate": "usage_update"}), False, set(), id="state"),
        pytest.param(_frame({"sessionUpdate": "tool_call"}), True, set(), id="a-call-with-no-id"),
        pytest.param(
            _frame(_call("t" * (ws.MAX_CALL_ID_BYTES + 1))), True, set(), id="an-id-too-long"
        ),
        pytest.param(
            _frame({**_call(), "_meta": {"claudeCode": {"parentToolUseId": "toolu_a"}}}),
            False,
            set(),
            id="a-subagents-call",
        ),
        pytest.param(
            _frame({"sessionUpdate": "agent_message_chunk"}), True, set(), id="claudes-own-text"
        ),
        pytest.param(
            _frame(
                {
                    "sessionUpdate": "agent_message_chunk",
                    "_meta": {"claudeCode": {"parentToolUseId": "toolu_a"}},
                }
            ),
            False,
            set(),
            id="a-subagents-text",
        ),
        pytest.param(
            JsonRpcMessage(id=5, method="elicitation/create", params={"sessionId": "s1"}),
            True,
            set(),
            id="a-question",
        ),
    ],
)
def test_what_a_frame_says_about_who_works(msg, root_worked, unproven) -> None:
    state = ws.WorkflowSteer()
    ws.prove(state, [LATE])
    ws.note_agent_turn_frame(state, "s1", msg)
    assert (state.root_worked, state.unproven) == (root_worked, unproven)


@pytest.mark.parametrize(
    "named",
    [
        pytest.param(
            _frame(
                {
                    "sessionUpdate": "tool_call_update",
                    "toolCallId": CALL,
                    "_meta": {"claudeCode": {"parentToolUseId": "toolu_a"}},
                }
            ),
            id="stamped",
        ),
        pytest.param(
            _frame({"sessionUpdate": "tool_call_update", "toolCallId": CALL}, "child"),
            id="on-the-childs-session",
        ),
        pytest.param(
            JsonRpcMessage(
                id=5,
                method="session/request_permission",
                params={"sessionId": "child", "toolCall": {"toolCallId": CALL}},
            ),
            id="asked-by-the-child",
        ),
    ],
)
def test_a_call_named_a_childs_later_is_not_claudes_own(named: JsonRpcMessage) -> None:
    """The adapter sends the call naming no one when its permission is asked early."""
    state = ws.WorkflowSteer()
    ws.note_agent_turn_frame(state, "s1", _frame(_call()))
    assert state.unproven == {CALL}
    ws.note_agent_turn_frame(state, "s1", named)
    ws.note_agent_turn_frame(state, "s1", _frame(_call()))
    assert not state.unproven and not state.root_worked


def _said(caplog) -> list[str]:
    """What the module under test logged, without another test's late record."""
    return [r.getMessage() for r in caplog.records if r.name == ws.logger.name]


def test_what_is_kept_is_bounded(monkeypatch, caplog) -> None:
    caplog.set_level("WARNING", logger=ws.logger.name)
    monkeypatch.setattr(ws, "MAX_AGENT_CALLS", 2)
    monkeypatch.setattr(ws, "MAX_UNPROVEN", 1)
    state = ws.WorkflowSteer()
    ws.prove(state, ["a", "b", "c"])
    assert list(state.agents) == ["b", "c"]
    assert state.disowned == 0
    ws.note_agent_turn_frame(state, "s1", _frame(_call("x")))
    ws.note_agent_turn_frame(state, "s1", _frame(_call("x")))
    assert not state.root_worked and state.unproven == {"x"}
    for call_id in ("y", "z"):
        ws.note_agent_turn_frame(state, "s1", _frame(_call(call_id)))
        assert state.root_worked and not state.unproven
    [said] = _said(caplog)
    assert "2 calls of one agent-started turn have no proven owner" in said


def test_the_proof_of_an_open_call_is_dropped_last_and_said_once_per_look(
    monkeypatch, caplog
) -> None:
    caplog.set_level("WARNING", logger=ws.logger.name)
    monkeypatch.setattr(ws, "MAX_AGENT_CALLS", 2)
    state = ws.WorkflowSteer()
    ws.prove(state, ["open1", "open2"], ["open1", "open2"])
    ws.prove(state, ["done"], ["open1", "open2"])
    assert list(state.agents) == ["open1", "open2"]
    assert state.disowned == 0 and not _said(caplog)

    ws.prove(state, ["open3", "open4"], ["open1", "open2", "open3", "open4"])
    assert list(state.agents) == ["open3", "open4"]
    assert state.disowned == 2
    [said] = _said(caplog)
    assert "2 open over the 2 kept" in said


def test_an_unanswered_question_keeps_the_turn(clock) -> None:
    client, _reader, _sent = _steering_client()
    state = _calls(client).steer
    state.asked_at = clock.monotonic()
    assert ws.may_end(client, state)
    client._pending_elicitations["q1"] = {}
    assert not ws.may_end(client, state)


def test_a_call_dropped_from_the_open_ones_may_be_claudes_own() -> None:
    client, _reader, _sent = _steering_client()
    ws.prove(_calls(client).steer, [CALL])
    client._active_tool_calls = InFlightIdSet(max_ids=1)
    client._active_tool_calls.add(CALL)
    assert not ws.client_root_call_open(client)
    client._active_tool_calls.clear()
    for call_id in (ROOT, CALL):
        client._active_tool_calls.add(call_id)
    assert list(client._active_tool_calls) == [ws.liveness_key(CALL)]
    assert ws.client_root_call_open(client)


def test_a_call_dropped_from_a_shared_sessions_open_ones_may_be_claudes_own(
    tmp_path, harness  # noqa: F811
) -> None:
    async def scenario(_rt, chat, _other, _stdout) -> None:
        ws.prove(_calls(chat).steer, [CALL])
        chat._tool_tracker = InFlightToolTracker(max_calls=1)
        chat._tool_tracker.dispatch(CALL, object())
        assert not ws.handle_root_call_open(chat)
        chat._tool_tracker.clear()
        for call_id in (ROOT, CALL):
            chat._tool_tracker.dispatch(call_id, object())
        assert list(chat._active_tool_calls) == [CALL]
        assert ws.handle_root_call_open(chat)

    _run(tmp_path, scenario)


def test_a_call_with_too_long_an_id_is_not_proven_and_counted(caplog) -> None:
    state = ws.WorkflowSteer()
    ws.prove(state, ["t" * (ws.MAX_CALL_ID_BYTES + 1), "t" * ws.MAX_CALL_ID_BYTES])
    assert len(state.agents) == 1 and state.disowned == 1
    assert "1 with an id over" in caplog.text


@pytest.mark.asyncio
async def test_a_look_keeps_the_proof_of_the_calls_still_open(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(ws, "MAX_AGENT_CALLS", 1)
    client, reader, sent = _steering_client()
    _ran_workflow(client)
    turn = await _user_turn(client)
    _feed(reader, _update(_call()))
    _append(_transcript(tmp_path), _use_row())
    await async_wait_until(lambda: _proven(client))
    _append(_transcript(tmp_path), _use_row("toolu_of_a_call_no_turn_showed"))
    await _looks(monkeypatch)
    assert _proven(client)
    steer = asyncio.ensure_future(client.steer(TEXT))
    [steering_id] = await async_wait_until(lambda: _steering_ids(sent))
    _feed(reader, _steering_answer(steering_id, "injected"))
    assert await await_until(steer, what="the steer") is True
    _feed(reader, _HUMAN_END, _PROMPT_END)
    await await_until(turn, what="the user turn")
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
async def test_an_open_call_still_gets_its_result_once_too_many_are_unproven(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(ws, "MAX_UNPROVEN", 1)
    client, reader, _sent = _steering_client()
    turn, events = await _agent_turn(client, reader, _update(_call()), _update(_call(LATE)))
    await async_wait_until(lambda: LATE in _calls(client).open)
    steer = _calls(client).steer
    assert steer.root_worked and not steer.unproven

    _append(_transcript(tmp_path), _use_row(), _result_row("a.txt"))
    await async_wait_until(lambda: any(e.kind == EVENT_TOOL_RESULT for e in events))
    assert CALL not in _calls(client).open
    _feed(reader, _AUTONOMOUS_END)
    await await_until(turn, what="the agent-started turn")
    await _stop_restarted_reader(client)


def test_a_refused_message_counts_for_a_later_turn_only_for_a_while(clock) -> None:
    state = ws.WorkflowSteer(asked_at=clock.monotonic(), root_worked=True, unproven={CALL})
    ws.start_dispatch(state, prompted=False)
    assert state.asked_at is not None and not state.root_worked and not state.unproven
    clock.advance(ws.ASK_CARRY_SECS + 1)
    ws.start_dispatch(state, prompted=False)
    assert state.asked_at is None


@pytest.mark.parametrize("prompted", [True, False], ids=["prompted", "agent-started"])
def test_a_message_refused_in_a_turn_counts_from_that_turns_end(clock, prompted) -> None:
    client, _reader, _sent = _steering_client()
    state = _calls(client).steer
    ws.start_dispatch(state, prompted=prompted)
    ws.note_refused(client, STEER_ORIGIN_USER)
    clock.advance(ws.ASK_CARRY_SECS * 6)
    ws.end_turn(client)
    clock.advance(ws.ASK_CARRY_SECS * 0.6)
    ws.start_dispatch(state, prompted=False)
    assert ws.may_end(client, state)
    # It was not refused in this one, so its end does not start the time again.
    ws.end_turn(client)
    clock.advance(ws.ASK_CARRY_SECS * 0.6)
    ws.start_dispatch(state, prompted=False)
    assert not ws.may_end(client, state)


@pytest.mark.asyncio
async def test_a_long_silence_before_a_turns_end_does_not_use_up_the_wait(clock) -> None:
    client, reader, _sent = _steering_client()
    turn = await _user_turn(client)
    ws.note_refused(client, STEER_ORIGIN_USER)
    clock.advance(ws.ASK_CARRY_SECS + 1)
    _feed(reader, _HUMAN_END, _PROMPT_END)
    await await_until(turn, what="the user turn")
    assert _calls(client).steer.asked_at == clock.monotonic()
    await _stop_restarted_reader(client)


def test_a_long_silence_before_a_shared_turns_end_does_not_use_up_the_wait(
    tmp_path, harness, clock  # noqa: F811
) -> None:
    async def scenario(rt, chat, _other, stdout) -> None:
        _shared(rt, chat)
        turn = await _prompt_turn(rt, chat, [])
        ws.note_refused(chat, STEER_ORIGIN_USER)
        clock.advance(ws.ASK_CARRY_SECS + 1)
        _feed(stdout, _SHARED_END)
        await await_until(turn, what="the shared turn")
        assert _calls(chat).steer.asked_at == clock.monotonic()

    _run(tmp_path, scenario)


@pytest.mark.asyncio
@pytest.mark.parametrize("origin", [STEER_ORIGIN_USER, STEER_ORIGIN_AUTOMATION])
async def test_a_held_message_the_adapter_refuses_ends_the_agents_turn_behind_it(
    tmp_path, origin
) -> None:
    client, reader, sent = _steering_client()
    turn = await _user_turn(client)
    _ran_workflow(client)
    _feed(reader, _update(_call()))
    await async_wait_until(lambda: CALL in client._active_tool_calls)
    assert await client.steer(TEXT, origin=origin) is True
    _append(_transcript(tmp_path), _use_row(), _use_row(LATE))
    [steering_id] = await async_wait_until(lambda: _steering_ids(sent))
    _feed(reader, _steering_answer(steering_id, "refused"))
    await async_wait_until(lambda: not client._steers_held)
    _feed(reader, _HUMAN_END, _PROMPT_END)
    await await_until(turn, what="the user turn")
    assert TEXT in client.held_steers_unsent
    assert (_calls(client).steer.asked_at is not None) == (origin == STEER_ORIGIN_USER)
    if origin == STEER_ORIGIN_USER:
        turn, _ = await _agent_turn(client, reader, _update(_call(LATE)))
        events = await await_until(turn, what="the agent-started turn")
        assert (events[-1].kind, events[-1].stop_reason) == (EVENT_COMPLETE, "end_turn")
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("end", "waits"),
    [
        ({"result": {"stopReason": "end_turn"}}, False),
        ({"result": {"stopReason": "max_tokens"}}, True),
        ({"error": {"code": -32603, "message": "overloaded"}}, True),
    ],
    ids=["clean", "max_tokens", "error"],
)
async def test_an_accepted_message_its_turn_did_not_run_waits_like_a_refused_one(
    end, waits
) -> None:
    client, reader, sent = _steering_client()
    turn = await _user_turn(client)
    steer = asyncio.ensure_future(client.steer(TEXT))
    [steering_id] = await async_wait_until(lambda: _steering_ids(sent))
    _feed(reader, _steering_answer(steering_id, "injected"))
    assert await await_until(steer, what="the steer") is True
    _feed(reader, _HUMAN_END, {"jsonrpc": "2.0", "id": _PROMPT_END["id"], **end})
    with contextlib.suppress(AcpError):
        await await_until(turn, what="the user turn")
    assert (_calls(client).steer.asked_at is not None) == waits
    await _stop_restarted_reader(client)


@pytest.mark.parametrize("reason", ["end_turn", "max_tokens"])
def test_an_accepted_message_a_shared_turn_did_not_run_waits_like_a_refused_one(
    tmp_path, harness, reason  # noqa: F811
) -> None:
    async def scenario(rt, chat, _other, stdout) -> None:
        _shared(rt, chat)
        turn = await _prompt_turn(rt, chat, [])
        assert await chat.steer(TEXT) is True
        # Else the turn can read its end first, and then it did not run the message.
        await async_wait_until(lambda: chat._steers_proven)
        _feed(stdout, {**_SHARED_END, "result": {"stopReason": reason}})
        await await_until(turn, what="the shared turn")
        assert (_calls(chat).steer.asked_at is not None) == (reason != "end_turn")

    _run(tmp_path, scenario)


@pytest.mark.asyncio
@pytest.mark.parametrize("origin", [STEER_ORIGIN_USER, STEER_ORIGIN_AUTOMATION])
async def test_a_message_still_held_at_the_end_of_its_turn_ends_the_agents_turn_behind_it(
    tmp_path, monkeypatch, origin
) -> None:
    client, reader, sent = _steering_client()
    turn = await _user_turn(client)
    _ran_workflow(client)
    _feed(reader, _update(_call()))
    await async_wait_until(lambda: CALL in client._active_tool_calls)
    assert await client.steer(TEXT, origin=origin) is True
    _feed(reader, _HUMAN_END, _PROMPT_END)
    await await_until(turn, what="the user turn")
    assert sent == [] and TEXT in client.held_steers_unsent

    turn, _ = await _agent_turn(client, reader, _update(_call(LATE)))
    _append(_transcript(tmp_path), _use_row(), _use_row(LATE))
    if origin == STEER_ORIGIN_AUTOMATION:
        await async_wait_until(lambda: _proven(client, LATE))
        await _rounds(monkeypatch)
        assert not turn.done()
        _feed(reader, _AUTONOMOUS_END)
    events = await await_until(turn, what="the agent-started turn")
    assert (events[-1].kind, events[-1].stop_reason) == (EVENT_COMPLETE, "end_turn")
    await _stop_restarted_reader(client)


def test_only_the_first_turn_that_ends_for_a_message_starts_its_time_again(clock) -> None:
    client, _reader, _sent = _steering_client()
    state = _calls(client).steer

    def turns_that_end() -> int:
        count = 0
        for _ in range(20):
            ws.start_dispatch(state, prompted=False)
            if not ws.may_end(client, state):
                return count
            ws.end_frame(client, state, -1)
            count += 1
            clock.advance(ws.ASK_CARRY_SECS * 0.4)
        return count

    ws.note_refused(client, STEER_ORIGIN_USER)
    # An unanswered approval kept the turn open for longer than the refusal counts.
    clock.advance(ws.ASK_CARRY_SECS * 5)
    ws.end_frame(client, state, -1)
    # The turn the text has to get ahead of ends too, and the chain is over in time.
    assert turns_that_end() == 3
    # The next refused message counts anew.
    ws.note_refused(client, STEER_ORIGIN_USER)
    assert turns_that_end() == 3


def test_a_cancelled_message_is_forgotten_behind_the_shared_sessions_provider(
    tmp_path, harness  # noqa: F811
) -> None:
    async def scenario(rt, chat, _other, _stdout) -> None:
        ws.note_refused(chat, STEER_ORIGIN_USER)
        assert _calls(chat).steer.asked_at is not None
        AcpSessionProvider(chat, rt, session_key="dashboard:chat-1").forget_refused_steer()
        assert _calls(chat).steer.asked_at is None

    _run(tmp_path, scenario)


def test_only_the_message_a_later_try_takes_stops_waiting(monkeypatch, caplog) -> None:
    caplog.set_level("WARNING", logger=ws.logger.name)
    monkeypatch.setattr(ws, "MAX_REFUSED", 2)
    client, _reader, _sent = _steering_client()
    state = _calls(client).steer
    for text in ("a", "b", "a"):
        ws.note_refused(client, STEER_ORIGIN_USER, text)
    ws.note_taken(client, "a")
    ws.note_taken(client, "never refused")
    assert state.asked_at is not None
    ws.note_taken(client, "b")
    assert state.asked_at is None
    # Past the bound a text is not known, so no later try ends the wait for it.
    assert not _said(caplog)
    for text in ("a", "b", "c"):
        ws.note_refused(client, STEER_ORIGIN_USER, text)
    [said] = _said(caplog)
    assert "over 2 refused messages wait" in said
    # A refused text can be of any length, so none is kept.
    assert all(isinstance(key, int) for key in state.refused)
    for text in ("a", "b", "c"):
        ws.note_taken(client, text)
    assert state.asked_at is not None
    # Nothing of it is left for the next refused message.
    ws.forget_refused(client)
    ws.note_refused(client, STEER_ORIGIN_USER, "d")
    ws.note_taken(client, "d")
    assert state.asked_at is None


@pytest.mark.asyncio
async def test_nothing_of_a_message_refused_for_its_size_is_kept() -> None:
    client, reader, _sent = _steering_client()
    turn = await _user_turn(client)
    text = "secret " * MAX_STEERING_TEXT_CHARS
    assert await client.steer(text) is False
    state = _calls(client).steer
    assert state.asked_at is not None and "secret" not in repr(state)
    ws.note_taken(client, text.strip())
    assert state.asked_at is None and not state.refused
    _feed(reader, _HUMAN_END, _PROMPT_END)
    await await_until(turn, what="the user turn")
    await _stop_restarted_reader(client)


@pytest.mark.parametrize("prompted", [True, False], ids=["prompted", "agent-started"])
def test_a_refused_message_past_the_bound_holds_no_later_turn(clock, caplog, prompted) -> None:
    caplog.set_level("WARNING", logger=ws.logger.name)
    client, _reader, _sent = _steering_client()
    state = _calls(client).steer
    texts = [f"message {n}" for n in range(ws.MAX_REFUSED + 1)]
    for text in texts[:-1]:
        ws.note_refused(client, STEER_ORIGIN_USER, text)
    assert not _said(caplog)
    ws.note_refused(client, STEER_ORIGIN_USER, texts[-1])
    [said] = _said(caplog)
    assert f"over {ws.MAX_REFUSED} refused messages wait" in said and "message 3" not in said
    for text in texts:
        ws.note_taken(client, text)
    # A new try does not clear the one past the bound; the turn's end and its time do.
    assert state.asked_at is not None and state.refused == {hash("")}
    ws.end_turn(client)
    if not prompted:
        clock.advance(ws.ASK_CARRY_SECS + 1)
    ws.start_dispatch(state, prompted=prompted)
    assert state.asked_at is None and not state.refused and not ws.may_end(client, state)
    ws.note_refused(client, STEER_ORIGIN_USER, "next")
    ws.note_taken(client, "next")
    assert state.asked_at is None


@pytest.mark.asyncio
async def test_a_refused_message_now_held_waits_again_only_if_it_is_not_sent() -> None:
    client, reader, sent = _steering_client()
    turn = await _user_turn(client)
    ws.note_refused(client, STEER_ORIGIN_USER, TEXT)
    _feed(reader, _update(_call(ROOT)))
    await async_wait_until(lambda: ROOT in client._active_tool_calls)
    assert await client.steer(TEXT) is True
    assert _calls(client).steer.asked_at is None
    _feed(reader, _HUMAN_END, _PROMPT_END)
    await await_until(turn, what="the user turn")
    assert sent == [] and _calls(client).steer.asked_at is not None
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
async def test_the_messages_own_turn_settles_the_wait(clock) -> None:
    client, reader, _sent = _steering_client()
    _calls(client).steer.asked_at = clock.monotonic()
    turn = await _user_turn(client)
    await async_wait_until(lambda: _calls(client).steer.asked_at is None)
    _feed(reader, _HUMAN_END, _PROMPT_END)
    await await_until(turn, what="the user turn")
    await _stop_restarted_reader(client)


# ── the shared runtime ──


def _shared(rt: Any, handle: Any) -> list[str]:
    """Make *handle* a steerable session that ran a Workflow; the texts it steers."""
    _ran_workflow(handle)
    rt._initialize_result = {"_meta": {"steering": {"supported": True}}}
    steered: list[str] = []

    async def answer(method: str, params: dict, *, on_registered, on_answered=None) -> Any:
        assert method == METHOD_SESSION_STEERING
        steered.append(params["prompt"][0]["text"])
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        on_registered(future)
        future.set_result({"outcome": "injected"})
        if on_answered is not None:
            on_answered()
        return future

    rt.send_request_for_answer = answer
    return steered


def _on(sid: str, update: dict[str, Any]) -> dict[str, Any]:
    frame = _update(update)
    return {**frame, "params": {**frame["params"], "sessionId": sid}}


async def _collect(stream: Any, events: list) -> list:
    async for event in stream:
        events.append(event)
    return events


async def _prompt_turn(rt: Any, handle: Any, events: list) -> asyncio.Future[list]:
    async def send_request(method: str, params: dict, **_: Any) -> int:
        rt._routed_requests[100] = handle.session_id
        return 100

    rt.send_request = send_request
    turn = asyncio.ensure_future(_collect(handle.prompt("go"), events))
    await async_wait_until(
        lambda: (handle.is_turn_active and handle._prompt_written) or turn.done()
    )
    return turn


_SHARED_END = {"jsonrpc": "2.0", "id": 100, "result": {"stopReason": "end_turn"}}


def test_a_shared_steer_is_refused_at_once_until_the_open_call_is_proven(
    tmp_path, harness, monkeypatch  # noqa: F811
) -> None:
    refused: list[str] = []

    async def scenario(rt, chat, _other, stdout) -> None:
        steered = _shared(rt, chat)
        turn = await _prompt_turn(rt, chat, [])
        _feed(stdout, _on("s-a", _call()))
        await async_wait_until(lambda: CALL in chat._active_tool_calls)
        # The running turn's next read clears what the note sets, so the notes are kept.
        monkeypatch.setattr(
            ws, "note_refused", lambda _reader, origin, _text: refused.append(origin)
        )
        for origin in (STEER_ORIGIN_USER, STEER_ORIGIN_AUTOMATION):
            # Its first step is its last: it never gives the event loop a turn.
            with pytest.raises(StopIteration) as answer:
                chat.steer(TEXT, origin=origin).send(None)
            assert answer.value.value is False
        assert steered == [] and refused == [STEER_ORIGIN_USER, STEER_ORIGIN_AUTOMATION]

        _append(_transcript(tmp_path, "s-a"), _use_row())
        await async_wait_until(lambda: _proven(chat))
        assert await chat.steer(TEXT) is True
        assert steered == [TEXT] and len(refused) == 2
        assert CALL in chat._active_tool_calls
        # Else the turn can read its end first, and then notes the message once more.
        await async_wait_until(lambda: chat._steers_proven)
        _feed(stdout, _SHARED_END)
        await await_until(turn, what="the shared turn")

    _run(tmp_path, scenario)


def test_a_message_refused_in_a_prompted_turn_ends_the_agents_turn_behind_it(
    tmp_path, harness  # noqa: F811
) -> None:
    async def scenario(rt, chat, _other, stdout) -> None:
        steered = _shared(rt, chat)
        shown: list = []
        prompt = await _prompt_turn(rt, chat, shown)
        _feed(stdout, _on("s-a", _call()))
        await async_wait_until(lambda: CALL in chat._active_tool_calls)
        assert await chat.steer(TEXT) is False
        # The turn reads on after the refusal, to its own end.
        said = {"type": "text", "text": "Launched."}
        _feed(stdout, _on("s-a", {"sessionUpdate": "agent_message_chunk", "content": said}))
        await async_wait_until(lambda: any(e.kind == EVENT_TEXT_CHUNK for e in shown))
        _feed(stdout, _SHARED_END)
        await await_until(prompt, what="the prompted turn")

        # An agent's next call comes before the caller has sent its queued text.
        started: list[None] = []
        assert chat.watch_agent_turns(lambda: started.append(None)) is True
        _feed(stdout, _on("s-a", _call(LATE)))
        await async_wait_until(lambda: started)
        events: list = []
        turn = asyncio.ensure_future(_collect(chat.stream_unsolicited(), events))
        _append(_transcript(tmp_path, "s-a"), _use_row(), _use_row(LATE))
        await await_until(turn, what="the agent-started turn")
        assert (events[-1].kind, events[-1].stop_reason) == (EVENT_COMPLETE, "end_turn")
        assert steered == [] and LATE in _calls(chat).open

    _run(tmp_path, scenario)


@pytest.mark.parametrize("another_waits", [False, True])
def test_a_refused_message_the_turn_then_took_ends_no_agents_turn(
    tmp_path, harness, monkeypatch, another_waits  # noqa: F811
) -> None:
    async def scenario(rt, chat, _other, stdout) -> None:
        steered = _shared(rt, chat)
        prompt = await _prompt_turn(rt, chat, [])
        _feed(stdout, _on("s-a", _call(ROOT)))
        await async_wait_until(lambda: ROOT in chat._active_tool_calls)
        for text in (TEXT, "and hurry") if another_waits else (TEXT,):
            assert await chat.steer(text) is False
        _feed(stdout, _on("s-a", _done(ROOT)))
        await async_wait_until(lambda: ROOT not in chat._active_tool_calls)
        # The caller tries again at the tool boundary, and the turn takes it.
        assert await chat.steer(TEXT) is True
        await async_wait_until(lambda: chat._steers_proven)
        _feed(stdout, _SHARED_END)
        events = await await_until(prompt, what="the prompted turn")
        assert [TEXT] == steered and any(e.kind == EVENT_STEER_CONSUMED for e in events)

        started: list[None] = []
        assert chat.watch_agent_turns(lambda: started.append(None)) is True
        _feed(stdout, _on("s-a", _call(LATE)))
        await async_wait_until(lambda: started)
        _append(_transcript(tmp_path, "s-a"), _use_row(LATE))
        turn = asyncio.ensure_future(_collect(chat.stream_unsolicited(), []))
        if not another_waits:
            await async_wait_until(lambda: _proven(chat, LATE))
            await _rounds(monkeypatch)
            assert not turn.done()
            _feed(stdout, _on("s-a", _AUTONOMOUS_END["params"]["update"]))
        events = await await_until(turn, what="the agent-started turn")
        assert (events[-1].kind, events[-1].stop_reason) == (EVENT_COMPLETE, "end_turn")

    _run(tmp_path, scenario)


def test_a_message_ends_a_shared_sessions_turn_of_agents_calls(
    tmp_path, harness  # noqa: F811
) -> None:
    async def scenario(rt, chat, _other, stdout) -> None:
        steered = _shared(rt, chat)
        started: list[None] = []
        assert chat.watch_agent_turns(lambda: started.append(None)) is True
        _feed(stdout, _on("s-a", _call()))
        await async_wait_until(lambda: started)
        events: list = []
        turn = asyncio.ensure_future(_collect(chat.stream_unsolicited(), events))
        await async_wait_until(lambda: events)
        assert await chat.steer(TEXT) is False
        _append(_transcript(tmp_path, "s-a"), _use_row())
        await await_until(turn, what="the agent-started turn")
        assert (events[-1].kind, events[-1].stop_reason) == (EVENT_COMPLETE, "end_turn")
        assert steered == [] and not chat.is_turn_active
        assert CALL in _calls(chat).open

        # An agent asks before the message's prompt starts: its turn shows the card.
        _feed(stdout, _on("s-a", _call(LATE)), _permission(LATE, "s-a"))
        await async_wait_until(lambda: chat._queue.qsize() == 2)
        _append(_transcript(tmp_path, "s-a"), _use_row(LATE), _result_row("a.txt"))
        shown: list = []
        rt.send_response = AsyncMock()
        prompt = await _prompt_turn(rt, chat, shown)
        await async_wait_until(lambda: any(e.kind == EVENT_PERMISSION_REQUEST for e in shown))
        rt.send_response.assert_not_awaited()
        await chat.approve_tool(501)
        await async_wait_until(lambda: CALL not in _calls(chat).open)
        _feed(stdout, _SHARED_END)
        await await_until(prompt, what="the message's turn")
        assert [e.tool_call_id for e in shown if e.kind == EVENT_TOOL_CALL] == [LATE]
        assert CALL in [e.tool_call_id for e in shown if e.kind == EVENT_TOOL_RESULT]

    _run(tmp_path, scenario)


@pytest.mark.parametrize("claude_code_answers", [True, False])
def test_a_stop_ends_a_shared_sessions_turn_of_agents_calls(
    tmp_path, harness, monkeypatch, claude_code_answers  # noqa: F811
) -> None:
    # The grace is read between two waits for a frame.
    monkeypatch.setattr(session_handle_dispatch, "QUEUE_POLL_SECS", DEFAULT_INTERVAL_SECS)

    async def scenario(rt, chat, other, stdout) -> None:
        _shared(rt, chat)
        rt.send_notification = AsyncMock()
        started: list[None] = []
        assert chat.watch_agent_turns(lambda: started.append(None)) is True
        _feed(stdout, _on("s-a", _call()))
        await async_wait_until(lambda: started)
        events: list = []
        turn = asyncio.ensure_future(_collect(chat.stream_unsolicited(), events))
        await async_wait_until(lambda: events)
        _append(_transcript(tmp_path, "s-a"), _use_row(), _result_row("rejected", is_error=True))
        await async_wait_until(lambda: CALL not in _calls(chat).open)

        await chat.cancel()
        [sent] = rt.send_notification.await_args_list
        assert sent.args == (METHOD_CANCEL, {"sessionId": "s-a"})
        assert not turn.done()
        if claude_code_answers:
            _ended(chat)
        else:
            chat._cancel_ts -= chat._cancel_grace_secs
        await await_until(turn, what="the stopped turn")
        reason = "cancelled" if claude_code_answers else STOP_REASON_CANCEL_UNACKED
        assert (events[-1].kind, events[-1].stop_reason) == (EVENT_COMPLETE, reason)
        assert chat.cancel_went_unacked is not claude_code_answers
        assert not _calls(other).steer.stopping

        if claude_code_answers:
            prompt = await _prompt_turn(rt, chat, [])
            _feed(stdout, _SHARED_END)
            shown = await await_until(prompt, what="the next turn")
            assert shown[-1].stop_reason == "end_turn"

    _run(tmp_path, scenario)


def test_the_watchdogs_own_cancel_is_no_stop(tmp_path, harness) -> None:  # noqa: F811
    async def scenario(rt, chat, _other, _stdout) -> None:
        _shared(rt, chat)
        rt.send_notification = AsyncMock()
        await chat.cancel(_stale_probe=True)
        assert not _calls(chat).steer.stopping

    _run(tmp_path, scenario)
