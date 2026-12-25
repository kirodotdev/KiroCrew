"""``agent.sandbox: "off"`` stays off on Crew's own engine, kiro-cli installed or not.

A macOS host with kiro-cli installed runs an ``"off"`` KAS session with no OS
sandbox, the tier the owner chose (the ``a-macos-sandbox-off-stays-off-on-kas``
entry in ``docs/decisions/``). Every other tier is the session's own too: the plan
never names a tier of its own.
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from kiro_crew.acp import kas_bundle
from kiro_crew.acp.harness.base import SpawnContext
from kiro_crew.acp.harness.kas import KasHarness


def _installed(tmp_path: Path) -> kas_bundle.InstalledKasBundle:
    home = tmp_path / "engine"
    (home / "bin").mkdir(parents=True)
    node = home / "bin" / "node"
    node.write_text("#!/bin/sh\n", encoding="utf-8")
    server = home / "acp-server.js"
    server.write_text("// engine\n", encoding="utf-8")
    return kas_bundle.InstalledKasBundle(
        version="0.0.0-test",
        node_version="22.0.0",
        root=home,
        node_bin=node,
        acp_server=server,
        bundled=False,
    )


@pytest.fixture
def kiro_cli_on_a_mac(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """A macOS host with a kiro-cli file at every place a lookup checks. Nothing runs it."""
    binary = tmp_path / "bin" / "kiro-cli"
    binary.parent.mkdir(parents=True)
    binary.write_text("#!/bin/sh\nexit 99\n", encoding="utf-8")
    local = tmp_path / "home" / ".local" / "bin" / "kiro-cli"
    local.parent.mkdir(parents=True)
    local.write_text("#!/bin/sh\nexit 99\n", encoding="utf-8")
    environ = {"KIROCREW_KIRO_BIN": str(binary), "PATH": str(binary.parent)}
    for name, value in environ.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(Path, "home", classmethod(lambda _cls: tmp_path / "home"))
    monkeypatch.setattr(sys, "platform", "darwin")
    return environ


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["off", "auto", "strict"])
async def test_the_engine_runs_at_the_sessions_own_tier(tmp_path, kiro_cli_on_a_mac, mode) -> None:
    ctx = SpawnContext(
        agent="kirocrew",
        work_dir=tmp_path,
        model=None,
        environ=dict(kiro_cli_on_a_mac),
        home=tmp_path,
        sandbox_mode=mode,
    )
    harness = KasHarness()
    with patch.object(kas_bundle, "installed_bundle", return_value=_installed(tmp_path)):
        plan = await harness.resolve_spawn(ctx)
    # ``None`` is the session's own tier: both launch drivers fall back to it.
    assert plan.sandbox_mode is None
    # The SSH forward verdict reads the tier the engine really runs at.
    assert harness.spawn_sandbox_mode == mode
