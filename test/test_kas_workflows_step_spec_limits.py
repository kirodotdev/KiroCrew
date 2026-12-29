"""A workflow step is held to the limits its chat's agent file sets that only Kiro Crew's gate applies.

Kiro Agent has no rule for an agent file's shell allow-list (``denyByDefault`` with
``allowedCommands``), its write allow-list (``fallbackAction: "deny"`` with
``allowedPaths``) and the denied commands it cannot express. The chat's own session
stamps them on every permission request of the chat's turn, and the gate refuses by
them in every mode. A step's request is stamped by the same session before the gate
judges it, so a step in Trust is refused where the chat's own call is.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from kas_workflow_helpers import FakeRuntime, make_router, name_chat_session
from test_kas_workflows_step_gate import (
    _SHELL_FRAME,
    _SHELL_REQ,
    _ask_framed,
    _no_name_refusal,
    _sent,
)
from test_kas_workflows_step_hooks import layout  # noqa: F401

from kiro_crew.kas_workflows import wire
from kiro_crew.testing.wait import async_wait_until

#: The chat's own Kiro Agent session id; the run's parent.
CHAT_SESSION = "acp-parent"

_SHELL_ALLOWLIST = {"shell": {"denyByDefault": True, "allowedCommands": ["git status"]}}
_WRITE_ALLOWLIST = {"fs_write": {"fallbackAction": "deny", "allowedPaths": ["out"]}}


def chat_session(cwd: Path, settings: dict[str, Any]) -> Any:
    """The chat's Kiro Agent session handle at *cwd*, its agent file's ``toolsSettings``
    being *settings*, with the batch recorded as the harness records it."""
    from unittest.mock import MagicMock

    from kiro_crew.acp import kas_agents
    from kiro_crew.acp.harness.kas import KasHarness
    from kiro_crew.acp.session_handle import AcpSessionHandle
    from kiro_crew.acp_backends import ACP_BACKEND_KAS

    runtime = MagicMock()
    runtime.pid = None
    runtime.acp_backend = ACP_BACKEND_KAS
    runtime._remote_workspace = None
    handle = AcpSessionHandle(CHAT_SESSION, asyncio.Queue(), runtime)
    handle._bound_cwd = str(cwd)
    spec = {
        "name": "probe",
        "prompt": "p",
        "tools": ["execute_bash", "fs_read", "fs_write"],
        "toolsSettings": settings,
    }
    entry = kas_agents.to_client_custom_agent("probe", spec, "p")
    KasHarness.record_session_projection(object.__new__(KasHarness), handle, [entry], "probe")
    return handle


def chat_event(handle: Any, frame: dict[str, Any], request: dict[str, Any]) -> Any:
    """The permission event the chat's own turn gets for *frame*'s call, built by *handle*."""
    from kiro_crew.acp.types import JsonRpcMessage

    handle._handle_update(
        JsonRpcMessage(
            method="session/update", params={"sessionId": CHAT_SESSION, "update": dict(frame)}
        )
    )
    event = handle._build_permission_event(
        JsonRpcMessage(
            id=7,
            method="session/request_permission",
            params={**request, "sessionId": CHAT_SESSION},
        )
    )
    assert event is not None
    return event


def chat_provider(handle: Any, cwd: Path) -> Any:
    """The chat's provider as its turn notes it: a Kiro Agent session over *handle*."""
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
    from kiro_crew.agent_sdk.capabilities import capabilities_for

    return SimpleNamespace(
        capabilities=capabilities_for(ACP_BACKEND_KAS),
        cwd=str(cwd),
        client=SimpleNamespace(runtime=FakeRuntime(), session_id=CHAT_SESSION, _handle=handle),
    )


@pytest.fixture
def work(tmp_path: Path) -> Path:
    root = Path(os.path.realpath(tmp_path)) / "proj"
    (root / "out").mkdir(parents=True)
    return root


def _write(path: str) -> tuple[dict[str, Any], dict[str, Any]]:
    frame = {
        "sessionUpdate": "tool_call",
        "toolCallId": "tc-w",
        "title": "Write File",
        "kind": "edit",
        "status": "in_progress",
        "rawInput": {"path": path, "text": "x"},
        "locations": [{"path": path}],
        "_meta": {"kiro": {"toolOrigin": "default"}},
    }
    request = {
        "sessionId": "s0",
        "toolCall": {"toolCallId": "tc-w", "status": "pending", "title": "Write File"},
        "options": [
            {"optionId": "yes", "kind": "allow_once", "name": "Allow"},
            {"optionId": "no", "kind": "reject_once", "name": "Reject"},
        ],
        "_meta": {
            "kiro": {
                "toolId": "write_file",
                "consent": {"capability": "fs_write", "resource": path},
            }
        },
    }
    return frame, request


async def _step_asks(handle: Any, cwd: Path, frame, request) -> tuple[list[str | None], str]:
    """A Trust step of the chat's run asks for *frame*'s call; ``(answers, audit reason)``."""
    audits: list[dict[str, Any]] = []
    router = make_router(
        audit=lambda **kw: audits.append(kw), identity=None, name_grant=_no_name_refusal
    )
    name_chat_session(router)
    router.note_chat_session(
        "chat-1",
        chat_provider(handle, cwd),
        mode=lambda _: ("trust", "trust"),
        identity=lambda: ("", "", "dashboard:chat-1"),
    )
    rt = FakeRuntime()
    sink = router.sink_for(rt)
    step = {"type": "step", "id": "a", "label": "Do", "agentName": "wf-coder"}
    sink.on_notification(
        wire.NOTIFY_RUN_START,
        {"workflowId": "w0", "parentSessionId": CHAT_SESSION, "nodeTree": [step]},
    )
    sink.on_notification(
        wire.NOTIFY_NODE_START,
        {"workflowId": "w0", "nodeId": "a", "type": "step", "sessionId": "s0"},
    )
    await _ask_framed(sink, 1, frame, request)
    await async_wait_until(lambda: rt.responses)
    return _sent(rt), str(audits[-1]["metadata"].get("reason", ""))


def _chat_refusal(event: Any) -> str | None:
    from kiro_crew.permission_floor import refusal_for

    return refusal_for(event, session_key="dashboard:chat-1", agent="", app="", security_only=False)


@pytest.mark.asyncio
async def test_a_command_outside_the_agent_files_shell_allow_list_is_refused_for_the_step(
    layout, work  # noqa: F811
):
    # Given: the chat's agent file allows only git status, and the chat's own turn is refused make build
    handle = chat_session(work, _SHELL_ALLOWLIST)
    refusal = _chat_refusal(chat_event(handle, _SHELL_FRAME, _SHELL_REQ))
    assert refusal and "allowedCommands" in refusal
    # When: a step of the chat's run asks for make build under Trust
    sent, reason = await _step_asks(handle, work, _SHELL_FRAME, _SHELL_REQ)
    # Then: the step is refused for the same reason
    assert sent == ["no"]
    assert refusal in reason


@pytest.mark.asyncio
async def test_a_write_outside_the_agent_files_allowed_paths_is_refused_for_the_step(
    layout, work  # noqa: F811
):
    # Given: the chat's agent file allows writes under out/ only, and the chat's own
    # turn is refused a write elsewhere
    handle = chat_session(work, _WRITE_ALLOWLIST)
    frame, request = _write(str(work / "elsewhere.txt"))
    refusal = _chat_refusal(chat_event(handle, frame, request))
    assert refusal and "allowedPaths" in refusal
    # When: a step of the chat's run asks for that write under Trust
    sent, reason = await _step_asks(handle, work, frame, request)
    # Then: the step is refused for the same reason
    assert sent == ["no"]
    assert refusal in reason


@pytest.mark.asyncio
async def test_a_write_the_agent_file_allows_is_approved_for_the_step(layout, work):  # noqa: F811
    # Given: the chat's agent file allows writes under out/, and the chat's own turn
    # is not refused a write there
    handle = chat_session(work, _WRITE_ALLOWLIST)
    frame, request = _write(str(work / "out" / "a.txt"))
    assert _chat_refusal(chat_event(handle, frame, request)) is None
    # When: a step of the chat's run asks for that write under Trust
    sent, _reason = await _step_asks(handle, work, frame, request)
    # Then: Trust approves it
    assert sent == ["yes"]
