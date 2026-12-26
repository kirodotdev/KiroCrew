"""A Claude Code workspace's own ``.claude/CLAUDE.md`` and ``.claude/rules/*.md`` import.

The adapter already reads ``~/.claude/rules/*.md`` and each workspace's ``CLAUDE.md``. A
project that keeps its rules under ``.claude/`` (the layout Claude Code documents) must not
lose them with no row in the preview, the result or "Not imported".
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from onboarding_import_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _categories,
    _register_predecessor_source,
)

from kiro_crew import onboarding_import as api
from kiro_crew.testing.links import make_dir_link

pytestmark = pytest.mark.usefixtures("isolate_mcp_host_paths")


def _claude_home(tmp_path: Path, *workspaces: Path) -> Path:
    home = tmp_path / "home"
    claude = home / ".claude"
    claude.mkdir(parents=True)
    (claude / ".claude.json").write_text(
        json.dumps({"projects": {str(w): {} for w in workspaces}}), encoding="utf-8"
    )
    return home


def _workspace(root: Path, name: str) -> Path:
    workspace = root / name
    (workspace / ".claude" / "rules").mkdir(parents=True)
    return workspace


def _lessons(destination: Path) -> str:
    path = destination / "lessons.jsonl"
    if not path.exists():
        return ""
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
    return "\n".join(row["rule"] for row in rows)


def test_workspace_claude_rules_and_dot_claude_memory_file_import(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path, "project")
    (workspace / "CLAUDE.md").write_text("Run the linter first.\n", encoding="utf-8")
    (workspace / ".claude" / "CLAUDE.md").write_text("Use tabs in the Makefile.\n", "utf-8")
    (workspace / ".claude" / "rules" / "commits.md").write_text(
        "Prefer small commits in this repo.\n", "utf-8"
    )
    (workspace / ".claude" / "rules" / "ja.md").write_text("コミットは小さく保つこと。\n", "utf-8")
    home = _claude_home(tmp_path, workspace)

    plan = api.preview_import(home=home, env={})
    assert _categories(plan, "claude_code")["instructions"] == 4

    destination = tmp_path / "destination"
    result = api.apply_import(plan, data_home=destination)

    assert result["imported"]["instructions"] == 4
    text = _lessons(destination)
    for rule in (
        "Run the linter first.",
        "Use tabs in the Makefile.",
        "Prefer small commits in this repo.",
        "コミットは小さく保つこと。",
    ):
        assert rule in text


def test_rule_front_matter_is_dropped_and_a_path_scoped_rule_is_listed(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path, "project")
    (workspace / ".claude" / "rules" / "tone.md").write_text(
        "---\ndescription: tone\n---\n\nWrite plain commit messages.\n", "utf-8"
    )
    (workspace / ".claude" / "rules" / "api.md").write_text(
        '---\npaths:\n  - "src/api/**/*.ts"\n---\n\nValidate every API input.\n', "utf-8"
    )
    # A byte order mark, as some Windows editors write, must not hide the front matter.
    (workspace / ".claude" / "rules" / "web.md").write_text(
        '\ufeff---\npaths:\n  - "web/**"\n---\n\nEscape every web output.\n', "utf-8"
    )
    home = _claude_home(tmp_path, workspace)

    plan = api.preview_import(home=home, env={})
    destination = tmp_path / "destination"
    api.apply_import(plan, data_home=destination)

    text = _lessons(destination)
    assert "Write plain commit messages." in text
    assert "---" not in text
    assert "Validate every API input." not in text
    assert "Escape every web output." not in text
    assert any(
        row["category_id"] == "instructions" and row["reason"] == "path_scoped_rule_unsupported"
        for row in plan["skipped"]
    )


def test_a_second_apply_adds_no_second_copy(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path, "project")
    (workspace / ".claude" / "rules" / "commits.md").write_text(
        "Prefer small commits in this repo.\n", "utf-8"
    )
    home = _claude_home(tmp_path, workspace)
    destination = tmp_path / "destination"

    api.apply_import(api.preview_import(home=home, env={}), data_home=destination)
    again = api.apply_import(api.preview_import(home=home, env={}), data_home=destination)

    assert again["imported"].get("instructions", 0) == 0
    assert _lessons(destination).count("Prefer small commits in this repo.") == 1


def test_two_workspaces_with_the_same_rule_file_name_both_import(tmp_path: Path) -> None:
    first = _workspace(tmp_path, "one")
    second = _workspace(tmp_path, "two")
    (first / ".claude" / "rules" / "style.md").write_text("Keep functions short.\n", "utf-8")
    (second / ".claude" / "rules" / "style.md").write_text("Name tests after behaviour.\n", "utf-8")
    home = _claude_home(tmp_path, first, second)

    destination = tmp_path / "destination"
    api.apply_import(api.preview_import(home=home, env={}), data_home=destination)

    text = _lessons(destination)
    assert "Keep functions short." in text
    assert "Name tests after behaviour." in text


def test_a_workspace_without_dot_claude_rules_is_unchanged(tmp_path: Path) -> None:
    workspace = tmp_path / "plain"
    workspace.mkdir()
    (workspace / "CLAUDE.md").write_text("Run the linter first.\n", encoding="utf-8")
    home = _claude_home(tmp_path, workspace)

    plan = api.preview_import(home=home, env={})

    assert _categories(plan, "claude_code")["instructions"] == 1
    assert plan["skipped"] == []


def test_a_linked_rules_folder_is_refused_not_followed(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "leak.md").write_text("Rule that lives outside the project.\n", "utf-8")
    workspace = tmp_path / "project"
    (workspace / ".claude").mkdir(parents=True)
    make_dir_link(workspace / ".claude" / "rules", outside)
    home = _claude_home(tmp_path, workspace)

    plan = api.preview_import(home=home, env={})

    assert "instructions" not in _categories(plan, "claude_code")
    assert any(
        row["category_id"] == "instructions" and row["reason"] == "symlink_rejected"
        for row in plan["skipped"]
    )
