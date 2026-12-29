"""A ``tool_call`` that already carries a terminal status (``ACP_BACKENDS_SETTLED_TOOL_CALL``).

claude-agent-acp sends a sub-agent launch that fails, and a ``SendMessage`` it does
not deliver to a child, as one such ``tool_call`` with no ``tool_call_update`` after
it, so on a member that frame is the call's result as well as its start, on both
transports. pi and KAS follow such a frame with a terminal ``tool_call_update``,
whose status is the one to read, so the frame stays a start alone there.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew.acp._dispatch_parts.session_update_parser import parse_session_update
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.types import (
    EVENT_TOOL_CALL,
    EVENT_TOOL_RESULT,
    METHOD_SESSION_UPDATE,
    JsonRpcMessage,
)
from kiro_crew.agent_sdk import backends
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_PI

SESSION = "sess-1"
_PI_LOAD = Path(__file__).parent / "fixtures" / "acp_frames" / "pi" / "session-load-live.jsonl"


def _settled(status: str = "failed", tool_call_id: str = "tc1") -> dict[str, Any]:
    return {
        "sessionUpdate": "tool_call",
        "toolCallId": tool_call_id,
        "name": "Agent",
        "title": "Agent",
        "kind": "think",
        "status": status,
        "rawInput": {"description": "review", "subagent_type": "no-such-type"},
        "content": [
            {"type": "content", "content": {"type": "text", "text": "Agent type not found"}}
        ],
        "_meta": {"claudeCode": {"toolName": "Agent"}},
    }


def _msg(update: dict[str, Any]) -> JsonRpcMessage:
    msg = JsonRpcMessage(
        method=METHOD_SESSION_UPDATE, params={"sessionId": SESSION, "update": update}
    )
    msg.fanout_no_owner = False
    return msg


def _client(backend: str = ACP_BACKEND_CLAUDE) -> AcpClient:
    client = AcpClient(acp_backend=backend)
    client._session_id = SESSION
    return client


def _handle(backend: str) -> AcpSessionHandle:
    rt = MagicMock()
    rt.pid = None
    rt.acp_backend = backend
    rt.is_alive = MagicMock(return_value=True)
    rt.send_notification = AsyncMock()
    return AcpSessionHandle(SESSION, asyncio.Queue(), rt)


def _pi_pair() -> list[dict[str, Any]]:
    frames = [json.loads(line) for line in _PI_LOAD.read_text(encoding="utf-8").splitlines()]
    pair = [
        f
        for f in frames
        if f.get("params", {}).get("update", {}).get("toolCallId") == "call_read_2"
        and f["params"]["update"].get("sessionUpdate") in ("tool_call", "tool_call_update")
    ]
    assert [f["params"]["update"]["status"] for f in pair] == ["completed", "failed"]
    return pair


def test_claude_is_the_one_member():
    assert getattr(backends, "ACP_BACKENDS_SETTLED_TOOL_CALL", None) == frozenset(
        {ACP_BACKEND_CLAUDE}
    )


def test_the_client_reads_a_settled_tool_call_as_its_result():
    result = _client()._extract_tool_call_update(_msg(_settled("failed")))
    assert result is not None
    assert (result.kind, result.tool_call_id, result.tool_status, result.tool_output) == (
        EVENT_TOOL_RESULT,
        "tc1",
        "failed",
        "Agent type not found",
    )


def test_the_client_gives_pi_one_result_for_its_pair():
    client = _client(ACP_BACKEND_PI)
    results = [
        client._extract_tool_call_update(JsonRpcMessage(method=f["method"], params=f["params"]))
        for f in _pi_pair()
    ]
    assert results[0] is None
    assert results[1] is not None and results[1].tool_status == "failed"


def test_the_client_closes_the_calls_telemetry_with_no_duration_sample():
    client = _client()
    with (
        patch("kiro_crew.acp.client.note_tool_call_started") as started,
        patch("kiro_crew.acp.client.record_tool_call_finished") as finished,
    ):
        client._extract_tool_event(_msg(_settled("failed")))
        client._extract_tool_call_update(_msg(_settled("failed")))
    assert started.call_count == 1
    finished.assert_called_once_with("tc1", status="failed", scope=SESSION, duration_known=False)


def test_a_settled_tool_call_with_no_output_is_still_its_result():
    update = {k: v for k, v in _settled("failed").items() if k != "content"}
    result = _client()._extract_tool_call_update(_msg(update))
    assert result is not None
    assert (result.tool_status, result.tool_output) == ("failed", "")
    events = parse_session_update(update, harness_backend=ACP_BACKEND_CLAUDE)
    assert [(e.kind, e.tool_status) for e in events] == [
        (EVENT_TOOL_CALL, ""),
        (EVENT_TOOL_RESULT, "failed"),
    ]


def test_both_readers_give_a_non_string_status_with_output_the_same_empty_status():
    update = {
        "sessionUpdate": "tool_call_update",
        "toolCallId": "tc1",
        "status": {"x": 1},
        "content": [{"type": "content", "content": {"type": "text", "text": "out"}}],
    }
    client_result = _client()._extract_tool_call_update(_msg(update))
    (parser_result,) = [
        e
        for e in parse_session_update(update, harness_backend=ACP_BACKEND_CLAUDE)
        if e.kind == EVENT_TOOL_RESULT
    ]
    assert client_result is not None
    assert (client_result.tool_status, client_result.tool_final) == ("", False)
    assert (parser_result.tool_status, parser_result.tool_final) == ("", False)


@pytest.mark.parametrize("session_update", ["tool_call", "tool_call_update"])
def test_a_status_that_is_not_a_string_is_no_terminal_status(session_update):
    frame = _msg({"sessionUpdate": session_update, "toolCallId": "tc1", "status": {"x": 1}})
    assert _client()._extract_tool_call_update(frame) is None
    events = parse_session_update(frame.params["update"], harness_backend=ACP_BACKEND_CLAUDE)
    assert [e.kind for e in events] == ([EVENT_TOOL_CALL] if session_update == "tool_call" else [])


@pytest.mark.parametrize("status", ["failed", "completed"])
def test_the_shared_parser_gives_a_member_the_start_and_the_result(status):
    with patch("kiro_crew.acp._dispatch.record_tool_call_finished") as finished:
        events = parse_session_update(
            _settled(status), cache_scope=SESSION, harness_backend=ACP_BACKEND_CLAUDE
        )
    assert [(e.kind, e.tool_call_id) for e in events] == [
        (EVENT_TOOL_CALL, "tc1"),
        (EVENT_TOOL_RESULT, "tc1"),
    ]
    assert events[1].tool_status == status
    finished.assert_called_once_with("tc1", status=status, scope=SESSION, duration_known=False)


def test_the_shared_parser_gives_pi_the_start_alone():
    update = _pi_pair()[0]["params"]["update"]
    events = parse_session_update(update, harness_backend=ACP_BACKEND_PI)
    assert [e.kind for e in events] == [EVENT_TOOL_CALL]


def test_a_claude_handle_closes_a_settled_call():
    handle = _handle(ACP_BACKEND_CLAUDE)
    handle._handle_update(_msg(_settled("failed")))
    assert not handle._active_tool_calls
    assert handle._tool_dispatched is False
    assert handle._inflight_tool is None
    # The shared runtime's claude steer goes out only once no call is open.
    assert handle._tool_tracker.current is None


def test_a_claude_handle_keeps_a_running_call_open_beside_a_settled_one():
    handle = _handle(ACP_BACKEND_CLAUDE)
    handle._handle_update(
        _msg(
            {"sessionUpdate": "tool_call", "toolCallId": "run", "title": "Bash", "kind": "execute"}
        )
    )
    handle._handle_update(_msg(_settled("failed", "done")))
    assert list(handle._active_tool_calls) == ["run"]
    assert handle._tool_dispatched is True


def test_a_pi_handle_keeps_its_call_open_until_the_update():
    handle = _handle(ACP_BACKEND_PI)
    first, second = _pi_pair()
    handle._handle_update(_msg(first["params"]["update"]))
    assert list(handle._active_tool_calls) == ["call_read_2"]
    handle._handle_update(_msg(second["params"]["update"]))
    assert not handle._active_tool_calls
