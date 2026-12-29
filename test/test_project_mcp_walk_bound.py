"""A test's ``.mcp.json`` walk never reaches a folder above the run's temp tree."""

from __future__ import annotations

import json
import os

from conftest_resets_mcp import bounded_walk

from kiro_crew import project_mcp_approvals as approvals
from kiro_crew.agent_sdk import project_mcp_holds as holds
from kiro_crew.project_mcp_files import CLAUDE_PROJECT_MCP_FILE


def _plant(folder):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / CLAUDE_PROJECT_MCP_FILE).write_text(
        json.dumps({"mcpServers": {"s": {"command": "tool"}}}), encoding="utf-8"
    )


def test_the_walk_keeps_parents_inside_the_bound_and_drops_those_above(tmp_path):
    outer, box = tmp_path / "outer", tmp_path / "outer" / "box"
    repo = box / "repo"
    for folder in (outer, box, repo):
        _plant(folder)
    walk = approvals.claude_mcp_json_folders

    assert str(outer.resolve()) in walk(repo)
    assert bounded_walk(walk, box)(repo) == [str(repo.resolve()), str(box.resolve())]


def test_a_session_walk_drops_a_parent_above_basetemp(tmp_path, tmp_path_factory, monkeypatch):
    above = os.path.realpath(tmp_path_factory.getbasetemp().parent)
    project = tmp_path / "project"
    _plant(project)
    real = os.path.lexists
    planted = os.path.join(above, CLAUDE_PROJECT_MCP_FILE)
    monkeypatch.setattr(os.path, "lexists", lambda p: os.fspath(p) == planted or real(p))

    assert holds.claude_mcp_json_folders(project) == [str(project.resolve())]
