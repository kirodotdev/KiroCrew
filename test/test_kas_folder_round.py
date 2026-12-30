"""KAS's folder round of a shell command a person just approved, through a real session handle.

KAS asks about a shell call that states ``cwd`` twice under the call's one id: the
command, then (once the command is allowed) ``list_directory`` of the folder. The
second request has the engine's shape: no arguments of its own, consent capability
``fs_read``, the folder written relative to the workspace root (``"."`` for the root
itself) with ``workspaceRoot`` beside it, and no ``workspaceRoot`` for a folder
outside the workspace. A dashboard chat turn answers it from the person's yes when
it is the command's own folder in the session's folder and a plain listing of it
would run unasked; every other case reaches the consumer as before.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from kiro_crew.acp import kas_folder_round
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.types import EVENT_PERMISSION_REQUEST, JsonRpcMessage
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.hooks import HooksConfig
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_SID = "sess_folder_round"
_CALL = "run_command_call_1"
_COMMAND = "touch once.txt"
_OPTIONS = [
    {"optionId": "accept", "name": "Allow", "kind": "allow_once"},
    {"optionId": "always-accept", "name": "Always allow", "kind": "allow_always"},
    {"optionId": "reject", "name": "Deny", "kind": "reject_once"},
    {"optionId": "always-reject", "name": "Always deny", "kind": "reject_always"},
]


def _tool_call(arguments: dict[str, Any]) -> JsonRpcMessage:
    return JsonRpcMessage.from_dict(
        {
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {
                "sessionId": _SID,
                "update": {
                    "sessionUpdate": "tool_call",
                    "toolCallId": _CALL,
                    "title": _COMMAND,
                    "kind": "execute",
                    "status": "pending",
                    "rawInput": arguments,
                    "_meta": {"kiro": {"toolOrigin": "default"}},
                },
            },
        }
    )


def _ask(rid: int, title: str, kiro: dict[str, Any], call: str = _CALL) -> JsonRpcMessage:
    return JsonRpcMessage.from_dict(
        {
            "jsonrpc": "2.0",
            "id": rid,
            "method": "session/request_permission",
            "params": {
                "sessionId": _SID,
                "toolCall": {"toolCallId": call, "status": "pending", "title": title},
                "options": _OPTIONS,
                "_meta": {"kiro": kiro},
            },
        }
    )


def _command_round() -> JsonRpcMessage:
    consent = {"capability": "shell", "resource": _COMMAND, "askType": "implicit"}
    return _ask(
        1,
        _COMMAND,
        {"toolId": "run_command", "command": _COMMAND, "consent": consent, "consentRound": 1},
    )


def _folder_round(resource: str, root: str | None, call: str = _CALL) -> JsonRpcMessage:
    consent: dict[str, Any] = {
        "capability": "fs_read",
        "resource": resource,
        "triggeringResource": resource,
        "askType": "implicit",
    }
    if root is not None:
        consent["workspaceRoot"] = root
    kiro = {"toolId": "list_directory", "consent": consent, "consentRound": 2}
    return _ask(2, "List Directory", kiro, call)


class _Runtime:
    """Plays KAS: the command round, then the folder round once the command is allowed."""

    def __init__(self, queue: asyncio.Queue, tool_call: JsonRpcMessage, folder: JsonRpcMessage):
        self._queue = queue
        self._tool_call = tool_call
        self._folder = folder
        self.pid = None
        self.is_alive = MagicMock(return_value=True)
        self.supports_image_prompt = False
        self.acp_backend = ACP_BACKEND_KAS
        self._last_activity = time.monotonic()
        self.answers: list[tuple[Any, str]] = []

    def mark_turn_active(self, session_id: str, active: bool) -> None:
        return None

    async def send_notification(self, method: str, params: dict) -> None:
        return None

    async def send_error(self, *args: Any, **kwargs: Any) -> None:
        return None

    async def send_request(self, method: str, params: dict, **_kwargs: Any) -> int:
        self._queue.put_nowait(self._tool_call)
        self._queue.put_nowait(_command_round())
        return 99

    async def send_response(self, rid: Any, body: dict, **_recheck: Any) -> None:
        outcome = (body.get("outcome") or {}).get("optionId", "")
        self.answers.append((rid, outcome))
        if rid == 1 and outcome == "accept":
            self._queue.put_nowait(self._folder)
        else:
            self._queue.put_nowait(JsonRpcMessage(id=99, result={"stopReason": "end_turn"}))


async def _turn(
    tmp_path: Path,
    arguments: dict[str, Any],
    folder: JsonRpcMessage,
    *,
    opted_in: bool = True,
    answer_command: str = "approve",
) -> tuple[list[str], _Runtime]:
    """One turn; the person approves every card. Returns the cards' titles and the wire."""
    queue: asyncio.Queue = asyncio.Queue()
    runtime = _Runtime(queue, _tool_call(arguments), folder)
    handle = AcpSessionHandle(_SID, queue, runtime, bound_cwd=str(tmp_path))
    handle.answers_call_folder_round = opted_in
    cards: list[str] = []
    async for event in handle.prompt("run it", timeout=FALLBACK_TIMEOUT_SECS):
        if event.kind != EVENT_PERMISSION_REQUEST:
            continue
        cards.append(event.title)
        if answer_command == "reject" and event.request_id == 1:
            await handle.reject_tool(event.request_id)
        else:
            await handle.approve_tool(event.request_id)
    return cards, runtime


@pytest.fixture
def project(tmp_path: Path) -> Path:
    folder = tmp_path / "project"
    (folder / "src").mkdir(parents=True)
    return folder


@pytest.fixture(autouse=True)
def _plain_gate(monkeypatch):
    """The gate as a fresh install builds it: no confirm list, no deny rules of the user's."""
    monkeypatch.setattr(kas_folder_round, "_gate_config", lambda: HooksConfig())


@pytest.mark.asyncio
@pytest.mark.parametrize("named", ["project", "dot", "relative-src"])
async def test_one_yes_runs_a_command_in_the_project_folder(project, named):
    cwd, resource = {
        "project": (str(project), "."),
        "dot": (".", "."),
        "relative-src": ("src", "src"),
    }[named]
    cards, runtime = await _turn(
        project, {"command": _COMMAND, "cwd": cwd}, _folder_round(resource, str(project))
    )
    assert cards == [_COMMAND]
    assert runtime.answers == [(1, "accept"), (2, "accept")]


@pytest.mark.asyncio
async def test_a_folder_outside_the_project_still_asks(project, tmp_path):
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    cards, _ = await _turn(
        project, {"command": _COMMAND, "cwd": str(outside)}, _folder_round(str(outside), None)
    )
    assert cards == [_COMMAND, "List Directory"]


@pytest.mark.asyncio
async def test_a_protected_folder_still_asks(project):
    ssh = str(Path.home() / ".ssh")
    cards, _ = await _turn(project, {"command": _COMMAND, "cwd": ssh}, _folder_round(ssh, None))
    assert cards == [_COMMAND, "List Directory"]


@pytest.mark.asyncio
async def test_a_link_out_of_the_project_still_asks(project, tmp_path):
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    os.symlink(outside, project / "link")
    # The engine follows the link and names the real folder, outside the workspace.
    cards, _ = await _turn(
        project, {"command": _COMMAND, "cwd": "link"}, _folder_round(str(outside), None)
    )
    assert cards == [_COMMAND, "List Directory"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("cwd", "resource"),
    [
        ("src", "."),  # the engine names another folder than the command's
        ("~/project", "."),
        ("$HOME/project", "."),
        ("%USERPROFILE%", "."),
    ],
)
async def test_a_folder_that_cannot_be_tied_to_the_command_still_asks(project, cwd, resource):
    cards, _ = await _turn(
        project, {"command": _COMMAND, "cwd": cwd}, _folder_round(resource, str(project))
    )
    assert cards == [_COMMAND, "List Directory"]


@pytest.mark.asyncio
async def test_a_workspace_root_other_than_the_session_folder_still_asks(project, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    cards, _ = await _turn(
        project, {"command": _COMMAND, "cwd": str(other)}, _folder_round(".", str(other))
    )
    assert cards == [_COMMAND, "List Directory"]


@pytest.mark.asyncio
async def test_a_turn_that_did_not_opt_in_still_asks(project):
    cards, _ = await _turn(
        project,
        {"command": _COMMAND, "cwd": str(project)},
        _folder_round(".", str(project)),
        opted_in=False,
    )
    assert cards == [_COMMAND, "List Directory"]


@pytest.mark.asyncio
async def test_a_confirm_rule_for_the_listing_still_asks(project, monkeypatch):
    monkeypatch.setattr(
        kas_folder_round,
        "_gate_config",
        lambda: HooksConfig(confirm_tools=["List Directory"]),
    )
    cards, _ = await _turn(
        project, {"command": _COMMAND, "cwd": str(project)}, _folder_round(".", str(project))
    )
    assert cards == [_COMMAND, "List Directory"]


@pytest.mark.asyncio
async def test_a_held_rule_still_asks(project, monkeypatch):
    from kiro_crew import mate_held_rules

    monkeypatch.setattr(mate_held_rules, "held_for", lambda *_a, **_k: ["fs_read"])
    cards, _ = await _turn(
        project, {"command": _COMMAND, "cwd": str(project)}, _folder_round(".", str(project))
    )
    assert cards == [_COMMAND, "List Directory"]


@pytest.mark.asyncio
async def test_a_folder_round_under_another_call_still_asks(project):
    cards, _ = await _turn(
        project,
        {"command": _COMMAND, "cwd": str(project)},
        _folder_round(".", str(project), call="another_call"),
    )
    assert cards == [_COMMAND, "List Directory"]


def _request(tool_id: str, arguments: dict[str, Any]) -> Any:
    return SimpleNamespace(
        is_shell=True,
        tool_call_id=_CALL,
        harness_tool_id=tool_id,
        sub_session_id="",
        raw_tool_params=arguments,
    )


def test_only_an_approved_command_that_names_a_folder_is_recorded():
    handle = SimpleNamespace(_approved_shell_calls=set())
    named = {"command": _COMMAND, "cwd": "/srv"}
    # A folder round, and a command that names no folder (KAS asks no folder round
    # for it): nothing to answer later.
    kas_folder_round.note_approved_shell_call(handle, _request("list_directory", named))
    kas_folder_round.note_approved_shell_call(handle, _request("run_command", {"command": "ls"}))
    assert handle._approved_shell_calls == set()
    command = _request("run_command", named)
    kas_folder_round.note_approved_shell_call(handle, command)
    assert handle._approved_shell_calls == {("", _CALL)}
    kas_folder_round.forget_approved_shell_call(handle, command)
    assert handle._approved_shell_calls == set()


class _FolderRoundOnly(_Runtime):
    """Sends a folder round with no command round before it in this turn."""

    async def send_request(self, method: str, params: dict, **_kwargs: Any) -> int:
        self._queue.put_nowait(self._tool_call)
        self._queue.put_nowait(self._folder)
        return 99


@pytest.mark.asyncio
async def test_a_yes_from_an_earlier_turn_answers_nothing(project):
    queue: asyncio.Queue = asyncio.Queue()
    arguments = {"command": _COMMAND, "cwd": str(project)}
    runtime = _FolderRoundOnly(queue, _tool_call(arguments), _folder_round(".", str(project)))
    handle = AcpSessionHandle(_SID, queue, runtime, bound_cwd=str(project))
    handle.answers_call_folder_round = True
    handle._approved_shell_calls.add(("", _CALL))
    cards: list[str] = []
    async for event in handle.prompt("run it", timeout=FALLBACK_TIMEOUT_SECS):
        if event.kind == EVENT_PERMISSION_REQUEST:
            cards.append(event.title)
            await handle.reject_tool(event.request_id)
    assert cards == ["List Directory"]


class _LostWire(_Runtime):
    """The answer to the command round never reaches the engine."""

    async def send_response(self, rid: Any, body: dict, **_recheck: Any) -> None:
        self._queue.put_nowait(JsonRpcMessage(id=99, result={"stopReason": "end_turn"}))
        raise ConnectionError("the engine's pipe closed")


@pytest.mark.asyncio
async def test_a_yes_that_was_not_sent_leaves_no_record(project):
    queue: asyncio.Queue = asyncio.Queue()
    arguments = {"command": _COMMAND, "cwd": str(project)}
    runtime = _LostWire(queue, _tool_call(arguments), _folder_round(".", str(project)))
    handle = AcpSessionHandle(_SID, queue, runtime, bound_cwd=str(project))
    handle.answers_call_folder_round = True
    cards: list[str] = []
    async for event in handle.prompt("run it", timeout=FALLBACK_TIMEOUT_SECS):
        if event.kind == EVENT_PERMISSION_REQUEST:
            cards.append(event.title)
            with contextlib.suppress(ConnectionError):
                await handle.approve_tool(event.request_id)
    assert cards == [_COMMAND]
    assert handle._approved_shell_calls == set()
