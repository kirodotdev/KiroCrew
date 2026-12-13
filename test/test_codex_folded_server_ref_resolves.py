"""A codex session's spec server whose name holds whitespace is not reported missing.

codex-acp registers each ``session/new`` element under its name with every
whitespace character replaced by ``_``, so Crew's codex mirror sends the name that
way (``providers.mirrors.codex.codex_name``): the spec's ``"my server"`` goes on
the wire as ``"my_server"`` and mounts. The unresolved-``@server``-ref detector
matches the spec's ``@my server`` against that wire under codex's spelling, so a
server that runs is not reported as "declared by the agent spec but not
configured" in the gateway log, on the session's MCP report (whose problem summary
reaches a spawned run's prompt) or in ``kirocrew doctor``'s codex row. These tests
drive the real codex projection over a spec on disk, the session-start guard and
the doctor's resolver, and count the refs each reports.
"""

from __future__ import annotations

import json
import logging

import pytest

from kiro_crew import agent as agent_mod
from kiro_crew.acp import mcp_ref_guard, session_mcp
from kiro_crew.acp.harness.codex import CodexHarness
from kiro_crew.acp.mcp_ref_guard import warn_unresolved_server_refs
from kiro_crew.acp.mcp_session_report import McpSessionReport
from kiro_crew.agent_sdk import mcp_refs
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX
from kiro_crew.agent_sdk.drivers.acp import agent_spec_mcp_refs
from kiro_crew.agent_sdk.mcp_refs import unresolved_server_refs
from kiro_crew.providers.mirrors.codex import codex_name, codex_projection

_CORE = {"command": "/opt/kirocrew", "args": ["mcp-core"]}
_CRON = {"command": "/opt/kirocrew", "args": ["mcp-cron"]}
_TOOL = {"command": "/opt/tools/notes-mcp", "args": []}

#: Names codex folds, one per whitespace shape: space, tab, no-break space, a
#: leading and a trailing space, a double space and a name of whitespace only (per
#: character, no collapse).
_FOLDED_NAMES = ["a b", "a\tb", "a\u00a0b", " lead", "trail ", "x  y", "   "]


@pytest.fixture
def agents_dir(tmp_path, monkeypatch):
    d = tmp_path / "agents"
    d.mkdir()
    monkeypatch.setattr(agent_mod, "KIRO_AGENTS_DIR", d)
    monkeypatch.setattr(agent_mod, "_KIRO_MCP_JSON", tmp_path / "settings-mcp.json")
    monkeypatch.setattr(session_mcp, "ensure_agent_materialized", lambda _a: True)
    monkeypatch.setattr(
        session_mcp,
        "managed_mcp_spec_entry",
        lambda name: {"kirocrew-core": dict(_CORE), "kirocrew-cron": dict(_CRON)}.get(name),
    )
    monkeypatch.setattr(session_mcp, "_mcp_registry_mode", lambda: False)
    return d


def _write_spec(agents_dir, server_name: str) -> None:
    (agents_dir / "kirocrew.json").write_text(
        json.dumps(
            {
                "name": "kirocrew",
                "mcpServers": {"kirocrew-core": dict(_CORE), server_name: dict(_TOOL)},
                "tools": ["@kirocrew-core", "@kirocrew-cron", f"@{server_name}"],
            }
        ),
        encoding="utf-8",
    )


def _codex_session(tmp_path, caplog):
    """The array Crew sends a codex session, and the report its guard left."""
    projected = codex_projection("kirocrew", work_dir=tmp_path).params["mcpServers"]
    wire = CodexHarness().session_mcp_servers(
        list(projected), agent_capabilities={"mcpCapabilities": {"stdio": True}}
    )
    report = McpSessionReport()
    report.begin_session(wire)
    with caplog.at_level(logging.WARNING, logger=mcp_ref_guard.__name__):
        report.record_unresolved_refs(
            warn_unresolved_server_refs(
                session_mcp.agent_spec_snapshot("kirocrew", work_dir=tmp_path),
                wire,
                backend=ACP_BACKEND_CODEX,
                agent="kirocrew",
                gateway_enabled=False,
            )
        )
    return wire, report


@pytest.mark.parametrize("server_name", ["my notes", "team\tnotes"])
def test_a_folded_server_that_mounts_is_not_reported_on_the_session(
    tmp_path, agents_dir, caplog, server_name
):
    _write_spec(agents_dir, server_name)
    wire, report = _codex_session(tmp_path, caplog)
    names = [e["name"] for e in wire]
    # The server IS on the wire, under codex's spelling.
    assert codex_name(server_name) in names, names
    reported = list(report.unresolved_refs)
    assert reported == [], (
        f"{len(reported)} ref(s) reported unresolved for a server the session mounts "
        f"as {codex_name(server_name)!r}: {reported}; summary: {report.problem_summary()!r}"
    )
    assert "name no MCP server" not in caplog.text


def test_doctor_codex_row_does_not_report_the_mounted_server(tmp_path, agents_dir):
    _write_spec(agents_dir, "my notes")
    found, rows = agent_spec_mcp_refs("kirocrew", backends=[ACP_BACKEND_CODEX])
    assert found
    [(backend, unresolved, _has_mirror)] = rows
    assert backend == ACP_BACKEND_CODEX
    assert unresolved == [], f"doctor's codex row lists {unresolved} for a mounted server"


def test_doctor_claude_row_is_unchanged_for_the_same_spec(tmp_path, agents_dir):
    """claude is sent the name as written, so its row was already empty."""
    _write_spec(agents_dir, "my notes")
    found, rows = agent_spec_mcp_refs("kirocrew", backends=[ACP_BACKEND_CLAUDE])
    assert found
    [(backend, unresolved, _has_mirror)] = rows
    assert backend == ACP_BACKEND_CLAUDE
    assert unresolved == []


def test_a_ref_naming_nothing_is_still_reported_in_the_spec_spelling(tmp_path, agents_dir):
    """The fold only matches; a server nothing defines is still named as written.

    The control-plane refs are absent from this wire, so they stay reported too.
    """
    _write_spec(agents_dir, "my notes")
    spec = session_mcp.agent_spec_snapshot("kirocrew", work_dir=tmp_path)
    spec["tools"].append("@gone server")
    assert unresolved_server_refs(spec, [{"name": "my_notes"}], backend=ACP_BACKEND_CODEX) == [
        "@gone server",
        "@kirocrew-core",
        "@kirocrew-cron",
    ]


def test_the_control_plane_refs_are_still_reported_against_an_empty_wire():
    spec = {"mcpServers": {}, "tools": ["@kirocrew-core", "@kirocrew-cron"]}
    assert unresolved_server_refs(spec, [], backend=ACP_BACKEND_CODEX) == [
        "@kirocrew-core",
        "@kirocrew-cron",
    ]


def test_other_backends_still_match_the_name_as_sent():
    """Only codex folds: claude registers the name it is sent."""
    spec = {"mcpServers": {"my notes": {}}, "tools": ["@my notes"]}
    assert unresolved_server_refs(spec, [{"name": "my_notes"}], backend=ACP_BACKEND_CLAUDE) == [
        "@my notes"
    ]


@pytest.mark.parametrize("name", [*_FOLDED_NAMES, "plain"])
def test_the_detector_folds_exactly_as_the_codex_mirror_does(name):
    spec = {"mcpServers": {}, "tools": [f"@{name}"]}
    assert (
        unresolved_server_refs(spec, [{"name": codex_name(name)}], backend=ACP_BACKEND_CODEX) == []
    )


@pytest.mark.parametrize("name", [*_FOLDED_NAMES, "plain"])
def test_the_inlined_rule_equals_the_codex_mirror(name):
    """mcp_refs spells codex's rule itself; it must stay equal to ``codex_name``."""
    assert mcp_refs._WIRE_SPELLING[ACP_BACKEND_CODEX](name) == codex_name(name)
