"""``debug_refusals`` lists a transport-floor refusal once, under the calling session.

Each transport site that asks the security floor writes the floor's own SEL row
(``permission_floor.audit_refusal``). That row names the calling session and keeps the
reason in its metadata; a consumer's row for the same refusal names no reason. The
reader lists the refusal once, from the floor's row, classed by that reason.
"""

from __future__ import annotations

import asyncio
import copy
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import permission_floor
from kiro_crew import sel as sel_mod
from kiro_crew.acp.batch_guard import refusal_outcome
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.types import EVENT_PERMISSION_REQUEST, AcpEvent, JsonRpcMessage
from kiro_crew.dashboard.handlers import debug as mod

OWNER = "dashboard:chat-owner"
REASON = "Blocked: access to sensitive path: /w/x/f"


def test_a_gate_that_cannot_run_keeps_its_audit_row(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its reason carries a cause, and the writer deep-copies every row it appends."""
    monkeypatch.setattr(sel_mod.SecurityEventLog, "_instance", None)
    monkeypatch.setattr(sel_mod.SecurityEventLog, "_initialized", False)
    log = sel_mod.SecurityEventLog(base_dir=tmp_path, sync=True)
    monkeypatch.setattr(sel_mod, "sel", lambda: log)
    event = AcpEvent(kind=EVENT_PERMISSION_REQUEST, request_id="req-1", title="Read f")
    reason = permission_floor.REASON_GATE_UNAVAILABLE

    permission_floor.audit_refusal(event, reason, request_id="req-1", session_key=OWNER)

    got = mod._read_refusals(keys={OWNER}, since_ts=None, limit=50)
    assert [entry["reason"] for entry in got["refusals"]] == [reason]
    assert copy.deepcopy(reason).cause == reason.cause


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["client", "handle", "auto_approve"])
async def test_a_transport_floor_refusal_is_listed_once_under_the_calling_session(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    monkeypatch.setattr(sel_mod.SecurityEventLog, "_instance", None)
    monkeypatch.setattr(sel_mod.SecurityEventLog, "_initialized", False)
    log = sel_mod.SecurityEventLog(base_dir=tmp_path, sync=True)
    monkeypatch.setattr(sel_mod, "sel", lambda: log)
    monkeypatch.setattr(permission_floor, "refusal_for", lambda event, **_kw: REASON)
    transport: Any
    if path == "handle":
        runtime = MagicMock(send_response=AsyncMock(), send_error=AsyncMock())
        transport = AcpSessionHandle("s1", asyncio.Queue(), runtime, session_key=OWNER)
    else:
        transport = AcpClient(work_dir=tmp_path)
        transport._session_key = OWNER
        transport._send_response = AsyncMock()
        transport._send_error = AsyncMock()
    if path == "auto_approve":
        # No consumer answers on this path, so the floor's row is the only one.
        call = {"toolCallId": "tc-1", "title": "Read f"}
        await transport._handle_permission(
            JsonRpcMessage(
                id="req-1",
                method="session/request_permission",
                params={"toolCall": call, "options": []},
            )
        )
    else:
        event = AcpEvent(kind=EVENT_PERMISSION_REQUEST, request_id="req-1", title="Read f")
        transport._permission_gate_events["req-1"] = event
        assert await transport.approve_tool("req-1") is False
        # The consumer's row, labelled as a consumer labels a floor refusal.
        log.log_tool_invocation(
            session_key=OWNER,
            source="dashboard",
            tool_name="Read f",
            outcome=refusal_outcome(None)[0],
            request_id="req-1",
        )

    got = mod._read_refusals(keys={OWNER}, since_ts=None, limit=50)

    assert len(got["refusals"]) == 1, got["refusals"]
    entry = got["refusals"][0]
    assert entry["session"] == OWNER
    assert entry["outcome"] == permission_floor.OUTCOME_REJECTED_TRANSPORT_FLOOR
    assert entry["class"] == "sensitive_path_match"
    assert entry["reason"] == REASON
