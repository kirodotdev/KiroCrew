"""A hung engine start with real processes: each engine given up is gone, none is left behind.

The stub engine answers ``initialize`` and nothing else for its first runs, and ignores
SIGTERM, as the engine did on the Mac where this was seen.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.acp import kas_bundle, kas_hung_start
from kiro_crew.acp import session_handle as sh
from kiro_crew.acp.harness import kas as kas_harness
from kiro_crew.acp.kas_shared_model_picker import GET_STATE_METHOD
from kiro_crew.config.paths import data_home, kiro_agents_dir
from kiro_crew.providers import acp_runtime_start
from kiro_crew.providers.acp import AcpProvider

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the stub engine launcher is a POSIX script"
)

_STUB = """
import json, os, signal, sys

runs = os.environ["KIROCREW_TEST_ENGINE_RUNS"]
with open(runs, "a") as fh:
    fh.write(f"{os.getpid()}\\n")
hangs = len(open(runs).readlines()) <= int(os.environ["KIROCREW_TEST_ENGINE_HANGS"])
if hangs:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    signal.alarm(60)  # a test that failed leaves none behind either
VIEW = "%s"

def send(mid, result):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": result}) + "\\n")
    sys.stdout.flush()

for line in sys.stdin:
    msg = json.loads(line)
    method, mid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
    if method == "initialize":
        send(mid, {"protocolVersion": params.get("protocolVersion"), "agentCapabilities": {
            "loadSession": True,
            "_meta": {"kiro": {"sharedModelPicker": True, "extensionMethods": [VIEW]}}}})
    elif hangs or mid is None:
        continue
    elif method == "session/new":
        send(mid, {"sessionId": "stub-session", "modes": {"currentModeId": "default"}})
    else:
        send(mid, {})
while hangs:  # stdin closed: the engine still waits for its answer
    signal.pause()
""" % GET_STATE_METHOD


@pytest.fixture
def engine_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The stub in place of Crew's own engine; returns the file that lists its PIDs."""
    script = tmp_path / "stub.py"
    script.write_text(_STUB, encoding="utf-8")
    node = tmp_path / "node"
    node.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}"\n', encoding="utf-8")
    node.chmod(0o755)
    bundle = SimpleNamespace(
        version="0.66.117",
        node_version="22",
        node_bin=node,
        acp_server=tmp_path / "acp-server.js",
        root=tmp_path,
    )
    monkeypatch.setattr(kas_bundle, "installed_bundle", lambda: bundle)
    monkeypatch.setattr(kas_bundle, "engine_roots", lambda: [tmp_path])
    monkeypatch.setattr(kas_harness, "ensure_engine_bundle_cache", lambda argv, **_kw: None)
    monkeypatch.setattr(sh, "_MCP_DRAIN_NO_REPORT_CEILING", 0.0)  # flake-ok: no server to wait for
    monkeypatch.setenv("KIRO_HOME", str(tmp_path / "kiro-home"))
    data_home().mkdir(parents=True, exist_ok=True)
    agents = kiro_agents_dir()
    agents.mkdir(parents=True, exist_ok=True)
    spec = {"name": "kirocrew", "description": "", "prompt": "", "tools": [], "allowedTools": []}
    (agents / "kirocrew.json").write_text(json.dumps(spec), encoding="utf-8")
    runs = tmp_path / "runs"
    monkeypatch.setenv("KIROCREW_TEST_ENGINE_RUNS", str(runs))
    return runs


def _pids(runs: Path) -> list[int]:
    return [int(line) for line in runs.read_text().split()] if runs.exists() else []


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.mark.asyncio
@pytest.mark.parametrize("hangs", [1, 2])
async def test_no_engine_given_up_outlives_the_start(
    engine_runs: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hangs: int
):
    monkeypatch.setenv("KIROCREW_TEST_ENGINE_HANGS", str(hangs))
    monkeypatch.setattr(kas_hung_start, "HUNG_AFTER_SECS", 0.3)  # flake-ok: it never answers
    monkeypatch.setattr(kas_hung_start, "LAST_HUNG_AFTER_SECS", 0.3)  # flake-ok: never answers
    monkeypatch.setattr(kas_hung_start, "GIVEN_UP_EXIT_SECS", 0.3)  # flake-ok: it never answers
    if hangs == 1:  # the engine that answers has all the time it needs
        end_given_up = kas_hung_start.end_given_up

        def then_wait(*args: Any, **kwargs: Any) -> object:
            monkeypatch.setattr(kas_hung_start, "LAST_HUNG_AFTER_SECS", 120)  # flake-ok: never used
            return end_given_up(*args, **kwargs)

        monkeypatch.setattr(acp_runtime_start, "end_given_up", then_wait)
    provider = AcpProvider(work_dir=tmp_path / "ws", acp_backend="kas", sandbox_mode="off")
    try:
        if hangs == 1:
            await provider._start_kiro_runtime()
        else:
            with pytest.raises(kas_hung_start.KasStartHung):
                await provider._start_kiro_runtime()
        await kas_hung_start.given_up_ended()
        pids = _pids(engine_runs)
        assert len(pids) == 2
        assert [_alive(pid) for pid in pids] == [False, hangs == 1]
        assert not provider._kas_shutdown_unconfirmed
    finally:
        await provider.shutdown()
