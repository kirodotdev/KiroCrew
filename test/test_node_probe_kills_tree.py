"""A timed-out node probe at gateway start ends every process it started.

``subprocess.run``'s POSIX timeout kills only the direct child, so a hung
``node -v`` behind a version-manager shim or ``ensure-node.sh`` was orphaned and
kept running. Each probe now goes through
``platform_compat.run_killing_tree_on_timeout`` in its own session, whose
timeout arm kills the whole process group.
"""

from __future__ import annotations

import subprocess
from typing import Any

from kiro_crew import cli as kc_cli
from kiro_crew import env as env_mod
from kiro_crew import platform_compat


def _spy(monkeypatch, result: subprocess.CompletedProcess[Any]) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []

    def fake(argv, **kwargs):
        seen.append({"argv": list(argv), **kwargs})
        return result

    monkeypatch.setattr(platform_compat, "run_killing_tree_on_timeout", fake)
    return seen


def test_node_ok_runs_node_in_its_own_killable_group(monkeypatch):
    monkeypatch.setattr(kc_cli.shutil, "which", lambda name: "/opt/node/bin/node")
    seen = _spy(monkeypatch, subprocess.CompletedProcess([], 0, stdout="v24.1.0\n"))

    assert kc_cli._node_ok() is True
    assert len(seen) == 1
    assert seen[0]["argv"] == ["/opt/node/bin/node", "-v"]
    assert seen[0]["start_new_session"] is True
    assert seen[0]["timeout"] == 5


def test_ensure_node_runs_the_script_in_its_own_killable_group(monkeypatch, tmp_path):
    script = tmp_path / "ensure-node.sh"
    script.write_text("#!/bin/sh\nexit 0\n")
    monkeypatch.setattr(kc_cli.platform_compat, "IS_WINDOWS", False)
    seen = _spy(monkeypatch, subprocess.CompletedProcess([], 0))

    assert kc_cli._ensure_node(str(tmp_path)) is True
    assert [c["argv"] for c in seen] == [["bash", str(script)]]
    assert seen[0]["start_new_session"] is True
    assert seen[0]["timeout"] == 120


def test_ensure_node_timeout_falls_back_to_the_probe(monkeypatch, tmp_path):
    (tmp_path / "ensure-node.sh").write_text("#!/bin/sh\nexit 0\n")
    monkeypatch.setattr(kc_cli.platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(kc_cli, "_node_ok", lambda: False)

    def timed_out(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    monkeypatch.setattr(platform_compat, "run_killing_tree_on_timeout", timed_out)
    assert kc_cli._ensure_node(str(tmp_path)) is False


def test_env_ensure_node_runs_the_script_in_its_own_killable_group(monkeypatch, tmp_path):
    script = tmp_path / "ensure-node.sh"
    script.write_text("#!/bin/bash\n")
    monkeypatch.setattr(env_mod, "_ensure_node_script", lambda: script)
    monkeypatch.setattr(env_mod.platform_compat, "IS_WINDOWS", False)
    calls = iter([None, "/opt/node/bin/node"])
    monkeypatch.setattr(env_mod, "find_node_tool", lambda name, base=None: next(calls))
    seen = _spy(monkeypatch, subprocess.CompletedProcess([], 0))

    assert env_mod.ensure_node() == "/opt/node/bin/node"
    assert [c["argv"] for c in seen] == [["bash", str(script)]]
    assert seen[0]["start_new_session"] is True
    assert seen[0]["timeout"] == 180.0
