"""An approval the dead agent process asked for is forgotten when the client resets.

``_reset_state`` runs once the process is gone. Its open approvals have no one left to
answer, and the next process numbers its own requests from the start, so an
``approve_tool`` on an old id must not write an allow to the new process.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.acp import client_permissions
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.types import (
    EVENT_PERMISSION_REQUEST,
    OUTCOME_CANCELLED,
    OUTCOME_SELECTED,
    AcpEvent,
    JsonRpcMessage,
)

_SID = "sess-reset-1"


@pytest.fixture(autouse=True)
def _floor_allows(_floor_monkeypatch):
    """The deny floor is not under test: every recorded request passes it."""
    _floor_monkeypatch.setattr(
        client_permissions.permission_floor, "refusal_for", lambda *_a, **_k: None
    )


def _client(tmp_path) -> AcpClient:
    client = AcpClient(work_dir=tmp_path)
    client._session_id = _SID
    client._send_response = AsyncMock()
    return client


def _record(client: AcpClient, request_id: int) -> None:
    """What building the request's event leaves behind for ``approve_tool``."""
    client._permission_options[request_id] = {"once": "allow-once", "reject": "reject-once"}
    client._permission_gate_events[request_id] = AcpEvent(
        kind=EVENT_PERMISSION_REQUEST, request_id=request_id, title="notes.txt"
    )


def _allows_written(client: AcpClient) -> list:
    return [
        c.args
        for c in client._send_response.await_args_list
        if (c.args[1].get("outcome") or {}).get("outcome") == OUTCOME_SELECTED
        and "allow" in str(c.args[1]["outcome"].get("optionId", ""))
    ]


@pytest.mark.asyncio
async def test_an_approval_of_the_dead_process_request_writes_no_allow(tmp_path) -> None:
    client = _client(tmp_path)
    _record(client, 7)

    client._reset_state()
    await client.approve_tool(7)

    assert _allows_written(client) == []
    assert client._permission_options == {}
    assert client._permission_gate_events == {}


@pytest.mark.asyncio
async def test_the_new_process_request_is_recorded_and_approved(tmp_path) -> None:
    """A request read after the reset, the same id included, is judged as a new one."""
    client = _client(tmp_path)
    _record(client, 7)
    client._reset_state()
    client._session_id = _SID
    frame = JsonRpcMessage(
        id=7,
        method="session/request_permission",
        params={
            "sessionId": _SID,
            "toolCall": {"toolCallId": "t7", "title": "notes.txt", "kind": "read"},
            "options": [
                {"optionId": "allow-once", "kind": "allow_once", "name": "Allow"},
                {"optionId": "reject-once", "kind": "reject_once", "name": "Reject"},
            ],
        },
    )

    event = client._build_permission_event(frame)
    assert event is not None and 7 in client._permission_gate_events
    assert await client.approve_tool(7) is True

    assert _allows_written(client) == [
        (7, {"outcome": {"outcome": OUTCOME_SELECTED, "optionId": "allow-once"}})
    ]


@pytest.mark.asyncio
async def test_a_request_recorded_in_the_live_process_is_still_approved(tmp_path) -> None:
    client = _client(tmp_path)
    _record(client, 7)

    assert await client.approve_tool(7) is True

    assert _allows_written(client) == [
        (7, {"outcome": {"outcome": OUTCOME_SELECTED, "optionId": "allow-once"}})
    ]


@pytest.mark.asyncio
async def test_cancel_still_answers_an_open_request_cancelled(tmp_path) -> None:
    client = _client(tmp_path)
    client._audit_cancelled_approvals = AsyncMock()
    proc = MagicMock()
    proc.returncode = None
    proc.stdin = MagicMock()
    proc.stdin.drain = AsyncMock()
    proc.stdin.transport.get_write_buffer_size.return_value = 0
    client._process = proc
    _record(client, 7)

    await client.cancel_session()

    client._send_response.assert_awaited_once_with(7, {"outcome": {"outcome": OUTCOME_CANCELLED}})
    client._audit_cancelled_approvals.assert_awaited_once_with([7])
    assert client._permission_options == {}
