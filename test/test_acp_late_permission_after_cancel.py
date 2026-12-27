"""An approval an agent asks for after Crew cancelled the turn is answered ``cancelled``.

Any backend can still send ``session/request_permission`` after ``session/cancel``.
The person pressed Stop, so the request is answered ``cancelled`` and audited, never
put on a card that could be approved. Each test drives ``AcpClient``'s own prompt loop
over a list of frames with no process.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from acp_client_helpers import _native_projection_for_fake_processes  # noqa: F401 - fixture
from acp_client_helpers import _pin_the_installed_kiro_cli_version  # noqa: F401 - fixture

from kiro_crew.acp import client_permissions
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.types import (
    EVENT_PERMISSION_REQUEST,
    OUTCOME_CANCELLED,
    OUTCOME_SELECTED,
    STOP_REASON_CANCELLED,
    JsonRpcMessage,
)
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_CODEX,
    ACP_BACKEND_GOOSE,
    ACP_BACKEND_OPENCODE,
)
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_SESSION = "late-perm-session-1"
_BACKENDS = [ACP_BACKEND_GOOSE, ACP_BACKEND_OPENCODE, ACP_BACKEND_CODEX]


@pytest.fixture(autouse=True)
def _floor_allows(_floor_monkeypatch):
    """The deny floor is not under test: a request that reaches a person can be approved."""
    _floor_monkeypatch.setattr(
        client_permissions.permission_floor, "refusal_for", lambda *_a, **_k: None
    )


def _permission(request_id) -> JsonRpcMessage:
    return JsonRpcMessage(
        id=request_id,
        method="session/request_permission",
        params={
            "sessionId": _SESSION,
            "toolCall": {"toolCallId": f"t{request_id}", "title": "notes.txt", "kind": "read"},
            "options": [
                {"optionId": "allow-once", "kind": "allow_once", "name": "Allow"},
                {"optionId": "reject-once", "kind": "reject_once", "name": "Reject"},
            ],
        },
    )


def _end(req_id: int, stop: str) -> JsonRpcMessage:
    return JsonRpcMessage(id=req_id, result={"stopReason": stop})


class _Stdin:
    def write(self, _data: bytes) -> None:
        pass

    async def drain(self) -> None:
        pass


def _client(tmp_path, backend: str):
    """A client whose reads come from the returned list; a hook runs before each read."""
    frames: list[JsonRpcMessage] = []
    hooks: list = []
    client = AcpClient(work_dir=tmp_path, acp_backend=backend)
    client._session_id = _SESSION
    client.ensure_ready = AsyncMock()
    client._send_response = AsyncMock()
    client._audit_cancelled_approvals = AsyncMock()
    client._is_process_alive = lambda: True
    client._process = type("_Proc", (), {"stdin": _Stdin(), "returncode": None})()

    async def _read(timeout: float = 0.0):
        if hooks:
            hooks.pop(0)()
        return frames.pop(0) if frames else None

    client._read_message = _read
    return client, frames, hooks


def _prompt_id(client: AcpClient, req_id: int) -> None:
    client._send_prompt = AsyncMock(return_value=req_id)
    client._send_request = AsyncMock(return_value=req_id)


def _cancel(client: AcpClient):
    """What ``cancel_session`` leaves on the client once the cancel went out."""

    def _hook() -> None:
        client._cancelled = True

    return _hook


async def _turn_approving(client: AcpClient, text: str) -> list:
    """Run one turn, approving every request a person is shown."""
    events = []
    async for event in client.stream_events(text, timeout=FALLBACK_TIMEOUT_SECS):
        events.append(event)
        if event.kind == EVENT_PERMISSION_REQUEST:
            await client.approve_tool(event.request_id)
    return events


def _allows(client: AcpClient) -> list:
    return [
        c.args
        for c in client._send_response.await_args_list
        if c.args[1]["outcome"]["outcome"] == OUTCOME_SELECTED
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", _BACKENDS)
async def test_an_approval_asked_after_the_cancel_is_answered_cancelled_not_shown(
    tmp_path, backend
) -> None:
    client, frames, hooks = _client(tmp_path, backend)
    _prompt_id(client, 3)
    hooks.append(_cancel(client))
    frames.append(_permission(901))
    frames.append(_end(3, STOP_REASON_CANCELLED))

    events = await _turn_approving(client, "go")

    assert [e for e in events if e.kind == EVENT_PERMISSION_REQUEST] == []
    assert _allows(client) == []
    client._send_response.assert_awaited_once_with(901, {"outcome": {"outcome": OUTCOME_CANCELLED}})
    client._audit_cancelled_approvals.assert_awaited_once_with([901], cause="asked_after_cancel")


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", _BACKENDS)
async def test_an_approval_in_the_next_turn_still_reaches_a_person(tmp_path, backend) -> None:
    client, frames, hooks = _client(tmp_path, backend)
    _prompt_id(client, 3)
    hooks.append(_cancel(client))
    frames.append(_end(3, STOP_REASON_CANCELLED))
    await _turn_approving(client, "go")
    client._send_response.reset_mock()

    _prompt_id(client, 4)
    frames.append(_permission(902))
    frames.append(_end(4, "end_turn"))
    events = await _turn_approving(client, "again")

    assert [e.request_id for e in events if e.kind == EVENT_PERMISSION_REQUEST] == [902]
    assert _allows(client) == [
        (902, {"outcome": {"outcome": OUTCOME_SELECTED, "optionId": "allow-once"}})
    ]
    client._audit_cancelled_approvals.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", _BACKENDS)
async def test_an_approval_open_when_the_cancel_goes_out_is_answered_cancelled(
    tmp_path, backend
) -> None:
    client, frames, _hooks = _client(tmp_path, backend)
    _prompt_id(client, 3)
    frames.append(_permission(903))
    frames.append(_end(3, STOP_REASON_CANCELLED))

    shown = []
    async for event in client.stream_events("go", timeout=FALLBACK_TIMEOUT_SECS):
        if event.kind == EVENT_PERMISSION_REQUEST:
            shown.append(event.request_id)
            await client.cancel_session()

    assert shown == [903]
    client._send_response.assert_awaited_once_with(903, {"outcome": {"outcome": OUTCOME_CANCELLED}})
    client._audit_cancelled_approvals.assert_awaited_once_with([903])


def _handle(cancelled: bool):
    from types import SimpleNamespace

    runtime = SimpleNamespace(acp_backend=ACP_BACKEND_GOOSE, send_response=AsyncMock())
    return SimpleNamespace(
        _cancelled=cancelled,
        _session_key="dashboard:s1",
        _crew_agent="kirocrew-worker",
        _runtime=runtime,
    )


@pytest.mark.asyncio
async def test_a_shared_runtime_session_answers_a_late_approval_cancelled(monkeypatch):
    from kiro_crew import sel
    from kiro_crew.acp.disposed_session import answer_late_permission_on_handle

    log = MagicMock()
    monkeypatch.setattr(sel, "sel", lambda: log)
    handle = _handle(cancelled=True)

    assert await answer_late_permission_on_handle(handle, _permission(901)) is True
    handle._runtime.send_response.assert_awaited_once_with(
        901, {"outcome": {"outcome": OUTCOME_CANCELLED}}
    )
    kwargs = log.log_tool_invocation.call_args.kwargs
    assert kwargs["metadata"]["cause"] == "asked_after_cancel"
    assert kwargs["agent"] == "kirocrew-worker"


@pytest.mark.asyncio
async def test_a_shared_runtime_session_that_was_not_stopped_still_asks():
    from kiro_crew.acp.disposed_session import answer_late_permission_on_handle

    handle = _handle(cancelled=False)
    assert await answer_late_permission_on_handle(handle, _permission(902)) is False
    handle._runtime.send_response.assert_not_awaited()
