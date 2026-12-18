"""A gateway started from a Codex agent's shell gives each Codex runtime its OWN SQLite home.

Every Codex runtime points ``CODEX_SQLITE_HOME`` at a private allocation under the
managed scratch root, and its agent shell inherits that value. A gateway started or
restarted from that shell carries it in its own environment. At gateway start
``agent_scratch.drop_own_inherited_scratch_env`` drops every inherited export that names
a tree under the managed root, ``CODEX_SQLITE_HOME`` included; otherwise the Codex
harness reads the inherited value as the operator's choice and every Codex runtime the
new gateway spawns is handed the dead runtime's directory: no allocation of its own, no
seed, and a path that is not among its private sandbox windows.
"""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import test_subagent_shared_scratch as shared_scratch_tests

from kiro_crew import agent_scratch
from kiro_crew.acp import client as client_mod
from kiro_crew.acp import runtime as runtime_mod
from kiro_crew.acp.codex_sqlite import SQLITE_HOME_ENV
from kiro_crew.acp.harness import codex as codex_mod
from kiro_crew.acp.types import ACP_BACKEND_CODEX


@pytest.fixture
def data_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "datahome"
    home.mkdir()
    monkeypatch.setattr(agent_scratch, "config_dir", lambda: home)
    return home


@pytest.fixture
def codex_spawn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The codex spawn up to process creation: the plan, env and sandbox wrap run for real."""
    monkeypatch.setattr(
        client_mod, "_resolve_codex_acp_bin", lambda: (["/n/node", "/p/index.js"], "/s")
    )
    monkeypatch.setattr(codex_mod, "resolve_spawn_masks", AsyncMock(return_value=((), ())))
    monkeypatch.setattr(codex_mod, "_sandbox_wrapper_generations", lambda mode: 0)
    seeded: list[Path] = []
    monkeypatch.setattr(codex_mod, "seed_private_state", lambda env, path: seeded.append(path))
    # A module import, not the class: a class name bound here would be collected again.
    wrapped, stop = shared_scratch_tests.TestSpawnersMountTheTreeWindow._install_capture(
        monkeypatch, runtime_mod, tmp_path, "create_subprocess_limited"
    )

    async def _spawn(**runtime_kwargs) -> tuple[str | None, tuple[str, ...]]:
        runtime = runtime_mod.AcpRuntime(
            work_dir=tmp_path / "workspace", acp_backend=ACP_BACKEND_CODEX, **runtime_kwargs
        )
        with pytest.raises(stop):
            await runtime.spawn()
        env = wrapped["spawn_kwargs"]["env"]  # type: ignore[index]
        windows = wrapped["kwargs"]["extra_private_dirs"]  # type: ignore[index]
        return env.get(SQLITE_HOME_ENV), tuple(windows)

    return _spawn, seeded


def _inherit_previous_runtime_home(monkeypatch: pytest.MonkeyPatch) -> Path:
    """The previous gateway's Codex runtime's private SQLite home, as its shell exports it."""
    inherited = agent_scratch.allocate_scratch("private-state")
    monkeypatch.setenv(SQLITE_HOME_ENV, str(inherited))
    return inherited


@pytest.mark.asyncio
async def test_a_runtime_after_a_restart_from_a_codex_shell_gets_its_own_sqlite_home(
    data_home: Path, codex_spawn, monkeypatch: pytest.MonkeyPatch
) -> None:
    spawn, seeded = codex_spawn
    inherited = _inherit_previous_runtime_home(monkeypatch)
    # A drop clears ``tempfile``'s cached default; restored after the test.
    monkeypatch.setattr(agent_scratch.tempfile, "tempdir", agent_scratch.tempfile.tempdir)

    agent_scratch.drop_own_inherited_scratch_env()  # gateway start

    child_home, windows = await spawn()
    assert child_home != str(inherited), (
        f"new Codex runtime handed the previous runtime's private dir; "
        f"among its windows: {str(inherited) in windows}"
    )
    # Its own directory, mounted for it and seeded, as on a clean start.
    assert child_home is not None and Path(child_home).parent == data_home / "scratch"
    assert child_home in windows
    assert seeded == [Path(child_home)]
    assert os.environ.get(SQLITE_HOME_ENV) is None


@pytest.mark.asyncio
async def test_a_driver_extra_env_sqlite_home_still_reaches_the_child(
    data_home: Path, codex_spawn, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cron or workflow ``extra_env`` value is applied after the drop, as set."""
    spawn, _seeded = codex_spawn
    _inherit_previous_runtime_home(monkeypatch)
    chosen = str(tmp_path / "driver-sqlite")

    child_home, _windows = await spawn(extra_env={SQLITE_HOME_ENV: chosen})
    assert child_home == chosen


def test_the_launch_tail_drops_an_under_root_sqlite_home(data_home: Path) -> None:
    """The launch tail's drop on ``{**os.environ}``, beside the five temp keys."""
    under = str(data_home / "scratch" / "2f04d358")
    env = {SQLITE_HOME_ENV: under, "TMPDIR": under, "PATH": "/usr/bin"}
    assert agent_scratch.drop_inherited_scratch_env(env) == ("TMPDIR", SQLITE_HOME_ENV)
    assert env == {"PATH": "/usr/bin"}


def test_an_operator_sqlite_home_outside_the_root_is_kept(data_home: Path, tmp_path: Path) -> None:
    """An operator's own location (a service drop-in) is a choice and reaches every child."""
    operator = str(tmp_path / "codex-sqlite")
    env = {SQLITE_HOME_ENV: operator}
    assert agent_scratch.drop_inherited_scratch_env(env) == ()
    assert env == {SQLITE_HOME_ENV: operator}


def test_the_scratch_env_key_set_is_unchanged() -> None:
    """The sweep's live-user read and the cron guard keep their own five keys."""
    assert SQLITE_HOME_ENV not in agent_scratch.SCRATCH_ENV_KEYS
