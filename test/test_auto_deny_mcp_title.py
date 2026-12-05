"""``hooks.auto_deny_tools`` in the ``@server/tool`` spelling binds to an ``mcp__`` title.

A harness that sends no ``_meta.kiro`` block (claude) names an MCP call only in its
title, ``mcp__<server>__<tool>``, so the call reaches the gate with no server. The
``mcp-auto-deny`` tier reads that title through the governance split and denies it
when an operator's ``@server/tool``, ``@server`` or ``Running: @server/*`` rule names
it. The reading is deny-only: the grant tiers never see it.

claude-agent-acp 0.113.0 titles the call ``<server>: <tool>`` and keeps the
``mcp__`` name on the ``tool_call`` frame, so the same rules are read against
that stated name too, under either title.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kiro_crew.acp import _dispatch
from kiro_crew.acp.types import EVENT_PERMISSION_REQUEST, JsonRpcMessage
from kiro_crew.acp_backends import ACP_BACKEND_CLAUDE
from kiro_crew.hooks import (
    TOOL_ALLOW,
    TOOL_AUTO_APPROVE,
    TOOL_DENY,
    HookManager,
    HooksConfig,
    hook_gate_kwargs,
)

_CLAUDE_MCP_CAPTURE = (
    Path(__file__).parent / "fixtures" / "acp_frames" / "claude" / "mcp-stdio-mount-live.jsonl"
)


@pytest.mark.parametrize("rule", ["@atlassian/delete*", "@atlassian", "Running: @atlassian/*"])
def test_an_identity_spelled_rule_denies_the_bare_mcp_title(rule):
    result = HookManager(HooksConfig(auto_deny_tools=[rule])).on_tool_call(
        "mcp__atlassian__deleteJiraIssue"
    )
    assert result.action == TOOL_DENY


def test_a_tool_level_rule_leaves_a_sibling_tool_alone():
    manager = HookManager(HooksConfig(auto_deny_tools=["@atlassian/delete*"]))
    assert manager.on_tool_call("mcp__atlassian__getJiraIssue").action == TOOL_ALLOW


def test_another_servers_rule_does_not_bind():
    manager = HookManager(HooksConfig(auto_deny_tools=["@github/*"]))
    assert manager.on_tool_call("mcp__atlassian__deleteJiraIssue").action == TOOL_ALLOW


def test_a_server_name_with_double_underscores_splits_on_the_last_one():
    # The governance split: the tool is the last ``__`` segment.
    manager = HookManager(HooksConfig(auto_deny_tools=["@npm__playwright/click"]))
    assert manager.on_tool_call("mcp__npm__playwright__click").action == TOOL_DENY


def test_a_title_with_no_server_is_not_read_as_an_identity():
    manager = HookManager(HooksConfig(auto_deny_tools=["@/x"]))
    assert manager.on_tool_call("mcp____x").action == TOOL_ALLOW


def test_the_title_reading_grants_nothing():
    manager = HookManager(HooksConfig(auto_approve_tools=["@atlassian/*"]))
    assert manager.on_tool_call("mcp__atlassian__deleteJiraIssue").action != TOOL_AUTO_APPROVE


def _claude_mcp_permission_event():
    lines = _CLAUDE_MCP_CAPTURE.read_text(encoding="utf-8").splitlines()
    return _permission_event(json.loads(line) for line in lines if line.strip())


def _permission_event(frames):
    """The permission event the shared parser builds from *frames*, in order."""
    caches: dict = {
        "tool_input_cache": {},
        "shell_cache": {},
        "raw_params_cache": {},
        "mcp_server_name_cache": {},
        "tool_name_cache": {},
        "tool_input_redacted_cache": {},
        "diff_path_cache": {},
        "harness_tool_name_cache": {},
    }
    for frame in frames:
        params = frame.get("params") or {}
        if frame.get("method") == "session/update":
            _dispatch.parse_session_update(params.get("update") or {}, **caches)
        elif frame.get("method") == "session/request_permission":
            msg = JsonRpcMessage(id=frame["id"], method=frame["method"], params=params)
            event, _ = _dispatch.build_permission_event(
                msg, **caches, harness_backend=ACP_BACKEND_CLAUDE
            )
            assert event is not None and event.kind == EVENT_PERMISSION_REQUEST
            return event
    raise AssertionError("no permission request in the frames")


def _judge(event, **config):
    return (
        HookManager(HooksConfig(**config))
        .on_tool_call(event.title, **hook_gate_kwargs(event))
        .action
    )


def test_a_live_claude_mcp_permission_request_is_denied_by_a_server_rule():
    # The title is the release's own spelling of the call; the name the adapter
    # stated for it is the same on every release.
    event = _claude_mcp_permission_event()
    assert event.harness_tool_id == "claude#mcp__crew-probe__crew_probe_echo"
    assert _judge(event, auto_deny_tools=["@crew-probe/*"]) == TOOL_DENY
    assert _judge(event, auto_deny_tools=["@other/*"]) == TOOL_ALLOW


def _new_title_frames(
    title="crew-probe: crew_probe_echo", stated="mcp__crew-probe__crew_probe_echo"
):
    """The ``tool_call`` frame and the ``session/request_permission`` that
    claude-agent-acp 0.113.0 sent for one MCP call: the title is
    ``<server>: <tool>``, and ``name`` and ``_meta.claudeCode.toolName`` keep the
    ``mcp__<server>__<tool>`` name. *title* and *stated* replace those two."""
    call = {
        "toolCallId": "toolu_stub_003_0",
        "name": stated,
        "rawInput": {},
        "status": "pending",
        "title": title,
        "kind": "other",
        "content": [],
    }
    server = {"name": "crew-probe", "source": "dynamic"}
    return [
        {
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {
                "sessionId": "claude-session-1",
                "update": {
                    **call,
                    "sessionUpdate": "tool_call",
                    "_meta": {"claudeCode": {"toolName": stated}},
                },
            },
        },
        {
            "jsonrpc": "2.0",
            "id": 0,
            "method": "session/request_permission",
            "params": {
                "sessionId": "claude-session-1",
                "toolCall": {
                    **call,
                    "_meta": {"claudeCode": {"toolName": stated, "mcpServer": server}},
                },
                "options": [
                    {"optionId": "allow-once", "name": "Yes", "kind": "allow_once"},
                    {"optionId": "reject", "name": "No", "kind": "reject_once"},
                ],
            },
        },
    ]


def test_a_server_rule_denies_a_claude_mcp_call_titled_server_colon_tool():
    event = _permission_event(_new_title_frames())
    assert event.title == "crew-probe: crew_probe_echo"
    assert _judge(event, auto_deny_tools=["@crew-probe/*"]) == TOOL_DENY
    assert _judge(event, auto_deny_tools=["@other/*"]) == TOOL_ALLOW


_RULES_NAMING_THE_PROBE = [
    "@crew-probe/*",
    "@crew-probe",
    "@crew-probe/crew_probe_echo",
    "Running: @crew-probe/*",
    "mcp__crew-probe__*",
    "mcp__crew-probe__crew_probe_echo",
]


@pytest.mark.parametrize("rule", _RULES_NAMING_THE_PROBE)
def test_every_spelling_of_the_rule_denies_under_either_title(rule):
    for event in (_claude_mcp_permission_event(), _permission_event(_new_title_frames())):
        assert _judge(event, auto_deny_tools=[rule]) == TOOL_DENY, event.title


def test_a_rule_written_on_the_new_title_still_denies_it():
    event = _permission_event(_new_title_frames())
    assert _judge(event, auto_deny_tools=["crew-probe: *"]) == TOOL_DENY


@pytest.mark.parametrize("rule", _RULES_NAMING_THE_PROBE)
def test_the_stated_name_grants_nothing(rule):
    event = _permission_event(_new_title_frames())
    assert _judge(event, auto_approve_tools=[rule]) == TOOL_ALLOW


def test_a_call_no_rule_names_is_left_to_the_approval_step():
    event = _permission_event(_new_title_frames())
    assert _judge(event) == TOOL_ALLOW
    assert _judge(event, auto_deny_tools=["@crew-probe/other_tool"]) == TOOL_ALLOW


def test_a_stated_server_name_with_double_underscores_splits_on_the_last_one():
    event = _permission_event(
        _new_title_frames("npm__playwright: click", "mcp__npm__playwright__click")
    )
    assert _judge(event, auto_deny_tools=["@npm__playwright/click"]) == TOOL_DENY
    assert _judge(event, auto_deny_tools=["@npm/*"]) == TOOL_ALLOW


def test_a_separator_inside_the_title_does_not_change_the_server_that_is_read():
    # The title is never split: only the stated name says which server it is.
    event = _permission_event(_new_title_frames("my: server: tool", "mcp__my_server__tool"))
    assert _judge(event, auto_deny_tools=["@my_server/*"]) == TOOL_DENY
    assert _judge(event, auto_deny_tools=["@my/*"]) == TOOL_ALLOW


def test_a_title_naming_another_server_is_denied_by_a_rule_on_either():
    event = _permission_event(_new_title_frames(title="other: crew_probe_echo"))
    assert _judge(event, auto_deny_tools=["@crew-probe/*"]) == TOOL_DENY
    assert _judge(event, auto_deny_tools=["other: *"]) == TOOL_DENY


def test_the_stated_name_is_read_without_the_frames_name_field():
    frames = _new_title_frames()
    del frames[0]["params"]["update"]["name"]
    del frames[1]["params"]["toolCall"]["name"]
    assert _judge(_permission_event(frames), auto_deny_tools=["@crew-probe/*"]) == TOOL_DENY


def test_a_new_title_with_no_adapter_stamp_is_judged_by_its_title_alone():
    frames = _new_title_frames()
    del frames[0]["params"]["update"]["_meta"]
    del frames[1]["params"]["toolCall"]["_meta"]
    event = _permission_event(frames)
    assert _judge(event, auto_deny_tools=["@crew-probe/*"]) == TOOL_ALLOW
    assert _judge(event, auto_deny_tools=["crew-probe: *"]) == TOOL_DENY
