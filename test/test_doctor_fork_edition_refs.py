"""``kirocrew doctor`` names a fork of the default agent that cannot call an edition server.

A crew's copy of ``kirocrew.json`` made before an edition supplied a server is
refreshed with that server in ``mcpServers`` but never gains its ``@<server>``
ref, which only the default spec gets (``guide_platform.grant_edition_refs_once``).
Kiro Crew does not write the ref into the user's copy; the doctor row names the
fork, the missing ref and the fix that fits it. These tests pin the row and the
negatives that keep it honest.
"""

from __future__ import annotations

import inspect
import json
from pathlib import Path
from typing import Any

import pytest

import kiro_crew.config.paths as paths_mod
from kiro_crew import agent, agent_state, cli_doctor
from kiro_crew.agent_files import AGENT_FILENAME
from kiro_crew.doctor_checks import mcp
from kiro_crew.kiro_cli import SPEC_PERMISSIONS_MIN_VERSION

EXTRA = "edition-late"
EXTRA_REF = f"@{EXTRA}"
FORK = "team-copy"
CREW = "team"


@pytest.fixture()
def rebuildable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An agents dir a full ``rebuild_agent_config`` (and its fork refresh) can write into."""
    directory = tmp_path / "agents"
    directory.mkdir()
    monkeypatch.setattr(agent, "kiro_agents_dir_path", lambda: directory)
    monkeypatch.setattr(agent, "KIRO_AGENTS_DIR", directory)
    monkeypatch.setattr(paths_mod, "mate_agents_dir", lambda: tmp_path / "mates" / "agents")
    monkeypatch.setattr(
        "kiro_crew.kiro_cli.installed_kiro_cli_version", lambda: SPEC_PERMISSIONS_MIN_VERSION
    )
    bindir = tmp_path / "bin"
    bindir.mkdir()
    launcher = bindir / "kirocrew"
    launcher.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    launcher.chmod(0o755)
    monkeypatch.setattr(agent, "_KIROCREW_BIN", str(launcher))
    monkeypatch.setattr(agent, "_KIRO_MCP_JSON", tmp_path / "kiro-global-mcp.json")
    monkeypatch.setattr(agent, "_DEFAULT_KIRO_HOOKS_DIR", tmp_path / "hooks")
    monkeypatch.setattr("kiro_crew.apps.bridges._mcp_json_path", lambda: directory / AGENT_FILENAME)
    return directory


def _supply(monkeypatch: pytest.MonkeyPatch, extras: dict[str, dict[str, Any]]) -> None:
    monkeypatch.setattr(
        agent, "_extra_mcp_servers", lambda: {k: dict(v) for k, v in extras.items()}
    )


def _extra_spec() -> dict[str, Any]:
    return {"command": agent._KIROCREW_BIN, "args": ["mcp-late"]}


def _read(agents_dir: Path, name: str) -> dict[str, Any]:
    return json.loads((agents_dir / f"{name}.json").read_text(encoding="utf-8"))


def _write(agents_dir: Path, name: str, spec: dict[str, Any]) -> None:
    (agents_dir / f"{name}.json").write_text(json.dumps(spec), encoding="utf-8")


def _fork_before_edition(agents_dir: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Fork the default agent while no edition server exists, then let the edition supply one.

    The second rebuild runs the fork refresh, which seeds the server into the
    fork's ``mcpServers``; returns the fork as it then sits on disk.
    """
    from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig

    _supply(monkeypatch, {})
    agent.rebuild_agent_config()
    fork = _read(agents_dir, "kirocrew")
    fork["name"] = FORK
    _write(agents_dir, FORK, fork)
    agent_state.set_fork_info(FORK, forked_from="kirocrew", private_to=CREW)
    cfg = KiroCrewConfig.load()
    cfg.agents = {CREW: KiroCrewAgentConfig(kiro_agent=FORK)}
    cfg.save()

    _supply(monkeypatch, {EXTRA: _extra_spec()})
    agent.rebuild_agent_config()
    assert EXTRA_REF in _read(agents_dir, "kirocrew")["tools"]
    spec = _read(agents_dir, FORK)
    assert EXTRA in spec["mcpServers"]
    assert EXTRA_REF not in spec["tools"]
    return spec


def _doctor(capsys: pytest.CaptureFixture[str]) -> str:
    from kiro_crew.config.loader import KiroCrewConfig

    capsys.readouterr()
    mcp._doctor_fork_edition_refs(KiroCrewConfig.load())
    return capsys.readouterr().out


def test_a_fork_made_before_the_server_existed_is_named_with_its_fix(
    rebuildable: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fork_before_edition(rebuildable, monkeypatch)
    out = _doctor(capsys)
    assert f"agent {FORK!r} (a copy of the default agent, crew {CREW!r}) cannot call" in out
    assert repr(EXTRA_REF) in out
    assert f'"{EXTRA_REF}"' in out and "to the tools list" in out
    assert "inherit" not in out
    # Advisory only: nothing was written into the user's copy.
    assert EXTRA_REF not in _read(rebuildable, FORK)["tools"]


def test_a_fork_that_follows_the_default_agent_is_told_the_reviewed_path(
    rebuildable: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fork_before_edition(rebuildable, monkeypatch)
    saved = {FORK: {"schema_version": 1, "status": "saved"}}
    monkeypatch.setattr(agent_state, "get_capabilities", lambda name: saved.get(name))
    out = _doctor(capsys)
    assert f"agent {FORK!r} (follows the default agent, crew {CREW!r}) cannot call" in out
    assert json.dumps({"section": "tools", "id": EXTRA_REF, "action": "inherit"}) in out
    assert "/api/agents/<crew>/capabilities" in out
    assert '"revision": <revision>' in out and "preview_token" in out
    assert "to the tools list" not in out


@pytest.mark.parametrize("ref", [EXTRA_REF, f"{EXTRA_REF}/some_tool", "*"])
def test_a_fork_that_can_call_the_server_gets_no_row(
    rebuildable: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    ref: str,
) -> None:
    spec = _fork_before_edition(rebuildable, monkeypatch)
    spec["tools"].append(ref)
    _write(rebuildable, FORK, spec)
    assert _doctor(capsys) == ""


def test_a_disabled_entry_gets_no_row(
    rebuildable: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    spec = _fork_before_edition(rebuildable, monkeypatch)
    spec["mcpServers"][EXTRA]["disabled"] = True
    _write(rebuildable, FORK, spec)
    assert _doctor(capsys) == ""


def test_a_copy_its_crew_no_longer_runs_gets_no_row(
    rebuildable: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig

    _fork_before_edition(rebuildable, monkeypatch)
    cfg = KiroCrewConfig.load()
    cfg.agents = {CREW: KiroCrewAgentConfig(kiro_agent="kirocrew")}
    cfg.save()
    assert _doctor(capsys) == ""


def test_a_hand_written_agent_that_is_no_fork_gets_no_row(
    rebuildable: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _supply(monkeypatch, {EXTRA: _extra_spec()})
    agent.rebuild_agent_config()
    _write(
        rebuildable,
        "mine",
        {"name": "mine", "tools": ["@builtin"], "mcpServers": {EXTRA: _extra_spec()}},
    )
    assert _doctor(capsys) == ""


def test_a_ref_removed_from_the_default_agent_is_not_pressed_on_its_forks(
    rebuildable: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fork_before_edition(rebuildable, monkeypatch)
    default = _read(rebuildable, "kirocrew")
    default["tools"].remove(EXTRA_REF)
    _write(rebuildable, "kirocrew", default)
    assert _doctor(capsys) == ""


def test_the_public_build_with_no_edition_server_prints_nothing(
    rebuildable: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fork_before_edition(rebuildable, monkeypatch)
    _supply(monkeypatch, {})
    assert _doctor(capsys) == ""


def test_the_row_is_reached_from_the_report_itself() -> None:
    assert "mcp._doctor_fork_edition_refs(cfg)" in inspect.getsource(cli_doctor._doctor)
