"""The operator line names a server the MCP registry dropped as dropped, not as silent.

Under an organization's MCP registry the host lists a declared server it will not
start in its status snapshot (``accessModeFilteredServers``). The session's report
holds it as ``registry_dropped`` (``McpSessionReport.not_ready``). The webhook
result and the task-runner step notice name declared servers through
``missing_mcp_notice``; these tests read that line from a real report fed the
host's own snapshot frame.
"""

from __future__ import annotations

from kiro_crew.acp.mcp_session_report import METHOD_KAS_MCP_STATUS, McpSessionReport
from kiro_crew.acp.types import EVENT_MCP_SERVER_INIT_FAILURE, JsonRpcMessage
from kiro_crew.agent_sdk.mcp_problems import (
    declared_mcp_missing,
    missing_mcp_notice,
    session_mcp_problems,
)
from kiro_crew.task_executor import _step_mcp_problems

_DROPPED = "Declared MCP servers the organization's MCP registry dropped (they will not start): "
_SILENT = "Declared MCP servers that never reported: "


class _Provider:
    def __init__(self, report: McpSessionReport) -> None:
        self._report = report

    def mcp_session_report(self) -> McpSessionReport:
        return self._report


def _session(*declared: str, connected: tuple[str, ...] = (), dropped: tuple[str, ...] = ()):
    report = McpSessionReport()
    report.begin_session([])
    report.record_declared({"mcpServers": {name: {"command": "node"} for name in declared}})
    report.record_frame(
        JsonRpcMessage(
            method=METHOD_KAS_MCP_STATUS,
            params={
                "servers": [{"name": name, "status": "connected"} for name in connected],
                "accessModeFilteredServers": [{"name": name} for name in dropped],
            },
        ),
        owned=True,
    )
    return _Provider(report)


def test_a_registry_dropped_server_is_named_as_dropped() -> None:
    provider = _session("github", "jira", connected=("github",), dropped=("jira",))

    assert missing_mcp_notice(provider) == _DROPPED + "jira"


def test_a_dropped_and_a_silent_server_each_get_their_own_clause() -> None:
    provider = _session("github", "jira", "slow", connected=("github",), dropped=("jira",))

    assert missing_mcp_notice(provider) == f"{_SILENT}slow; {_DROPPED}jira"


def test_a_session_with_no_dropped_server_keeps_the_never_reported_line() -> None:
    provider = _session("github", "slow", "late", connected=("github",))

    assert missing_mcp_notice(provider) == _SILENT + "slow, late"


def test_a_clean_session_has_no_line() -> None:
    assert missing_mcp_notice(_session("github", connected=("github",))) == ""


def test_a_failed_server_keeps_its_problem_summary_beside_a_dropped_one() -> None:
    provider = _session("github", "jira", dropped=("jira",))
    provider.mcp_session_report().record_event(EVENT_MCP_SERVER_INIT_FAILURE, "github", "boom")

    assert "failed to start: github (boom)" in session_mcp_problems(provider)
    assert missing_mcp_notice(provider) == _DROPPED + "jira"
    # The run's outcome still counts the dropped server as one it went without.
    assert declared_mcp_missing(provider) == ("github", "jira")


def test_the_task_step_notice_names_the_dropped_server_once() -> None:
    line = _step_mcp_problems(_session("jira", dropped=("jira",)))

    assert line == _DROPPED + "jira"
