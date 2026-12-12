"""Identical same-name specs give an array session what one copy gives.

A package installer can write two byte-identical specs for one agent: a locally
published package ships ``{package}-{name}.json`` and ``local-{package}-{name}.json``,
and an installer that flattens dependencies writes twins. Every reader treats them
as one spec (``declared_spec_claim``), and the start check lets the session start
(``refuse_contested_agent_spec``: "identical copies" start as before). The array a
claude or codex session takes its MCP servers from, and the deny rules the claude
seed writes, must then be the ones a single copy gives. Differing copies with no
pin, and a broken pin, still give no spec: the control plane alone.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
from acp_session_mcp_helpers import _installed_claude_adapter_version  # noqa: F401
from acp_session_mcp_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_session_mcp_helpers import agents_dir_fixture  # noqa: F401
from acp_session_mcp_helpers import isolated_seed_provenance  # noqa: F401

from kiro_crew import agent_spec_pins
from kiro_crew.acp import session_mcp
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.types import ACP_BACKEND_CLAUDE
from kiro_crew.agent_discovery import AmbiguousAgentSpecError, declared_spec_claim
from kiro_crew.agent_files import MATE_WORKER_AGENT_FILENAME
from kiro_crew.providers.mirrors.codex import codex_projection

_CONTROL_PLANE = ["kirocrew-core", "kirocrew-cron"]
_SPEC = {
    "name": "helper",
    "prompt": "p",
    "tools": ["*"],
    "mcpServers": {"probe": {"command": "probe-mcp", "args": []}},
}
_TWINS = ("acme-helper.json", "local-acme-helper.json", "zeta-helper.json")


def _write(agents_dir: Path, file_names: tuple[str, ...], spec: dict) -> None:
    for file_name in file_names:
        (agents_dir / file_name).write_text(json.dumps(spec), encoding="utf-8")


def _array_names() -> list[str]:
    return sorted(entry["name"] for entry in session_mcp.session_mcp_servers("helper"))


@pytest.fixture(name="no_pins")
def _no_pins(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agent_spec_pins, "spec_pins", lambda: {})


@pytest.mark.parametrize("count", [1, 2, 3], ids=["one-copy", "two-identical", "three-identical"])
def test_identical_copies_mount_the_specs_own_servers(
    agents_dir: Path, no_pins: None, count: int
) -> None:
    _write(agents_dir, _TWINS[:count], _SPEC)

    # The resolver every other reader and the start check ask: one spec, no refusal.
    claim = declared_spec_claim(agents_dir, "helper", operation="test", source="unknown")
    assert claim is not None and not claim.divergent and len(claim.claimants) == count
    assert session_mcp.refuse_contested_agent_spec("helper") is None

    assert _array_names() == [*_CONTROL_PLANE, "probe"]


def test_identical_copies_with_no_tools_field_mount_what_one_copy_mounts(
    agents_dir: Path, no_pins: None
) -> None:
    spec = {key: value for key, value in _SPEC.items() if key != "tools"}
    _write(agents_dir, _TWINS[:1], spec)
    one_copy = _array_names()

    _write(agents_dir, _TWINS[1:2], spec)

    assert _array_names() == one_copy


def _whole_answer() -> dict:
    """The array and the deny rules the claude and codex sessions of ``helper`` take."""
    codex = codex_projection("helper")
    return {
        "array": session_mcp.session_mcp_servers("helper"),
        "claude_deny": session_mcp.session_mcp_deny_rules("helper"),
        "codex_array": codex.params["mcpServers"],
        "codex_denied": sorted(codex.denied_tools),
    }


def test_identical_copies_give_the_whole_answer_one_copy_gives(
    agents_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_pins: None
) -> None:
    """Compared whole: the array, claude's deny rules, codex's array and denied tools."""
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home-unset"))
    spec = json.loads(json.dumps(_SPEC))
    spec["mcpServers"]["probe"]["disabledTools"] = ["wipe"]
    spec["mcpServers"]["second"] = {"command": "second-mcp", "args": ["--flag"]}
    _write(agents_dir, _TWINS[:1], spec)
    one_copy = _whole_answer()
    assert one_copy["claude_deny"] and one_copy["codex_denied"], "the switched-off tool is denied"
    assert {"probe", "second"} <= {entry["name"] for entry in one_copy["array"]}

    _write(agents_dir, _TWINS[1:3], spec)

    assert _whole_answer() == one_copy


def test_a_claude_session_of_identical_copies_gets_the_specs_server(
    agents_dir: Path, tmp_path: Path, no_pins: None
) -> None:
    _write(agents_dir, _TWINS[:2], _SPEC)
    work_dir = tmp_path / "work"
    work_dir.mkdir()

    client = AcpClient(work_dir=work_dir, agent="helper", acp_backend=ACP_BACKEND_CLAUDE)
    client._write_claude_local_settings()

    assert "probe" in {entry["name"] for entry in client._session_mcp_servers()}


def test_differing_copies_with_no_pin_still_get_the_control_plane_only(
    agents_dir: Path, no_pins: None, caplog: pytest.LogCaptureFixture
) -> None:
    _write(agents_dir, _TWINS[:1], _SPEC)
    _write(agents_dir, _TWINS[1:2], {**_SPEC, "prompt": "other"})

    with pytest.raises(AmbiguousAgentSpecError) as refused:
        session_mcp.refuse_contested_agent_spec("helper")
    assert "with differing content" in str(refused.value)
    with caplog.at_level(logging.WARNING, logger=session_mcp.__name__):
        assert session_mcp._user_agent_spec("helper") is None
        assert _array_names() == _CONTROL_PLANE
        assert session_mcp.session_mcp_deny_rules("helper") == []
    warned = [r for r in caplog.records if r.name == session_mcp.__name__]
    assert any("ambiguous agent spec" in r.getMessage() for r in warned)


def test_identical_copies_of_a_crew_service_name_keep_their_own_folder(
    agents_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_pins: None
) -> None:
    """The mate worker's folder is not the user level: twins there get no other file."""
    mates_dir = tmp_path / "mates" / "agents"
    mates_dir.mkdir(parents=True)
    monkeypatch.setattr("kiro_crew.config.paths.mate_agents_dir", lambda: mates_dir)
    worker = MATE_WORKER_AGENT_FILENAME.removesuffix(".json")
    spec = {**_SPEC, "name": worker}
    _write(mates_dir, (MATE_WORKER_AGENT_FILENAME, f"copy-{MATE_WORKER_AGENT_FILENAME}"), spec)
    # A user-level file declaring the name, which no read of the mates folder takes.
    other = {**spec, "mcpServers": {"elsewhere": {"command": "other-mcp", "args": []}}}
    _write(agents_dir, (MATE_WORKER_AGENT_FILENAME,), other)

    names = {entry["name"] for entry in session_mcp.session_mcp_servers(worker)}

    assert "elsewhere" not in names and "probe" not in names


def test_a_broken_pin_on_identical_copies_still_gets_the_control_plane_only(
    agents_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(agent_spec_pins, "spec_pins", lambda: {"helper": "gone-helper.json"})
    _write(agents_dir, _TWINS[:2], _SPEC)

    assert _array_names() == _CONTROL_PLANE


def test_a_pin_on_one_identical_copy_mounts_the_specs_server(
    agents_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(agent_spec_pins, "spec_pins", lambda: {"helper": _TWINS[1]})
    _write(agents_dir, _TWINS[:2], _SPEC)

    assert _array_names() == [*_CONTROL_PLANE, "probe"]
