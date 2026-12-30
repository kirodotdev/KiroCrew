"""KAS's folder round of a shell command this turn approved, through a real session handle.

KAS asks about a shell call that states ``cwd`` twice under the call's one id: the
command, then (once the command is allowed) ``list_directory`` of the folder. The
second request has the engine's shape: no arguments of its own, consent capability
``fs_read``, the folder written relative to the workspace root (``"."`` for the root
itself) with ``workspaceRoot`` beside it, and no ``workspaceRoot`` for a folder
outside the workspace. The handle hands it on as a listing of the command's folder
when it can show it is one, and as before otherwise; it never answers it. How the
dashboard decides the listing is ``test_kas_folder_round_dashboard.py``.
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

from kiro_crew import platform_compat
from kiro_crew.acp import kas_folder_round
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.types import EVENT_PERMISSION_REQUEST, AcpEvent, JsonRpcMessage
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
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


def _tool_call(arguments: dict[str, Any], call: str = _CALL) -> JsonRpcMessage:
    return JsonRpcMessage.from_dict(
        {
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {
                "sessionId": _SID,
                "update": {
                    "sessionUpdate": "tool_call",
                    "toolCallId": call,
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


def _folder_round(
    resource: str, root: str | None, call: str = _CALL, *, rule: dict | None = None
) -> JsonRpcMessage:
    consent: dict[str, Any] = {
        "capability": "fs_read",
        "resource": resource,
        "triggeringResource": resource,
        "askType": "implicit",
    }
    if root is not None:
        consent["workspaceRoot"] = root
    if rule is not None:
        consent.update(rule)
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
    tmp_path: Path, arguments: dict[str, Any], folder: JsonRpcMessage
) -> tuple[list[AcpEvent], _Runtime]:
    """One turn; every request is approved. Returns the requests yielded and the wire."""
    queue: asyncio.Queue = asyncio.Queue()
    runtime = _Runtime(queue, _tool_call(arguments), folder)
    handle = AcpSessionHandle(_SID, queue, runtime, bound_cwd=str(tmp_path))
    asked: list[AcpEvent] = []
    async for event in handle.prompt("run it", timeout=FALLBACK_TIMEOUT_SECS):
        if event.kind != EVENT_PERMISSION_REQUEST:
            continue
        asked.append(event)
        await handle.approve_tool(event.request_id)
    return asked, runtime


def _is_listing_of(event: AcpEvent, folder: Path) -> bool:
    return (
        event.title == "List Directory"
        and not event.is_shell
        and event.shell_classified
        and event.folder_round
        and event.raw_tool_params == {"path": os.path.normcase(os.path.realpath(folder))}
    )


def _is_the_command_again(event: AcpEvent) -> bool:
    return event.is_shell and (event.raw_tool_params or {}).get("command") == _COMMAND


@pytest.fixture
def project(tmp_path: Path) -> Path:
    folder = tmp_path / "project"
    (folder / "src").mkdir(parents=True)
    return folder


@pytest.mark.asyncio
@pytest.mark.parametrize("named", ["project", "dot", "relative-src"])
async def test_the_folder_round_of_an_approved_command_is_a_listing_of_its_folder(project, named):
    cwd, resource, folder = {
        "project": (str(project), ".", project),
        "dot": (".", ".", project),
        "relative-src": ("src", "src", project / "src"),
    }[named]
    asked, runtime = await _turn(
        project, {"command": _COMMAND, "cwd": cwd}, _folder_round(resource, str(project))
    )
    assert [e.request_id for e in asked] == [1, 2]
    assert _is_listing_of(asked[1], folder)
    # The engine's own fields ride along: the same options and provenance.
    assert asked[1].options == asked[0].options
    assert asked[1].kas_builtin_ids and asked[1].raw_params_trusted
    assert runtime.answers == [(1, "accept"), (2, "accept")]


@pytest.mark.asyncio
async def test_the_listing_keeps_an_organisations_ask(project):
    rule = {"matchedRule": {"effect": "ask"}, "scope": "organization"}
    asked, _ = await _turn(
        project,
        {"command": _COMMAND, "cwd": str(project)},
        _folder_round(".", str(project), rule=rule),
    )
    assert _is_listing_of(asked[1], project)
    assert asked[1].kas_managed_ask is True


@pytest.mark.asyncio
async def test_a_folder_outside_the_project_stays_the_command(project, tmp_path):
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    asked, _ = await _turn(
        project, {"command": _COMMAND, "cwd": str(outside)}, _folder_round(str(outside), None)
    )
    assert _is_the_command_again(asked[1])


@pytest.mark.asyncio
async def test_a_protected_folder_stays_the_command(project):
    ssh = str(Path.home() / ".ssh")
    asked, _ = await _turn(project, {"command": _COMMAND, "cwd": ssh}, _folder_round(ssh, None))
    assert _is_the_command_again(asked[1])


@pytest.mark.asyncio
async def test_a_link_out_of_the_project_stays_the_command(project, tmp_path):
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    platform_compat.symlink_or_junction(outside, project / "link")
    # The engine follows the link and names the real folder, outside the workspace.
    asked, _ = await _turn(
        project, {"command": _COMMAND, "cwd": "link"}, _folder_round(str(outside), None)
    )
    assert _is_the_command_again(asked[1])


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
async def test_a_folder_that_cannot_be_tied_to_the_command_stays_the_command(
    project, cwd, resource
):
    asked, _ = await _turn(
        project, {"command": _COMMAND, "cwd": cwd}, _folder_round(resource, str(project))
    )
    assert _is_the_command_again(asked[1])


@pytest.mark.asyncio
async def test_a_workspace_root_other_than_the_session_folder_stays_the_command(project, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    asked, _ = await _turn(
        project, {"command": _COMMAND, "cwd": str(other)}, _folder_round(".", str(other))
    )
    assert _is_the_command_again(asked[1])


class _TwoCalls(_Runtime):
    """A second shell call with the same arguments, which this turn did not approve."""

    def __init__(self, queue: asyncio.Queue, arguments: dict[str, Any], folder: JsonRpcMessage):
        super().__init__(queue, _tool_call(arguments), folder)
        self._other = _tool_call(arguments, "another_call")

    async def send_request(self, method: str, params: dict, **_kwargs: Any) -> int:
        self._queue.put_nowait(self._other)
        return await super().send_request(method, params, **_kwargs)


@pytest.mark.asyncio
async def test_a_folder_round_under_another_call_is_not_corrected(project):
    """The other call is a cached shell call with the same ``cwd``: only the record
    of this turn's yes tells them apart."""
    arguments = {"command": _COMMAND, "cwd": str(project)}
    queue: asyncio.Queue = asyncio.Queue()
    runtime = _TwoCalls(queue, arguments, _folder_round(".", str(project), call="another_call"))
    handle = AcpSessionHandle(_SID, queue, runtime, bound_cwd=str(project))
    asked: list[AcpEvent] = []
    async for event in handle.prompt("run it", timeout=FALLBACK_TIMEOUT_SECS):
        if event.kind == EVENT_PERMISSION_REQUEST:
            asked.append(event)
            await handle.approve_tool(event.request_id)
    assert asked[1].tool_call_id == "another_call" and _is_the_command_again(asked[1])


@pytest.mark.asyncio
async def test_a_folder_above_the_project_stays_the_command(project, tmp_path):
    """The engine names the parent with the project as its root: not inside it."""
    asked, _ = await _turn(
        project, {"command": _COMMAND, "cwd": ".."}, _folder_round("..", str(project))
    )
    assert _is_the_command_again(asked[1])


@pytest.mark.asyncio
@pytest.mark.parametrize("spelled", ["$DIR", "~dir", "%DIR%"])
async def test_a_folder_spelled_with_a_variable_stays_the_command(project, spelled):
    """The engine expands no variable, so a folder it names that way is left alone,
    even where both spellings would join to one folder inside the project."""
    asked, _ = await _turn(
        project, {"command": _COMMAND, "cwd": spelled}, _folder_round(spelled, str(project))
    )
    assert _is_the_command_again(asked[1])


def _second_round(kiro_changes: dict[str, Any], root: str) -> JsonRpcMessage:
    consent = {"capability": "fs_read", "resource": ".", "workspaceRoot": root}
    kiro: dict[str, Any] = {"toolId": "list_directory", "consent": consent, "consentRound": 2}
    for key, value in kiro_changes.items():
        if key == "capability":
            consent["capability"] = value
        else:
            kiro[key] = value
    return _ask(2, "List Directory", kiro)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changes",
    [{"toolId": "read_file"}, {"command": _COMMAND}, {"capability": "shell"}],
    ids=["another-tool", "a-command", "another-capability"],
)
async def test_a_second_request_that_is_not_a_folder_round_stays_the_command(project, changes):
    asked, _ = await _turn(
        project, {"command": _COMMAND, "cwd": str(project)}, _second_round(changes, str(project))
    )
    assert _is_the_command_again(asked[1])


@pytest.mark.asyncio
async def test_a_folder_round_that_is_not_corrected_still_takes_the_record(project, tmp_path):
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    queue: asyncio.Queue = asyncio.Queue()
    arguments = {"command": _COMMAND, "cwd": str(outside)}
    runtime = _Runtime(queue, _tool_call(arguments), _folder_round(str(outside), None))
    handle = AcpSessionHandle(_SID, queue, runtime, bound_cwd=str(project))
    async for event in handle.prompt("run it", timeout=FALLBACK_TIMEOUT_SECS):
        if event.kind == EVENT_PERMISSION_REQUEST:
            await handle.approve_tool(event.request_id)
    assert handle._approved_shell_calls == set()


def _request(tool_id: str, arguments: dict[str, Any], sub_session: str = "") -> Any:
    return SimpleNamespace(
        is_shell=True,
        tool_call_id=_CALL,
        harness_tool_id=tool_id,
        sub_session_id=sub_session,
        raw_tool_params=arguments,
    )


def test_only_an_approved_command_that_names_a_folder_is_recorded():
    handle = SimpleNamespace(_approved_shell_calls=set())
    named = {"command": _COMMAND, "cwd": "/srv"}
    # A folder round, and a command that names no folder (KAS asks no folder round
    # for it): nothing to correct later.
    kas_folder_round.note_approved_shell_call(handle, _request("list_directory", named))
    kas_folder_round.note_approved_shell_call(handle, _request("run_command", {"command": "ls"}))
    # A sub-agent's call keeps its folder round as it was.
    kas_folder_round.note_approved_shell_call(handle, _request("run_command", named, "child"))
    assert handle._approved_shell_calls == set()
    command = _request("run_command", named)
    kas_folder_round.note_approved_shell_call(handle, command)
    assert handle._approved_shell_calls == {("", _CALL)}
    kas_folder_round.forget_approved_shell_call(handle, command)
    assert handle._approved_shell_calls == set()


class _FolderRoundOnly(_Runtime):
    """Sends a folder round with no command round before it in this turn.

    With *approved_handle*, it first writes the record this turn's yes to the command
    round would have written (``approve_tool``), after the turn's own reset.
    """

    approved_handle: AcpSessionHandle | None = None

    async def send_request(self, method: str, params: dict, **_kwargs: Any) -> int:
        if self.approved_handle is not None:
            self.approved_handle._approved_shell_calls.add(("", _CALL))
        self._queue.put_nowait(self._tool_call)
        self._queue.put_nowait(self._folder)
        return 99


async def _folder_round_only(
    project: Path, arguments: dict[str, Any]
) -> tuple[list[AcpEvent], _Runtime, AcpSessionHandle]:
    queue: asyncio.Queue = asyncio.Queue()
    runtime = _FolderRoundOnly(queue, _tool_call(arguments), _folder_round(".", str(project)))
    handle = AcpSessionHandle(_SID, queue, runtime, bound_cwd=str(project))
    runtime.approved_handle = handle
    asked: list[AcpEvent] = []
    async for event in handle.prompt("run it", timeout=FALLBACK_TIMEOUT_SECS):
        if event.kind == EVENT_PERMISSION_REQUEST:
            asked.append(event)
            await handle.approve_tool(event.request_id)
    return asked, runtime, handle


@pytest.mark.asyncio
async def test_a_yes_from_an_earlier_turn_corrects_nothing(project):
    queue: asyncio.Queue = asyncio.Queue()
    arguments = {"command": _COMMAND, "cwd": str(project)}
    runtime = _FolderRoundOnly(queue, _tool_call(arguments), _folder_round(".", str(project)))
    handle = AcpSessionHandle(_SID, queue, runtime, bound_cwd=str(project))
    handle._approved_shell_calls.add(("", _CALL))
    asked: list[AcpEvent] = []
    async for event in handle.prompt("run it", timeout=FALLBACK_TIMEOUT_SECS):
        if event.kind == EVENT_PERMISSION_REQUEST:
            asked.append(event)
            await handle.reject_tool(event.request_id)
    assert len(asked) == 1 and _is_the_command_again(asked[0])


@pytest.mark.asyncio
async def test_a_command_allowed_over_a_deny_rule_does_not_get_its_folder_refused(project):
    """The floor at the answer judges the listing, not the denied command again: the
    person's override of the command's deny rule is not needed for its folder."""
    denied = "rm -rf /"
    asked, runtime, _ = await _folder_round_only(project, {"command": denied, "cwd": str(project)})
    assert len(asked) == 1 and _is_listing_of(asked[0], project)
    assert runtime.answers == [(2, "accept")]


@pytest.mark.asyncio
async def test_a_stop_during_the_check_sends_no_yes(project, monkeypatch):
    real = kas_folder_round._target

    def _stopped_meanwhile(event: Any, params: Any, folder: str) -> str:
        _FolderRoundOnly.approved_handle_seen._cancelled = True  # type: ignore[attr-defined]
        return real(event, params, folder)

    monkeypatch.setattr(kas_folder_round, "_target", _stopped_meanwhile)
    queue: asyncio.Queue = asyncio.Queue()
    arguments = {"command": _COMMAND, "cwd": str(project)}
    runtime = _FolderRoundOnly(queue, _tool_call(arguments), _folder_round(".", str(project)))
    handle = AcpSessionHandle(_SID, queue, runtime, bound_cwd=str(project))
    runtime.approved_handle = handle
    monkeypatch.setattr(_FolderRoundOnly, "approved_handle_seen", handle, raising=False)
    asked: list[AcpEvent] = []
    stream = handle.prompt("run it", timeout=FALLBACK_TIMEOUT_SECS)
    with contextlib.suppress(Exception):
        async for event in stream:
            if event.kind == EVENT_PERMISSION_REQUEST:
                asked.append(event)
                await handle.approve_tool(event.request_id)
    assert asked == []
    assert [rid for rid, outcome in runtime.answers if outcome == "accept"] == []
    assert 2 in [rid for rid, _ in runtime.answers]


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
    cards: list[str] = []
    async for event in handle.prompt("run it", timeout=FALLBACK_TIMEOUT_SECS):
        if event.kind == EVENT_PERMISSION_REQUEST:
            cards.append(event.title)
            with contextlib.suppress(ConnectionError):
                await handle.approve_tool(event.request_id)
    assert cards == [_COMMAND]
    assert handle._approved_shell_calls == set()


@pytest.mark.asyncio
async def test_the_floor_judges_the_folder_not_the_command(project, monkeypatch):
    from kiro_crew import permission_floor

    judged: list[tuple[Any, AcpEvent]] = []
    real = permission_floor.refusal_for

    def _spy(event: AcpEvent, **kwargs: Any) -> str | None:
        judged.append((event.request_id, event))
        return real(event, **kwargs)

    monkeypatch.setattr(permission_floor, "refusal_for", _spy)
    await _turn(
        project, {"command": _COMMAND, "cwd": str(project)}, _folder_round(".", str(project))
    )
    assert [rid for rid, _ in judged] == [1, 2]
    assert _is_the_command_again(judged[0][1])
    assert _is_listing_of(judged[1][1], project)
    assert _COMMAND not in judged[1][1].tool_input and not judged[1][1].shell_command


@pytest.mark.asyncio
async def test_a_request_under_no_approved_call_never_waits_on_the_check(project, monkeypatch):
    """Only a request under a call this turn approved is checked, so every other
    request reaches the consumer exactly as before: with the one late-answer pass
    every request gets on arrival, and no second one."""
    from kiro_crew.acp import session_handle_dispatch

    passes: list[Any] = []
    real = session_handle_dispatch.answer_late_permission_on_handle

    async def _spy(handle: Any, msg: Any) -> bool:
        passes.append(msg.id)
        return await real(handle, msg)

    monkeypatch.setattr(session_handle_dispatch, "answer_late_permission_on_handle", _spy)
    await _turn(
        project,
        {"command": _COMMAND, "cwd": str(project)},
        _folder_round(".", str(project), call="another_call"),
    )
    assert passes == [1, 2]
    passes.clear()
    await _turn(
        project, {"command": _COMMAND, "cwd": str(project)}, _folder_round(".", str(project))
    )
    assert passes == [1, 2, 2]


@pytest.mark.asyncio
async def test_a_stop_takes_back_the_record(project):
    queue: asyncio.Queue = asyncio.Queue()
    runtime = _Runtime(queue, _tool_call({}), _folder_round(".", str(project)))
    handle = AcpSessionHandle(_SID, queue, runtime, bound_cwd=str(project))
    handle._approved_shell_calls.add(("", _CALL))
    await handle.cancel()
    assert handle._approved_shell_calls == set()


@pytest.mark.asyncio
async def test_a_new_handle_for_the_session_carries_no_record(project):
    """A handle swapped in for the same session (a reload, a tool reinject) starts
    with no yes of the old one: its folder round stays the command."""
    queue: asyncio.Queue = asyncio.Queue()
    arguments = {"command": _COMMAND, "cwd": str(project)}
    runtime = _FolderRoundOnly(queue, _tool_call(arguments), _folder_round(".", str(project)))
    old = AcpSessionHandle(_SID, queue, runtime, bound_cwd=str(project))
    runtime.approved_handle = old
    new = AcpSessionHandle(_SID, queue, runtime, bound_cwd=str(project))
    asked: list[AcpEvent] = []
    async for event in new.prompt("run it", timeout=FALLBACK_TIMEOUT_SECS):
        if event.kind == EVENT_PERMISSION_REQUEST:
            asked.append(event)
            await new.reject_tool(event.request_id)
    assert len(asked) == 1 and _is_the_command_again(asked[0])
