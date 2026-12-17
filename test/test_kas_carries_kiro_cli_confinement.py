"""Crew's own engine keeps the confinement kiro-cli's sandbox gave the chats it replaces.

On macOS a host with kiro-cli installed wraps every ``"off"`` KAS session at Crew's
default tier, whatever harness pick, Bot default, sign-in, ``agent.kas_bundle`` or
kiro-cli sandbox setting is saved (the maintainer decision on the removal PR).
kiro-cli is looked up with ``stat`` only and never run; only a confirmed absence at
every candidate keeps the session's tier. Every other tier and platform keeps it too.
Both launch drivers read the plan's tier.
"""

from __future__ import annotations

import ast
import inspect
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from kiro_crew.acp import kas_bundle
from kiro_crew.acp.harness import kas as kas_harness
from kiro_crew.acp.harness.base import SpawnContext
from kiro_crew.acp.harness.kas import (
    KIRO_CLI_CONFINEMENT_CARRIED_MODE,
    KasHarness,
    kiro_cli_confinement_carried_mode,
)


@pytest.fixture
def kiro_cli(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch) -> Path:
    """A kiro-cli file at the one candidate the lookup checks. Nothing runs it."""
    binary = tmp_path / "bin" / "kiro-cli"
    binary.parent.mkdir(parents=True)
    binary.write_text("#!/bin/sh\nexit 99\n", encoding="utf-8")
    _floor_monkeypatch.setattr(kas_harness, "_kiro_cli_candidate_paths", lambda _env: [str(binary)])
    return binary


@pytest.fixture(autouse=True)
def _darwin(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _platform(_floor_monkeypatch, "darwin")


def _platform(monkeypatch: pytest.MonkeyPatch, platform: str) -> None:
    # The harness module's own ``sys`` only, so nothing else on this host changes.
    monkeypatch.setattr(kas_harness, "sys", SimpleNamespace(platform=platform))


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


def _kiro_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, content: str | None) -> None:
    """kiro-cli's own sandbox switch file; the carry never reads it."""
    path = tmp_path / "settings" / "amazon-internal.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    if content is not None:
        path.write_text(content, encoding="utf-8")
    monkeypatch.setattr("kiro_crew.sandbox._KIRO_INTERNAL_SETTINGS_PATH", str(path))


def _save(agent: dict) -> None:
    import json

    from kiro_crew.config.loader import KiroCrewConfig, config_path

    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"agent": agent}), encoding="utf-8")
    KiroCrewConfig.load()


def _launch_tier(plan_mode: str | None, session_mode: str) -> str:
    """The tier both launch drivers hand ``LaunchRequest`` (pinned below by AST)."""
    return plan_mode or session_mode


@pytest.mark.parametrize(
    "content",
    [None, '{"sandbox": false}', '{"sandbox": "false"}', "{}", '{"sandbox": true}'],
    ids=["settings-missing", "explicit-false", "string-false", "no-key", "explicit-true"],
)
def test_kiro_clis_own_sandbox_setting_decides_nothing(
    monkeypatch, tmp_path, kiro_cli, content
) -> None:
    """The owner rule is the host's: kiro-cli installed and the tier off carries,
    whatever kiro-cli's own sandbox switch says, an explicit off included."""
    _kiro_settings(monkeypatch, tmp_path, content)
    mode = kiro_cli_confinement_carried_mode("off")
    assert mode == KIRO_CLI_CONFINEMENT_CARRIED_MODE
    assert _launch_tier(mode, "off") == "auto"


@pytest.mark.parametrize(
    "agent",
    [
        {},
        {"acp_backend": "kas"},
        {"acp_backend": "kiro"},
        {"acp_backend": "claude", "member_acp_backend": "kas"},
        {"acp_backend": "kas", "member_acp_backend": "kiro"},
        {"kas_bundle": True},
        {"kas_bundle": False},
        {"acp_backend": "kiro", "kas_bundle": True},
    ],
    ids=[
        "nothing-saved",
        "main-kas",
        "main-kiro",
        "main-claude-bot-kas",
        "bot-default-kiro",
        "kas-bundle-true",
        "kas-bundle-false",
        "main-kiro-kas-bundle-true",
    ],
)
@pytest.mark.parametrize("signed_in", [True, False], ids=["crew-signed-in", "crew-signed-out"])
def test_any_off_session_on_a_mac_with_kiro_cli_carries(
    monkeypatch, tmp_path, kiro_cli, agent, signed_in
) -> None:
    """Whatever pick, Bot default, ``kas_bundle`` or Crew sign-in is saved, the host
    rule carries the tier: kiro-cli is installed."""
    monkeypatch.setattr(
        "kiro_crew.acp.kas_route._crew_holds_usable_sign_in", lambda *_a, **_k: signed_in
    )
    _save(agent)
    assert kiro_cli_confinement_carried_mode("off") == KIRO_CLI_CONFINEMENT_CARRIED_MODE


def test_a_mac_with_no_kiro_cli_keeps_the_tier(monkeypatch, tmp_path) -> None:
    """Every candidate confirmed absent: the session keeps its tier."""
    missing = [str(tmp_path / "nowhere" / "kiro-cli"), str(tmp_path / "file" / "kiro-cli")]
    (tmp_path / "file").write_text("a file where a directory would be", encoding="utf-8")
    monkeypatch.setattr(kas_harness, "_kiro_cli_candidate_paths", lambda _env: missing)
    _save({"acp_backend": "kiro"})
    assert kiro_cli_confinement_carried_mode("off") is None


@pytest.mark.parametrize("error", [PermissionError, OSError], ids=["EACCES", "EIO"])
def test_a_filesystem_error_at_a_candidate_counts_as_installed(
    monkeypatch, tmp_path, error
) -> None:
    """Only a confirmed absence is absence: any other ``stat`` failure carries."""
    candidate = str(tmp_path / "bin" / "kiro-cli")
    monkeypatch.setattr(kas_harness, "_kiro_cli_candidate_paths", lambda _env: [candidate])
    real_stat = os.stat

    def failing(path, *args, **kwargs):
        if os.fspath(path) == candidate:
            raise error(13 if error is PermissionError else 5, "lookup failed", candidate)
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(kas_harness.os, "stat", failing)
    assert kiro_cli_confinement_carried_mode("off") == KIRO_CLI_CONFINEMENT_CARRIED_MODE


def test_a_candidate_list_that_cannot_be_built_carries(monkeypatch) -> None:
    def broken(_env):
        raise RuntimeError("no home")

    monkeypatch.setattr(kas_harness, "_kiro_cli_candidate_paths", broken)
    assert kiro_cli_confinement_carried_mode("off") == KIRO_CLI_CONFINEMENT_CARRIED_MODE


def test_the_real_candidate_list_names_the_override_and_path(monkeypatch, tmp_path) -> None:
    """The lookup checks the paths kiro-cli's resolver searches, override first."""
    override = str(tmp_path / "custom" / "kiro-cli")
    # A PATH directory outside the data home (the resolver skips one under it).
    paths = kas_harness._kiro_cli_candidate_paths(
        {"KIROCREW_KIRO_BIN": override, "PATH": "/opt/kiro-cli-test-path"}
    )
    assert paths[0] == override
    name = "kiro-cli.exe" if kas_harness.sys.platform == "win32" else "kiro-cli"
    assert str(Path("/opt/kiro-cli-test-path") / name) in paths


def test_the_kiro_cli_lookup_runs_nothing(monkeypatch, tmp_path, kiro_cli) -> None:
    """kiro-cli is found by ``stat``: no process starts, no sign-in is read."""
    import subprocess

    def refused(*_a, **_k):
        raise AssertionError("kiro-cli was run")

    monkeypatch.setattr(subprocess, "run", refused)
    monkeypatch.setattr(subprocess, "Popen", refused)
    assert kiro_cli_confinement_carried_mode("off") == KIRO_CLI_CONFINEMENT_CARRIED_MODE


@pytest.mark.parametrize(
    ("mode", "platform"),
    [
        ("off", "linux"),
        ("off", "win32"),
        # Crew's own wrap is on already: the session's tier is kept, never loosened.
        ("auto", "darwin"),
        ("strict", "darwin"),
        (None, "darwin"),
    ],
)
def test_other_tiers_and_platforms_keep_their_tier(monkeypatch, kiro_cli, mode, platform) -> None:
    _platform(monkeypatch, platform)
    assert kiro_cli_confinement_carried_mode(mode) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "content",
    [None, '{"sandbox": false}', '{"sandbox": true}'],
    ids=["settings-missing", "explicit-false", "explicit-true"],
)
async def test_the_engine_plan_carries_the_tier(monkeypatch, tmp_path, kiro_cli, content):
    _kiro_settings(monkeypatch, tmp_path, content)
    ctx = SpawnContext(
        agent="kirocrew",
        work_dir=tmp_path,
        model=None,
        environ={},
        home=tmp_path,
        sandbox_mode="off",
    )
    harness = KasHarness()
    with patch.object(kas_bundle, "installed_bundle", return_value=_installed(tmp_path)):
        plan = await harness.resolve_spawn(ctx)
    assert plan.sandbox_mode == KIRO_CLI_CONFINEMENT_CARRIED_MODE
    assert _launch_tier(plan.sandbox_mode, "off") == "auto"
    # The SSH forward verdict reads the tier the engine is wrapped at.
    assert harness.spawn_sandbox_mode == "auto"


@pytest.mark.asyncio
@pytest.mark.parametrize("member_context", [True, False], ids=["bot", "main"])
async def test_every_session_on_the_host_carries_through_the_spawn(
    monkeypatch, tmp_path, kiro_cli, member_context
):
    """Main and Bot sessions (a Bot cron or ``crew=`` child included) carry alike."""
    _save({"acp_backend": "kas", "member_acp_backend": "kas", "kas_bundle": True})
    ctx = SpawnContext(
        agent="kirocrew",
        work_dir=tmp_path,
        model=None,
        environ={},
        home=tmp_path,
        sandbox_mode="off",
        member_context=member_context,
        harness_pin="kas",
    )
    harness = KasHarness()
    with patch.object(kas_bundle, "installed_bundle", return_value=_installed(tmp_path)):
        plan = await harness.resolve_spawn(ctx)
    assert plan.sandbox_mode == KIRO_CLI_CONFINEMENT_CARRIED_MODE


@pytest.mark.parametrize(
    "module",
    ["kiro_crew.acp.runtime_spawn_launch", "kiro_crew.acp.client_start"],
)
def test_both_launch_drivers_wrap_at_the_plan_tier(module) -> None:
    """Each ``LaunchRequest`` takes the plan's tier before the session's."""
    import importlib

    tree = ast.parse(inspect.getsource(importlib.import_module(module)))
    requests = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and getattr(node.func, "id", getattr(node.func, "attr", "")) == "LaunchRequest"
    ]
    assert requests, module
    for call in requests:
        mode = next(kw.value for kw in call.keywords if kw.arg == "sandbox_mode")
        assert ast.unparse(mode) == "plan.sandbox_mode or self._sandbox_mode", module
