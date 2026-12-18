"""Google Antigravity's step-error flush and the unasked-call tripwire.

After a step error Antigravity 1.4.4 reports every call still open as ``failed``; a call
Crew allowed that was still running then re-opens under the same id and completes once.
That completion is the allowed call itself and must not stop the harness, while every
call that was never asked, was denied, completed before Crew answered, or completes a
second time still does. The shapes (``_call``, ``_end``, ``_ask``, ``_feed``) and the
armed client are the ones the tripwire tests in ``test_acp_antigravity_backend`` use.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_acp_antigravity_backend import (  # noqa: F401 - ``unasked`` is a fixture
    _approved,
    _ask,
    _call,
    _end,
    _feed,
    _frame,
    _tripped,
    unasked,
)

from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.transport_errors import AcpToolGateUnroutable
from kiro_crew.acp.types import JsonRpcMessage
from kiro_crew.agent_sdk.backends import ACP_BACKEND_MIMOCODE

_FIXTURE = Path(__file__).parent / "fixtures/acp_frames/antigravity/turn-live-step-error.jsonl"


def _reopen(call_id: str) -> JsonRpcMessage:
    """Antigravity's re-announce of a flushed call: a fresh ``tool_call``, same id."""
    return _frame(
        {
            "sessionUpdate": "tool_call",
            "toolCallId": call_id,
            "title": "echo run; sleep 8; echo done",
            "kind": "execute",
            "status": "in_progress",
            "rawInput": {"command_line": "echo run; sleep 8; echo done"},
        }
    )


async def _allowed_and_flushed(client: AcpClient, call_id: str = "call-1") -> None:
    await _feed(client, _call(call_id, "execute"), _ask(call_id, "execute"))
    _approved(client)
    await _feed(client, _end(call_id, "failed"))


async def _feed_unstopped(client: AcpClient, *frames: JsonRpcMessage) -> None:
    """Feed frames the harness must survive: a stop fails the test as a judgement."""
    try:
        await _feed(client, *frames)
    except AcpToolGateUnroutable as stopped:
        pytest.fail(f"the harness was stopped: {stopped}")


def _fixture_frames() -> list[dict]:
    lines = _FIXTURE.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines[1:]]


def test_the_capture_shows_one_ask_two_terminal_frames_and_a_reopen_for_one_call() -> None:
    """The premise, read off the live wire: the allowed command is asked about once,
    flushed ``failed`` when the denied write errors, re-opened, and completed."""
    seen: list[str] = []
    for raw in _fixture_frames():
        params = raw.get("params") or {}
        if raw.get("method") == "session/request_permission":
            if params["toolCall"]["toolCallId"] == "call-1":
                seen.append("ask")
            continue
        update = params.get("update") or {}
        if update.get("toolCallId") == "call-1":
            seen.append(f"{update['sessionUpdate']}:{update.get('status')}")
    assert seen == [
        "tool_call:pending",
        "ask",
        "tool_call_update:in_progress",
        "tool_call_update:failed",
        "tool_call:in_progress",
        "tool_call_update:completed",
    ]


@pytest.mark.asyncio
async def test_the_recorded_step_error_turn_trips_no_tripwire(unasked) -> None:  # noqa: F811
    """Every frame of the live capture, answered as the capture's client answered:
    the commands allowed, the new-file write denied."""
    build, audited = unasked
    client = build()
    for raw in _fixture_frames():
        msg = JsonRpcMessage.from_dict(raw)
        if msg.method not in ("session/update", "session/request_permission"):
            continue
        await _feed_unstopped(client, msg)
        if msg.method == "session/request_permission":
            if raw["params"]["toolCall"]["kind"] == "edit":
                await client.reject_tool(msg.id)
            else:
                _approved(client, msg.id)
    client._kill_process.assert_not_awaited()
    assert audited == []


@pytest.mark.asyncio
async def test_an_allowed_call_flushed_then_completed_is_left_alone(unasked) -> None:  # noqa: F811
    build, audited = unasked
    client = build()
    await _allowed_and_flushed(client)
    await _feed_unstopped(client, _reopen("call-1"), _end("call-1"))
    client._kill_process.assert_not_awaited()
    assert audited == []


@pytest.mark.asyncio
async def test_an_allowed_call_flushed_twice_then_completed_is_left_alone(
    unasked,  # noqa: F811
) -> None:
    build, audited = unasked
    client = build()
    await _allowed_and_flushed(client)
    await _feed_unstopped(client, _reopen("call-1"), _end("call-1", "failed"))
    await _feed_unstopped(client, _reopen("call-1"), _end("call-1"))
    client._kill_process.assert_not_awaited()
    assert audited == []


@pytest.mark.asyncio
async def test_a_second_completion_after_the_flush_ends_the_session(unasked) -> None:  # noqa: F811
    build, audited = unasked
    client = build()
    await _allowed_and_flushed(client)
    await _feed_unstopped(client, _reopen("call-1"), _end("call-1"))
    assert audited == []
    with pytest.raises(AcpToolGateUnroutable, match="without asking Kiro Crew's gate"):
        await _feed(client, _reopen("call-1"), _end("call-1"))
    _tripped(audited, "call-1")


@pytest.mark.asyncio
async def test_a_never_asked_call_flushed_then_completed_ends_the_session(
    unasked,  # noqa: F811
) -> None:
    build, audited = unasked
    client = build()
    await _feed(client, _call("call-1", "execute"), _end("call-1", "failed"))
    with pytest.raises(AcpToolGateUnroutable, match="without asking Kiro Crew's gate"):
        await _feed(client, _reopen("call-1"), _end("call-1"))
    _tripped(audited, "call-1")


@pytest.mark.asyncio
async def test_a_denied_call_flushed_then_completed_ends_the_session(unasked) -> None:  # noqa: F811
    build, audited = unasked
    client = build()
    await _feed(client, _call("call-1", "execute"), _ask("call-1", "execute"))
    await client.reject_tool(7)
    await _feed(client, _end("call-1", "failed"))
    with pytest.raises(AcpToolGateUnroutable):
        await _feed(client, _reopen("call-1"), _end("call-1"))
    _tripped(audited, "call-1")


@pytest.mark.asyncio
async def test_a_call_flushed_before_crew_answered_then_completed_ends_the_session(
    unasked,  # noqa: F811
) -> None:
    build, audited = unasked
    client = build()
    await _feed(
        client, _call("call-1", "execute"), _ask("call-1", "execute"), _end("call-1", "failed")
    )
    with pytest.raises(AcpToolGateUnroutable):
        await _feed(client, _reopen("call-1"), _end("call-1"))
    _tripped(audited, "call-1")


@pytest.mark.asyncio
async def test_a_flushed_call_asked_again_and_denied_ends_the_session(
    unasked,  # noqa: F811
) -> None:
    build, audited = unasked
    client = build()
    await _allowed_and_flushed(client)
    await _feed(client, _reopen("call-1"), _ask("call-1", "execute", request_id=8))
    await client.reject_tool(8)
    with pytest.raises(AcpToolGateUnroutable, match="DENIED"):
        await _feed(client, _end("call-1"))
    _tripped(audited, "call-1", "ran_despite_deny")


@pytest.mark.asyncio
async def test_a_flushed_call_asked_again_and_unanswered_ends_the_session(
    unasked,  # noqa: F811
) -> None:
    build, audited = unasked
    client = build()
    await _allowed_and_flushed(client)
    with pytest.raises(AcpToolGateUnroutable, match="before Kiro Crew answered"):
        await _feed(
            client, _reopen("call-1"), _ask("call-1", "execute", request_id=8), _end("call-1")
        )
    _tripped(audited, "call-1", "ran_before_answer")


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["denied", "unanswered"])
async def test_a_flushed_call_refused_on_a_fresh_ask_then_failed_ends_the_session(
    unasked, answer: str  # noqa: F811
) -> None:
    """A ``failed`` that ends a fresh ask Crew refused or never answered drops the
    record the first flush left, so the next completion is an unasked call."""
    build, audited = unasked
    client = build()
    await _allowed_and_flushed(client)
    await _feed(client, _reopen("call-1"), _ask("call-1", "execute", request_id=8))
    if answer == "denied":
        await client.reject_tool(8)
    await _feed(client, _end("call-1", "failed"))
    with pytest.raises(AcpToolGateUnroutable, match="without asking Kiro Crew's gate"):
        await _feed(client, _reopen("call-1"), _end("call-1"))
    _tripped(audited, "call-1")


@pytest.mark.asyncio
async def test_mimocode_still_stops_on_the_same_flush_frames(unasked) -> None:  # noqa: F811
    build, audited = unasked
    client = build(ACP_BACKEND_MIMOCODE)
    client._unasked_shell_tripwire = True
    await _allowed_and_flushed(client)
    with pytest.raises(AcpToolGateUnroutable, match="without asking Kiro Crew's gate"):
        await _feed(client, _reopen("call-1"), _end("call-1"))
    client._kill_process.assert_awaited_once_with(force=True)
    assert [row["outcome"] for row in audited] == ["ran_without_gate"]
    assert audited[0]["metadata"]["backend"] == ACP_BACKEND_MIMOCODE


@pytest.mark.asyncio
async def test_an_unarmed_antigravity_client_is_untouched_by_the_flush_frames(
    unasked,  # noqa: F811
) -> None:
    build, audited = unasked
    client = build()
    client._unasked_shell_tripwire = False
    await _allowed_and_flushed(client)
    await _feed(client, _reopen("call-1"), _end("call-1"), _reopen("call-1"), _end("call-1"))
    client._kill_process.assert_not_awaited()
    assert audited == []
