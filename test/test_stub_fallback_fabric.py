"""The stub's direct launch with the runtime fabric on: the session token survives an
inherited loader or interpreter key, and never enters an env that holds one.

``test_mcp_gateway_stub_session_token.py`` holds main's half, which the switch off keeps.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import logging
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import platform_compat
from kiro_crew.mcp_gateway import gatewayd, stub, stub_fallback_fabric
from kiro_crew.mcp_gateway.claim import STUB_SESSION_TOKEN_ENV
from kiro_crew.testing import wait

# ``fallback_exec`` runs in the pytest process here, with ``os.execvpe`` patched.
pytestmark = pytest.mark.usefixtures("keep_interpreter_signals")

TOKEN = "fabric-fallback-token"
LOADER_PREFIXES = ("LD_", "DYLD_", "PYTHON")
INHERITED = {
    "LD_LIBRARY_PATH": "/opt/python/lib",
    "DYLD_LIBRARY_PATH": "/opt/python/dylib",
    "PYTHONHASHSEED": "0",
    "PYTHONUNBUFFERED": "1",
    "PYTHONUSERBASE": "/opt/python/userbase",
}


class _Launch:
    """One ``fallback_exec`` run: what was judged, tried and finally started."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self.monkeypatch, self.tmp_path = monkeypatch, tmp_path
        self.judged: list[dict[str, str]] = []
        self.trials: list[tuple[list[str], dict[str, str]]] = []
        self.outcome: int | None = 0
        for key in list(os.environ):
            if key.upper().startswith(LOADER_PREFIXES):
                monkeypatch.delenv(key)
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
        monkeypatch.setenv(STUB_SESSION_TOKEN_ENV, TOKEN)
        monkeypatch.setattr(gatewayd, "_spawns_own_control_plane", self._vet)
        monkeypatch.setattr(gatewayd, "_user_site_holds_our_package", lambda: False)
        monkeypatch.setattr(stub.platform_compat, "IS_WINDOWS", False)

    def _vet(self, _name: str, _command: str, _args: Any, *, env: Any = None, **_kw: Any) -> bool:
        self.judged.append(dict(env))
        return not any(v and k.upper().startswith(LOADER_PREFIXES) for k, v in env.items())

    def fake_trial(self) -> None:
        async def _run(argv: list[str], env: dict[str, str], _stop: Any) -> int | None:
            self.trials.append((list(argv), dict(env)))
            return self.outcome

        self.monkeypatch.setattr(stub_fallback_fabric, "_trial_status", _run)

    def run(
        self,
        inherited: dict[str, str],
        declared: dict[str, str] | None = None,
        *,
        server: str = "kirocrew-core",
        command: str = "/opt/kc/bin/kirocrew",
        target_args: tuple[str, ...] = ("mcp-core",),
    ) -> dict[str, str]:
        for key, value in inherited.items():
            self.monkeypatch.setenv(key, value)
        env_file = self.tmp_path / "declared-env.json"
        env_file.write_text(json.dumps(declared or {}), encoding="utf-8")
        args = stub._parse_args(
            ["--server", server, "--agent", "a", "--target-command", command]
            + ["--target-args-b64=" + base64.b64encode(json.dumps(target_args).encode()).decode()]
            + ["--work-dir", str(self.tmp_path), "--env-file", str(env_file)]
        )
        started: list[dict[str, str]] = []

        def _exec(_file: str, _argv: list[str], env: dict[str, str]) -> None:
            started.append(dict(env))
            raise SystemExit(0)

        self.monkeypatch.setattr(stub.os, "execvpe", _exec)

        async def _amain() -> int:
            stub.fallback_exec(args)
            return 1

        with pytest.raises(SystemExit):
            asyncio.run(stub_fallback_fabric.serve(_amain))
        [env] = started
        return env


@pytest.fixture
def launch(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _Launch:
    return _Launch(monkeypatch, tmp_path)


def test_an_inherited_loader_key_no_longer_costs_the_token(launch: _Launch) -> None:
    launch.fake_trial()
    env = launch.run({**INHERITED, "PYTHONIOENCODING": "latin-1", "OTHER": "x"})

    assert env[STUB_SESSION_TOKEN_ENV] == TOKEN
    assert not INHERITED.keys() & env.keys()
    assert env["PYTHONIOENCODING"] == platform_compat._UTF8_PROCESS_ENV["PYTHONIOENCODING"]
    assert env["OTHER"] == "x"
    assert launch.judged and not [
        k for judged in launch.judged for k in judged if k.startswith(LOADER_PREFIXES)
    ]
    [(argv, trial_env)] = launch.trials
    assert argv == ["/opt/kc/bin/kirocrew", "mcp-core", "--help"]
    assert {**trial_env, STUB_SESSION_TOKEN_ENV: TOKEN} == env, "the trial is that start, tokenless"
    assert TOKEN not in json.dumps(trial_env)


@pytest.mark.parametrize("key", sorted(INHERITED))
def test_a_declared_key_still_costs_the_token(launch: _Launch, key: str) -> None:
    launch.fake_trial()
    env = launch.run(INHERITED, {key: "declared"})

    assert STUB_SESSION_TOKEN_ENV not in env
    assert env == {**env, **INHERITED, key: "declared"}, "a tokenless start keeps its env"
    assert launch.trials == []


@pytest.mark.parametrize("outcome", [1, 127, -6])
def test_a_start_that_needs_the_key_keeps_it_and_loses_the_token(
    launch: _Launch, outcome: int, caplog: pytest.LogCaptureFixture
) -> None:
    launch.fake_trial()
    launch.outcome = outcome
    with caplog.at_level(logging.WARNING, logger=stub.logger.name):
        env = launch.run(INHERITED)

    assert STUB_SESSION_TOKEN_ENV not in env and TOKEN not in json.dumps(env)
    assert env == {**env, **INHERITED}
    assert "PYTHONSAFEPATH" not in env, "the env main starts it with"
    [record] = [r for r in caplog.records if "does not start without" in r.getMessage()]
    assert "LD_LIBRARY_PATH" in record.getMessage()
    assert TOKEN not in caplog.text and INHERITED["LD_LIBRARY_PATH"] not in caplog.text


def test_a_trial_that_shows_no_failed_start_keeps_the_token(launch: _Launch) -> None:
    launch.fake_trial()
    launch.outcome = None
    env = launch.run(INHERITED)
    assert env[STUB_SESSION_TOKEN_ENV] == TOKEN
    assert not INHERITED.keys() & env.keys()


@pytest.mark.parametrize("inherited", [{}, {"PYTHONUNBUFFERED": "1"}])
def test_a_launch_that_drops_nothing_a_start_needs_is_not_tried(
    launch: _Launch, inherited: dict[str, str]
) -> None:
    launch.fake_trial()
    assert launch.run(inherited)[STUB_SESSION_TOKEN_ENV] == TOKEN
    assert launch.trials == []


def test_a_third_party_server_keeps_its_env_and_gets_no_token(launch: _Launch) -> None:
    launch.fake_trial()
    env = launch.run(INHERITED, server="echo-mcp")
    assert STUB_SESSION_TOKEN_ENV not in env
    assert env == {**env, **INHERITED}
    assert launch.trials == launch.judged == []


def test_the_switch_off_keeps_mains_answer(
    launch: _Launch, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    launch.fake_trial()
    env = launch.run(INHERITED)
    assert STUB_SESSION_TOKEN_ENV not in env
    assert env == {**env, **INHERITED}
    assert launch.trials == []


@pytest.mark.skipif(os.name == "nt", reason="a POSIX shell script stands in for the server")
@pytest.mark.parametrize("needs_the_key", [True, False])
def test_the_trial_reads_a_real_start(launch: _Launch, tmp_path: Path, needs_the_key: bool) -> None:
    """A server that exits without its library path, as one with a shared libpython does."""
    server = tmp_path / "kirocrew"  # read by the host's shell: a temp folder may be noexec
    check = '[ -n "$PYTHONUSERBASE" ] || exit 127' if needs_the_key else "exit 0"
    server.write_text(f"{check}\n", encoding="utf-8")
    # A stalled host must not read as a slow start here: only the exit status may answer.
    launch.monkeypatch.setattr(stub_fallback_fabric, "_TRIAL_START_SECS", wait.default_timeout())
    env = launch.run(
        {"PYTHONUSERBASE": "/opt/python/userbase"}, command="/bin/sh", target_args=(str(server),)
    )
    assert (STUB_SESSION_TOKEN_ENV in env) is not needs_the_key
    assert ("PYTHONUSERBASE" in env) is needs_the_key


@pytest.mark.asyncio
async def test_a_trial_that_cannot_start_or_is_slow_has_no_status(monkeypatch) -> None:
    run = stub_fallback_fabric._trial_status
    assert await run(["/no/such/kirocrew", "--help"], {}, asyncio.Event()) is None
    monkeypatch.setattr(stub_fallback_fabric, "_TRIAL_START_SECS", 0.0)
    stays = [sys.executable, "-c", "import sys; sys.stdin.read(); import time; time.sleep(600)"]
    assert await run(stays, dict(os.environ), asyncio.Event()) is None


@pytest.mark.asyncio
async def test_a_stop_during_the_trial_starts_no_server(monkeypatch) -> None:
    """The trial runs with the loop free: the stop is served, the trial ended and reaped."""
    stop = asyncio.Event()
    args = argparse.Namespace(stop_event=stop)
    stays = [sys.executable, "-c", "import time; time.sleep(600)"]
    started: list[Any] = []

    async def amain() -> int:
        asyncio.get_running_loop().call_soon(stop.set)
        raise stub_fallback_fabric.TrialDue(args, stays, dict(os.environ))

    monkeypatch.setattr(stub, "fallback_exec", started.append)
    served = stub_fallback_fabric.serve(amain)
    assert await asyncio.wait_for(served, wait.default_timeout()) == 0
    assert started == []


@pytest.mark.xdist_group(name="subprocess_spawn")
def test_the_real_servers_help_loads_the_cli_and_writes_nothing(tmp_path: Path) -> None:
    """The trial's proof: ``--help`` loads the CLI, whose imports hold the servers'."""
    home = tmp_path / "crew"
    env = {**os.environ, "KIROCREW_HOME": str(home), "PYTHONPROFILEIMPORTTIME": "1"}
    env["PYTHONPATH"] = str(Path(stub.__file__).resolve().parents[2])
    done = subprocess.run(
        [sys.executable, "-m", "kiro_crew", "mcp-core", "--help"],
        env=env,
        cwd=tmp_path,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=wait.default_timeout(),
        check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    assert b"kiro_crew.cli" in done.stderr and b"yaml" in done.stderr
    assert not home.exists()
