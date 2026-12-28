"""The batch write guard on the Claude harness while helper agents run.

claude-agent-acp can send a Workflow or background agent's call on the root
session with no ``parentToolUseId``, before the agent's task is registered; a
later frame names its parent Agent call, stamped or on the child's own session.
Until then the call looks like one of the lead's. Once a frame names it a child's,
it leaves the lead's batch, on the dedicated client and on the shared-runtime
handle alike, and a stamped child call never joins it. The lead's own read and
write sent in one step are still refused.

A file write's ``#`` and digits is a colour or an anchor, not a PR or issue
number: it is never cited, so a write whose only new value is ``#333`` passes.
Shell commands keep the rule.
"""

from __future__ import annotations

import asyncio
import importlib
import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.acp.types import EVENT_PERMISSION_REQUEST, AcpEvent, JsonRpcMessage

_UNSEEN_SHA = "1f69e7c13c1bb4c1b0bb1fa5b1e2f75c73a25ae0"
_MERGE = f"gh pr merge 7 --squash --match-head-commit {_UNSEEN_SHA}"
_AGENT_CALL = "toolu_agent"
_KEY = "chat-1-test"


def _guard():
    return importlib.import_module("kiro_crew.acp.batch_guard")


@pytest.fixture(autouse=True)
def _guard_on(_floor_monkeypatch):
    _floor_monkeypatch.setattr(_guard(), "guard_settings", lambda: (True, ()))


def _client(tmp_path):
    from kiro_crew.acp.client import AcpClient
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE

    client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_CLAUDE)
    client._send_response = AsyncMock()
    client._send_error = AsyncMock()
    client._session_id = "s1"
    client._session_key = _KEY
    client._batch_window.set_feeding(True)
    return client


def _handle(_tmp_path=None):
    from kiro_crew.acp.session_handle import AcpSessionHandle

    runtime = MagicMock()
    runtime.acp_backend = "claude"
    runtime.send_response = AsyncMock()
    runtime.send_error = AsyncMock()
    handle = AcpSessionHandle("s1", asyncio.Queue(), runtime, session_key=_KEY)
    handle._batch_window.set_feeding(True)
    return handle


_TRANSPORTS = [
    pytest.param(_client, id="AcpClient"),
    pytest.param(_handle, id="AcpSessionHandle"),
]


def _feed(transport, msg: JsonRpcMessage) -> None:
    if hasattr(transport, "_handle_update"):
        transport._handle_update(msg)
        return
    transport._extract_tool_event(msg)
    transport._extract_tool_call_update(msg)


def _frame(sid: str, update: dict) -> JsonRpcMessage:
    return JsonRpcMessage(method="session/update", params={"sessionId": sid, "update": update})


def _call(call_id: str, command: str, *, stamp: str = "") -> JsonRpcMessage:
    claude: dict = {"toolName": "Bash"}
    if stamp:
        claude["parentToolUseId"] = stamp
    return _frame(
        "s1",
        {
            "sessionUpdate": "tool_call",
            "toolCallId": call_id,
            "title": command,
            "kind": "execute",
            "status": "pending",
            "rawInput": {"command": command},
            "_meta": {"claudeCode": claude},
        },
    )


def _agent_call() -> JsonRpcMessage:
    return _frame(
        "s1",
        {
            "sessionUpdate": "tool_call",
            "toolCallId": _AGENT_CALL,
            "title": "Task",
            "kind": "think",
            "status": "pending",
            "rawInput": {"description": "look around", "prompt": "x"},
            "_meta": {"claudeCode": {"toolName": "Agent"}},
        },
    )


def _naming_update(call_id: str, *, routed: bool) -> JsonRpcMessage:
    """The update that first names *call_id* a child's: stamped with its Agent call
    on the root session, or *routed* to the child's own session."""
    update: dict = {"sessionUpdate": "tool_call_update", "toolCallId": call_id}
    if routed:
        return _frame("child-1", update)
    update["_meta"] = {"claudeCode": {"toolName": "Bash", "parentToolUseId": _AGENT_CALL}}
    return _frame("s1", update)


def _ask(request_id: int, call_id: str, command: str) -> AcpEvent:
    return AcpEvent(
        kind=EVENT_PERMISSION_REQUEST,
        request_id=request_id,
        tool_call_id=call_id,
        title=command,
        tool_kind="execute",
        is_shell=True,
        tool_input=json.dumps({"command": command}),
    )


# -- a helper's call does not hold the lead's batch --


@pytest.mark.asyncio
@pytest.mark.parametrize("make_transport", _TRANSPORTS)
@pytest.mark.parametrize("routed", [False, True], ids=["stamped", "routed"])
async def test_a_helper_call_named_by_a_later_frame_leaves_the_leads_batch(
    tmp_path, make_transport, routed
):
    transport = make_transport(tmp_path)
    _feed(transport, _agent_call())
    # The helper's read, sent on the root session before its task registered.
    _feed(transport, _call("toolu_helper_read", "gh pr view 7 --json headRefOid"))
    _feed(transport, _naming_update("toolu_helper_read", routed=routed))
    # The lead's write, sent alone, while the helper's read is still running.
    _feed(transport, _call("toolu_lead_write", _MERGE))
    transport._permission_gate_events[41] = _ask(41, "toolu_lead_write", _MERGE)

    assert await transport.approve_tool(41) is True


@pytest.mark.asyncio
@pytest.mark.parametrize("make_transport", _TRANSPORTS)
async def test_a_helper_call_no_frame_names_is_still_read_as_the_leads(tmp_path, make_transport):
    # The control: until a frame names its parent, the call is the lead's.
    transport = make_transport(tmp_path)
    _feed(transport, _agent_call())
    _feed(transport, _call("toolu_helper_read", "gh pr view 7 --json headRefOid"))
    _feed(transport, _call("toolu_lead_write", _MERGE))
    transport._permission_gate_events[42] = _ask(42, "toolu_lead_write", _MERGE)

    assert await transport.approve_tool(42) is False
    assert _UNSEEN_SHA[:12] in (transport.take_batch_refusal(42) or "")


@pytest.mark.asyncio
@pytest.mark.parametrize("make_transport", _TRANSPORTS)
async def test_a_stamped_helper_call_never_joins_the_leads_batch(tmp_path, make_transport):
    transport = make_transport(tmp_path)
    _feed(transport, _agent_call())
    _feed(transport, _call("toolu_helper_read", "gh pr view 7", stamp=_AGENT_CALL))
    _feed(transport, _call("toolu_lead_write", _MERGE))
    transport._permission_gate_events[43] = _ask(43, "toolu_lead_write", _MERGE)

    assert await transport.approve_tool(43) is True


@pytest.mark.asyncio
@pytest.mark.parametrize("make_transport", _TRANSPORTS)
async def test_the_leads_own_read_and_write_in_one_step_are_still_refused(tmp_path, make_transport):
    transport = make_transport(tmp_path)
    _feed(transport, _call("toolu_lead_read", "gh pr view 7 --json headRefOid"))
    _feed(transport, _call("toolu_lead_write", _MERGE))
    transport._permission_gate_events[44] = _ask(44, "toolu_lead_write", _MERGE)

    assert await transport.approve_tool(44) is False


@pytest.mark.asyncio
@pytest.mark.parametrize("make_transport", _TRANSPORTS)
async def test_a_guard_refusal_row_names_the_session(tmp_path, monkeypatch, make_transport):
    from kiro_crew import permission_floor

    audit = MagicMock()
    monkeypatch.setattr(permission_floor.sel_mod, "sel", lambda: audit)
    transport = make_transport(tmp_path)
    _feed(transport, _call("toolu_lead_read", "gh pr view 7 --json headRefOid"))
    _feed(transport, _call("toolu_lead_write", _MERGE))
    transport._permission_gate_events[45] = _ask(45, "toolu_lead_write", _MERGE)

    assert await transport.approve_tool(45) is False
    rows = [
        c.kwargs
        for c in audit.log_tool_invocation.call_args_list
        if c.kwargs.get("source") == _guard().AUDIT_SOURCE
    ]
    assert [r["session_key"] for r in rows] == [_KEY]
    assert _UNSEEN_SHA[:12] in rows[0]["metadata"]["reason"]


def test_a_forgotten_call_keeps_what_it_held_seen_when_the_batch_ends():
    guard = _guard()
    window = guard.BatchWindow()
    window.dispatched("h", guard.READ, text=json.dumps({"item": "it_16e4c6ed"}))
    window.settled("h", "head d25f0e89912c9713fdbb7a1ed451c75b840a2c6a")
    window.forget("h")
    assert "it_16e4c6ed" not in window.seen
    window.dispatched("next", guard.READ, text="")
    assert "it_16e4c6ed" in window.seen
    assert "d25f0e89912c9713fdbb7a1ed451c75b840a2c6a" in window.seen


# -- a colour in a file write is no id --


_COLOURS = ["a { color:#333 }", "background: #000000;", "border:1px solid #474"]


def _edit(window, call_id: str, content: str) -> None:
    guard = _guard()
    text = json.dumps({"file_path": "/w/site.css", "old_string": "", "new_string": content})
    window.dispatched(call_id, guard.WRITE, text=text, edit=True)


@pytest.mark.parametrize("content", _COLOURS)
def test_a_file_write_whose_only_new_value_is_a_colour_is_not_refused(content):
    guard = _guard()
    window = guard.BatchWindow()
    window.dispatched("r", guard.READ, text=json.dumps({"command": "cat site.css"}))
    _edit(window, "e", content)
    assert window.refusal_for("e", guard.WRITE) is None


@pytest.mark.parametrize("content", _COLOURS)
def test_the_same_text_in_a_command_still_counts_as_a_number(content):
    guard = _guard()
    window = guard.BatchWindow()
    window.dispatched("r", guard.READ, text=json.dumps({"command": "cat site.css"}))
    command = f"git commit -m {json.dumps(content)}"
    window.dispatched("w", guard.WRITE, command, text=json.dumps({"command": command}))
    assert window.refusal_for("w", guard.WRITE) is not None


def test_a_gh_pr_comment_beside_a_read_is_still_refused():
    guard = _guard()
    window = guard.BatchWindow()
    window.dispatched("r", guard.READ, text=json.dumps({"command": "gh pr list --state open"}))
    command = "gh pr comment 1234 --body 'merged'"
    window.dispatched("w", guard.WRITE, command, text=json.dumps({"command": command}))
    reason = window.refusal_for("w", guard.WRITE)
    assert reason is not None and "1234" in reason


def test_a_file_write_still_cites_its_other_values():
    guard = _guard()
    window = guard.BatchWindow()
    window.dispatched("r", guard.READ, text=json.dumps({"command": "gh pr view 7"}))
    _edit(window, "e", f"color:#333; head {_UNSEEN_SHA}")
    reason = window.refusal_for("e", guard.WRITE)
    assert reason is not None and _UNSEEN_SHA[:12] in reason and "`333`" not in reason


def test_a_colour_in_a_file_write_is_seen_once_its_batch_ends():
    guard = _guard()
    window = guard.BatchWindow()
    _edit(window, "e", "color:#333")
    assert "333" not in window.seen
    window.settled("e")
    window.dispatched("next", guard.READ, text="")
    assert "333" in window.seen


def test_a_colour_in_a_write_that_ends_a_stale_batch_waits_for_its_own_batch():
    # The only open call is past its TTL, so this write starts a new batch.
    guard = _guard()
    now = [0.0]
    window = guard.BatchWindow(clock=lambda: now[0])
    window.dispatched("old", guard.READ, text="")
    now[0] = guard.OPEN_MEMBER_TTL_SECS + 1
    _edit(window, "e", "color:#333")
    assert "333" not in window.seen
    window.settled("e")
    window.dispatched("next", guard.READ, text="")
    assert "333" in window.seen
