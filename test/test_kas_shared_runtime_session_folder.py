"""Which folder a KAS session on a shared runtime projects its sub-agent targets and skills from.

A template sub-agent opened in folder X on its parent's process, started in folder P
(``agent.session_sharing``, on by default). With the runtime fabric preview on, the
session's own folder X; off, the runtime's folder P, as on main.
Hooks fire from X both ways (``kas_hook_checkout``), which this file does not touch.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import kiro_crew.agent as agent_mod
import kiro_crew.config.paths as paths_mod


def _folder(root: Path, tag: str) -> Path:
    (root / ".kiro" / "agents").mkdir(parents=True)
    (root / ".kiro" / "agents" / f"helper{tag}.json").write_text(
        json.dumps({"name": f"helper{tag}", "prompt": f"helper-prompt-{tag}"}), encoding="utf-8"
    )
    skill = root / ".kiro" / "skills" / f"skill{tag}"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        f"---\nname: skill{tag}\ndescription: skill from {tag}\n---\nbody {tag}\n", encoding="utf-8"
    )
    return root


@pytest.fixture
def folders(monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("KIRO_HOME", raising=False)
    user = tmp_path / "user-agents"
    user.mkdir()
    mates = tmp_path / "mate-agents"
    mates.mkdir()
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: user)
    monkeypatch.setattr(paths_mod, "mate_agents_dir", lambda: mates)
    monkeypatch.setattr(agent_mod, "ensure_agent_materialized", lambda _a: None)
    (user / "proj.json").write_text(
        json.dumps(
            {
                "name": "proj",
                "prompt": "prompt-from-user",
                "tools": ["*"],
                "toolsSettings": {"subagent": {"availableAgents": ["*"]}},
                "resources": ["skill://.kiro/skills/*/SKILL.md"],
            }
        ),
        encoding="utf-8",
    )
    return _folder(tmp_path / "P", "P"), _folder(tmp_path / "X", "X")


def _batch_text(runtime_dir: Path, session_dir: Path) -> tuple[list[str], str]:
    from kiro_crew.acp.harness.kas import KasHarness
    from kiro_crew.acp.runtime_session_setup import _kas_custom_agents

    runtime = SimpleNamespace(
        _work_dir=runtime_dir,
        _harness=KasHarness(),
        _mcp_gateway_overlay=None,
        _agent_capabilities={},
        _governance_scope=None,
        _ssh_auth_sock_forwarded=False,
        _refuse_if_loader_unreachable=lambda *a, **k: None,
    )
    extras = asyncio.run(
        _kas_custom_agents(
            runtime, "proj", session_key="dashboard:sub-1", session_cwd=str(session_dir)
        )
    )
    ids = sorted(a.get("id") for a in extras.custom_agents if isinstance(a, dict))
    return ids, json.dumps(extras.custom_agents, sort_keys=True, default=str)


@pytest.mark.parametrize("fabric", [False, True], ids=["fabric-off", "fabric-on"])
def test_a_shared_runtime_session_projects_targets_and_skills(
    folders, monkeypatch, request, fabric
):
    from kiro_crew.edition_locks import RUNTIME_FABRIC_ENV

    if fabric:
        request.getfixturevalue("runtime_fabric_on")
    else:
        monkeypatch.setenv(RUNTIME_FABRIC_ENV, "0")
    runtime_dir, session_dir = folders
    ids, text = _batch_text(runtime_dir, session_dir)
    read, other = ("X", "P") if fabric else ("P", "X")
    assert ids == sorted([f"helper{read}", "proj"])
    assert f"skill{read}" in text and f"skill{other}" not in text


def test_with_the_fabric_off_the_provider_reports_the_runtimes_folder(monkeypatch):
    """Off, ``_work_dir`` is the runtime's folder and ``cwd`` the bound one, as on main;
    a new conversation and a run-directory reclaim then act on the runtime's folder."""
    from test_acp_session_provider import _make_handle, _make_runtime

    from kiro_crew.acp.session_provider import AcpSessionProvider
    from kiro_crew.edition_locks import RUNTIME_FABRIC_ENV

    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "0")
    handle = _make_handle()
    handle._bound_cwd = str(Path("/home/user/project-b"))
    runtime = _make_runtime()
    runtime._work_dir = Path("/home/user/workspace")
    provider = AcpSessionProvider(handle, runtime)
    assert provider._work_dir == Path("/home/user/workspace")
    assert provider.cwd == handle._bound_cwd
