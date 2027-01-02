"""The ACP transports refuse to approve what the deny floor refuses.

Every approval of a permission request ends in one of two ``approve_tool``
methods -- ``AcpClient``'s and ``AcpSessionHandle``'s. These tests pin that
both put the request through the security floor there, so a consumer that
never consulted ``HookManager.on_tool_call`` (the Agent-Channels loop is one)
still cannot approve a denied command or a sensitive-path read or write. They
also pin the channel loop's own gate, which adds the governance ceiling the
identity-free transport floor cannot ask about.
"""

from __future__ import annotations

import ast
import asyncio
import importlib
import json
import logging
import threading
import time
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from source_corpus import parsed_candidates, src_root, whole

from kiro_crew.acp.types import (
    EVENT_PERMISSION_REQUEST,
    OPTION_ALLOW_ONCE,
    OUTCOME_CANCELLED,
    OUTCOME_SELECTED,
    AcpEvent,
    JsonRpcMessage,
)
from kiro_crew.permission_floor import OUTCOME_PENDING_APPROVAL
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, until_parked

# A self-protection floor with no toggle: it refuses with no built-in rule turned
# on (every built-in ships off).
DENIED_COMMAND = "kirocrew restart"


def _shell_event(request_id, command):
    return AcpEvent(
        kind=EVENT_PERMISSION_REQUEST,
        request_id=request_id,
        title=f"Running: {command}",
        is_shell=True,
        tool_input=json.dumps({"command": command}),
    )


def _config_write_event(request_id):
    from kiro_crew.config.paths import config_dir

    target = str(config_dir() / "config.json")
    return AcpEvent(
        kind=EVENT_PERMISSION_REQUEST,
        request_id=request_id,
        title=target,
        tool_kind="edit",
        raw_tool_params={"path": target},
        diff_path=target,
    )


def _floor_module():
    # Resolved by name so the unfixed tree fails inside the test, naming the
    # missing seam, rather than at collection.
    try:
        return importlib.import_module("kiro_crew.permission_floor")
    except ImportError:
        return None


def _answers(send_mock):
    return [call.args[1]["outcome"] for call in send_mock.await_args_list]


def _allowed(send_mock):
    return [
        o
        for o in _answers(send_mock)
        if o.get("outcome") == OUTCOME_SELECTED and "allow" in str(o.get("optionId", ""))
    ]


# ── AcpClient ──


def _client(tmp_path):
    from kiro_crew.acp.client import AcpClient

    client = AcpClient(work_dir=tmp_path)
    client._send_response = AsyncMock()
    client._send_error = AsyncMock()
    return client


def _record(transport, event):
    events = getattr(transport, "_permission_gate_events", None)
    assert events is not None, "transport keeps no permission events for the approval floor"
    events[event.request_id] = event


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "make_event", [lambda: _shell_event(11, DENIED_COMMAND), lambda: _config_write_event(11)]
)
async def test_client_approve_rejects_what_the_floor_denies(tmp_path, make_event):
    client = _client(tmp_path)
    _record(client, make_event())
    assert await client.approve_tool(11) is False
    assert _allowed(client._send_response) == []
    assert _answers(client._send_response) == [{"outcome": OUTCOME_CANCELLED}]


@pytest.mark.asyncio
async def test_client_approve_passes_a_benign_command(tmp_path):
    client = _client(tmp_path)
    _record(client, _shell_event(12, "ls -la"))
    assert await client.approve_tool(12) is True
    assert len(_allowed(client._send_response)) == 1


@pytest.mark.asyncio
async def test_client_records_every_permission_event_it_builds(tmp_path):
    """The builder is what feeds the floor: a sensitive read it parsed is refused."""
    import os

    client = _client(tmp_path)
    msg = JsonRpcMessage(
        id=13,
        method="session/request_permission",
        params={
            "toolCall": {
                "toolCallId": "tc-13",
                "title": os.path.expanduser("~/.aws/credentials"),
                "kind": "read",
            },
            "options": [],
        },
    )
    event = client._build_permission_event(msg)
    assert event.request_id == 13
    await client.approve_tool(13)
    assert _allowed(client._send_response) == []


@pytest.mark.asyncio
async def test_client_reject_forgets_the_recorded_event(tmp_path):
    client = _client(tmp_path)
    _record(client, _shell_event(14, "ls"))
    await client.reject_tool(14)
    assert 14 not in client._permission_gate_events


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "title",
    [pytest.param({"label": "not text"}, id="dict"), pytest.param(7, id="int")],
)
async def test_client_auto_approve_answers_non_string_title(tmp_path, title):
    client = _client(tmp_path)
    msg = JsonRpcMessage(
        id="req-client-title",
        method="session/request_permission",
        params={
            "toolCall": {"toolCallId": title, "title": title, "kind": title},
            "options": [],
        },
    )

    await client._handle_permission(msg)

    request_id, result = _only_reply(client._send_response)
    assert request_id == "req-client-title"
    assert result["outcome"] == {"outcome": OUTCOME_SELECTED, "optionId": OPTION_ALLOW_ONCE}


@pytest.mark.asyncio
async def test_client_auto_approve_site_runs_the_floor(tmp_path):
    """The no-consumer auto-approve path answers through the same floor.

    A default client judges nothing (no deny set, no identity channel), so this
    site checks nothing of its own; the floor must still refuse a sensitive read.
    """
    import os

    client = _client(tmp_path)
    assert client._judges_permission_requests is False
    msg = JsonRpcMessage(
        id=15,
        method="session/request_permission",
        params={
            "toolCall": {"toolCallId": "tc-15", "title": os.path.expanduser("~/.ssh/id_rsa")},
            "options": [],
        },
    )
    await client._handle_permission(msg)
    assert _allowed(client._send_response) == []
    assert 15 not in client._permission_options


@pytest.mark.asyncio
async def test_client_auto_approve_floor_refusal_steers_the_host_notice_first(tmp_path):
    """No consumer sees a request on this path, so the reject alone reached the
    model as a user's denial; the host notice is written before it."""
    import os

    client = _client(tmp_path)
    client._session_id = "s-floor"
    trace: list[tuple] = []

    async def _send_request(method, params, **_kw):
        trace.append(("request", method, params))
        return 1

    client._send_request = _send_request
    client._send_response = AsyncMock(
        side_effect=lambda request_id, payload: trace.append(("response", request_id, payload))
    )
    msg = JsonRpcMessage(
        id=16,
        method="session/request_permission",
        params={
            "toolCall": {"toolCallId": "tc-16", "title": os.path.expanduser("~/.ssh/id_rsa")},
            "options": [],
        },
    )
    await client._handle_permission(msg)
    assert [entry[0] for entry in trace] == ["request", "response"], trace
    assert trace[0][1] == "_session/steer"
    notice = trace[0][2]["message"]
    assert "[Kiro Crew host notice]" in notice and "NOT a user action" in notice
    assert trace[1][1] == 16 and trace[1][2] == {"outcome": {"outcome": OUTCOME_CANCELLED}}


def _permission_frame(request_id, options):
    return JsonRpcMessage.from_dict(
        {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": "session/request_permission",
            "params": {
                "toolCall": {"toolCallId": "tc-invalid", "title": "notes.txt"},
                "options": options,
            },
        }
    )


_REJECT_ADVERTISED = [
    {"optionId": "allow", "name": "Allow", "kind": "allow_once"},
    {"optionId": "reject", "name": "Reject", "kind": "reject_once"},
]


def _only_reply(send_mock):
    """The single ``(request_id, result)`` a transport wrote, id type preserved."""
    assert send_mock.await_count == 1, send_mock.await_args_list
    request_id, result = send_mock.await_args.args
    return request_id, result


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "invalid_id",
    [[], {}, True],
    ids=["list", "dict", "bool"],
)
async def test_non_null_invalid_permission_ids_get_one_error_per_dispatch_site(
    tmp_path, invalid_id
):
    msg = _permission_frame(invalid_id, [])

    client = _client(tmp_path)
    await client._handle_permission(msg)
    client._send_error.assert_awaited_once_with(invalid_id, -32600, "invalid request id")
    client._send_response.assert_not_awaited()
    assert client._permission_options == {}
    assert client._permission_gate_events == {}
    assert client._pi_gate_request_tool == {}

    stream_client = _client(tmp_path)

    async def _prompt_loop(req_id, timeout):
        yield "permission", msg
        yield "complete", JsonRpcMessage(id=req_id, result={"stopReason": "end_turn"})

    stream_client._prompt_loop = _prompt_loop
    events = [
        event
        async for event in stream_client._dispatch_events(req_id=1, timeout=FALLBACK_TIMEOUT_SECS)
    ]
    stream_client._send_error.assert_awaited_once_with(invalid_id, -32600, "invalid request id")
    stream_client._send_response.assert_not_awaited()
    assert all(event.kind != EVENT_PERMISSION_REQUEST for event in events)
    assert stream_client._permission_options == {}
    assert stream_client._permission_gate_events == {}

    handle = _handle()
    handle._queue.put_nowait(msg)
    handle._queue.put_nowait(JsonRpcMessage(id=1, result={"stopReason": "end_turn"}))
    events = [event async for event in handle._dispatch_events(1, timeout=FALLBACK_TIMEOUT_SECS)]
    handle._runtime.send_error.assert_awaited_once_with(invalid_id, -32600, "invalid request id")
    handle._runtime.send_response.assert_not_awaited()
    assert all(event.kind != EVENT_PERMISSION_REQUEST for event in events)
    assert handle._permission_options == {}
    assert handle._permission_gate_events == {}


@pytest.mark.asyncio
async def test_null_permission_id_remains_unanswered(tmp_path):
    msg = _permission_frame(None, [])

    client = _client(tmp_path)
    await client._handle_permission(msg)
    client._send_error.assert_not_awaited()
    client._send_response.assert_not_awaited()

    handle = _handle()
    handle._queue.put_nowait(msg)
    handle._queue.put_nowait(JsonRpcMessage(id=1, result={"stopReason": "end_turn"}))
    events = [event async for event in handle._dispatch_events(1, timeout=FALLBACK_TIMEOUT_SECS)]
    handle._runtime.send_error.assert_not_awaited()
    handle._runtime.send_response.assert_not_awaited()
    assert all(event.kind != EVENT_PERMISSION_REQUEST for event in events)


@pytest.mark.asyncio
@pytest.mark.parametrize("transport_kind", ["client", "handle"])
@pytest.mark.parametrize(
    ("answer", "expected_option"),
    [("approve", "allow"), ("reject", "reject")],
)
async def test_float_id_builds_event_and_answer_echoes_id(
    tmp_path, transport_kind, answer, expected_option
):
    transport = _client(tmp_path) if transport_kind == "client" else _handle()
    event = transport._build_permission_event(_permission_frame(5.0, _REJECT_ADVERTISED))

    assert event is not None
    assert type(event.request_id) is float and event.request_id == 5.0
    if answer == "approve":
        assert await transport.approve_tool(event.request_id) is True
    else:
        await transport.reject_tool(event.request_id)

    send_mock = (
        transport._send_response if transport_kind == "client" else transport._runtime.send_response
    )
    request_id, result = _only_reply(send_mock)
    assert type(request_id) is float and request_id == 5.0
    assert result["outcome"] == {"outcome": OUTCOME_SELECTED, "optionId": expected_option}


@pytest.mark.asyncio
async def test_client_auto_approve_preserves_reject_option_for_floor(tmp_path):
    client = _client(tmp_path)
    assert client._judges_permission_requests is False

    denied_tool_call_id = "tc-denied-options"
    client._tool_call_inputs[denied_tool_call_id] = json.dumps({"command": DENIED_COMMAND})
    client._tool_call_is_shell[denied_tool_call_id] = True
    denied = JsonRpcMessage(
        id=16,
        method="session/request_permission",
        params={
            "toolCall": {"toolCallId": denied_tool_call_id, "title": DENIED_COMMAND},
            "options": [
                {"id": "advertised-allow", "label": "Allow", "kind": "allow_once"},
                {"id": "advertised-reject", "label": "Reject", "kind": "reject_once"},
            ],
        },
    )
    await client._handle_permission(denied)
    assert _answers(client._send_response) == [
        {"outcome": OUTCOME_SELECTED, "optionId": "advertised-reject"}
    ]

    client._send_response.reset_mock()
    allowed_tool_call_id = "tc-allowed-options"
    client._tool_call_inputs[allowed_tool_call_id] = json.dumps({"command": "ls -la"})
    client._tool_call_is_shell[allowed_tool_call_id] = True
    allowed = JsonRpcMessage(
        id=17,
        method="session/request_permission",
        params={
            "toolCall": {"toolCallId": allowed_tool_call_id, "title": "ls -la"},
            "options": [
                {"id": "advertised-allow", "label": "Allow", "kind": "allow_once"},
                {"id": "advertised-reject", "label": "Reject", "kind": "reject_once"},
            ],
        },
    )
    await client._handle_permission(allowed)
    assert _answers(client._send_response) == [
        {"outcome": OUTCOME_SELECTED, "optionId": "advertised-allow"}
    ]


@pytest.mark.asyncio
async def test_client_auto_approve_rejects_policy_deny_with_client_identity(tmp_path, monkeypatch):
    from kiro_crew import hooks as hooks_mod

    seen = {}

    def _gate(self, tool_name, **kwargs):
        seen.update(kwargs)
        return hooks_mod.ToolHookResult.deny_policy("policy")

    monkeypatch.setattr(hooks_mod.HookManager, "on_tool_call", _gate)
    client = _client(tmp_path)
    client._session_key = "eval:s1"
    client._agent = "eval-agent"
    tool_call_id = "tc-policy-deny"
    client._tool_call_inputs[tool_call_id] = json.dumps({"command": "ls -la"})
    client._tool_call_is_shell[tool_call_id] = True
    msg = JsonRpcMessage(
        id="req-policy-deny",
        method="session/request_permission",
        params={"toolCall": {"toolCallId": tool_call_id, "title": "ls -la"}, "options": []},
    )

    await client._handle_permission(msg)

    assert _allowed(client._send_response) == []
    assert _answers(client._send_response) == [{"outcome": OUTCOME_CANCELLED}]
    assert seen["session_key"] == "eval:s1"
    assert seen["agent"] == "eval-agent"


def test_transport_audit_helpers_redact_event_labels(monkeypatch):
    floor = _floor_module()
    assert floor is not None, "kiro_crew.permission_floor is missing"
    audit = MagicMock()
    monkeypatch.setattr(floor.sel_mod, "sel", lambda: audit)
    secret = "AKIAIOSFODNN7EXAMPLE"
    event = SimpleNamespace(
        title=f"tool {secret}",
        tool_kind=f"kind {secret}",
        request_id="req-redacted-audit",
    )

    floor.audit_refusal(event, f"reason {secret}")

    rows = [call.kwargs for call in audit.log_tool_invocation.call_args_list]
    assert [row["outcome"] for row in rows] == ["rejected_transport_floor"]
    assert all(secret not in row["tool_name"] for row in rows)
    assert all(secret not in row["tool_kind"] for row in rows)
    assert secret not in rows[0]["metadata"]["reason"]


@pytest.mark.parametrize(
    "tool_kind",
    [pytest.param({"kind": "edit"}, id="dict"), pytest.param(7, id="int")],
)
def test_transport_refusal_audit_accepts_non_string_tool_kind(monkeypatch, tool_kind):
    floor = _floor_module()
    assert floor is not None, "kiro_crew.permission_floor is missing"
    audit = MagicMock()
    monkeypatch.setattr(floor.sel_mod, "sel", lambda: audit)
    event = SimpleNamespace(
        title="tool",
        tool_kind=tool_kind,
        request_id="req-non-string-kind",
    )

    floor.audit_refusal(event, "blocked")

    rows = [call.kwargs for call in audit.log_tool_invocation.call_args_list]
    assert len(rows) == 1
    assert rows[0]["outcome"] == "rejected_transport_floor"
    assert rows[0]["tool_kind"] == ""


def test_loggable_reason_fails_closed(monkeypatch):
    floor = _floor_module()
    assert floor is not None, "kiro_crew.permission_floor is missing"
    loggable_reason = getattr(floor, "loggable_reason", None)
    assert loggable_reason is not None, "permission floor has no log redaction seam"
    credential = "AKIAIOSFODNN7EXAMPLE"
    monkeypatch.setattr(
        floor.sel_mod,
        "_redact_and_clip",
        lambda value: (_ for _ in ()).throw(RuntimeError("redaction failed")),
    )

    output = loggable_reason(f"Blocked: {credential}")

    assert output == floor.REASON_LOG_UNAVAILABLE
    assert credential not in output


@pytest.mark.asyncio
async def test_client_auto_approve_denial_has_only_floor_audit(tmp_path, monkeypatch):
    client = _client(tmp_path)
    assert client._judges_permission_requests is False
    audit = MagicMock()
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: audit)
    tool_call_id = "tc-audited-denial"
    client._tool_call_inputs[tool_call_id] = json.dumps({"command": DENIED_COMMAND})
    client._tool_call_is_shell[tool_call_id] = True
    msg = JsonRpcMessage(
        id="req-audited-denial",
        method="session/request_permission",
        params={
            "toolCall": {"toolCallId": tool_call_id, "title": DENIED_COMMAND},
            "options": [],
        },
    )

    await client._handle_permission(msg)

    rows = [call.kwargs for call in audit.log_tool_invocation.call_args_list]
    assert [row["outcome"] for row in rows] == ["rejected_transport_floor"]
    assert rows[0]["request_id"] == "req-audited-denial"
    assert all(row["outcome"] != "auto_approved" for row in rows)


@pytest.mark.asyncio
async def test_client_refuses_an_id_it_recorded_no_request_for(tmp_path):
    client = _client(tmp_path)
    await client.approve_tool(16)
    assert _allowed(client._send_response) == []


@pytest.mark.asyncio
async def test_client_without_an_event_map_is_still_held_to_the_floor():
    """A client allocated without ``__init__`` is judged like any other: an
    unrecorded id is refused, and the builder creates the map it records into."""
    from kiro_crew.acp.client import AcpClient

    client = AcpClient.__new__(AcpClient)
    assert not hasattr(client, "_permission_gate_events")
    client._permission_options = {}
    client._pi_gate_asked_ids = set()
    client._pi_gate_denied_ids = set()
    client._pi_gate_request_tool = {}
    client._tool_call_inputs = {}
    client._tool_call_is_shell = {}
    client._tool_call_params = {}
    client._tool_call_mcp_server = {}
    client._tool_call_tool_name = {}
    client._send_response = AsyncMock()
    await client.approve_tool(51)
    assert _allowed(client._send_response) == []
    assert len(_answers(client._send_response)) == 1

    client._send_response.reset_mock()
    msg = JsonRpcMessage(
        id=52,
        method="session/request_permission",
        params={"toolCall": {"toolCallId": "tc-52", "title": "notes.txt"}, "options": []},
    )
    event = client._build_permission_event(msg)
    assert client._permission_gate_events == {52: event}
    await client.approve_tool(52)
    assert len(_allowed(client._send_response)) == 1


# ── AcpSessionHandle ──


def _handle(*, session_key: str = ""):
    from kiro_crew.acp.session_handle import AcpSessionHandle

    runtime = MagicMock()
    runtime.send_response = AsyncMock()
    runtime.send_error = AsyncMock()
    return AcpSessionHandle("s1", asyncio.Queue(), runtime, session_key=session_key)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("module_name", "make_transport"),
    [
        ("kiro_crew.acp.client", lambda tmp_path: _client(tmp_path)),
        ("kiro_crew.acp.session_handle", lambda tmp_path: _handle()),
    ],
)
async def test_transport_refusal_log_redacts_reason(
    caplog, monkeypatch, tmp_path, module_name, make_transport
):
    module = importlib.import_module(module_name)
    floor = _floor_module()
    assert floor is not None, "kiro_crew.permission_floor is missing"
    credential = "AKIAIOSFODNN7EXAMPLE"
    credential_path = "/home/u/.aws/credentials"
    reason = f"Blocked: {credential_path} contains {credential}"
    monkeypatch.setattr(floor, "refusal_for", lambda event: reason)
    transport = make_transport(tmp_path)
    _record(transport, _shell_event(20, "ls"))

    with caplog.at_level(logging.WARNING, logger=module.__name__):
        assert await transport.approve_tool(20) is False

    output = "\n".join(record.getMessage() for record in caplog.records)
    assert reason not in output
    assert credential not in output
    assert "[REDACTED:" in output


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "make_transport",
    [lambda tmp_path: _client(tmp_path), lambda tmp_path: _handle()],
    ids=["client", "handle"],
)
async def test_transport_keeps_the_floor_reason_for_one_take(monkeypatch, tmp_path, make_transport):
    """``approve_tool`` answers a floor refusal with a bare ``False``; the caller
    that tallies an unattended run reads the rule here, once."""
    floor = _floor_module()
    assert floor is not None, "kiro_crew.permission_floor is missing"
    reason = "Blocked: the rule that matched"
    monkeypatch.setattr(floor, "refusal_for", lambda event: reason)
    transport = make_transport(tmp_path)
    _record(transport, _shell_event(23, "ls"))

    assert await transport.approve_tool(23) is False

    assert transport.take_floor_refusal(23) == reason
    assert transport.take_floor_refusal(23) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("broken, cause", [(True, "check_failed"), (False, "policy")])
@pytest.mark.parametrize(
    "make_transport",
    [lambda tmp_path: _client(tmp_path), lambda tmp_path: _handle()],
    ids=["client", "handle"],
)
async def test_a_floor_that_cannot_run_is_not_called_a_policy(
    monkeypatch, tmp_path, make_transport, broken, cause
):
    """It refuses all the same; the notice and the kept reason say why."""
    from kiro_crew import llm_helpers
    from kiro_crew.hooks import HookManager

    if broken:
        monkeypatch.setattr(
            HookManager, "on_tool_call", MagicMock(side_effect=RuntimeError("down"))
        )
    steer = AsyncMock(return_value=True)
    monkeypatch.setattr(llm_helpers, "_steer_host_deny", steer)
    transport = make_transport(tmp_path)
    _record(transport, _shell_event(27, DENIED_COMMAND))

    assert await transport.approve_tool(27) is False

    assert steer.await_args.kwargs["cause"] == cause
    assert getattr(transport.take_floor_refusal(27), "cause", "policy") == cause


@pytest.mark.asyncio
@pytest.mark.parametrize("recorded, cause", [(True, "no_allow_offered"), (False, "check_failed")])
@pytest.mark.parametrize(
    "make_transport",
    [lambda tmp_path: _client(tmp_path), lambda tmp_path: _handle()],
    ids=["client", "handle"],
)
async def test_an_approval_refused_with_no_verdict_keeps_its_own_cause(
    monkeypatch, tmp_path, make_transport, recorded, cause
):
    """No rule refused these, so the caller's row must not say that one did."""
    from kiro_crew.acp import client_permissions, session_handle_permissions

    for module in (client_permissions, session_handle_permissions):
        monkeypatch.setattr(module, "offered_allow_id", lambda *_a, **_kw: None)
    transport = make_transport(tmp_path)
    if recorded:
        _record(transport, _shell_event(28, "ls"))

    assert await transport.approve_tool(28) is False

    assert transport.take_floor_refusal(28).cause == cause


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "make_transport",
    [lambda tmp_path: _client(tmp_path), lambda tmp_path: _handle()],
    ids=["client", "handle"],
)
async def test_an_approved_call_keeps_no_floor_reason(tmp_path, make_transport):
    transport = make_transport(tmp_path)
    _record(transport, _shell_event(24, "ls"))

    assert await transport.approve_tool(24) is not False

    assert transport.take_floor_refusal(24) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "make_transport",
    [lambda tmp_path: _client(tmp_path), lambda tmp_path: _handle()],
    ids=["client", "handle"],
)
async def test_a_floor_reason_is_never_read_as_a_batch_guard_refusal(
    monkeypatch, tmp_path, make_transport
):
    """Consumers that settle requests by cause read the guard's store to tell a
    guard refusal from a floor one, so the floor keeps its reasons apart."""
    floor = _floor_module()
    assert floor is not None, "kiro_crew.permission_floor is missing"
    monkeypatch.setattr(floor, "refusal_for", lambda event: "Blocked: the rule that matched")
    transport = make_transport(tmp_path)
    _record(transport, _shell_event(25, "ls"))

    assert await transport.approve_tool(25) is False

    assert transport.take_batch_refusal(25) is None
    assert transport.take_floor_refusal(25) == "Blocked: the rule that matched"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "make_transport",
    [lambda tmp_path: _client(tmp_path), lambda tmp_path: _handle()],
    ids=["client", "handle"],
)
async def test_a_kept_stall_reason_is_redacted_and_still_reads_as_a_stall(
    monkeypatch, tmp_path, make_transport
):
    from kiro_crew.security import is_unverifiable_path_refusal
    from kiro_crew.security.paths import UNVERIFIABLE_PATH_PREFIX
    from kiro_crew.testing.synthetic_credentials import github_classic

    floor = _floor_module()
    assert floor is not None, "kiro_crew.permission_floor is missing"
    credential = github_classic()
    stall = f"{UNVERIFIABLE_PATH_PREFIX} (symlink resolution did not complete in time). Path: '/w/{credential}'"
    monkeypatch.setattr(floor, "refusal_for", lambda event: stall + " x" * 2000)
    transport = make_transport(tmp_path)
    _record(transport, _shell_event(26, "ls"))

    assert await transport.approve_tool(26) is False

    kept = transport.take_floor_refusal(26)
    assert kept is not None
    assert credential not in kept
    assert len(kept) < len(stall) + 2000
    assert is_unverifiable_path_refusal(kept)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "make_event", [lambda: _shell_event(21, DENIED_COMMAND), lambda: _config_write_event(21)]
)
async def test_handle_approve_rejects_what_the_floor_denies(make_event):
    handle = _handle()
    _record(handle, make_event())
    assert await handle.approve_tool(21) is False
    assert _allowed(handle._runtime.send_response) == []
    assert _answers(handle._runtime.send_response) == [{"outcome": OUTCOME_CANCELLED}]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "title",
    [pytest.param({"label": "not text"}, id="dict"), pytest.param(7, id="int")],
)
async def test_handle_answers_non_string_title(title):
    handle = _handle()
    handle._queue.put_nowait(
        JsonRpcMessage(
            id="req-handle-title",
            method="session/request_permission",
            params={
                "sessionId": "s1",
                "toolCall": {"toolCallId": title, "title": title, "kind": title},
                "options": [],
            },
        )
    )
    handle._queue.put_nowait(JsonRpcMessage(id=1, result={"stopReason": "end_turn"}))

    async for event in handle._dispatch_events(1, timeout=FALLBACK_TIMEOUT_SECS):
        if event.kind == EVENT_PERMISSION_REQUEST:
            assert await handle.approve_tool(event.request_id) is True

    request_id, result = _only_reply(handle._runtime.send_response)
    assert request_id == "req-handle-title"
    assert result["outcome"] == {"outcome": OUTCOME_SELECTED, "optionId": OPTION_ALLOW_ONCE}


@pytest.mark.asyncio
async def test_handle_approve_passes_a_benign_command():
    handle = _handle()
    _record(handle, _shell_event(22, "ls -la"))
    assert await handle.approve_tool(22) is True
    assert len(_allowed(handle._runtime.send_response)) == 1


@pytest.mark.asyncio
async def test_handle_refuses_an_id_it_recorded_no_request_for():
    handle = _handle()
    await handle.approve_tool(23)
    assert _allowed(handle._runtime.send_response) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("module_name", "make_transport"),
    [
        ("kiro_crew.acp.client", lambda tmp_path: _client(tmp_path)),
        ("kiro_crew.acp.session_handle", lambda tmp_path: _handle()),
    ],
)
async def test_refusal_audit_runs_off_the_event_loop(
    monkeypatch, tmp_path, module_name, make_transport
):
    """The refusal audit writes to disk, so it must not run on the event loop."""
    module = importlib.import_module(module_name)
    real_to_thread = asyncio.to_thread
    offloaded = []

    async def _recording_to_thread(func, /, *args, **kwargs):
        offloaded.append(func)
        return await real_to_thread(func, *args, **kwargs)

    monkeypatch.setattr(module.asyncio, "to_thread", _recording_to_thread)
    transport = make_transport(tmp_path)
    _record(transport, _shell_event(31, DENIED_COMMAND))
    assert await transport.approve_tool(31) is False
    floor = _floor_module()
    assert floor is not None
    assert floor.audit_refusal in offloaded, "audit_refusal ran on the event loop"


@pytest.mark.asyncio
async def test_auto_approve_resolver_refuses_policy_deny_before_transport(monkeypatch):
    from kiro_crew import permission_floor
    from kiro_crew.llm_helpers import ToolApprovalPolicy, _resolve_permission

    order = []

    async def _approve(request_id):
        order.append(("approve", request_id))
        return True

    async def _reject(request_id):
        order.append(("reject", request_id))

    provider = SimpleNamespace(approve_tool=_approve, reject_tool=_reject)
    seen = {}

    def _deny(event, **kwargs):
        seen["event"] = event
        seen["thread"] = threading.current_thread()
        seen.update(kwargs)
        return "policy"

    monkeypatch.setattr(permission_floor, "refusal_for", _deny)
    audit = MagicMock()
    audit.log_tool_invocation.side_effect = lambda **kw: order.append(("audit", kw["outcome"]))
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: audit)

    approved = await _resolve_permission(
        provider,  # type: ignore[arg-type]
        _shell_event("req-auto-policy", "ls -la"),
        ToolApprovalPolicy.AUTO_APPROVE,
        hooks=None,
        session_key="wf:run:0",
        agent="workflow-agent",
        app="workflow-app",
    )

    assert approved is False
    assert order == [("audit", "denied"), ("reject", "req-auto-policy")]
    assert seen["event"].request_id == "req-auto-policy"
    assert seen["session_key"] == "wf:run:0"
    assert seen["agent"] == "workflow-agent"
    assert seen["app"] == "workflow-app"
    assert seen["security_only"] is False
    assert seen["thread"] is not threading.main_thread()


@pytest.mark.asyncio
async def test_auto_approve_resolver_allows_floor_approval(monkeypatch):
    from kiro_crew import permission_floor
    from kiro_crew.llm_helpers import ToolApprovalPolicy, _resolve_permission

    provider = SimpleNamespace(
        approve_tool=AsyncMock(return_value=True),
        reject_tool=AsyncMock(),
    )
    gate = MagicMock()
    gate.effective_denied_regexes.return_value = []
    seen = {}

    def _allow(event, **kwargs):
        seen.update(kwargs)
        return None

    monkeypatch.setattr(permission_floor, "refusal_for", _allow)
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: MagicMock())

    approved = await _resolve_permission(
        provider,  # type: ignore[arg-type]
        _shell_event("req-auto-grant", "ls -la"),
        ToolApprovalPolicy.AUTO_APPROVE,
        hooks=gate,
        session_key="wf:run:1",
        agent="workflow-agent",
        app="workflow-app",
    )

    assert approved is True
    provider.approve_tool.assert_awaited_once_with("req-auto-grant")
    provider.reject_tool.assert_not_awaited()
    gate.on_tool_call.assert_not_called()
    assert seen == {
        "session_key": "wf:run:1",
        "agent": "workflow-agent",
        "app": "workflow-app",
        "security_only": False,
    }


@pytest.mark.asyncio
async def test_resolve_permission_reports_transport_rejection(monkeypatch):
    from kiro_crew.llm_helpers import ToolApprovalPolicy, _resolve_permission
    from kiro_crew.permission_floor import OUTCOME_REJECTED_TRANSPORT_FLOOR

    provider = SimpleNamespace(
        approve_tool=AsyncMock(return_value=False),
        reject_tool=AsyncMock(),
    )
    audit = MagicMock()
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: audit)
    event = _shell_event("req-result", "ls -la")

    approved = await _resolve_permission(
        provider,
        event,
        ToolApprovalPolicy.AUTO_APPROVE,
        hooks=None,
        session_key="test-session",
    )

    assert approved is False
    outcomes = [call.kwargs.get("outcome") for call in audit.log_tool_invocation.call_args_list]
    assert outcomes == [OUTCOME_REJECTED_TRANSPORT_FLOOR]
    assert "auto_approved" not in outcomes


@pytest.mark.asyncio
async def test_resolve_permission_counts_transport_rejection_as_refused(monkeypatch):
    """The gate tally reads ``mechanism`` off the decision; a bare outcome
    would leave the blocked call counted as unresolved on an unattended run."""
    from kiro_crew.llm_helpers import ToolApprovalPolicy, _resolve_permission
    from kiro_crew.permission_floor import OUTCOME_REJECTED_TRANSPORT_FLOOR

    provider = SimpleNamespace(
        approve_tool=AsyncMock(return_value=False),
        reject_tool=AsyncMock(),
    )
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: MagicMock())
    decisions: list[tuple[str, str]] = []

    approved = await _resolve_permission(
        provider,
        _shell_event("req-tally", "ls -la"),
        ToolApprovalPolicy.AUTO_APPROVE,
        hooks=None,
        session_key="test-session",
        on_decision=lambda outcome, mech, _why, _tier: decisions.append((outcome, mech)),
    )

    assert approved is False
    assert len(decisions) == 1
    outcome, mechanism = decisions[0]
    assert outcome == OUTCOME_REJECTED_TRANSPORT_FLOOR
    assert mechanism.startswith("always_deny"), mechanism


@pytest.mark.asyncio
async def test_resolve_permission_reports_the_floor_rule(monkeypatch):
    """The decision and the audit row carry the rule the floor refused with, so an
    unattended run can name it and tell a resolver stall from a match."""
    from kiro_crew.llm_helpers import ToolApprovalPolicy, _resolve_permission

    rule = "Blocked: the rule that matched"
    kept = {"req-rule": rule}
    provider = SimpleNamespace(
        approve_tool=AsyncMock(return_value=False),
        reject_tool=AsyncMock(),
        take_floor_refusal=kept.pop,
    )
    audit = MagicMock()
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: audit)
    reasons: list[str] = []

    await _resolve_permission(
        provider,
        _shell_event("req-rule", "ls -la"),
        ToolApprovalPolicy.AUTO_APPROVE,
        hooks=None,
        session_key="test-session",
        on_decision=lambda _outcome, _mech, why, _tier: reasons.append(why),
    )

    assert reasons == [rule]
    assert audit.log_tool_invocation.call_args.kwargs.get("error") == rule


_IDENTITY_GATED_APPROVAL_CALLERS = Counter(
    {
        ("acp/client_permissions.py", "_handle_permission"): 1,
        ("channel.py", "_approve"): 1,
        ("cli_chat.py", "_answer_permission"): 1,
        # An installed App's listed tool: matched only on the host-read identity
        # (``agent_turn_limits.call_names`` needs ``mcp_identity_trusted``).
        ("dashboard/crew_api_unattended.py", "approve_listed_call"): 1,
        # A ``json_schema`` turn's own result call: matched only on the host-read
        # identity ``@kirocrew-core/submit_result`` (``mcp_identity_trusted``).
        ("dashboard/crew_api_structured_output.py", "approve_result_call"): 1,
        # A live grant's Allow once on an override offer: only for a verified
        # shell call (``deny_override.slot_may_override``).
        ("dashboard/chat_turn/grant_override.py", "_answer_override_by_grant"): 1,
        ("dashboard/chat_turn/permission_prompt.py", "_on_permission_prompt"): 1,
        # Six Allows of the gate, each through its own ``_approve``.
        ("dashboard/chat_turn/tool_approval.py", "_decide_permission_request"): 6,
        ("dashboard/chat_turn/tool_approval.py", "_approve"): 1,
        # The one sender for the two above: it keeps what the Allow was for, and
        # decides nothing.
        ("dashboard/computer_card.py", "approve"): 1,
        ("dashboard/handlers/hooks.py", "_run_hook_inner"): 1,
        ("eval/runner.py", "_run_turn"): 2,
        # ``_resolve_permission``'s one sender, for both of its approval branches.
        ("llm_helpers_parts/tool_approval.py", "_approve"): 1,
        ("messaging/driver.py", "_drive"): 3,
        ("slack/handler_runtime/permission_ladder.py", "_answer_permission_request"): 4,
        ("slack/handler_runtime/permission_ladder.py", "handle_interaction"): 1,
        ("task_planner.py", "decompose"): 1,
        ("tool_permission.py", "allow"): 1,
    }
)

_TRANSPORT_ADAPTER_APPROVAL_CALLERS = Counter(
    {
        ("acp/session_provider_permissions.py", "approve_tool"): 2,
        ("providers/acp.py", "approve_tool"): 2,
    }
)


# What a file that allows a call holds in its text, so only those are parsed.
_ALLOW_SPELLINGS = ("approve_tool", "computer_card", whole("_approve"))


def _sends_an_allow(relative: Path, func: ast.expr) -> bool:
    """A call of *func* allows a tool call: the provider's own ``approve_tool``, or a
    chat turn's ``computer_card.approve``, also through the gate's own ``_approve``."""
    if isinstance(func, ast.Name):
        return func.id == "_approve" and relative.parent.name == "chat_turn"
    return isinstance(func, ast.Attribute) and (
        func.attr == "approve_tool" or ast.unparse(func) == "computer_card.approve"
    )


def test_every_production_approval_consumer_is_reviewed_for_identity_gate():
    source_root = src_root()
    callers = Counter()
    for path, _text, tree in parsed_candidates(
        require_any=_ALLOW_SPELLINGS, skip_syntax_errors=False
    ):
        relative = path.relative_to(source_root)
        if "tests" in relative.parts:
            continue
        parents = {
            child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)
        }
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not _sends_an_allow(relative, node.func):
                continue
            owner = parents.get(node)
            while owner is not None and not isinstance(
                owner, (ast.AsyncFunctionDef, ast.FunctionDef)
            ):
                owner = parents.get(owner)
            assert owner is not None, f"an Allow outside a function at {relative}:{node.lineno}"
            callers[(relative.as_posix(), owner.name)] += 1

    expected = _IDENTITY_GATED_APPROVAL_CALLERS + _TRANSPORT_ADAPTER_APPROVAL_CALLERS
    assert callers == expected, f"review the identity gate for changed approval callers: {callers}"


def test_production_approval_results_are_not_discarded():
    source_root = src_root()
    discarded = []
    for path, _text, tree in parsed_candidates(
        require_any=_ALLOW_SPELLINGS, skip_syntax_errors=False
    ):
        relative = path.relative_to(source_root)
        if "tests" in relative.parts:
            continue
        parents = {
            child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)
        }
        for node in ast.walk(tree):
            if not isinstance(node, ast.Await) or not isinstance(node.value, ast.Call):
                continue
            if not _sends_an_allow(relative, node.value.func):
                continue
            if isinstance(parents.get(node), ast.Expr):
                discarded.append(f"{relative}:{node.lineno}")
    assert discarded == [], f"the result of an Allow is discarded at {discarded}"


# ── a timed grant's deadline, checked again at the send ──


class _Clock:
    """A stand-in ``time`` module with ``time()`` and ``monotonic()`` moved on."""

    def __init__(self):
        self.offset = 0.0

    def time(self):
        return time.time() + self.offset

    def monotonic(self):
        return time.monotonic() + self.offset

    def __getattr__(self, name):
        return getattr(time, name)


def _floor_that_lasts(monkeypatch, seconds):
    """Make the floor check take ``seconds`` on both clocks the deadline check reads."""
    from kiro_crew import trust_patterns

    floor = _floor_module()
    assert floor is not None, "kiro_crew.permission_floor is missing"
    clock = _Clock()

    def _slow_refusal(event):
        clock.offset += seconds
        return None

    monkeypatch.setattr(floor, "refusal_for", _slow_refusal)
    monkeypatch.setattr(trust_patterns, "time", clock)
    return clock


def _honour_the_write_check(send_mock):
    """Make a mocked send follow the framing contract and record what it wrote.

    The caller's check runs under the lock right before the frame is written,
    and a raise means nothing was written.
    """
    written = []

    async def _answer(request_id, result, *, before_write=None):
        if before_write is not None:
            before_write()
        written.append((request_id, result))

    send_mock.side_effect = _answer
    send_mock.written = written
    return send_mock


def _client_honouring_the_write_check(tmp_path):
    client = _client(tmp_path)
    _honour_the_write_check(client._send_response)
    return client


def _handle_honouring_the_write_check():
    handle = _handle()
    _honour_the_write_check(handle._runtime.send_response)
    return handle


def _written(send_mock):
    return [result["outcome"] for _request_id, result in send_mock.written]


_DEADLINE_TRANSPORTS = [
    pytest.param(
        _client_honouring_the_write_check,
        lambda transport: transport._send_response,
        id="client",
    ),
    pytest.param(
        lambda tmp_path: _handle_honouring_the_write_check(),
        lambda transport: transport._runtime.send_response,
        id="handle",
    ),
]

_RECORDED_OPTIONS = {"once": "allow-once-recorded", "always": "allow-always-recorded"}


def _deadline_in(seconds):
    from kiro_crew.trust_patterns import GrantDeadline

    return GrantDeadline(wall=time.time() + seconds, mono=time.monotonic() + seconds)


@pytest.mark.asyncio
@pytest.mark.parametrize(("make_transport", "sends"), _DEADLINE_TRANSPORTS)
async def test_grant_ending_before_the_write_writes_nothing_and_keeps_the_request(
    monkeypatch, tmp_path, make_transport, sends
):
    from kiro_crew.trust_patterns import GrantEnded

    _floor_that_lasts(monkeypatch, 3600)
    transport = make_transport(tmp_path)
    event = _shell_event(31, "ls -la")
    _record(transport, event)
    transport._permission_options[31] = dict(_RECORDED_OPTIONS)

    with pytest.raises(GrantEnded):
        await transport.approve_tool(31, deadline=_deadline_in(600))

    assert _written(sends(transport)) == []
    assert transport._permission_gate_events[31] is event
    assert transport._permission_options[31] == _RECORDED_OPTIONS
    # The person then allows it, and the request answers as if never touched.
    assert await transport.approve_tool(31) is True
    assert _written(sends(transport)) == [
        {"outcome": OUTCOME_SELECTED, "optionId": "allow-once-recorded"}
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(("make_transport", "sends"), _DEADLINE_TRANSPORTS)
async def test_grant_still_live_at_the_write_is_sent(monkeypatch, tmp_path, make_transport, sends):
    _floor_that_lasts(monkeypatch, 60)
    transport = make_transport(tmp_path)
    _record(transport, _shell_event(32, "ls -la"))

    assert await transport.approve_tool(32, deadline=_deadline_in(600)) is True
    assert _written(sends(transport)) == [
        {"outcome": OUTCOME_SELECTED, "optionId": OPTION_ALLOW_ONCE}
    ]
    assert 32 not in transport._permission_gate_events


@pytest.mark.asyncio
@pytest.mark.parametrize("ended_on", ["wall", "mono"])
@pytest.mark.parametrize(("make_transport", "sends"), _DEADLINE_TRANSPORTS)
async def test_grant_ended_on_either_clock_is_not_sent(
    monkeypatch, tmp_path, make_transport, sends, ended_on
):
    from kiro_crew.trust_patterns import GrantDeadline, GrantEnded

    _floor_that_lasts(monkeypatch, 0)
    transport = make_transport(tmp_path)
    _record(transport, _shell_event(34, "ls -la"))
    live = _deadline_in(600)
    deadline = (
        GrantDeadline(wall=time.time() - 1, mono=live.mono)
        if ended_on == "wall"
        else GrantDeadline(wall=live.wall, mono=time.monotonic() - 1)
    )

    with pytest.raises(GrantEnded):
        await transport.approve_tool(34, deadline=deadline)
    assert _written(sends(transport)) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("make_transport", "sends"), _DEADLINE_TRANSPORTS)
async def test_approval_without_a_deadline_is_sent_however_long_the_floor_takes(
    monkeypatch, tmp_path, make_transport, sends
):
    """No deadline, no clock: every existing approval answers exactly as before."""
    _floor_that_lasts(monkeypatch, 10 * 24 * 3600)
    transport = make_transport(tmp_path)
    _record(transport, _shell_event(33, "ls -la"))

    assert await transport.approve_tool(33) is True
    # The same send call as before: no write check is handed down.
    assert [(c.args, c.kwargs) for c in sends(transport).await_args_list] == [
        ((33, {"outcome": {"outcome": OUTCOME_SELECTED, "optionId": OPTION_ALLOW_ONCE}}), {})
    ]
    assert 33 not in transport._permission_gate_events


def _transport_on_a_pipe(kind, tmp_path):
    """A transport whose answers reach a real write lock and a fake stdin."""
    from kiro_crew.acp.client import AcpClient
    from kiro_crew.acp.runtime import AcpRuntime
    from kiro_crew.acp.session_handle import AcpSessionHandle

    proc = MagicMock()
    proc.stdin = MagicMock()
    proc.stdin.write = MagicMock()
    proc.stdin.drain = AsyncMock()
    proc.returncode = None
    if kind == "client":
        client = AcpClient(work_dir=tmp_path)
        client._process = proc
        return client, client._stdin_write_lock(), proc.stdin.write
    runtime = AcpRuntime(work_dir=str(tmp_path))
    runtime._process = proc
    runtime._initialized = True
    return (
        AcpSessionHandle("s1", asyncio.Queue(), runtime),
        runtime._stdin_write_lock(),
        proc.stdin.write,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["client", "handle"])
async def test_grant_ending_while_the_answer_waits_for_the_write_lock_writes_nothing(
    monkeypatch, tmp_path, kind
):
    from kiro_crew.trust_patterns import GrantEnded

    clock = _floor_that_lasts(monkeypatch, 0)
    transport, lock, write = _transport_on_a_pipe(kind, tmp_path)
    event = _shell_event(51, "ls -la")
    _record(transport, event)
    transport._permission_options[51] = dict(_RECORDED_OPTIONS)

    await lock.acquire()  # another frame is being written
    pending = asyncio.ensure_future(transport.approve_tool(51, deadline=_deadline_in(600)))
    await until_parked(lock)
    assert not pending.done(), "the answer waits for the write lock"
    clock.offset += 3600  # the grant ends while it waits
    lock.release()

    with pytest.raises(GrantEnded):
        await pending
    write.assert_not_called()
    assert transport._permission_gate_events[51] is event
    assert transport._permission_options[51] == _RECORDED_OPTIONS
    # The person then allows it: one answer, through the same lock.
    assert await transport.approve_tool(51) is True
    write.assert_called_once()
    assert not lock.locked()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("dies", "withdrawn", "raised"),
    [
        pytest.param(True, False, "AcpRuntimeDead", id="died"),
        pytest.param(False, False, "GrantEnded", id="alive"),
        pytest.param(True, True, "ApprovalWithdrawn", id="died-and-withdrawn"),
    ],
)
async def test_what_the_shared_runtime_reports_when_the_grant_ends_during_the_lock_wait(
    monkeypatch, tmp_path, dies, withdrawn, raised
):
    """The grant ends while the answer waits for the shared runtime's write lock,
    and a sibling's stall may mark the runtime dead in the same wait. A runtime
    that died reports its death, so the caller takes the session-reset recovery
    instead of asking a person to approve into a dead pipe; only a live runtime
    reports the ended grant. A withdrawal is read ahead of both: a withdrawn
    approval is withdrawn whatever the pipe's state."""
    from kiro_crew.acp.session_handle import AcpRuntimeDead
    from kiro_crew.permission_floor import ApprovalWithdrawn
    from kiro_crew.trust_patterns import GrantEnded

    expected = {
        "AcpRuntimeDead": AcpRuntimeDead,
        "GrantEnded": GrantEnded,
        "ApprovalWithdrawn": ApprovalWithdrawn,
    }[raised]
    clock = _floor_that_lasts(monkeypatch, 0)
    handle, lock, write = _transport_on_a_pipe("handle", tmp_path)
    _record(handle, _shell_event(52, "ls -la"))
    stop = SimpleNamespace(on=False)

    await lock.acquire()  # a sibling's frame holds the pipe
    pending = asyncio.ensure_future(
        handle.approve_tool(52, deadline=_deadline_in(600), withdraw_if=lambda: stop.on)
    )
    await until_parked(lock)
    clock.offset += 3600  # the grant ends while the answer waits
    if dies:
        handle._runtime._mark_dead("sibling stall")
    stop.on = withdrawn
    lock.release()

    with pytest.raises(expected):
        await pending
    write.assert_not_called()


@pytest.mark.asyncio
async def test_providers_pass_a_deadline_only_when_one_is_given():
    from kiro_crew.acp.session_provider import AcpSessionProvider
    from kiro_crew.providers.acp import AcpProvider

    deadline = _deadline_in(600)
    acp = AcpProvider.__new__(AcpProvider)
    acp._client = SimpleNamespace(approve_tool=AsyncMock(return_value=True))
    session = AcpSessionProvider.__new__(AcpSessionProvider)
    session._handle = SimpleNamespace(approve_tool=AsyncMock(return_value=True))
    session._guarded = lambda awaitable, **_: awaitable

    assert await acp.approve_tool(41) is True
    assert await acp.approve_tool(42, deadline=deadline) is True
    assert await session.approve_tool(43) is True
    assert await session.approve_tool(44, deadline=deadline) is True

    assert [(c.args, c.kwargs) for c in acp._client.approve_tool.await_args_list] == [
        ((41,), {"always": False}),
        ((42,), {"always": False, "deadline": deadline}),
    ]
    assert [(c.args, c.kwargs) for c in session._handle.approve_tool.await_args_list] == [
        ((43,), {"option_id": "allow_once"}),
        ((44,), {"option_id": "allow_once", "deadline": deadline}),
    ]


# ── the floor itself ──


def test_floor_ignores_a_policy_deny(monkeypatch):
    """Governance needs the caller's identity, so only a SECURITY deny refuses here."""
    floor = _floor_module()
    assert floor is not None, "kiro_crew.permission_floor is missing"
    from kiro_crew import hooks as hooks_mod

    monkeypatch.setattr(
        hooks_mod.HookManager,
        "on_tool_call",
        lambda self, *a, **k: hooks_mod.ToolHookResult(
            action=hooks_mod.TOOL_DENY, reason="policy", security_deny=False
        ),
    )
    assert floor.refusal_for(_shell_event(31, "ls")) is None


def test_floor_fails_closed_when_the_gate_raises(monkeypatch):
    floor = _floor_module()
    assert floor is not None, "kiro_crew.permission_floor is missing"
    from kiro_crew import hooks as hooks_mod

    def _boom(self, *a, **k):
        raise RuntimeError("gate broke")

    monkeypatch.setattr(hooks_mod.HookManager, "on_tool_call", _boom)
    assert floor.refusal_for(_shell_event(32, "ls")) is not None


def test_floor_consultation_is_not_counted(monkeypatch):
    """The consumer already counted this request; the floor's re-ask must not."""
    floor = _floor_module()
    assert floor is not None, "kiro_crew.permission_floor is missing"
    emitted = []
    import kiro_crew.metrics.events as events_mod

    monkeypatch.setattr(events_mod, "emit_counter", lambda name, labels: emitted.append(labels))
    floor.refusal_for(_shell_event(33, DENIED_COMMAND))
    assert emitted == []
    from kiro_crew.hooks import ToolHookResult

    ToolHookResult.deny("outside the floor")
    assert len(emitted) == 1


def test_an_identity_bearing_consultation_refuses_a_policy_deny(monkeypatch):
    """With the consumer's identity the governance ceiling applies, so any deny refuses."""
    floor = _floor_module()
    assert floor is not None, "kiro_crew.permission_floor is missing"
    from kiro_crew import hooks as hooks_mod

    seen = {}

    def _gate(self, tool_name, **kwargs):
        seen.update(kwargs)
        return hooks_mod.ToolHookResult(
            action=hooks_mod.TOOL_DENY, reason="policy", security_deny=False
        )

    monkeypatch.setattr(hooks_mod.HookManager, "on_tool_call", _gate)
    reason = floor.refusal_for(
        _shell_event(34, "ls"), session_key="channel:c1:a1", agent="dev", security_only=False
    )
    assert reason == "policy"
    assert seen["session_key"] == "channel:c1:a1"
    assert seen["agent"] == "dev"


def test_an_identity_bearing_consultation_forwards_app(monkeypatch):
    floor = _floor_module()
    assert floor is not None, "kiro_crew.permission_floor is missing"
    from kiro_crew import hooks as hooks_mod

    seen = {}

    def _gate(self, tool_name, **kwargs):
        seen.update(kwargs)
        return hooks_mod.ToolHookResult(
            action=hooks_mod.TOOL_DENY, reason="policy", security_deny=False
        )

    monkeypatch.setattr(hooks_mod.HookManager, "on_tool_call", _gate)
    reason = floor.refusal_for(_shell_event(36, "ls"), app="issue-radar", security_only=False)
    assert reason == "policy"
    assert seen["app"] == "issue-radar"


def test_an_identity_bearing_consultation_is_counted(monkeypatch):
    """It is the consumer's first and only gate decision for the request."""
    floor = _floor_module()
    assert floor is not None, "kiro_crew.permission_floor is missing"
    emitted = []
    import kiro_crew.metrics.events as events_mod

    monkeypatch.setattr(events_mod, "emit_counter", lambda name, labels: emitted.append(labels))
    floor.refusal_for(_shell_event(35, DENIED_COMMAND), security_only=False)
    assert len(emitted) == 1


@pytest.fixture
def _governed_secret_commands(tmp_path, monkeypatch):
    """A ceiling that denies ``*secret*`` commands; records governance audit rows."""
    import dataclasses

    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.platform import context as ctx_mod
    from kiro_crew.platform import governance_profiles as gp
    from kiro_crew.platform.bootstrap import build_default_context
    from kiro_crew.platform.governance import parse_policy

    monkeypatch.setattr(gp, "_PROFILES_DIR", tmp_path / "profiles")
    gp.reset_store()
    ceiling = parse_policy(
        {
            "version": 1,
            "boot": {"fail_closed": True},
            "commands": {"mode": "deny", "deny": ["*secret*"]},
        }
    )
    base = build_default_context(KiroCrewConfig.load())
    ctx_mod.set_context(dataclasses.replace(base, governance=ceiling))
    rows = []
    sel_mock = MagicMock()
    sel_mock.log_governance_decision.side_effect = lambda **kw: rows.append(kw)
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: sel_mock)
    yield rows
    ctx_mod.reset_context()
    gp.reset_store()


def test_security_only_consult_writes_no_governance_audit_row(_governed_secret_commands):
    """The floor discards a policy deny, so it must not record one as a denial."""
    floor = _floor_module()
    assert floor is not None, "kiro_crew.permission_floor is missing"
    assert floor.refusal_for(_shell_event(37, "echo my-secret-value")) is None
    assert _governed_secret_commands == []


def test_identity_bearing_consult_writes_the_governance_audit_row(_governed_secret_commands):
    floor = _floor_module()
    assert floor is not None, "kiro_crew.permission_floor is missing"
    reason = floor.refusal_for(
        _shell_event(38, "echo my-secret-value"),
        session_key="channel:c1:a1",
        agent="dev",
        security_only=False,
    )
    assert reason is not None and "governance" in reason.lower()
    assert [row["outcome"] for row in _governed_secret_commands] == ["denied"]
    assert _governed_secret_commands[0]["agent"] == "dev"


# ── the Agent-Channels loop ──


def _channel_agent():
    return SimpleNamespace(
        id="a1",
        role="dev",
        agent_name="dev",
        session_key="channel:c1:a1",
        _approval_future=None,
        _trusted_commands=set(),
        _trusted_bases=set(),
    )


def _trusted_channel():
    ch = SimpleNamespace(id="c1", trusted=True, members={})
    ch._broadcast = MagicMock()
    ch.post = AsyncMock()
    return ch


def _channel_client(events):
    client = SimpleNamespace()

    async def _stream(message):
        for ev in events:
            yield ev

    client.stream = _stream
    client.approve_tool = AsyncMock()
    client.reject_tool = AsyncMock()
    return client


def _record_channel_audit(monkeypatch, order):
    sel_mock = MagicMock()

    def _log(**kwargs):
        order.append(("audit", kwargs))

    sel_mock.log_tool_invocation.side_effect = _log
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: sel_mock)
    return sel_mock


def _set_channel_approval_result(client, order, result):
    async def _approve(request_id):
        order.append(("approve", request_id))
        return result

    client.approve_tool.side_effect = _approve


@pytest.mark.asyncio
async def test_trusted_channel_rejects_what_the_gate_denies(monkeypatch):
    """Channel trust and YOLO sit behind the gate: neither request is approved."""
    from kiro_crew.channel import _stream_task
    from kiro_crew.providers.base import EVENT_COMPLETE

    sel_mock = MagicMock()
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: sel_mock)
    client = _channel_client(
        [
            _shell_event("req-cmd", DENIED_COMMAND),
            _config_write_event("req-cfg"),
            SimpleNamespace(kind=EVENT_COMPLETE),
        ]
    )
    await _stream_task(_channel_agent(), _trusted_channel(), client, "go", is_yolo=lambda: True)
    client.approve_tool.assert_not_awaited()
    assert [c.args[0] for c in client.reject_tool.await_args_list] == ["req-cmd", "req-cfg"]
    rows = [kw for _, kw in sel_mock.log_tool_invocation.call_args_list]
    denials = [kw for kw in rows if kw.get("outcome") == "rejected_hook_deny"]
    assert len(denials) == 2
    # Permission events populate only ``title``; the audit row still names the tool.
    assert [kw.get("tool_name") for kw in denials] == [
        f"Running: {DENIED_COMMAND}",
        _config_write_event("req-cfg").title,
    ]
    assert all(kw.get("session_key") == "channel:c1:a1" for kw in denials)


@pytest.mark.asyncio
async def test_trusted_channel_still_auto_approves_an_allowed_call(monkeypatch):
    from kiro_crew.channel import _stream_task
    from kiro_crew.providers.base import EVENT_COMPLETE

    monkeypatch.setattr("kiro_crew.sel.sel", lambda: MagicMock())
    client = _channel_client(
        [_shell_event("req-ls", "ls -la"), SimpleNamespace(kind=EVENT_COMPLETE)]
    )
    await _stream_task(_channel_agent(), _trusted_channel(), client, "go")
    client.approve_tool.assert_awaited_once_with("req-ls")
    client.reject_tool.assert_not_awaited()


@pytest.mark.asyncio
async def test_channel_gate_carries_the_agent_identity(monkeypatch):
    """Governance keys on session + agent; the channel must pass its own."""
    from kiro_crew import hooks as hooks_mod
    from kiro_crew.channel import _stream_task
    from kiro_crew.providers.base import EVENT_COMPLETE

    seen = {}

    def _gate(self, tool_name, **kwargs):
        seen.update(kwargs)
        return hooks_mod.ToolHookResult(action=hooks_mod.TOOL_DENY, reason="p", security_deny=False)

    monkeypatch.setattr(hooks_mod.HookManager, "on_tool_call", _gate)
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: MagicMock())
    client = _channel_client([_shell_event("req-x", "ls"), SimpleNamespace(kind=EVENT_COMPLETE)])
    await _stream_task(_channel_agent(), _trusted_channel(), client, "go")
    assert seen.get("session_key") == "channel:c1:a1"
    assert seen.get("agent") == "dev"
    client.approve_tool.assert_not_awaited()


@pytest.mark.asyncio
async def test_trusted_channel_rejects_an_unverifiable_shell_command(monkeypatch):
    """A shell call whose command cannot be recovered is refused, as on every surface."""
    from kiro_crew.channel import _stream_task
    from kiro_crew.providers.base import EVENT_COMPLETE

    monkeypatch.setattr("kiro_crew.sel.sel", lambda: MagicMock())
    raw = AcpEvent(
        kind=EVENT_PERMISSION_REQUEST,
        request_id="req-raw",
        title="Running: ls /tmp",
        is_shell=True,
        tool_input="ls /tmp",
    )
    assert raw.shell_command is None
    client = _channel_client([raw, SimpleNamespace(kind=EVENT_COMPLETE)])
    await _stream_task(_channel_agent(), _trusted_channel(), client, "go")
    client.approve_tool.assert_not_awaited()
    client.reject_tool.assert_awaited_once_with("req-raw")


@pytest.mark.asyncio
@pytest.mark.parametrize("approval_sent", [False, True])
@pytest.mark.parametrize(
    ("trusted", "yolo", "success_outcome"),
    [
        (True, False, "auto_approved_channel_trust"),
        (False, True, "auto_approved_yolo"),
    ],
)
async def test_channel_auto_approval_audits_the_transport_result(
    monkeypatch, approval_sent, trusted, yolo, success_outcome
):
    from kiro_crew.channel import _stream_task
    from kiro_crew.permission_floor import OUTCOME_REJECTED_TRANSPORT_FLOOR
    from kiro_crew.providers.base import EVENT_COMPLETE

    order = []
    _record_channel_audit(monkeypatch, order)
    agent = _channel_agent()
    channel = _trusted_channel()
    channel.trusted = trusted
    client = _channel_client(
        [_shell_event("req-auto", "ls -la"), SimpleNamespace(kind=EVENT_COMPLETE)]
    )
    _set_channel_approval_result(client, order, approval_sent)

    await _stream_task(agent, channel, client, "go", is_yolo=lambda: yolo)

    expected = success_outcome if approval_sent else OUTCOME_REJECTED_TRANSPORT_FLOOR
    assert [entry[0] for entry in order] == ["audit", "approve", "audit"]
    assert order[0][1]["outcome"] == OUTCOME_PENDING_APPROVAL
    assert order[0][1]["tool_name"] == "Running: ls -la"
    assert order[1][1] == "req-auto"
    assert order[2][1]["outcome"] == expected
    assert order[2][1]["tool_name"] == "Running: ls -la"


@pytest.mark.asyncio
@pytest.mark.parametrize("approval_sent", [False, True])
async def test_channel_trusted_pattern_audits_the_transport_result(monkeypatch, approval_sent):
    from kiro_crew import name_grant
    from kiro_crew.channel import _stream_task
    from kiro_crew.permission_floor import OUTCOME_REJECTED_TRANSPORT_FLOOR
    from kiro_crew.providers.base import EVENT_COMPLETE

    async def _allow_name_grant(command, **_):
        return None

    monkeypatch.setattr(name_grant, "refusal_for_command_off_loop", _allow_name_grant)
    order = []
    _record_channel_audit(monkeypatch, order)
    agent = _channel_agent()
    agent._trusted_bases = {"ls"}
    channel = _trusted_channel()
    channel.trusted = False
    client = _channel_client(
        [_shell_event("req-pattern", "ls -la"), SimpleNamespace(kind=EVENT_COMPLETE)]
    )
    _set_channel_approval_result(client, order, approval_sent)

    await _stream_task(agent, channel, client, "go")

    expected = (
        "auto_approved_trusted_pattern" if approval_sent else OUTCOME_REJECTED_TRANSPORT_FLOOR
    )
    assert [entry[0] for entry in order] == ["audit", "approve", "audit"]
    assert order[0][1]["outcome"] == OUTCOME_PENDING_APPROVAL
    assert order[0][1]["metadata"] == {"pattern": "base:ls"}
    assert order[2][1]["outcome"] == expected
    assert order[2][1]["tool_name"] == "Running: ls -la"
    if approval_sent:
        assert order[2][1]["metadata"] == {"pattern": "base:ls"}


@pytest.mark.asyncio
@pytest.mark.parametrize("approval_sent", [False, True])
async def test_channel_human_approval_audits_the_transport_result(monkeypatch, approval_sent):
    from kiro_crew import name_grant
    from kiro_crew.channel import _stream_task
    from kiro_crew.permission_floor import OUTCOME_REJECTED_TRANSPORT_FLOOR
    from kiro_crew.providers.base import EVENT_COMPLETE

    agent = _channel_agent()
    channel = _trusted_channel()
    channel.trusted = False

    async def _post(*args, **kwargs):
        if kwargs.get("msg_type") == "approval":
            agent._approval_future.set_result("trust")

    channel.post = AsyncMock(side_effect=_post)
    monkeypatch.setattr(name_grant, "pin_human_approval", lambda command, **_: None)
    order = []
    _record_channel_audit(monkeypatch, order)
    client = _channel_client(
        [_shell_event("req-human", "ls -la"), SimpleNamespace(kind=EVENT_COMPLETE)]
    )
    _set_channel_approval_result(client, order, approval_sent)

    await _stream_task(agent, channel, client, "go")

    expected = "trust" if approval_sent else OUTCOME_REJECTED_TRANSPORT_FLOOR
    assert [entry[0] for entry in order] == ["audit", "approve", "audit"]
    assert order[0][1]["outcome"] == OUTCOME_PENDING_APPROVAL
    assert order[0][1]["metadata"] == {"human_decision": "trust"}
    assert order[2][1]["outcome"] == expected
    assert order[2][1]["tool_name"] == "Running: ls -la"
    assert order[2][1]["metadata"] == {"human_decision": "trust"}
    assert channel.trusted is True


@pytest.mark.asyncio
async def test_channel_human_rejection_writes_a_single_row(monkeypatch):
    """A human "no" never reaches approve_tool, so it is audited exactly once."""
    from kiro_crew.channel import _stream_task
    from kiro_crew.providers.base import EVENT_COMPLETE

    agent = _channel_agent()
    channel = _trusted_channel()
    channel.trusted = False

    async def _post(*args, **kwargs):
        if kwargs.get("msg_type") == "approval":
            agent._approval_future.set_result("rejected")

    channel.post = AsyncMock(side_effect=_post)
    order = []
    _record_channel_audit(monkeypatch, order)
    client = _channel_client(
        [_shell_event("req-human-no", "ls -la"), SimpleNamespace(kind=EVENT_COMPLETE)]
    )

    await _stream_task(agent, channel, client, "go")

    client.approve_tool.assert_not_awaited()
    client.reject_tool.assert_awaited_once_with("req-human-no")
    assert [(entry[0], entry[1]["outcome"]) for entry in order] == [("audit", "rejected")]


@pytest.mark.asyncio
async def test_channel_human_rejection_is_audited_when_the_transport_raises(monkeypatch):
    """``reject_tool`` can raise (a dead runtime); the human's "no" is on record first."""
    from kiro_crew.acp.client import AcpError
    from kiro_crew.channel import _stream_task
    from kiro_crew.providers.base import EVENT_COMPLETE

    agent = _channel_agent()
    channel = _trusted_channel()
    channel.trusted = False

    async def _post(*args, **kwargs):
        if kwargs.get("msg_type") == "approval":
            agent._approval_future.set_result("rejected")

    channel.post = AsyncMock(side_effect=_post)
    order = []
    _record_channel_audit(monkeypatch, order)
    client = _channel_client(
        [_shell_event("req-dead-no", "ls -la"), SimpleNamespace(kind=EVENT_COMPLETE)]
    )

    async def _reject(request_id):
        order.append(("reject", request_id))
        raise AcpError("runtime gone")

    client.reject_tool.side_effect = _reject

    await _stream_task(agent, channel, client, "go")

    client.approve_tool.assert_not_awaited()
    assert [entry[0] for entry in order] == ["audit", "reject"]
    row = order[0][1]
    assert row["outcome"] == "rejected"
    assert row["session_key"] == "channel:c1:a1"
    assert row["agent"] == "dev"
    assert row["source"] == "channel"
    assert row["tool_name"] == "Running: ls -la"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("trusted", "yolo"),
    [(True, False), (False, True)],
)
async def test_channel_auto_approval_is_audited_when_the_transport_raises(
    monkeypatch, trusted, yolo
):
    """``approve_tool`` can raise (a dead runtime); the decision must already be on record."""
    from kiro_crew.acp.session_handle import AcpRuntimeDead
    from kiro_crew.channel import _stream_task
    from kiro_crew.providers.base import EVENT_COMPLETE

    order = []
    _record_channel_audit(monkeypatch, order)
    agent = _channel_agent()
    channel = _trusted_channel()
    channel.trusted = trusted
    client = _channel_client(
        [_shell_event("req-dead", "ls -la"), SimpleNamespace(kind=EVENT_COMPLETE)]
    )

    async def _approve(request_id):
        order.append(("approve", request_id))
        raise AcpRuntimeDead("runtime gone")

    client.approve_tool.side_effect = _approve

    await _stream_task(agent, channel, client, "go", is_yolo=lambda: yolo)

    assert [entry[0] for entry in order] == ["audit", "approve"]
    pending = order[0][1]
    assert pending["outcome"] == OUTCOME_PENDING_APPROVAL
    assert pending["session_key"] == "channel:c1:a1"
    assert pending["agent"] == "dev"
    assert pending["source"] == "channel"
    assert pending["tool_name"] == "Running: ls -la"


@pytest.mark.asyncio
async def test_channel_blocked_tool_row_names_the_tool(monkeypatch):
    """Permission events populate only ``title``; the blocked-tool row still names it."""
    from kiro_crew.channel import _stream_task
    from kiro_crew.providers.base import EVENT_COMPLETE

    order = []
    _record_channel_audit(monkeypatch, order)
    title = "mcp__kirocrew-core__send_message"
    blocked = AcpEvent(kind=EVENT_PERMISSION_REQUEST, request_id="req-blocked", title=title)
    client = _channel_client([blocked, SimpleNamespace(kind=EVENT_COMPLETE)])

    await _stream_task(_channel_agent(), _trusted_channel(), client, "go")

    client.approve_tool.assert_not_awaited()
    client.reject_tool.assert_awaited_once_with("req-blocked")
    rows = [kw for _, kw in order]
    assert [(kw["outcome"], kw["tool_name"]) for kw in rows] == [("rejected_blocked_tool", title)]
