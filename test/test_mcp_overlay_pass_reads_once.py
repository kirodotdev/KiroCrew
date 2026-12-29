"""The broker's overlay pass reads each installed app once, whatever the number of agents.

The pass runs on every gateway start and asks, for every agent, which installed app
declares it. Those answers are kept for the pass and dropped with it, so an app switched
off while it runs must be read as off by the refresh that follows.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from slack_gateway_coverage_helpers import _make_orchestrator

from kiro_crew.acp import default_crew_servers
from kiro_crew.agent import kiro_agents_dir_path
from kiro_crew.agent_discovery_parts import dir_revision
from kiro_crew.apps import manager_lookup
from kiro_crew.apps.manager import apps_dir, owning_app_for_agent
from kiro_crew.mcp_gateway import backend_tmp

_SERVER = {"srv": {"command": sys.executable, "args": ["-c", "pass"]}}


def _agent(name: str) -> Path:
    path = kiro_agents_dir_path() / f"{name}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    spec = {"name": name, "tools": ["*"], "mcpServers": _SERVER}
    path.write_text(json.dumps(spec), encoding="utf-8")
    return path


def _app(name: str, *, enabled: bool = True) -> Path:
    """An installed app that ships one agent, registered the way enabling it does."""
    root = apps_dir() / name
    (root / "agents").mkdir(parents=True, exist_ok=True)
    manifest = {"name": name, "version": "1.0.0", "agents": [f"agents/{name}-agent.json"]}
    (root / "app.json").write_text(json.dumps(manifest), encoding="utf-8")
    (root / "agents" / f"{name}-agent.json").write_text(
        json.dumps({"name": f"{name}-agent"}), encoding="utf-8"
    )
    (root / "installed.json").write_text(
        json.dumps({"name": name, "version": "1.0.0", "enabled": enabled}), encoding="utf-8"
    )
    return _agent(f"{name}--{name}-agent")


@pytest.fixture
def broker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    overlay = tmp_path / "overlay"
    inputs = {
        "source_dir": kiro_agents_dir_path(),
        "overlay_dir": overlay,
        "socket_path": tmp_path / "gw.sock",
        "work_dir": tmp_path / "work",
        "stub_servers": frozenset({"srv", "kirocrew-core", "kirocrew-cron"}),
    }
    scratch = iter(tmp_path / f"probe-{i}" for i in range(9))

    def allocate() -> Path:
        path = next(scratch)
        path.mkdir()
        return path

    monkeypatch.setattr(backend_tmp, "allocate_probe_tmp", allocate)
    orch = _make_orchestrator()
    orch._cfg.mcp_gateway.enabled = True
    orch._cfg.mcp_gateway.stub_servers = sorted(inputs["stub_servers"])
    manager = MagicMock(start=AsyncMock(return_value=True), shutdown=AsyncMock())

    async def start() -> None:
        with (
            patch("kiro_crew.slack.gateway.is_gateway_supported", return_value=True),
            patch("kiro_crew.slack.gateway.rewrite_kwargs", return_value=inputs),
            patch("kiro_crew.slack.gateway.GatewayManager", return_value=manager),
        ):
            await orch._init_mcp_gateway()
        # What the process-ready event does: the refresh compares with the saved pass.
        assert await orch._save_launch_approvals(orch._mcp_unsaved_approvals)

    return SimpleNamespace(orch=orch, start=start, overlay=overlay)


@pytest.fixture
def app_reads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    reads: list[str] = []
    real = manager_lookup._declared_agents

    def counted(entry: Path) -> Any:
        reads.append(entry.name)
        return real(entry)

    monkeypatch.setattr(manager_lookup, "_declared_agents", counted)
    return reads


@pytest.mark.asyncio
async def test_the_pass_reads_each_app_once(broker, app_reads) -> None:
    for name in ("one", "two", "three"):
        _agent(name)
    for name in ("alpha", "beta"):
        _app(name)
    await broker.start()
    assert sorted(app_reads) == ["alpha", "beta"]
    assert sorted(p.name for p in broker.overlay.glob("*.json") if "--" not in p.name) == [
        "one.json",
        "three.json",
        "two.json",
    ]
    # Each agent of the user's own still got the stubs Crew adds; an app's agent none.
    added = {
        stem: "crewAddedMcpServers" in json.loads((broker.overlay / f"{stem}.json").read_text())
        for stem in ("one", "two", "three", "alpha--alpha-agent")
    }
    assert added == {"one": True, "two": True, "three": True, "alpha--alpha-agent": False}
    # The reads ended with the pass.
    assert default_crew_servers._PASS.get() is None
    assert dir_revision._REVISION_SCOPE.get() is None
    owning_app_for_agent("one")
    assert len(app_reads) == 4
    await broker.orch._stop_mcp_broker()


@pytest.mark.asyncio
async def test_an_app_switched_off_during_the_pass_is_off_for_the_refresh_after_it(
    broker, app_reads, monkeypatch
) -> None:
    from kiro_crew.mcp_gateway import rewriter

    _agent("one")
    spec = _app("demo")
    real = rewriter.crew_added_stubs
    switched: list[str] = []

    def switch_off_once_read(agent_spec: dict, kwargs: dict) -> dict:
        stubs = real(agent_spec, kwargs)
        if not switched and app_reads:
            # What disabling an app does: its record, then its registered agent specs.
            switched.append(str(agent_spec["name"]))
            _app("demo", enabled=False)
            spec.unlink()
        return stubs

    monkeypatch.setattr(rewriter, "crew_added_stubs", switch_off_once_read)
    await broker.start()
    assert switched and app_reads == ["demo"]
    owner = owning_app_for_agent("demo-agent")
    assert owner is not None and owner.enabled is False

    # The app's own spec is gone; a stale overlay of it is what the refresh repairs.
    (broker.overlay / spec.name).write_text("{}", encoding="utf-8")
    del app_reads[:]
    refreshed = await broker.orch._refresh_mcp_overlays()
    assert refreshed["applied"] is True
    assert "demo" in app_reads, "the refresh reads the app again"
    assert not (broker.overlay / spec.name).exists()
    assert (broker.overlay / "one.json").is_file()
    await broker.orch._stop_mcp_broker()
