"""A Stop, or a person's message, while only background Agents work, on claude.

Claude's own part is over and a background Agent's frames run a turn the agent started. No
prompt is open to be answered ``cancelled``, and the interrupt of a ``session/cancel``
naming the session spares such an Agent, so the Stop also stops each one by its own id and
the turn ends once they reported it. ``kiro_crew.acp.workflow_steer`` holds the rules, for
``AcpClient`` and the shared runtime's handle alike. The frames have the shape
claude-agent-acp 0.115.0 sends, and no process runs.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from test_acp_client_agent_started_turns import (
    _HUMAN_END,
    _PROMPT_END,
    _chunk,
    _feed,
    _handed_off,
    _steering_client,
    _stop_restarted_reader,
    _update,
    _user_turn,
)
from test_claude_shared_runtime import harness  # noqa: F401  (fixture, by name)
from test_claude_shared_surfaces import _run
from test_claude_workflow_agent_calls import _call

from kiro_crew.acp import workflow_steer as ws
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.client_transport import _AGENT_STARTED_REQUEST_ID
from kiro_crew.acp.types import EVENT_COMPLETE, METHOD_CANCEL
from kiro_crew.testing.wait import (
    DEFAULT_INTERVAL_SECS,
    FALLBACK_TIMEOUT_SECS,
    async_wait_until,
    await_until,
    default_timeout,
)

AGENTS = ("agent-1", "agent-2")
RUNNING = {"state": "running"}
STOPPED = {"state": "idle", "stopReason": "cancelled"}
FINISHED = {"state": "idle", "stopReason": "end_turn"}


@pytest.fixture(autouse=True)
def _short_quiet(_floor_monkeypatch) -> None:
    _floor_monkeypatch.setattr(ws, "QUIET_SECS", DEFAULT_INTERVAL_SECS)
    _floor_monkeypatch.setattr(ws, "STOP_POLL_SECS", DEFAULT_INTERVAL_SECS)


def _agent(child: str, state: dict[str, Any], sid: str = "s1") -> dict[str, Any]:
    frame = _update(
        {
            "sessionUpdate": "subagent_update",
            "sessionId": child,
            "title": "general-purpose",
            "description": f"task of {child}",
            "capabilities": {"cancel": {}},
            "state": state,
        }
    )
    return {**frame, "params": {**frame["params"], "sessionId": sid}}


def _agents_call(sid: str = "s1") -> dict[str, Any]:
    """A background Agent's tool call: it names its Agent call, and starts a turn."""
    call = _call()
    call["_meta"]["claudeCode"]["parentToolUseId"] = "toolu_agent"
    frame = _update(call)
    return {**frame, "params": {**frame["params"], "sessionId": sid}}


def _written(client: AcpClient) -> list[tuple[str, str]]:
    """The method and session id of each frame *client* writes straight to the process."""
    frames: list[tuple[str, str]] = []

    def write(data: bytes) -> None:
        frame = json.loads(data)
        frames.append((frame["method"], frame["params"]["sessionId"]))

    client._process.stdin = SimpleNamespace(write=write, drain=AsyncMock())
    return frames


async def _collect(stream: Any, events: list) -> list:
    async with contextlib.aclosing(stream) as opened:
        async for event in opened:
            events.append(event)
    return events


async def _agents_turn(client: AcpClient, reader: asyncio.StreamReader) -> asyncio.Future[list]:
    """A turn the agent started, read until both Agents are known to run."""
    running = [_agent(child, RUNNING) for child in AGENTS]
    await _handed_off(client, reader, *running, _agents_call())
    turn = asyncio.ensure_future(_collect(client.stream_unsolicited(timeout=default_timeout()), []))
    await async_wait_until(lambda: ws.running_children(client) == set(AGENTS) or turn.done())
    assert not turn.done()
    return turn


async def _still_open(turn: asyncio.Future[list]) -> None:
    """*turn* outlives several quiet times."""
    done, _ = await asyncio.wait({turn}, timeout=DEFAULT_INTERVAL_SECS * 20)
    assert not done


@pytest.mark.asyncio
async def test_a_stop_stops_each_background_agent_and_ends_the_turn() -> None:
    client, reader, _sent = _steering_client()
    written = _written(client)
    turn = await _agents_turn(client, reader)

    await client.cancel_session()
    assert written == [(METHOD_CANCEL, sid) for sid in ("s1", *AGENTS)]
    _feed(reader, _agent(AGENTS[0], STOPPED))
    await async_wait_until(lambda: ws.running_children(client) == {AGENTS[1]})
    # The other one has not reported its end.
    await _still_open(turn)

    _feed(reader, _agent(AGENTS[1], STOPPED))
    events = await await_until(turn, what="the stopped turn")
    assert (events[-1].kind, events[-1].stop_reason) == (EVENT_COMPLETE, "cancelled")

    # The same process and session take the next message.
    turn2 = await _user_turn(client)
    _feed(reader, _chunk("still here"), _HUMAN_END, _PROMPT_END)
    events = await await_until(turn2, what="the next turn")
    assert events[-1].stop_reason == "end_turn"
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
async def test_an_agent_that_finished_just_before_the_stop_gets_time_to_wake_claude(
    monkeypatch,
) -> None:
    monkeypatch.setattr(ws, "STOP_SETTLE_SECS", FALLBACK_TIMEOUT_SECS)
    client, reader, _sent = _steering_client()
    _written(client)
    turn = await _agents_turn(client, reader)
    await client.cancel_session()
    _feed(reader, _agent(AGENTS[0], STOPPED), _agent(AGENTS[1], FINISHED))
    await async_wait_until(lambda: not ws.running_children(client))
    await _still_open(turn)

    monkeypatch.setattr(ws, "STOP_SETTLE_SECS", 0.0)
    events = await await_until(turn, what="the stopped turn")
    assert events[-1].stop_reason == "cancelled"
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
async def test_a_stop_after_the_last_agent_ended_still_ends_the_turn() -> None:
    client, reader, _sent = _steering_client()
    written = _written(client)
    turn = await _agents_turn(client, reader)
    _feed(reader, *(_agent(child, STOPPED) for child in AGENTS))
    await async_wait_until(lambda: not ws.running_children(client))

    await client.cancel_session()
    assert written == [(METHOD_CANCEL, "s1")]
    events = await await_until(turn, what="the stopped turn")
    assert (events[-1].kind, events[-1].stop_reason) == (EVENT_COMPLETE, "cancelled")
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
async def test_an_agent_first_reported_after_the_stop_is_stopped_too() -> None:
    client, reader, _sent = _steering_client()
    written = _written(client)
    turn = await _agents_turn(client, reader)

    await client.cancel_session()
    _feed(reader, _agent("agent-late", RUNNING))
    _feed(reader, *(_agent(child, STOPPED) for child in AGENTS))
    await async_wait_until(lambda: ws.running_children(client) == {"agent-late"})
    await _still_open(turn)
    assert written == [(METHOD_CANCEL, sid) for sid in ("s1", *AGENTS, "agent-late")]

    _feed(reader, _agent("agent-late", STOPPED))
    events = await await_until(turn, what="the stopped turn")
    assert (events[-1].kind, events[-1].stop_reason) == (EVENT_COMPLETE, "cancelled")
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
async def test_the_cancel_after_a_provider_error_spares_the_agents() -> None:
    client, reader, _sent = _steering_client()
    written = _written(client)
    turn = await _agents_turn(client, reader)

    await client.cancel_session(recovery=True)
    assert written == [(METHOD_CANCEL, "s1")]
    assert not client._raw_sdk.agent_calls.steer.stopping_children
    turn.cancel()
    await asyncio.gather(turn, return_exceptions=True)
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
async def test_a_message_ends_the_turn_and_the_agents_go_on() -> None:
    client, reader, sent = _steering_client()
    written = _written(client)
    turn = await _agents_turn(client, reader)

    assert await client.steer("change course") is False
    events = await await_until(turn, what="the agent-started turn")
    assert (events[-1].kind, events[-1].stop_reason) == (EVENT_COMPLETE, "end_turn")
    assert written == [] and sent == []
    assert ws.running_children(client) == set(AGENTS)
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
@pytest.mark.parametrize("ran_workflow", [False, True])
async def test_a_message_waits_once_the_last_agent_ended(ran_workflow: bool) -> None:
    """Claude is about to read the Agents' results, and says nothing until it does. A
    Workflow that ended earlier in the session changes nothing."""
    client, reader, _sent = _steering_client()
    turn = await _agents_turn(client, reader)
    if ran_workflow:
        client._raw_sdk.tasks["wf"] = SimpleNamespace(  # type: ignore[assignment]
            workflow=object(), ended="completed"
        )
    _feed(reader, *(_agent(child, FINISHED) for child in AGENTS))
    await async_wait_until(lambda: not ws.running_children(client))
    assert await client.steer("change course") is False
    await _still_open(turn)
    turn.cancel()
    await asyncio.gather(turn, return_exceptions=True)
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
async def test_a_message_waits_while_claude_itself_works() -> None:
    client, reader, _sent = _steering_client()
    turn = await _agents_turn(client, reader)
    _feed(reader, _chunk("One agent is done."))
    await async_wait_until(lambda: client._raw_sdk.agent_calls.steer.root_worked)
    assert await client.steer("change course") is False
    await _still_open(turn)
    turn.cancel()
    await asyncio.gather(turn, return_exceptions=True)
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
async def test_a_stop_of_a_prompts_turn_leaves_background_agents_alone() -> None:
    client, reader, _sent = _steering_client()
    written = _written(client)
    turn = await _user_turn(client)
    _feed(reader, _agent(AGENTS[0], RUNNING))
    await async_wait_until(lambda: ws.running_children(client) == {AGENTS[0]})

    await client.cancel_session()
    assert written == [(METHOD_CANCEL, "s1")]
    _feed(reader, {"jsonrpc": "2.0", "id": 8, "result": {"stopReason": "cancelled"}})
    events = await await_until(turn, what="the stopped turn")
    assert events[-1].stop_reason == "cancelled"
    await _stop_restarted_reader(client)


async def _shared_agents_turn(chat: Any, stdout: asyncio.StreamReader) -> asyncio.Future[list]:
    """:func:`_agents_turn` on a shared runtime's session."""
    started: list[None] = []
    assert chat.watch_agent_turns(lambda: started.append(None)) is True
    _feed(stdout, *(_agent(child, RUNNING, "s-a") for child in AGENTS), _agents_call("s-a"))
    await async_wait_until(lambda: started)
    turn = asyncio.ensure_future(_collect(chat.stream_unsolicited(), []))
    await async_wait_until(lambda: ws.running_children(chat) == set(AGENTS))
    return turn


def test_a_shared_sessions_cancel_nobody_asked_for_spares_the_agents(
    tmp_path, harness  # noqa: F811
) -> None:
    async def scenario(rt, chat, other, stdout) -> None:
        rt.send_notification = AsyncMock()
        turn = await _shared_agents_turn(chat, stdout)

        stalled = chat._end_stalled_tool("hung", "no output", 1.0, req_id=_AGENT_STARTED_REQUEST_ID)
        events = await _collect(stalled, [])
        assert events[-1].kind == EVENT_COMPLETE
        sent = [call.args for call in rt.send_notification.await_args_list]
        assert sent == [(METHOD_CANCEL, {"sessionId": "s-a"})]
        assert not chat._raw_sdk.agent_calls.steer.stopping_children
        turn.cancel()
        await asyncio.gather(turn, return_exceptions=True)

    _run(tmp_path, scenario)


def test_a_stop_ends_a_shared_sessions_turn_of_background_agents(
    tmp_path, harness  # noqa: F811
) -> None:
    async def scenario(rt, chat, other, stdout) -> None:
        rt.send_notification = AsyncMock()
        turn = await _shared_agents_turn(chat, stdout)

        await chat.cancel()
        sent = [call.args for call in rt.send_notification.await_args_list]
        assert sent == [(METHOD_CANCEL, {"sessionId": sid}) for sid in ("s-a", *AGENTS)]
        await _still_open(turn)
        _feed(stdout, *(_agent(child, STOPPED, "s-a") for child in AGENTS))
        events = await await_until(turn, what="the stopped turn")
        assert (events[-1].kind, events[-1].stop_reason) == (EVENT_COMPLETE, "cancelled")
        assert chat.cancel_went_unacked is False
        assert not ws.running_children(other)

    _run(tmp_path, scenario)
