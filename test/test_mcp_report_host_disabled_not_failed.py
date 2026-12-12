"""A server the host reports ``disabled`` is switched off, not a server that failed to start.

``McpSessionReport.not_ready`` already names such a server ``disabled``. Every
other reader of the report -- the payload's ``failed`` list (the chat MCP panel's
ring, ``lib/mcpSessionReport.ts``), ``problem_summary`` (a worker's spawn notice
and the operator's log line) and the Bot's Capabilities pane
(``session_capabilities.runtime_view``) -- must agree with it, not call the
switched-off server failed. The checks that ask "has this server reported?"
still count it, so the unattended wait and the mount check behave as before.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

from kiro_crew.acp.mcp_session_report import McpSessionReport
from kiro_crew.acp.types import JsonRpcMessage
from kiro_crew.platform.governance_profiles import governance_answer_generation
from kiro_crew.session_capabilities import LoadedCapabilities, runtime_view

_SID = "sess-1"


def _status_entries(*entries: dict[str, Any]) -> JsonRpcMessage:
    """A KAS ``_kiro/mcp/status`` snapshot for this session, one dict per server."""
    return JsonRpcMessage.from_dict(
        {"method": "_kiro/mcp/status", "params": {"sessionId": _SID, "servers": list(entries)}}
    )


def _status(**servers: str) -> JsonRpcMessage:
    """A KAS ``_kiro/mcp/status`` snapshot for this session: ``name=status``."""
    return _status_entries(*({"name": name, "status": status} for name, status in servers.items()))


def _report_with_a_switched_off_server() -> McpSessionReport:
    """Crew's server connected; the owner's ``github`` entry is muted and the host says disabled."""
    report = McpSessionReport(folded_on_arrival=True)
    report.begin_session([{"name": "kirocrew-core"}])
    report.record_switched_off(
        {
            "mcpServers": {
                "kirocrew-core": {"command": "kirocrew-core"},
                "github": {"command": "github-mcp", "disabled": True},
            }
        }
    )
    report.record_declared({"mcpServers": {"kirocrew-core": {"command": "kirocrew-core"}}})
    report.fold_frame(_status(**{"kirocrew-core": "connected", "github": "disabled"}))
    return report


def _host_only_disabled_report() -> McpSessionReport:
    """``github`` is declared and only the HOST calls it disabled (no spec mute recorded)."""
    report = McpSessionReport(folded_on_arrival=True)
    report.begin_session([{"name": "kirocrew-core"}, {"name": "github"}])
    report.record_declared(
        {"mcpServers": {"kirocrew-core": {"command": "c"}, "github": {"command": "g"}}}
    )
    report.fold_frame(_status(**{"kirocrew-core": "connected", "github": "disabled"}))
    return report


def _capabilities_view(report: McpSessionReport) -> dict:
    stamp = LoadedCapabilities(
        "A",
        "kirocrew",
        "rev-1",
        "proc-1",
        _SID,
        governance_answer_generation(),
        ("kirocrew-core",),
    )
    provider = SimpleNamespace(
        is_process_alive=lambda: True,
        process_instance="proc-1",
        session_id=_SID,
        loaded_capability_template="kirocrew",
        capability_projection_gaps=(),
        mcp_session_report=lambda: report,
    )
    session = SimpleNamespace(
        capability_member="A",
        loaded_capabilities=stamp,
        provider=provider,
        semaphore=asyncio.Lock(),
    )
    state = SimpleNamespace(sessions={"dashboard:A": session}, capability_failures={})
    return runtime_view(state, "A", "rev-1")


def test_the_report_names_a_host_disabled_server_one_way():
    report = _report_with_a_switched_off_server()
    payload = report.payload()

    # The state vocabulary already says so.
    assert report.not_ready() == {"disabled": ("github",)}
    assert payload["states"] == {"disabled": ["github"]}
    # Every other reading must agree: nothing failed in this session.
    assert payload["failed"] == [], payload
    assert payload["failures"] == {}
    assert payload["ready"] == ["kirocrew-core"]
    assert report.problem_summary() == ""
    assert report.problem_summary(include_reasons=False) == ""


def test_the_bots_capabilities_pane_does_not_read_a_switched_off_server_as_failed():
    view = _capabilities_view(_report_with_a_switched_off_server())

    row = view["sessions"][0]
    assert row["status"] == "applied", row
    assert "error_code" not in row
    assert view["status"] == "applied"


def test_a_server_that_really_failed_still_reads_failed():
    report = _report_with_a_switched_off_server()
    report.fold_frame(_status(**{"kirocrew-core": "failed", "github": "disabled"}))

    assert report.payload()["failed"] == ["kirocrew-core"]
    assert report.problem_summary() == "failed to start: kirocrew-core"
    assert _capabilities_view(report)["sessions"][0]["error_code"] == "capability_mcp_failed"


def test_a_failed_server_that_the_host_then_disables_leaves_the_failed_list():
    report = _report_with_a_switched_off_server()
    report.fold_frame(
        _status_entries(
            {"name": "kirocrew-core", "status": "connected"},
            {"name": "github", "status": "failed", "errorMessage": "spawn ENOENT"},
        )
    )
    assert report.payload()["failed"] == ["github"]

    assert report.fold_frame(_status(**{"kirocrew-core": "connected", "github": "disabled"}))
    assert report.payload()["failed"] == []
    assert report.payload()["failures"] == {}
    assert report.not_ready() == {"disabled": ("github",)}
    # Still a server the host spoke for: not "still starting", not "never reported".
    assert report.still_starting(("github",)) == ()
    assert report.unreported(("github",)) == ()
    assert report.has_reported("github")


def test_a_disabled_server_that_connects_is_ready():
    report = _report_with_a_switched_off_server()
    report.fold_frame(_status(**{"kirocrew-core": "connected", "github": "connected"}))
    assert report.payload()["ready"] == ["kirocrew-core", "github"]
    assert report.payload()["failed"] == []


def test_a_disabled_server_that_needs_a_sign_in_still_awaits_it():
    report = _host_only_disabled_report()
    report.fold_frame(
        _status_entries(
            {"name": "kirocrew-core", "status": "connected"},
            {"name": "github", "status": "disabled", "failedAuthorization": True},
        )
    )
    assert report.payload()["awaiting_auth"] == ["github"]
    assert report.payload()["failed"] == []


def test_a_host_disabled_server_is_neither_starting_nor_given_up():
    report = _host_only_disabled_report()
    assert report.not_ready() == {"disabled": ("github",)}
    assert report.still_starting(("github",)) == ()
    assert report.given_up(0.0) == ()


def test_a_host_disabled_server_still_counts_as_reported():
    report = _host_only_disabled_report()
    assert report.has_reported("github")
    assert report.unreported(("kirocrew-core", "github")) == ()
    assert report.declared_unreported() == ()
    assert report.declared_never_reported() == ()


def test_the_mount_check_and_the_sign_in_probe_leave_a_host_disabled_server_alone():
    report = _host_only_disabled_report()
    wakes: list[None] = []
    report.on_change = lambda: wakes.append(None)

    assert report.record_not_mounted(["github"]) == []
    assert report.record_sign_in_asked(["github"]) == []
    payload = report.payload()
    assert payload["failed"] == []
    assert payload["sign_in_suspected"] == []
    assert wakes == []


def test_forget_reported_drops_a_host_disabled_server():
    report = McpSessionReport(folded_on_arrival=True)
    report.begin_session([{"name": "kirocrew-core"}])
    report.fold_frame(_status(**{"kirocrew-core": "connected", "github": "disabled"}))
    assert report.has_reported("github")

    # A switch requested after that frame: the frame described the old agent.
    report.forget_reported(report.fold_mark())
    assert not report.has_reported("github")
    assert "disabled" not in report.not_ready()
    assert report.payload()["failed"] == []
