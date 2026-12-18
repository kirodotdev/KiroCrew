"""A turn the agent starts while a between-turn request wait reads stdout still reaches the chat.

On the per-chat claude client a request wait between turns (an effort or model
write through ``set_config_option``) claims stdout and stops the idle reader.
A turn Claude Code starts on its own (a ``run_in_background`` command exited)
can begin while that wait reads, with no hand-off pending yet. Its frames must
be kept for the restarted idle reader to hand off, not filed in
``_mcp_notifications``, which no turn reads. Everything a claim reads that does
not start such a turn keeps the wait's own handling.

These drive ``AcpClient`` over a real ``asyncio.StreamReader`` and the real
``set_config_option``. Counts, not clocks: every wait is on a signal under the
shared fallback bound.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, await_until

_OPTIONS = [{"id": "effort", "currentValue": "high", "options": []}]


def _client(on_turn=None) -> tuple[AcpClient, asyncio.StreamReader, MagicMock]:
    client = AcpClient(acp_backend="claude")
    # The claude adapter's spawn step does this (ClaudeLaunch.resolve_spawn).
    client._install_idle_reader()
    reader = asyncio.StreamReader()
    proc = MagicMock()
    proc.stdout = reader
    proc.stdin = MagicMock()
    proc.stdin.drain = AsyncMock()
    proc.stdin.is_closing = MagicMock(return_value=False)
    proc.returncode = None
    client._process = proc
    client._session_id = "s1"
    client.on_agent_turn = on_turn
    return client, reader, proc


def _feed(reader: asyncio.StreamReader, *frames: dict) -> None:
    for frame in frames:
        reader.feed_data((json.dumps(frame) + "\n").encode())


def _update(update: dict) -> dict:
    return {
        "jsonrpc": "2.0",
        "method": "session/update",
        "params": {"sessionId": "s1", "update": update},
    }


def _chunk(text: str) -> dict:
    return _update(
        {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}
    )


# The usage_update claude-agent-acp closes a cycle Claude Code ran on its own with.
_AUTONOMOUS_END = _update(
    {
        "sessionUpdate": "usage_update",
        "used": 10,
        "size": 100,
        "_meta": {"_claude/origin": {"kind": "task-notification", "runId": "r"}},
    }
)
_SESSION_INFO = _update({"sessionUpdate": "session_info_update", "title": "probe"})
_PERMISSION = {
    "jsonrpc": "2.0",
    "id": 900,
    "method": "session/request_permission",
    "params": {"sessionId": "s1", "toolCall": {"toolCallId": "t1"}, "options": []},
}
_REPLY = "The build finished: 412 tests passed."


async def _parked(reader: asyncio.StreamReader) -> None:
    await async_wait_until(lambda: reader._waiter is not None, describe=lambda: "a reader parked")


async def _write_effort_while(client: AcpClient, reader: asyncio.StreamReader, *frames: dict):
    """Run an effort write between turns; *frames* arrive before its answer."""
    req_id = client._next_id
    write = asyncio.ensure_future(client.set_config_option("effort", "high"))
    # The write claims stdout: the idle reader stops and the wait reads.
    await async_wait_until(
        lambda: client._stdout_claims == 1 and reader._waiter is not None,
        describe=lambda: "the effort write's wait to read stdout",
    )
    _feed(reader, *frames, {"jsonrpc": "2.0", "id": req_id, "result": {"configOptions": _OPTIONS}})
    await await_until(write, what="the effort write to return")
    # The released claim restarts the idle reader; once it has read what is
    # buffered it either handed a turn off (and exited) or waits on stdout again.
    await async_wait_until(
        lambda: client._stdout_claims == 0
        and (
            client._idle_reader is None or client._idle_reader.done() or reader._waiter is not None
        ),
        describe=lambda: "the restarted idle reader to settle",
    )


def _filed(client: AcpClient) -> list[str]:
    return [m.params["update"]["sessionUpdate"] for m in client._mcp_notifications]


async def _streamed(client: AcpClient) -> list:
    async with contextlib.aclosing(
        client.stream_unsolicited(timeout=FALLBACK_TIMEOUT_SECS)
    ) as stream:
        return [event async for event in stream]


async def _stop(client: AcpClient) -> None:
    await async_wait_until(lambda: client._stdout_claims == 0, describe=lambda: "claims released")
    await client._stop_idle_reader()


@pytest.mark.asyncio
async def test_a_turn_the_agent_starts_during_an_effort_write_is_handed_to_the_chat() -> None:
    turns: list[AcpClient] = []
    client, reader, _proc = _client(turns.append)
    client._maybe_start_idle_reader()
    await _parked(reader)

    # A background command exits: Claude Code's own cycle streams before the
    # adapter answers the write.
    await _write_effort_while(client, reader, _chunk(_REPLY), _AUTONOMOUS_END)

    assert turns == [
        client
    ], f"on_agent_turn never fired; filed where no turn reads: {_filed(client)}"
    assert client.has_pending_agent_turn() is True
    # The write still got its own answer.
    assert client._acp_config_options == _OPTIONS
    events = await _streamed(client)
    assert [e.text for e in events if e.kind == EVENT_TEXT_CHUNK] == [_REPLY]
    assert events[-1].kind == EVENT_COMPLETE
    assert client._mcp_notifications == []
    await _stop(client)


@pytest.mark.asyncio
async def test_a_turn_started_during_a_write_after_an_earlier_turn_is_handed_off_too() -> None:
    turns: list[AcpClient] = []
    client, reader, _proc = _client(turns.append)
    client._maybe_start_idle_reader()
    _feed(reader, _chunk("first"), _AUTONOMOUS_END)
    await async_wait_until(lambda: len(turns) == 1, describe=lambda: "the first hand-off")
    assert [e.text for e in await _streamed(client) if e.kind == EVENT_TEXT_CHUNK] == ["first"]
    await async_wait_until(
        lambda: client._stdout_claims == 0
        and client._idle_reader is not None
        and reader._waiter is not None,
        describe=lambda: "the idle reader to watch again",
    )

    await _write_effort_while(client, reader, _chunk(_REPLY), _AUTONOMOUS_END)

    assert turns == [client, client], f"the second turn was filed: {_filed(client)}"
    events = await _streamed(client)
    assert [e.text for e in events if e.kind == EVENT_TEXT_CHUNK] == [_REPLY]
    assert events[-1].kind == EVENT_COMPLETE
    assert client._mcp_notifications == []
    await _stop(client)


@pytest.mark.asyncio
async def test_a_permission_request_that_starts_the_turn_during_the_write_keeps_its_place() -> None:
    turns: list[AcpClient] = []
    client, reader, proc = _client(turns.append)
    client._maybe_start_idle_reader()
    await _parked(reader)
    writes_before = proc.stdin.write.call_count

    await _write_effort_while(client, reader, _PERMISSION, _chunk(_REPLY))

    assert turns == [client]
    # The whole turn waits for the turn that shows it, in arrival order; the
    # request is not answered here.
    assert [m.method for m in client._buffer] == ["session/request_permission", "session/update"]
    assert client._buffer[0].id == 900
    assert client._mcp_notifications == []
    assert proc.stdin.write.call_count == writes_before + 1  # the write's own request only
    await _stop(client)


@pytest.mark.asyncio
async def test_frames_that_start_no_turn_during_the_write_keep_the_waits_handling() -> None:
    turns: list[AcpClient] = []
    client, reader, _proc = _client(turns.append)
    client._maybe_start_idle_reader()
    await _parked(reader)

    # An end marker before any activity closes nothing, and a state report is no turn.
    await _write_effort_while(client, reader, _AUTONOMOUS_END, _SESSION_INFO)

    assert _filed(client) == ["usage_update", "session_info_update"]
    assert turns == []
    assert list(client._buffer) == []
    await _stop(client)


@pytest.mark.parametrize("case", ["prompt in flight", "turn not done"])
@pytest.mark.asyncio
async def test_a_claim_inside_a_prompt_holds_nothing(case: str) -> None:
    turns: list[AcpClient] = []
    client, reader, _proc = _client(turns.append)
    client._maybe_start_idle_reader()
    await _parked(reader)
    # That prompt's turn reads these frames as its own.
    if case == "prompt in flight":
        client._prompts_in_flight += 1
    else:
        client._turn_done.clear()

    await _write_effort_while(client, reader, _chunk(_REPLY), _AUTONOMOUS_END)

    assert _filed(client) == ["agent_message_chunk", "usage_update"]
    assert turns == []
    await _stop(client)


@pytest.mark.asyncio
async def test_a_session_nothing_hands_a_turn_to_holds_nothing() -> None:
    client, reader, _proc = _client(on_turn=None)

    await _write_effort_while(client, reader, _chunk(_REPLY), _AUTONOMOUS_END)

    assert client._idle_reader is None
    assert _filed(client) == ["agent_message_chunk", "usage_update"]
    assert list(client._buffer) == []


@pytest.mark.asyncio
async def test_a_turn_that_starts_after_the_answer_is_handed_off_by_the_idle_reader() -> None:
    turns: list[AcpClient] = []
    client, reader, _proc = _client(turns.append)
    client._maybe_start_idle_reader()
    await _parked(reader)

    await _write_effort_while(client, reader)
    assert turns == []
    _feed(reader, _chunk(_REPLY), _AUTONOMOUS_END)
    await async_wait_until(lambda: len(turns) == 1, describe=lambda: "the idle reader to hand off")

    events = await _streamed(client)
    assert [e.text for e in events if e.kind == EVENT_TEXT_CHUNK] == [_REPLY]
    assert events[-1].kind == EVENT_COMPLETE
    assert client._mcp_notifications == []
    await _stop(client)


@pytest.mark.asyncio
async def test_a_fresh_conversation_resets_close_wait_holds_none_of_the_closing_sessions_turn(
    monkeypatch,
) -> None:
    """The closing session's frames get the close wait's own handling, as on main."""
    from kiro_crew.acp import client as client_facade
    from kiro_crew.acp import kas_env_launch

    turns: list[AcpClient] = []
    client, reader, _proc = _client(turns.append)
    client._maybe_start_idle_reader()
    await _parked(reader)
    # Old bridges put an await between the close answer and the buffer clear.
    client._crew_bridge_snapshots = ["old-bridge"]
    monkeypatch.setattr(kas_env_launch, "discard_batch", lambda agents, written: None)
    spec_checks: list[object] = []
    monkeypatch.setattr(client_facade, "require_unchanged_derived_spec", spec_checks.append)
    seen_at_new_session: list[tuple[int, bool]] = []

    async def new_session() -> dict:
        seen_at_new_session.append((len(turns), client.has_pending_agent_turn()))
        return {"sessionId": "s2"}

    for name in (
        "_seed_session_settings",
        "_prepare_claude_side_read_denies",
        "_prepare_session_mcp",
        "_prepare_claude_held_asks",
        "_persist_advertised_models_if_changed",
        "_reseed_after_capture",
        "_pin_claude_starting_mode",
        "confirm_member_projection",
        "_apply_startup_model",
        "_apply_claude_requested_mode",
        "_drain_notifications",
        "_restore_claude_asking_mode_if_due",
    ):
        setattr(client, name, AsyncMock())
    client._start_mount_check = MagicMock()  # type: ignore[method-assign]
    client._new_session_following_substitution = new_session  # type: ignore[method-assign]

    close_id = client._next_id
    reset = asyncio.ensure_future(client.new_conversation())
    await async_wait_until(
        lambda: client._stdout_claims == 1 and reader._waiter is not None,
        describe=lambda: "the close wait to read stdout",
    )
    # The closing session's own cycle streams before the adapter answers the close.
    _feed(reader, _chunk(_REPLY), _AUTONOMOUS_END, {"jsonrpc": "2.0", "id": close_id, "result": {}})
    await await_until(reset, what="the fresh-conversation reset to return")

    assert seen_at_new_session == [(0, False)]
    assert turns == []
    assert client.has_pending_agent_turn() is False
    assert client._session_id == "s2"
    # The facade patch reached the reset's own derived-spec check.
    assert spec_checks == [None]
    await _stop(client)
