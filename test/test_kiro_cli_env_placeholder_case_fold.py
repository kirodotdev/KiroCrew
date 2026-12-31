"""On Windows, a kiro-cli spec server's ``${SystemRoot}`` is not called unset.

Windows environment names are case-insensitive. ``os.environ`` there yields
upper-cased names, so the names the launch tail records for the kiro-cli child
(``AcpClient._child_env_names``, built from ``{**os.environ}``) read ``SYSTEMROOT``,
while kiro-cli, looking the name up in its own Windows environment, resolves
``${SystemRoot}`` whatever its case. Both halves of
``mcp_ref_guard.warn_unset_env_placeholders`` look a name up through the one rule
``rewriter_env._placeholder_value`` applies (exact, then folded on Windows), so the
session's MCP report and the gateway log name only a variable that is really unset.

Pure logic: the Windows rule is the module flag ``rewriter_env`` reads, switched on
here, so the test counts the same entries on every OS.
"""

from __future__ import annotations

import logging

import pytest

from kiro_crew.acp import mcp_ref_guard
from kiro_crew.acp.mcp_ref_guard import warn_unset_env_placeholders
from kiro_crew.acp.mcp_session_report import McpSessionReport
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KIRO
from kiro_crew.mcp_gateway import rewriter_env

#: Names as ``{**os.environ}`` yields them on Windows, plus an ``agent.env`` key as
#: the operator spelled it.
_WINDOWS_CHILD_ENV = frozenset({"PATH", "SYSTEMROOT", "LOCALAPPDATA", "USERPROFILE", "MyToken"})


def _spec(env: dict[str, str]) -> dict:
    return {
        "name": "notes",
        "mcpServers": {"files": {"command": "C:/tools/files-mcp.exe", "args": [], "env": env}},
        "tools": ["@files"],
    }


def _judge(spec: dict) -> tuple[list[str], McpSessionReport]:
    entries, omitted = warn_unset_env_placeholders(
        spec, [], backend=ACP_BACKEND_KIRO, agent="notes", child_env=_WINDOWS_CHILD_ENV
    )
    report = McpSessionReport()
    report.begin_session([])
    if entries:
        report.record_env_placeholder_refs(entries, omitted)
    return entries, report


@pytest.fixture
def windows_names(monkeypatch):
    monkeypatch.setattr(rewriter_env, "_ENV_NAMES_CASE_INSENSITIVE", True)


@pytest.mark.parametrize(
    "value",
    ["${SystemRoot}\\System32", "${env:LocalAppData}\\notes", "${UserProfile}", "${mytoken}"],
)
def test_a_set_name_in_another_case_is_not_reported(windows_names, caplog, value):
    with caplog.at_level(logging.WARNING, logger=mcp_ref_guard.__name__):
        entries, report = _judge(_spec({"VALUE": value}))
    assert entries == [], (
        f"{len(entries)} server(s) reported with an unset variable that kiro-cli's "
        f"Windows environment holds: {entries}; summary: {report.problem_summary()!r}"
    )
    assert "not set" not in caplog.text


def test_an_unset_name_is_still_reported_on_windows(windows_names, caplog):
    with caplog.at_level(logging.WARNING, logger=mcp_ref_guard.__name__):
        entries, _report = _judge(_spec({"A": "${SystemRoot}", "B": "${NOTES_TOKEN}"}))
    assert entries == ["files ('NOTES_TOKEN')"]
    assert "NOTES_TOKEN" in caplog.text


def test_a_reference_with_a_default_is_still_skipped(windows_names):
    entries, _report = _judge(_spec({"VALUE": "${NOTES_TOKEN:-none}"}))
    assert entries == []


def test_posix_names_stay_case_sensitive(monkeypatch):
    monkeypatch.setattr(rewriter_env, "_ENV_NAMES_CASE_INSENSITIVE", False)
    entries, _report = _judge(_spec({"VALUE": "${SystemRoot}"}))
    assert entries == ["files ('SystemRoot')"]


def test_the_kiro_cli_half_agrees_with_the_routed_half(windows_names, monkeypatch):
    """The same reference is judged the same whichever environment expands it."""
    # The routed view as Windows builds it: upper-cased names, filters applied.
    monkeypatch.setattr(
        "kiro_crew.mcp_gateway.rewriter._placeholder_source_env",
        lambda: {name.upper(): "x" for name in _WINDOWS_CHILD_ENV},
    )
    spec = _spec({"VALUE": "${SystemRoot}"})
    routed, _ = warn_unset_env_placeholders(
        spec,
        [{"name": "files", "command": "kirocrew-stub", "env": {}}],
        backend=ACP_BACKEND_KIRO,
        agent="notes",
        child_env=_WINDOWS_CHILD_ENV,
    )
    by_kiro_cli, _ = _judge(spec)
    assert routed == []
    assert by_kiro_cli == routed
