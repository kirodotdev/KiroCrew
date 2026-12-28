"""A rejected ``agent.kiro_hooks_dir`` is named by the Hooks page and ``kirocrew doctor``.

The folder stays rejected (``test_sandbox_kiro_hooks_seal.py`` pins that); these pin that
the person is told which setting it is, why, and which folder is read instead.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew import agent, kiro_hooks_dir_report
from kiro_crew.dashboard.handlers.hooks import api_kiro_hooks
from kiro_crew.doctor_checks import agents as doctor_agents


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    (home / "work" / "hooks").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("KIRO_HOME", raising=False)
    path = tmp_path / "config.json"
    monkeypatch.setattr(agent, "_mc_config_path", lambda: path)
    monkeypatch.setattr(agent, "_DEFAULT_KIRO_HOOKS_DIR", home / ".kiro" / "hooks")
    return path


def _set(config: Path, value: object) -> None:
    config.write_text(json.dumps({"agent": {"kiro_hooks_dir": value}}), encoding="utf-8")


def test_a_parent_segment_is_reported_with_the_folder_read_instead(config: Path) -> None:
    _set(config, "~/work/../work/hooks")
    assert kiro_hooks_dir_report.rejected_kiro_hooks_dir() == {
        "path": "~/work/../work/hooks",
        "code": "parent_segment",
        "reason": "it contains a '..' path segment; write the path without '..'",
        "read_from": str(agent._DEFAULT_KIRO_HOOKS_DIR),
    }


def test_every_other_rejection_is_reported_with_its_reason(config: Path, tmp_path: Path) -> None:
    _set(config, str(tmp_path / "elsewhere"))
    rejected = kiro_hooks_dir_report.rejected_kiro_hooks_dir()
    assert rejected is not None
    assert rejected["code"] == "other"
    assert "it resolves outside" in rejected["reason"]


@pytest.mark.parametrize("value", ["~/work/hooks", "", None, 7])
def test_a_used_or_unset_folder_reports_nothing(config: Path, capsys, value: object) -> None:
    _set(config, value)
    issues: list[str] = []
    doctor_agents._doctor_rejected_hooks_dir(issues)
    assert kiro_hooks_dir_report.rejected_kiro_hooks_dir() is None
    assert issues == []
    assert capsys.readouterr().out == ""


def test_doctor_names_the_folder_and_counts_an_issue(config: Path, capsys) -> None:
    _set(config, "~/work/../work/hooks")
    issues: list[str] = []
    doctor_agents._doctor_rejected_hooks_dir(issues)
    out = " ".join(capsys.readouterr().out.split())
    assert "'~/work/../work/hooks' is not used" in out
    assert "write the path without '..'" in out
    assert str(agent._DEFAULT_KIRO_HOOKS_DIR) in out
    assert issues == ["agent.kiro_hooks_dir is not used"]


@pytest.mark.asyncio
async def test_the_hooks_view_carries_the_rejected_folder_only_while_it_is_rejected(
    config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(agent, "KIRO_AGENTS_DIR", tmp_path / "agents")
    app = web.Application()
    app.router.add_get("/api/kiro-hooks", api_kiro_hooks)
    _set(config, "~/work/../work/hooks")
    async with TestClient(TestServer(app)) as client:
        body = await (await client.get("/api/kiro-hooks")).json()
        assert body["rejected_dir"]["path"] == "~/work/../work/hooks"
        assert body["rejected_dir"]["code"] == "parent_segment"
        _set(config, "~/work/hooks")
        assert "rejected_dir" not in await (await client.get("/api/kiro-hooks")).json()
