"""``holder_launch.pin_now`` over a real overlay rewrite: a server the gateway serves is
pinned, and one the rewrite leaves to the chat's own engine is told apart from a launch
that cannot be read now."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import kiro_crew.agent as agent_mod
from kiro_crew.mcp_gateway import hashing, session_servers
from kiro_crew.mcp_gateway.holder_launch import _declared_env, pin_now
from kiro_crew.mcp_gateway.resource_holder import HolderSpec
from kiro_crew.mcp_gateway.rewriter import rewrite_agents
from kiro_crew.mcp_gateway.stub import read_stub_flags
from kiro_crew.mcp_gateway.stub_register import build_register_payload

SERVER = "eventsfake"


@pytest.fixture
def agents(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr("kiro_crew.apps.manager.owning_app_for_agent", lambda agent: None)
    folder = agent_mod.kiro_agents_dir_path()
    assert folder.is_relative_to(tmp_path_factory.getbasetemp()), folder
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _save(agents: Path, tmp_path: Path, env: dict[str, str]) -> None:
    """A server in the global MCP file, as the owner sets one up; the gateway rewrites."""
    spec = {"name": "mine", "tools": ["*"], "mcpServers": {}}
    (agents / "mine.json").write_text(json.dumps(spec), encoding="utf-8")
    settings = agents.parent / "settings"
    settings.mkdir(parents=True, exist_ok=True)
    server = {"command": sys.executable, "args": ["-c", "pass"], "env": env}
    (settings / "mcp.json").write_text(json.dumps({"mcpServers": {SERVER: server}}), "utf-8")
    rewrite_agents(
        source_dir=agents,
        overlay_dir=tmp_path / "overlay",
        socket_path=tmp_path / "gw.sock",
        work_dir=tmp_path,
        stub_servers=frozenset({SERVER}),
    )


def _registered(tmp_path: Path) -> HolderSpec:
    stubs = session_servers.pooled_session_servers(
        tmp_path / "overlay", "mine", crew_added=(SERVER,)
    )
    (stub,) = [s for s in stubs if s["name"] == SERVER]
    flags = read_stub_flags(stub["args"])
    assert flags is not None
    return HolderSpec("dashboard:s", "C", SERVER, build_register_payload(flags), {})


def test_a_server_the_gateway_runs_is_pinned(agents: Path, tmp_path: Path) -> None:
    _save(agents, tmp_path, {"MODE": "1"})
    pin = pin_now(_registered(tmp_path), tmp_path / "overlay")
    assert pin is not None and {"command", "env"} <= set(pin) and "unserved" not in pin


def test_a_secret_added_after_approval_takes_it_out_of_the_gateway(
    agents: Path, tmp_path: Path
) -> None:
    _save(agents, tmp_path, {"MODE": "1"})
    held = _registered(tmp_path)
    _save(agents, tmp_path, {"MODE": "1", "OAUTH_CLIENT_SECRET": "made-up-value"})
    assert pin_now(held, tmp_path / "overlay") == {"unserved": "1"}


def test_an_overlay_that_cannot_be_read_is_no_answer(agents: Path, tmp_path: Path) -> None:
    _save(agents, tmp_path, {"MODE": "1"})
    held = _registered(tmp_path)
    assert pin_now(held, tmp_path / "missing-overlay") is None


def _env_digest(pairs: dict[str, str]) -> tuple[str, bool]:
    flags = SimpleNamespace(env_file="", later_env_file="", env_json=json.dumps(pairs), env="")
    return _declared_env(flags)


def test_a_changed_secret_or_other_value_changes_the_env_digest() -> None:
    base, secret = _env_digest({"MODE": "1", "OAUTH_CLIENT_SECRET": "a"})
    assert secret is True
    assert _env_digest({"MODE": "1", "OAUTH_CLIENT_SECRET": "b"})[0] != base
    assert _env_digest({"MODE": "2", "OAUTH_CLIENT_SECRET": "a"})[0] != base
    assert _env_digest({"MODE": "1"}) != (base, True)


def test_moving_the_install_site_packages_alone_keeps_the_env_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    digests = []
    for version in ("0.8.0.2", "0.8.0.3"):
        site = tmp_path / version / "lib" / "site-packages"
        monkeypatch.setattr(hashing, "_package_dir", lambda site=site: str(site / "kiro_crew"))
        digests.append(_env_digest({"MODE": "1", "PYTHONPATH": str(site)})[0])
    assert digests[0] == digests[1]
    # The same move under another key is the operator's own content: it still changes.
    moved = [_env_digest({"EXTRA": str(tmp_path / v)})[0] for v in ("a", "b")]
    assert moved[0] != moved[1]
