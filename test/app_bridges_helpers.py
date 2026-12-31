"""Fixtures and helpers shared by the ``test_app_bridges*.py`` modules.

``app_env`` is defined as ``app_env_fixture`` under ``@pytest.fixture(name="app_env")`` so a
test module can import it without each test's ``app_env`` parameter shadowing the import.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from kiro_crew.apps.manager import APP_MANIFEST_FILENAME


def _make_app_source(tmp_path, name="test-app", **extras):
    """Create a minimal app source with agents and skills."""
    src = tmp_path / "source" / name
    src.mkdir(parents=True)
    manifest = {
        "name": name,
        "version": "1.0.0",
        "displayName": "Test App",
        "description": "A test app",
        "author": "tester",
        "agents": ["agents/my-agent.json"],
        "skills": ["skills/my-skill"],
        "crons": [{"name": "refresh", "every": 3600, "agent": "my-agent", "message": "go"}],
        "permissions": {"cron": True},
        **extras,
    }
    (src / APP_MANIFEST_FILENAME).write_text(json.dumps(manifest, indent=2))
    (src / "agents").mkdir()
    (src / "agents" / "my-agent.json").write_text(json.dumps({"name": "my-agent", "model": "auto"}))
    (src / "skills" / "my-skill").mkdir(parents=True)
    (src / "skills" / "my-skill" / "SKILL.md").write_text("# My Skill\nDoes things.")
    return src


@pytest.fixture(name="app_env")
def app_env_fixture(tmp_path, monkeypatch):
    """Set up isolated KIROCREW_HOME and KIRO agents dir."""
    home = tmp_path / "kirocrew-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))

    kiro_agents = tmp_path / "kiro-agents"
    kiro_agents.mkdir()
    # Patch the KIRO_AGENTS_DIR in bridges module
    import kiro_crew.apps.bridges as bridges_mod
    import kiro_crew.apps.execution as execution_mod

    monkeypatch.setattr(bridges_mod, "KIRO_AGENTS_DIR", kiro_agents)
    monkeypatch.setattr(
        execution_mod,
        "third_party_execution_allowed",
        lambda: True,
    )

    # Patch _mcp_json_path to avoid file descriptor errors in tests
    mcp_path = tmp_path / "mcp.json"
    monkeypatch.setattr(bridges_mod, "_mcp_json_path", lambda: mcp_path)

    return {"home": home, "kiro_agents": kiro_agents}


@pytest.fixture(autouse=True)
def _stub_venv_probe(_floor_monkeypatch):
    """Replace the interpreter usability probe with its runnability check.

    The real probe runs under the OS sandbox, so on hosts without one (Windows CI) the
    venv is never preferred and these plumbing tests would flip per platform.
    """
    from kiro_crew.apps import interpreter as _interp

    _floor_monkeypatch.setattr(
        _interp,
        "_venv_is_usable",
        lambda root: _interp._runnable(_interp.venv_python_path(root)),
    )


def app_mcp_env(name: str) -> dict[str, str]:
    """The two variables registration sets on a stdio MCP server of app *name*."""
    from kiro_crew.apps.manager import app_data_dir

    return {"KIROCREW_APP_NAME": name, "KIROCREW_APP_DATA_DIR": str(app_data_dir(name))}


def app_server(name: str, command: str) -> dict[str, Any]:
    """A stdio entry of app *name* that declares only *command*, as registration writes it."""
    return {"command": command, "env": app_mcp_env(name)}
