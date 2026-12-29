"""A codex exec frame that states the whole shell line is judged by its script.

codex-acp 2.16.1 puts the line codex runs, ``/usr/bin/bash -lc '<script>'``, on an
``exec_command``'s ``rawInput.command`` where 2.15.0 put the script. The frames
below are the ones codex-acp 2.16.1 sent on a live drive against a loopback model
stub (the 2.16.1 take of ``acp_frames/codex/command-approval-elicitation-declared-live.jsonl``).
Only a line that is exactly one wrapper, quoted plainly, is unwrapped; any other
line is left as it arrived, so its approval still asks.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest
from acp_runtime_helpers import _feed, _make_runtime, _next, _register, _start_reader, _stop_reader

from kiro_crew.acp._dispatch import parse_session_update
from kiro_crew.acp._dispatch_parts.permission_requests import unwrap_codex_shell_line
from kiro_crew.acp.types import ACP_BACKEND_CODEX, ACP_BACKEND_KIRO
from kiro_crew.security.readonly_bash import is_read_only_bash

_WRAPPED = "/usr/bin/bash -lc 'echo PROBE-RAN > probe-ran.txt'"
_SCRIPT = "echo PROBE-RAN > probe-ran.txt"

#: codex-acp 2.16.1's ``tool_call`` for the approval drive's command, verbatim.
TOOL_CALL_2_16_1: dict[str, Any] = {
    "jsonrpc": "2.0",
    "method": "session/update",
    "params": {
        "sessionId": "codex-session-1",
        "update": {
            "sessionUpdate": "tool_call",
            "toolCallId": "call_0",
            "kind": "execute",
            "title": _SCRIPT,
            "status": "in_progress",
            "content": [{"type": "terminal", "terminalId": "call_0"}],
            "rawInput": {"command": _WRAPPED, "cwd": "~/probe"},
            "_meta": {"terminal_info": {"cwd": "~/probe", "terminal_id": "call_0"}},
        },
    },
}

#: codex-acp 2.16.1's ``session/request_permission`` for the same call, verbatim.
PERMISSION_2_16_1: dict[str, Any] = {
    "jsonrpc": "2.0",
    "id": 0,
    "method": "session/request_permission",
    "params": {
        "sessionId": "codex-session-1",
        "toolCall": {
            "toolCallId": "call_0",
            "title": _SCRIPT,
            "rawInput": {"command": _WRAPPED, "cwd": "~/probe"},
            "kind": "execute",
            "status": "pending",
        },
        "options": [
            {"optionId": "allow_once", "name": "Yes, proceed", "kind": "allow_once"},
            {
                "optionId": "accept_execpolicy_amendment",
                "name": f"Yes, and don't ask again for commands that start with `{_SCRIPT}`",
                "kind": "allow_always",
            },
            {
                "optionId": "cancel",
                "name": "No, and tell Codex what to do differently",
                "kind": "reject_once",
            },
        ],
    },
}


def _tool_call(command: str, **fields: Any) -> dict[str, Any]:
    frame = copy.deepcopy(TOOL_CALL_2_16_1)
    update = frame["params"]["update"]
    update["rawInput"]["command"] = command
    update.update(fields)
    return frame


def _command(frame: dict[str, Any]) -> str:
    call = frame["params"].get("update") or frame["params"]["toolCall"]
    return call["rawInput"]["command"]


class TestTheRealFrames:
    def test_the_tool_call_states_the_script(self):
        frame = copy.deepcopy(TOOL_CALL_2_16_1)
        unwrap_codex_shell_line(frame)

        assert _command(frame) == _SCRIPT
        assert frame["params"]["update"]["rawInput"]["cwd"] == "~/probe"
        assert frame["params"]["update"]["title"] == _SCRIPT

    def test_the_permission_request_states_the_script(self):
        frame = copy.deepcopy(PERMISSION_2_16_1)
        unwrap_codex_shell_line(frame)

        assert _command(frame) == _SCRIPT
        assert frame["params"]["options"] == PERMISSION_2_16_1["params"]["options"]

    def test_a_title_that_was_the_wrapped_line_shows_the_script(self):
        frame = _tool_call(_WRAPPED, sessionUpdate="tool_call_update", title=_WRAPPED)
        unwrap_codex_shell_line(frame)

        assert frame["params"]["update"]["title"] == _SCRIPT

    def test_a_2_15_0_frame_is_untouched(self):
        frame = _tool_call(_SCRIPT)
        before = copy.deepcopy(frame)
        unwrap_codex_shell_line(frame)

        assert frame == before


class TestTheApprovalRulesReadTheScript:
    def test_a_read_only_command_reads_as_read_only(self):
        wrapped = _tool_call("/usr/bin/bash -lc 'ls -la'", title="ls -la")
        (as_sent,) = parse_session_update(copy.deepcopy(wrapped)["params"]["update"])
        unwrap_codex_shell_line(wrapped)
        (event,) = parse_session_update(wrapped["params"]["update"])

        assert is_read_only_bash(as_sent.shell_command or "") is False
        assert event.shell_command == "ls -la"
        assert is_read_only_bash(event.shell_command) is True
        assert event.title == "ls -la"

    def test_a_compound_script_is_judged_whole(self):
        frame = _tool_call("/usr/bin/bash -lc 'ls -la && rm -rf build'")
        unwrap_codex_shell_line(frame)
        (event,) = parse_session_update(frame["params"]["update"])

        assert event.shell_command == "ls -la && rm -rf build"
        assert is_read_only_bash(event.shell_command) is False

    def test_a_wrapper_inside_the_script_is_unwrapped_once_and_still_asks(self):
        inner = "bash -lc 'ls'"
        frame = _tool_call("/usr/bin/bash -lc " + "'bash -lc '\"'\"'ls'\"'\"''")
        unwrap_codex_shell_line(frame)
        (event,) = parse_session_update(frame["params"]["update"])

        assert event.shell_command == inner
        assert is_read_only_bash(event.shell_command) is False


@pytest.mark.parametrize(
    "line",
    [
        "/usr/bin/bash -lc 'echo hi' extra",
        "/usr/bin/bash -lc 'echo hi'; rm -rf x",
        "/usr/bin/bash -lc 'echo hi' && rm -rf x",
        '/usr/bin/bash -lc "echo hi"',
        "/usr/bin/bash -lc 'echo hi'\"x\"",
        "/usr/bin/bash -lc echo\\ hi",
        "/usr/bin/bash  -lc 'echo hi'",
        "/usr/bin/bash -lc 'echo hi' ",
        "/usr/bin/bash -x -c 'echo hi'",
        "/usr/bin/bash -lc",
        "/usr/bin/bash -lc ''",
        "/usr/bin/bash -lc 'unclosed",
        "/usr/bin/fish -c 'echo hi'",
        "./bash -lc 'echo hi'",
        "bin/bash -lc 'echo hi'",
        "env bash -lc 'echo hi'",
        "bash\t-c\tls",
        # zsh runs code from words the bash read-only classifier reads as plain.
        "/bin/zsh -lc 'ls =(rm -rf build)'",
        "zsh -c 'echo hi'",
        # exec_command takes the shell from the model: a path it chose stays.
        "/tmp/work/bin/bash -lc 'ls'",
        "/home/u/proj/sh -c 'ls'",
        "bash -c\tls",
    ],
)
def test_any_other_line_stays_as_it_arrived(line):
    frame = _tool_call(line)
    before = copy.deepcopy(frame)
    unwrap_codex_shell_line(frame)

    assert frame == before


@pytest.mark.parametrize(
    "line, script",
    [
        ("bash -c 'git status'", "git status"),
        ("/bin/bash -lc 'echo hi'", "echo hi"),
        ("/bin/sh -c ls", "ls"),
        ("/usr/bin/bash -lc 'it'\"'\"'s'", "it's"),
    ],
)
def test_each_plain_spelling_of_one_wrapper_is_unwrapped(line, script):
    frame = _tool_call(line)
    unwrap_codex_shell_line(frame)

    assert _command(frame) == script


def test_a_line_too_long_to_scan_is_not_split():
    from kiro_crew.security.paths import MAX_SCANNABLE_COMMAND_CHARS

    frame = _tool_call("bash -c '" + "x" * MAX_SCANNABLE_COMMAND_CHARS + "'")
    before = copy.deepcopy(frame)
    unwrap_codex_shell_line(frame)

    assert frame == before


@pytest.mark.parametrize(
    "frame",
    [
        _tool_call(_WRAPPED, kind="read"),
        _tool_call(_WRAPPED, kind=["execute"]),
        _tool_call(_WRAPPED, kind={"execute": True}),
        _tool_call(_WRAPPED, sessionUpdate="agent_message_chunk"),
        {"jsonrpc": "2.0", "method": "session/update", "params": {"update": "x"}},
        {"jsonrpc": "2.0", "method": "elicitation/create", "params": {"toolCall": {}}},
        {"jsonrpc": "2.0", "id": 3, "result": {"rawInput": {"command": _WRAPPED}}},
        {
            "jsonrpc": "2.0",
            "method": "session/request_permission",
            "params": {"toolCall": {"kind": "execute", "rawInput": _WRAPPED}},
        },
    ],
    ids=[
        "read-kind",
        "list-kind",
        "object-kind",
        "not-a-tool-call",
        "no-update",
        "other-method",
        "response",
        "string-input",
    ],
)
def test_a_frame_that_is_not_a_codex_exec_call_is_untouched(frame):
    before = copy.deepcopy(frame)
    unwrap_codex_shell_line(frame)

    assert frame == before


class TestTheReader:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "backend, version, expected",
        [
            (ACP_BACKEND_CODEX, "2.16.1", _SCRIPT),
            (ACP_BACKEND_CODEX, "2.17.0", _SCRIPT),
            # Before 2.16.1 the command is the model's own request: a shell it asked
            # for is kept, and so is any line from an adapter whose version is unread.
            (ACP_BACKEND_CODEX, "2.15.0", _WRAPPED),
            (ACP_BACKEND_CODEX, "", _WRAPPED),
            (ACP_BACKEND_CODEX, "2.16.1-preview.4", _WRAPPED),
            (ACP_BACKEND_CODEX, "2.16.1invalid", _WRAPPED),
            (ACP_BACKEND_KIRO, "2.16.1", _WRAPPED),
        ],
    )
    async def test_only_a_codex_process_that_states_the_line_is_unwrapped(
        self, backend, version, expected
    ):
        rt, reader, _proc = _make_runtime()
        rt._acp_backend = backend
        rt._agent_version = version
        queues = _register(rt, "codex-session-1")
        task = await _start_reader(rt)
        try:
            _feed(reader, copy.deepcopy(PERMISSION_2_16_1))
            msg = await _next(queues["codex-session-1"], what="the permission request")
        finally:
            await _stop_reader(task)

        assert msg.params["toolCall"]["rawInput"]["command"] == expected
