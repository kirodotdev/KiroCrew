"""A real child reads the switch its gateway froze, on each way it is started.

The gateway freezes the Runtime Fabric switch into its own environment at start
(``edition_locks.freeze_runtime_fabric``); a child reads it from what it was started
with. Three ways start a Kiro Crew server, each tested as a real process serving
``tools/list``, where the switch shows: ``spawn_run`` names ``mcp_servers`` only on.

* the slim entry: the bare ``python -m kiro_crew mcp-core`` the gateway launches,
  with the gateway's environment;
* the full CLI: ``kiro_crew.cli.main`` dispatching the same server, as for any argv
  the slim entry declines;
* a mirror's launcher that clears the environment: the server starts with only the
  instance env (``providers.mirrors.identity.control_plane_instance_env``).

Off, each child reads off and lists main's schema.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from kiro_crew import edition_locks
from kiro_crew.config.schema import KiroCrewConfig

pytestmark = [
    pytest.mark.timeout(240),
    # Each case starts a whole server: one at a time, on one worker.
    pytest.mark.xdist_group(name="subprocess_spawn"),
]

#: ``-B``: a child started without the suite's environment writes no bytecode here.
_SLIM = [sys.executable, "-B", "-X", "utf8", "-m", "kiro_crew", "mcp-core"]
_FULL_CLI = [
    sys.executable,
    "-X",
    "utf8",
    "-c",
    "import sys; from kiro_crew.cli import main; sys.argv = ['kirocrew', 'mcp-core']; main()",
]
#: What a launcher that clears the environment still passes a child: enough to find
#: Python, this checkout and a throwaway home. Windows has no account database to read
#: the home directory from, so a launcher there passes ``USERPROFILE``.
_KEPT = ("PATH", "PYTHONPATH", "SYSTEMROOT", "USERPROFILE", "TMPDIR", "TEMP", "TMP", "LANG")


def _cfg(fabric: bool) -> KiroCrewConfig:
    cfg = KiroCrewConfig()
    cfg.dashboard.feature_previews = {edition_locks.RUNTIME_FABRIC: fabric}
    return cfg


def _read_line(proc: subprocess.Popen, what: str, budget: float = 90.0) -> str:
    stream = proc.stdout
    assert stream is not None
    box: list[str] = []
    reader = threading.Thread(target=lambda: box.append(stream.readline()), daemon=True)
    reader.start()
    reader.join(budget)
    assert box and box[0], f"no {what} response within {budget}s"
    return box[0]


def _spawn_run_fields(argv: list[str], env: dict[str, str], cwd: Path) -> list[str]:
    """Start *argv* over stdio and return the property names of its ``spawn_run``."""
    proc = subprocess.Popen(
        argv,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        cwd=cwd,
        env=env,
    )
    try:
        assert proc.stdin is not None
        init = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "test-switch-children", "version": "0"},
            },
        }
        proc.stdin.write(json.dumps(init) + "\n")
        proc.stdin.flush()
        assert json.loads(_read_line(proc, "initialize")).get("id") == 1
        proc.stdin.write(
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n"
        )
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}) + "\n")
        proc.stdin.flush()
        listed = json.loads(_read_line(proc, "tools/list"))
        (spawn_run,) = [t for t in listed["result"]["tools"] if t["name"] == "spawn_run"]
        return sorted(spawn_run["inputSchema"].get("properties", {}))
    finally:
        for step in (proc.terminate, proc.kill):
            try:
                step()
                proc.wait(timeout=10)
                break
            except subprocess.TimeoutExpired:
                continue


@pytest.fixture
def frozen(monkeypatch, tmp_path):
    """Freeze the switch as a gateway does; the floor removes what the freeze wrote."""

    def freeze(fabric: bool) -> dict[str, str]:
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
        assert edition_locks.freeze_runtime_fabric(_cfg(fabric)) is fabric
        return dict(os.environ)

    return freeze


@pytest.mark.parametrize("fabric", [True, False], ids=["on", "off"])
@pytest.mark.parametrize("argv", [_SLIM, _FULL_CLI], ids=["slim-entry", "full-cli"])
def test_a_server_the_gateway_starts_reads_the_frozen_switch(frozen, tmp_path, argv, fabric):
    env = frozen(fabric)
    assert ("mcp_servers" in _spawn_run_fields(argv, env, tmp_path)) is fabric


@pytest.mark.parametrize("fabric", [True, False], ids=["on", "off"])
def test_a_server_started_with_only_the_instance_env_reads_the_frozen_switch(
    frozen, tmp_path, fabric
):
    from kiro_crew.providers.mirrors.identity import control_plane_instance_env

    parent = frozen(fabric)
    instance = control_plane_instance_env(label="test")
    assert (instance.get(edition_locks.RUNTIME_FABRIC_ENV) == "1") is fabric
    env = {k: parent[k] for k in _KEPT if k in parent}
    env.update(instance)
    env.setdefault("KIROCREW_HOME", str(tmp_path / "home"))
    assert ("mcp_servers" in _spawn_run_fields(_SLIM, env, tmp_path)) is fabric
