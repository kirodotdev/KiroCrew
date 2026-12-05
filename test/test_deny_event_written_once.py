"""One denial writes one ``deny_event``, however many times its decision is read.

``is_denied`` decides and audits: each denial it returns writes a ``deny_event``
row to the security event log. A caller that needs only the decision, such as the
permission resolver classifying a denial it already enforced, uses ``would_deny``,
which returns the same answer and writes nothing. These tests count the rows.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401

import kiro_crew.sel as sel_mod
from kiro_crew import security
from kiro_crew.hooks import HookManager
from kiro_crew.llm_helpers import ToolApprovalPolicy, _resolve_permission
from kiro_crew.providers.base import EVENT_PERMISSION_REQUEST, LLMEvent
from kiro_crew.security import deny_gate

# Built by concatenation so this file never carries a denied command line itself.
_REGEX_DENIED = "aws ec2 " + "terminate-" + "instances --instance-ids i-1"
_FEATURE_PUSH = "git " + "push origin feature-x"


@pytest.fixture
def audit_rows(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The ``event_type`` of every row the deny gate writes."""
    rows: list[str] = []

    class _RecordingLog:
        def log(self, event: sel_mod.SecurityEvent) -> None:
            rows.append(event.event_type)

    monkeypatch.setattr(security, "SecurityEventLog", _RecordingLog)
    return rows


def test_is_denied_writes_one_deny_event_and_would_deny_writes_none(
    audit_rows: list[str],
) -> None:
    reason = security.would_deny(_REGEX_DENIED)
    assert reason is not None
    assert audit_rows == []

    assert security.is_denied(_REGEX_DENIED) == reason
    assert audit_rows == ["deny_event"]


def test_would_deny_writes_no_push_allowed_row(audit_rows: list[str]) -> None:
    assert security.would_deny(_FEATURE_PUSH) is None
    assert audit_rows == []

    assert security.is_denied(_FEATURE_PUSH) is None
    assert audit_rows == ["push_allowed"]


def test_a_muted_deny_exception_is_granted_and_not_written(audit_rows: list[str]) -> None:
    previous = deny_gate._AUDIT_MUTED.get()
    deny_gate._AUDIT_MUTED.set(True)
    try:
        assert deny_gate._emit_deny_exception_event(_REGEX_DENIED, "pattern") is True
    finally:
        deny_gate._AUDIT_MUTED.set(previous)
    assert audit_rows == []


class _RecordingProvider:
    def __init__(self) -> None:
        self.rejected: list[str] = []

    async def approve_tool(self, request_id: str) -> None:
        raise AssertionError("a denied call was approved")

    async def reject_tool(self, request_id: str) -> None:
        self.rejected.append(request_id)


@pytest.mark.asyncio
async def test_a_regex_denied_permission_request_writes_one_deny_event(
    audit_rows: list[str],
) -> None:
    # The resolver enforces the deny, then classifies it against the pin-free rule
    # set. Only the enforcing check may write the row.
    event = LLMEvent(
        kind=EVENT_PERMISSION_REQUEST,
        title=_REGEX_DENIED,
        request_id="r1",
        tool_kind="other",
        tool_input=json.dumps({"note": "nothing"}),
    )
    provider = _RecordingProvider()
    decisions: list[dict] = []
    sel_stub = MagicMock()
    sel_stub.log_tool_invocation.side_effect = lambda **kw: decisions.append(kw)
    with patch.object(sel_mod, "sel", lambda: sel_stub):
        approved = await _resolve_permission(
            provider,  # type: ignore[arg-type]
            event,
            ToolApprovalPolicy.AUTO_APPROVE,
            HookManager(),
        )
    assert approved is False
    assert provider.rejected == ["r1"]
    assert [d.get("metadata", {}).get("mechanism") for d in decisions] == ["always_deny"]
    assert audit_rows == ["deny_event"]
