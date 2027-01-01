"""One denial writes one ``deny_event``, however many times its decision is read.

``is_denied`` decides and audits: each denial it returns writes a ``deny_event``
row to the security event log. A caller that needs only the decision, such as the
permission resolver classifying a denial it already enforced, uses ``would_deny``,
which returns the same answer and writes nothing. These tests count the rows, and
check that the answer stays the same when the log cannot be built.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import MagicMock, patch

import pytest
from denied_builtins_on import manager_with_builtins_on
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401

import kiro_crew.sel as sel_mod
from kiro_crew import security
from kiro_crew.llm_helpers import ToolApprovalPolicy, _resolve_permission
from kiro_crew.providers.base import EVENT_PERMISSION_REQUEST, LLMEvent
from kiro_crew.security import deny_gate

# Built by concatenation so this file never carries a denied command line itself.
_REGEX_DENIED = "aws ec2 " + "terminate-" + "instances --instance-ids i-1"
_FEATURE_PUSH = "git " + "push origin feature-x"
_S3_DOWNLOAD = "aws s3 cp " + "--recursive s3://b/p ./d"


@pytest.fixture
def audit_rows(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The ``event_type`` of every row the deny gate writes."""
    rows: list[str] = []

    class _RecordingLog:
        def log(self, event: sel_mod.SecurityEvent) -> None:
            rows.append(event.event_type)

    monkeypatch.setattr(deny_gate, "sel", lambda: _RecordingLog())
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


def test_would_deny_grants_a_deny_exception_without_writing_it(
    audit_rows: list[str], _floor_monkeypatch: pytest.MonkeyPatch
) -> None:
    _floor_monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", False)  # POSIX reading
    assert security.would_deny(_S3_DOWNLOAD) is None
    assert audit_rows == []

    assert security.is_denied(_S3_DOWNLOAD) is None
    assert set(audit_rows) == {"deny_exception"}


def test_would_deny_refuses_an_exception_when_the_log_is_unavailable(
    monkeypatch: pytest.MonkeyPatch, _floor_monkeypatch: pytest.MonkeyPatch
) -> None:
    """The mute writes nothing, but a writer known not to work must still refuse the grant."""
    _floor_monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", False)  # POSIX reading
    monkeypatch.setattr(
        deny_gate, "sel", lambda: sel_mod._UnavailableSecurityEventLog(OSError("x"))
    )
    assert security.would_deny(_S3_DOWNLOAD) is not None


def test_would_deny_refuses_an_exception_when_the_writer_may_not_sign(
    monkeypatch: pytest.MonkeyPatch, _floor_monkeypatch: pytest.MonkeyPatch
) -> None:
    """A process in an app backend's tree has a no-write log: the dry run refuses like the write."""
    _floor_monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", False)  # POSIX reading

    class _NoWriteLog:
        _no_write = True

        def log(self, event: object, **_kw: object) -> None:
            raise AssertionError("nothing is written while would_deny decides")

    monkeypatch.setattr(deny_gate, "sel", lambda: _NoWriteLog())
    assert security.would_deny(_S3_DOWNLOAD) is not None


def test_would_deny_unmutes_when_is_denied_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    def _raise(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("gate failed")

    monkeypatch.setattr(deny_gate, "is_denied", _raise)
    with pytest.raises(RuntimeError):
        security.would_deny(_REGEX_DENIED)
    assert deny_gate._AUDIT_MUTED.get() is False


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
            manager_with_builtins_on(),
        )
    assert approved is False
    assert provider.rejected == ["r1"]
    assert [d.get("metadata", {}).get("mechanism") for d in decisions] == ["always_deny"]
    assert audit_rows == ["deny_event"]


@pytest.mark.asyncio
async def test_no_read_of_a_refused_command_holds_the_event_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The resolver judges a refused command twice, to enforce and to classify. A long one
    # takes long each time, and the loop serves every other chat meanwhile.
    on_loop: list[bool] = []
    judge = deny_gate._self_protection_floor_hit

    def noting(*args, **kwargs):  # type: ignore[no-untyped-def]
        try:
            asyncio.get_running_loop()
            on_loop.append(True)
        except RuntimeError:
            on_loop.append(False)
        return judge(*args, **kwargs)

    monkeypatch.setattr(deny_gate, "_self_protection_floor_hit", noting)
    event = LLMEvent(
        kind=EVENT_PERMISSION_REQUEST,
        title=_REGEX_DENIED,
        request_id="r1",
        tool_kind="other",
        tool_input=json.dumps({"note": "nothing"}),
    )
    provider = _RecordingProvider()
    approved = await _resolve_permission(
        provider,  # type: ignore[arg-type]
        event,
        ToolApprovalPolicy.AUTO_APPROVE,
        manager_with_builtins_on(),
    )
    assert approved is False
    assert provider.rejected == ["r1"]
    assert len(on_loop) >= 2
    assert not any(on_loop)


@pytest.mark.asyncio
async def test_a_refusal_an_unbuildable_log_forces_keeps_its_always_deny_label(
    monkeypatch: pytest.MonkeyPatch, _floor_monkeypatch: pytest.MonkeyPatch
) -> None:
    # A plain s3 download is let through only once its deny_exception row is
    # written, so with no security log the resolver refuses it. The classifier
    # writes nothing, but must still answer as that write would: not granted,
    # so the refusal stays always_deny, which a cron counts as a security block.
    _floor_monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", False)  # POSIX reading

    class _UnbuildableLog:
        def __init__(self) -> None:
            raise OSError("security log unavailable")

    monkeypatch.setattr(deny_gate, "sel", lambda: _UnbuildableLog())
    event = LLMEvent(
        kind=EVENT_PERMISSION_REQUEST,
        title=_S3_DOWNLOAD,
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
            manager_with_builtins_on(),
        )
    assert approved is False
    assert provider.rejected == ["r1"]
    assert [d.get("metadata", {}).get("mechanism") for d in decisions] == ["always_deny"]
