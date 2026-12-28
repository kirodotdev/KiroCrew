"""KAS asks twice about a shell call that names a folder: the command, then the folder.

Both requests carry the call's one id, first as ``run_command`` and then as
``list_directory``. The frames go through the real parser, permission builder, event
conversion and ``HookManager``: the second question is judged and shown as a listing of
the folder, never as the command again.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from governance_chokepoints_helpers import _install, _isolate  # noqa: F401 -- autouse

from kiro_crew.acp._dispatch import build_permission_event, parse_session_update
from kiro_crew.acp.types import JsonRpcMessage
from kiro_crew.acp_backends import ACP_BACKEND_KAS
from kiro_crew.cli_chat import _target_path
from kiro_crew.dashboard.chat_utils import _broadcast_auto_tool
from kiro_crew.hook_output import keep_post_tool_input
from kiro_crew.hook_runtime.tool_identity import hook_gate_kwargs
from kiro_crew.hooks import (
    TOOL_ALLOW,
    TOOL_AUTO_APPROVE,
    TOOL_DENY,
    HookManager,
    HooksConfig,
)
from kiro_crew.providers.acp import AcpProvider
from kiro_crew.providers.base import LLMEvent

_CALL, _SESSION, _COMMAND = "run_command_call_1", "sess_probe", "touch once.txt"


def _caches() -> dict[str, Any]:
    names = (
        "tool_input_cache",
        "tool_input_redacted_cache",
        "shell_cache",
        "raw_params_cache",
        "mcp_server_name_cache",
        "tool_name_cache",
        "diff_path_cache",
        "harness_tool_name_cache",
        "identity_unreadable_cache",
        "tool_kind_cache",
    )
    return {**{name: {} for name in names}, "cache_scope": _SESSION}


def _ask(caches: dict[str, Any], tool: str, title: str, consent: dict[str, str]) -> LLMEvent:
    message = {
        "jsonrpc": "2.0",
        "id": f"req-{tool}",
        "method": "session/request_permission",
        "params": {
            "sessionId": _SESSION,
            "toolCall": {"toolCallId": _CALL, "status": "pending", "title": title},
            "options": [{"optionId": "accept", "name": "Allow", "kind": "allow_once"}],
            "_meta": {"kiro": {"toolId": tool, "consent": {**consent, "askType": "implicit"}}},
        },
    }
    event, _recorded = build_permission_event(
        JsonRpcMessage.from_dict(message),
        **caches,
        kas_consent_meta=True,
        harness_backend=ACP_BACKEND_KAS,
    )
    assert event is not None
    return AcpProvider._to_llm_event(event)


def _both_questions(
    arguments: dict[str, Any], *, kind: str = "execute"
) -> tuple[LLMEvent, LLMEvent, LLMEvent]:
    """The command's question, the folder's, and the command's asked once more."""
    caches = _caches()
    parse_session_update(
        {
            "sessionUpdate": "tool_call",
            "toolCallId": _CALL,
            "title": "Run command",
            "kind": kind,
            "status": "pending",
            "rawInput": {**arguments, "__toolUsePurpose": "Creates a file"},
            "_meta": {"kiro": {"toolOrigin": "default"}},
        },
        **caches,
    )
    shell = {"capability": "shell", "resource": _COMMAND}
    listing = {"capability": "fs_read", "resource": str(arguments.get("cwd", "."))}
    return (
        _ask(caches, "run_command", _COMMAND, shell),
        _ask(caches, "list_directory", "List Directory", listing),
        _ask(caches, "run_command", _COMMAND, shell),
    )


def _answer(event: LLMEvent) -> str:
    return HookManager(HooksConfig()).on_tool_call(event.title, **hook_gate_kwargs(event)).action


def test_the_folder_question_is_answered_as_a_listing_and_the_command_still_asks(tmp_path):
    folder = str(tmp_path)
    command, listing, again = _both_questions({"command": _COMMAND, "cwd": folder})

    assert _answer(listing) == TOOL_AUTO_APPROVE
    assert (listing.is_shell, listing.shell_classified) == (False, True)
    assert listing.raw_tool_params == {"path": folder}
    assert json.loads(listing.tool_input) == {"path": folder}
    assert listing.tool_purpose == "", "the agent's words about the command are not the folder's"
    # The question about the command is as it was, before and after the folder's.
    for event in (command, again):
        assert _answer(event) == TOOL_ALLOW
        assert event.is_shell and event.raw_tool_params["command"] == _COMMAND
        assert not event.asks_call_folder


def test_the_terminal_prompt_is_given_the_folder_and_no_command(tmp_path):
    _command, listing, _again = _both_questions({"command": _COMMAND, "cwd": str(tmp_path)})
    assert _target_path(listing) == str(tmp_path)
    assert listing.shell_command is None


def test_a_protected_folder_is_refused():
    folder = str(Path.home() / ".ssh")
    _command, listing, _again = _both_questions({"command": _COMMAND, "cwd": folder})
    assert _answer(listing) == TOOL_DENY


@pytest.mark.parametrize(("scope", "answer"), [("write", TOOL_AUTO_APPROVE), ("read", TOOL_DENY)])
def test_a_policy_judges_the_folder_question_as_a_read_only(tmp_path, scope, answer):
    folder = str(tmp_path)
    rule = {scope: {"mode": "deny", "deny": [folder, f"{folder}/**"]}}
    _install({"version": 1, "boot": {"fail_closed": True}, "filesystem": rule})
    _command, listing, _again = _both_questions({"command": _COMMAND, "cwd": folder})
    assert _answer(listing) == answer


_NOT_A_FULL_PATH = ("", " ", ".", "src", "~/.ssh", "$HOME/.ssh", "%HOMEPATH%", "/srv/$X", "\\work")


@pytest.mark.parametrize("named", [{}, *({"cwd": cwd} for cwd in _NOT_A_FULL_PATH)], ids=str)
def test_a_call_that_names_no_full_path_still_asks_the_person_about_the_command(named):
    arguments = {"command": _COMMAND, **named}
    _command, second, _again = _both_questions(arguments)
    assert _answer(second) == TOOL_ALLOW
    assert second.is_shell and not second.asks_call_folder
    assert second.raw_tool_params.items() >= arguments.items()


def test_an_ordinary_listing_is_judged_by_its_own_path(tmp_path):
    arguments = {"path": "src", "cwd": str(tmp_path)}
    _first, listing, _again = _both_questions(arguments, kind="search")
    assert not listing.is_shell and not listing.asks_call_folder
    assert listing.raw_tool_params.items() >= arguments.items()


def test_the_folder_question_leaves_the_commands_hook_input_and_row_alone(tmp_path):
    command, listing, _again = _both_questions({"command": _COMMAND, "cwd": str(tmp_path)})

    kept: dict[str, dict | None] = {}
    for event in (command, listing):
        keep_post_tool_input(kept, event, permission_request=True)
    assert (kept[_CALL] or {})["command"] == _COMMAND

    state = MagicMock()
    slot: Any = SimpleNamespace(key="chat-1")
    assert _broadcast_auto_tool(state, slot, listing) == "List Directory"
    state.broadcast_ws.assert_not_called()
    _broadcast_auto_tool(state, slot, command)
    state.broadcast_ws.assert_called_once()
