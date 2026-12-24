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

from kiro_crew.acp import workflow_agent_calls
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
    _floor_monkeypatch.setattr(workflow_agent_calls, "POLL_SECS", DEFAULT_INTERVAL_SECS)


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


def _works_again(child: str, sid: str = "s1") -> dict[str, Any]:
    """Claude gave *child*, which had ended, new work: its id stays, and the adapter reports
    the state alone (``native-subagents.js`` ``resumeChild``)."""
    frame = _agent(child, RUNNING, sid)
    for key in ("title", "description", "capabilities"):
        del frame["params"]["update"][key]
    return frame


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


async def _still_open(turn: asyncio.Future[list], reader: Any) -> None:
    """*turn* is still open after its loop decided on the state as it is now.

    Each pass of the loop calls ``release`` once, ahead of that decision and of a read that
    ends the turn on silence. So a second pass from here proves that the first one, which
    saw this state, did not end the turn.
    """
    passes = 0
    release = ws.release

    def _count(who: Any) -> None:
        nonlocal passes
        passes += who is reader
        release(who)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(ws, "release", _count)
        await async_wait_until(lambda: passes >= 2 or turn.done())
    assert not turn.done()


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
    await _still_open(turn, client)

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
    await _still_open(turn, client)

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
async def test_a_stop_does_not_wait_for_an_agent_of_a_process_that_ended() -> None:
    client, reader, _sent = _steering_client()
    turn = await _agents_turn(client, reader)
    turn.cancel()
    await asyncio.gather(turn, return_exceptions=True)
    assert ws.running_children(client) == set(AGENTS)

    client._reset_state()
    assert not ws.running_children(client)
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
    await _still_open(turn, client)
    assert written == [(METHOD_CANCEL, sid) for sid in ("s1", *AGENTS, "agent-late")]

    _feed(reader, _agent("agent-late", STOPPED))
    events = await await_until(turn, what="the stopped turn")
    assert (events[-1].kind, events[-1].stop_reason) == (EVENT_COMPLETE, "cancelled")
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
@pytest.mark.parametrize("ended", ["before the stop", "after the stop"])
async def test_an_agent_given_new_work_after_the_stop_is_stopped_again(ended: str) -> None:
    client, reader, _sent = _steering_client()
    written = _written(client)
    turn = await _agents_turn(client, reader)
    asked = ["s1", *AGENTS]
    if ended == "before the stop":
        _feed(reader, _agent(AGENTS[0], FINISHED))
        await async_wait_until(lambda: ws.running_children(client) == {AGENTS[1]})
        asked.remove(AGENTS[0])
    await client.cancel_session()
    assert written == [(METHOD_CANCEL, sid) for sid in asked]

    # Both frames can wait to be read together.
    end = [] if ended == "before the stop" else [_agent(AGENTS[0], STOPPED)]
    _feed(reader, *end, _works_again(AGENTS[0]))
    await async_wait_until(lambda: len(written) > len(asked) or turn.done())
    await _still_open(turn, client)
    # Once for its new work, and not again for the other Agent.
    assert written == [(METHOD_CANCEL, sid) for sid in (*asked, AGENTS[0])]

    _feed(reader, *(_agent(child, STOPPED) for child in AGENTS))
    events = await await_until(turn, what="the stopped turn")
    assert (events[-1].kind, events[-1].stop_reason) == (EVENT_COMPLETE, "cancelled")
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
async def test_a_second_stop_asks_an_agent_that_works_again() -> None:
    client, reader, _sent = _steering_client()
    written = _written(client)
    turn = await _agents_turn(client, reader)
    await client.cancel_session()
    _feed(reader, _agent(AGENTS[0], STOPPED), _works_again(AGENTS[0]))
    await async_wait_until(lambda: len(written) == 4)
    await client.cancel_session()
    assert written[4:] == [(METHOD_CANCEL, sid) for sid in ("s1", *AGENTS)]
    _feed(reader, *(_agent(child, STOPPED) for child in AGENTS))
    events = await await_until(turn, what="the stopped turn")
    assert events[-1].stop_reason == "cancelled"
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
async def test_a_message_ends_the_turn_of_an_agent_that_works_again() -> None:
    client, reader, _sent = _steering_client()
    turn = await _agents_turn(client, reader)
    _feed(reader, *(_agent(child, FINISHED) for child in AGENTS))
    await async_wait_until(lambda: not ws.running_children(client))
    assert await client.steer("change course") is False
    await _still_open(turn, client)
    _feed(reader, _works_again(AGENTS[0]))
    events = await await_until(turn, what="the agent-started turn")
    assert events[-1].stop_reason == "end_turn"
    assert ws.running_children(client) == {AGENTS[0]}
    await _stop_restarted_reader(client)


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", [True, False], ids=["stop", "message"])
@pytest.mark.parametrize("stamped", [True, False], ids=["stamped", "childs-session"])
async def test_an_agents_call_first_sent_as_nobodys_does_not_keep_the_turn_open(
    stop: bool, stamped: bool
) -> None:
    client, reader, _sent = _steering_client()
    _written(client)
    turn = await _agents_turn(client, reader)
    steer = client._raw_sdk.agent_calls.steer
    _feed(reader, _update(_call("toolu_eager")))
    await async_wait_until(lambda: steer.unproven == {"toolu_eager"})
    update: dict[str, Any] = {"sessionUpdate": "tool_call_update", "toolCallId": "toolu_eager"}
    if stamped:
        update["_meta"] = {"claudeCode": {"parentToolUseId": "toolu_agent"}}
    named = _update(update)
    if not stamped:
        named = {**named, "params": {**named["params"], "sessionId": AGENTS[0]}}
    _feed(reader, named)
    await async_wait_until(lambda: not steer.unproven)

    if stop:
        await client.cancel_session()
        _feed(reader, *(_agent(child, STOPPED) for child in AGENTS))
    else:
        assert await client.steer("change course") is False
    events = await await_until(turn, what="the agent-started turn")
    assert (events[-1].kind, events[-1].stop_reason) == (
        EVENT_COMPLETE,
        "cancelled" if stop else "end_turn",
    )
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
    await _still_open(turn, client)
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
    await _still_open(turn, client)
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


async def _shared_agents_work(chat: Any, stdout: asyncio.StreamReader) -> None:
    """Until a shared runtime's session has a turn the agent started waiting to be read."""
    started: list[None] = []
    assert chat.watch_agent_turns(lambda: started.append(None)) is True
    _feed(stdout, *(_agent(child, RUNNING, "s-a") for child in AGENTS), _agents_call("s-a"))
    await async_wait_until(lambda: started)


async def _shared_agents_turn(chat: Any, stdout: asyncio.StreamReader) -> asyncio.Future[list]:
    """:func:`_agents_turn` on a shared runtime's session."""
    await _shared_agents_work(chat, stdout)
    turn = asyncio.ensure_future(_collect(chat.stream_unsolicited(), []))
    await async_wait_until(lambda: ws.running_children(chat) == set(AGENTS))
    return turn


def test_a_stop_sent_at_a_shared_turns_first_event_stops_its_agents(
    tmp_path, harness  # noqa: F811
) -> None:
    """The dashboard sends the Stop pressed while the turn was being prepared there, and the
    Agents' announcements read before the turn are that first event."""

    async def scenario(rt, chat, other, stdout) -> None:
        rt.send_notification = AsyncMock()
        await _shared_agents_work(chat, stdout)
        async with contextlib.aclosing(chat.stream_unsolicited()) as events:
            await await_until(asyncio.ensure_future(anext(events)), what="the first event")
            await chat.cancel()
            turn = asyncio.ensure_future(_collect(events, []))
            await async_wait_until(lambda: rt.send_notification.await_count == 3)
            sent = [call.args for call in rt.send_notification.await_args_list]
            assert sent == [(METHOD_CANCEL, {"sessionId": sid}) for sid in ("s-a", *AGENTS)]
            _feed(stdout, *(_agent(child, STOPPED, "s-a") for child in AGENTS))
            rest = await await_until(turn, what="the stopped turn")
        assert (rest[-1].kind, rest[-1].stop_reason) == (EVENT_COMPLETE, "cancelled")

    _run(tmp_path, scenario)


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
        await _still_open(turn, chat)
        _feed(stdout, *(_agent(child, STOPPED, "s-a") for child in AGENTS))
        events = await await_until(turn, what="the stopped turn")
        assert (events[-1].kind, events[-1].stop_reason) == (EVENT_COMPLETE, "cancelled")
        assert chat.cancel_went_unacked is False
        assert not ws.running_children(other)

    _run(tmp_path, scenario)


def test_a_shared_sessions_agent_given_new_work_after_the_stop_is_stopped_again(
    tmp_path, harness  # noqa: F811
) -> None:
    async def scenario(rt, chat, other, stdout) -> None:
        rt.send_notification = AsyncMock()
        turn = await _shared_agents_turn(chat, stdout)
        _feed(stdout, _agent(AGENTS[0], FINISHED, "s-a"))
        await async_wait_until(lambda: ws.running_children(chat) == {AGENTS[1]})
        await chat.cancel()
        _feed(stdout, _works_again(AGENTS[0], "s-a"))
        await async_wait_until(lambda: rt.send_notification.await_count > 2 or turn.done())
        sent = [call.args[1]["sessionId"] for call in rt.send_notification.await_args_list]
        assert sent == ["s-a", AGENTS[1], AGENTS[0]]
        _feed(stdout, *(_agent(child, STOPPED, "s-a") for child in AGENTS))
        events = await await_until(turn, what="the stopped turn")
        assert (events[-1].kind, events[-1].stop_reason) == (EVENT_COMPLETE, "cancelled")

    _run(tmp_path, scenario)
