"""The audit writer's ``record_tool_invocation`` (seam level 92): an app's own tool row.

What is pinned: the method is published at its level; the row it writes is the one
``serve_mcp_tools`` writes for a call; it writes only under the name the gateway gave the
app, so every writer the app builds itself writes nothing and refuses a critical row
before the log is touched; a critical row that did not land reaches the caller while a
non-critical one never raises; every caller field is redacted on disk; the row feeds the
recurring-failures scan as an MCP row; and the writer keeps nothing between calls.
"""

from __future__ import annotations

import inspect
import json
import logging
from pathlib import Path

import pytest

from kiro_crew import failure_recurrence
from kiro_crew.apps import audit_sdk
from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.apps.audit_sdk import AuditSDK
from kiro_crew.apps.context import build_app_context
from kiro_crew.security import REDACTED_CREDENTIAL_TAG
from kiro_crew.sel import _UnavailableSecurityEventLog
from kiro_crew.testing.synthetic_credentials import github_classic

_LEVEL = 92
_APP = "doc-store"
_LOGGER = audit_sdk.logger.name


class _Sink:
    """Counts each ``sel()`` lookup and captures what reached ``log_tool_invocation``."""

    def __init__(self, boom: Exception | None = None) -> None:
        self.opened = 0
        self.calls: list[dict] = []
        self._boom = boom

    def __call__(self) -> _Sink:
        self.opened += 1
        return self

    def log_tool_invocation(self, **kw: object) -> None:
        if self._boom is not None:
            raise self._boom
        self.calls.append(dict(kw))


@pytest.fixture()
def sink(monkeypatch) -> _Sink:
    s = _Sink()
    monkeypatch.setattr(audit_sdk, "sel", s)
    return s


@pytest.fixture()
def real_log(sel_private_root) -> Path:
    """The file of the real, synchronous log ``sel()`` answers, private to this test."""
    return Path(sel_private_root) / "security_events.jsonl"


def _rows(path: Path) -> list[dict]:
    """The app's tool rows in *path*, in the order they were written."""
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    rows = [json.loads(line) for line in text.splitlines()]
    return [
        r
        for r in rows
        if r["event_type"] == "tool_invocation" and r["caller_identity"] == f"app:{_APP}"
    ]


def _gateway_writer(tmp_path) -> AuditSDK:
    return build_app_context(_APP, tmp_path, permissions={}).audit


#: Every public way an app builds a writer whose name the gateway did not give: the class
#: itself, ``audit_log`` naming an app other than the spawned one, and ``audit_log``
#: naming an app in a process the gateway named no app in.
_SELF_BUILT = ["direct", "another-name", "no-spawned-name"]


def _self_built(shape: str, monkeypatch) -> AuditSDK:
    if shape == "direct":
        return AuditSDK(_APP)
    monkeypatch.delenv("KIROCREW_APP_DATA_DIR", raising=False)
    if shape == "another-name":
        monkeypatch.setenv("KIROCREW_APP_NAME", "other-app")
    else:
        monkeypatch.delenv("KIROCREW_APP_NAME", raising=False)
    return sdk.audit_log(_APP)


#: The parameters whose values are caller text.
_CALLER_FIELDS = ("tool", "outcome", "server", "tool_kind", "request_id", "error")


# ── the method and its level ────────────────────────────────────────────────


def test_the_method_is_published_at_its_level() -> None:
    from kiro_crew.apps.app_sdk_level import APP_SDK_LEVEL

    assert audit_sdk.METHOD_LEVELS["record_tool_invocation"] == _LEVEL
    assert _LEVEL <= APP_SDK_LEVEL
    assert callable(AuditSDK.record_tool_invocation)


def test_the_method_takes_no_attribution_parameter() -> None:
    params = inspect.signature(AuditSDK.record_tool_invocation).parameters
    assert list(params) == [
        "self",
        "tool",
        "outcome",
        "server",
        "tool_kind",
        "request_id",
        "error",
        "critical",
    ]
    for name in ("caller", "source", "agent", "session_key", "resources", "metadata"):
        assert name not in params, name


# ── the row ─────────────────────────────────────────────────────────────────


def test_the_row_is_the_one_serve_mcp_tools_writes(tmp_path, sink) -> None:
    _gateway_writer(tmp_path).record_tool_invocation(
        "get_status",
        "denied",
        server="srv",
        tool_kind="read",
        request_id=7,
        error="invalid_arguments",
    )
    assert sink.calls == [
        {
            "session_key": f"app:{_APP}",
            "source": "mcp",
            "tool_name": "get_status",
            "tool_kind": "read",
            "outcome": "denied",
            "request_id": 7,
            "downstream_service": f"{_APP}:srv",
            "error": "invalid_arguments",
            "critical": False,
        }
    ]


def test_the_spawned_name_writes_through_audit_log(monkeypatch, sink) -> None:
    monkeypatch.setenv("KIROCREW_APP_NAME", _APP)
    monkeypatch.delenv("KIROCREW_APP_DATA_DIR", raising=False)
    sdk.audit_log().record_tool_invocation("get_status", "invoked", server="srv", critical=True)
    sdk.audit_log(_APP).record_tool_invocation("get_status", "success", server="srv")
    assert [(c["session_key"], c["outcome"], c["critical"]) for c in sink.calls] == [
        (f"app:{_APP}", "invoked", True),
        (f"app:{_APP}", "success", False),
    ]


def test_a_critical_row_is_written_synchronously_under_the_gateway_name(tmp_path, real_log) -> None:
    _gateway_writer(tmp_path).record_tool_invocation(
        "get_status", "invoked", server="srv", tool_kind="read", request_id="r-1", critical=True
    )
    (row,) = _rows(real_log)
    assert row["event_type"] == "tool_invocation"
    assert row["caller_identity"] == f"app:{_APP}"
    assert row["source"] == "mcp"
    assert row["operation"] == "get_status"
    assert row["downstream_service"] == f"{_APP}:srv"
    assert (row["outcome"], row["tool_kind"], row["request_id"]) == ("invoked", "read", "r-1")


# ── only the gateway-named writer writes ────────────────────────────────────


@pytest.mark.parametrize("shape", _SELF_BUILT)
def test_a_writer_the_app_built_cannot_write_a_critical_row(monkeypatch, sink, shape) -> None:
    writer = _self_built(shape, monkeypatch)
    with pytest.raises(LookupError):
        writer.record_tool_invocation("get_status", "invoked", server="srv", critical=True)
    assert sink.opened == 0
    assert sink.calls == []


@pytest.mark.parametrize("shape", _SELF_BUILT)
def test_a_writer_the_app_built_writes_no_row_at_all(monkeypatch, sink, shape) -> None:
    writer = _self_built(shape, monkeypatch)
    for outcome in ("invoked", "denied", "success"):
        assert writer.record_tool_invocation("get_status", outcome, server="srv") is None
    assert sink.opened == 0
    assert sink.calls == []


def test_record_keeps_its_own_rule_for_a_writer_the_app_built(monkeypatch) -> None:
    # ``record`` still writes under any name; only the tool row needs the gateway's.
    class _ApiSink(_Sink):
        def log_api_access(self, **kw: object) -> None:
            self.calls.append(dict(kw))

    api = _ApiSink()
    monkeypatch.setattr(audit_sdk, "sel", api)
    AuditSDK("other-app").record("publish", "success")
    assert [c["caller"] for c in api.calls] == ["app:other-app"]


def test_a_server_whose_data_home_differs_writes_no_row(monkeypatch, tmp_path, sink) -> None:
    from kiro_crew.config.paths import peek_data_home

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "a"))
    monkeypatch.setenv("KIROCREW_APP_NAME", _APP)
    other = tmp_path / "b" / "apps" / _APP / "data"
    monkeypatch.setenv("KIROCREW_APP_DATA_DIR", str(other))
    assert peek_data_home() / "apps" / _APP / "data" != other

    with pytest.raises(LookupError):
        sdk.audit_log()
    writer = sdk.audit_log(_APP)
    with pytest.raises(LookupError):
        writer.record_tool_invocation("get_status", "invoked", server="srv", critical=True)
    assert writer.record_tool_invocation("get_status", "invoked", server="srv") is None
    assert sink.opened == 0
    assert sink.calls == []


# ── fail-closed when critical, never raising otherwise ──────────────────────


def test_a_critical_row_that_did_not_land_reaches_the_caller(monkeypatch, tmp_path) -> None:
    writer = _gateway_writer(tmp_path)
    monkeypatch.setattr(audit_sdk, "sel", _Sink(boom=OSError("sel unwritable")))
    with pytest.raises(OSError, match="sel unwritable"):
        writer.record_tool_invocation("get_status", "invoked", server="srv", critical=True)

    unavailable = _UnavailableSecurityEventLog(OSError("trust directory hidden"))
    monkeypatch.setattr(audit_sdk, "sel", lambda: unavailable)
    with pytest.raises(OSError, match="trust directory hidden"):
        writer.record_tool_invocation("get_status", "invoked", server="srv", critical=True)


@pytest.mark.parametrize(
    "kwargs",
    [
        pytest.param({"tool": 5}, id="tool-not-a-string"),
        pytest.param({"tool": "  "}, id="tool-empty"),
        pytest.param({"outcome": ""}, id="outcome-empty"),
        pytest.param({"server": None}, id="server-not-a-string"),
        pytest.param({"tool_kind": 1}, id="tool-kind-not-a-string"),
        pytest.param({"request_id": True}, id="request-id-a-bool"),
        pytest.param({"request_id": 1.5}, id="request-id-a-float"),
        pytest.param({"error": b"x"}, id="error-not-a-string"),
    ],
)
def test_an_argument_of_the_wrong_shape_is_refused_when_critical(tmp_path, sink, kwargs) -> None:
    args = {"tool": "get_status", "outcome": "invoked", "server": "srv", **kwargs}
    tool, outcome = args.pop("tool"), args.pop("outcome")
    writer = _gateway_writer(tmp_path)
    with pytest.raises((TypeError, ValueError)):
        writer.record_tool_invocation(tool, outcome, critical=True, **args)
    assert writer.record_tool_invocation(tool, outcome, **args) is None
    assert sink.calls == []


def test_a_non_critical_row_never_raises_and_logs_no_caller_text(
    monkeypatch, tmp_path, caplog
) -> None:
    caplog.set_level(logging.DEBUG, logger=_LOGGER)
    token = github_classic(seed=41)
    tool = f"get_status_{token}"
    writer = _gateway_writer(tmp_path)

    monkeypatch.setattr(audit_sdk, "sel", _Sink(boom=OSError("sel unwritable")))
    assert writer.record_tool_invocation(tool, "denied", server="srv", error=token) is None
    assert writer.record_tool_invocation(5, "denied", server=token) is None
    assert AuditSDK(token).record_tool_invocation(tool, "denied", server="srv") is None

    formatter = logging.Formatter()
    ours = [formatter.format(r) for r in caplog.records if r.name == _LOGGER]
    assert len(ours) >= 3, "the three refused writes left no debug note"
    for text in ours:
        assert token not in text
        assert "get_status" not in text


# ── redaction, on disk ──────────────────────────────────────────────────────


def test_every_caller_field_is_redacted_on_disk(tmp_path, real_log) -> None:
    tokens = {field: github_classic(seed=50 + i) for i, field in enumerate(_CALLER_FIELDS)}
    _gateway_writer(tmp_path).record_tool_invocation(
        f"get {tokens['tool']}",
        f"denied {tokens['outcome']}",
        server=f"srv {tokens['server']}",
        tool_kind=f"read {tokens['tool_kind']}",
        request_id=f"r {tokens['request_id']}",
        error=f"failed {tokens['error']} " + "y" * 600,
        critical=True,
    )
    raw = real_log.read_text(encoding="utf-8")
    for token in tokens.values():
        assert token not in raw
    (row,) = _rows(real_log)
    for field in ("operation", "outcome", "downstream_service", "tool_kind", "request_id", "error"):
        assert REDACTED_CREDENTIAL_TAG in row[field], field
    assert len(row["error"]) <= 500


# ── the recurring-failures scan ─────────────────────────────────────────────


def test_the_row_feeds_the_recurring_failures_scan(tmp_path, real_log) -> None:
    writer = _gateway_writer(tmp_path)
    for request_id in ("r-1", "r-2"):
        writer.record_tool_invocation(
            "get_status",
            "denied",
            server="srv",
            tool_kind="read",
            request_id=request_id,
            error="invalid_arguments",
            critical=True,
        )
    writer.record_tool_invocation("get_status", "invoked", server="srv", critical=True)
    denied_a, denied_b, invoked = _rows(real_log)

    signature = failure_recurrence.signature(denied_a)
    assert signature is not None
    assert signature == failure_recurrence.signature(denied_b)
    assert signature.split("|")[1] == "get_status"
    assert failure_recurrence.signature(invoked) is None


# ── statelessness ───────────────────────────────────────────────────────────


def test_the_writer_holds_no_per_call_state(tmp_path, sink) -> None:
    writer = _gateway_writer(tmp_path)
    before = dict(vars(writer))
    writer.record_tool_invocation("get_status", "invoked", server="srv", critical=True)
    writer.record_tool_invocation("list_findings", "denied", server="other", error="x")
    writer.record_tool_invocation(5, "denied", server="srv")
    assert dict(vars(writer)) == before
    assert len(sink.calls) == 2
