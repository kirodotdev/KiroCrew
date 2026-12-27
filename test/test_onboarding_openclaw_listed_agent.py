"""An agent named only in ``openclaw.json``'s ``agents.list`` has its workspace read.

OpenClaw keeps an agent with no ``workspace`` key in ``workspace-<id>/`` under its state
root. These tests build such a home, with and without the ``agents/<id>/`` folder OpenClaw
writes once it ran the agent, and count the memories the real ``preview_import`` offers.
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path

import pytest
from onboarding_import_helpers import _categories  # noqa: F401 -- registers the autouse fixture

DEPLOYS = "The deploy window is Tuesday mornings."
PROFILE = "Ada prefers short answers and works in London."


def _home(tmp_path: Path, agents_list: list) -> tuple[Path, Path]:
    home = tmp_path / "home"
    state = home / ".openclaw"
    state.mkdir(parents=True)
    (state / "openclaw.json").write_text(
        json.dumps({"agents": {"list": agents_list}}), encoding="utf-8"
    )
    return home, state


def _write_notes(workspace: Path) -> None:
    workspace.mkdir(parents=True)
    (workspace / "MEMORY.md").write_text(f"{DEPLOYS}\n", encoding="utf-8")
    (workspace / "USER.md").write_text(f"{PROFILE}\n", encoding="utf-8")


def _memory_count(home: Path) -> int:
    plan = importlib.import_module("kiro_crew.onboarding_import").preview_import(
        ["openclaw"], home=home, env={}
    )
    return _categories(plan, "openclaw").get("memories", 0)


@pytest.mark.parametrize("ran_before", [False, True], ids=["fresh_or_copied", "ran_before"])
def test_a_listed_agent_without_a_workspace_key_imports_its_workspace(
    tmp_path: Path, ran_before: bool
) -> None:
    home, state = _home(tmp_path, [{"id": "work"}])
    _write_notes(state / "workspace-work")
    if ran_before:
        (state / "agents" / "work" / "agent").mkdir(parents=True)

    # MEMORY.md and USER.md, each one memory.
    assert _memory_count(home) == 2


def test_a_listed_agent_with_its_own_workspace_is_read_only_there(tmp_path: Path) -> None:
    # Left as on the pin: an entry naming a workspace is read there, not at workspace-<id>/.
    own = tmp_path / "own-workspace"
    home, state = _home(tmp_path, [{"id": "work", "workspace": str(own)}])
    _write_notes(own)
    (state / "workspace-work").mkdir()
    (state / "workspace-work" / "MEMORY.md").write_text("A stray copy.\n", encoding="utf-8")

    assert _memory_count(home) == 2


@pytest.mark.parametrize(
    "entry",
    [{"id": ""}, {"id": 5}, {"name": "work"}, "work", {"id": "a\\b"}],
    ids=["empty_id", "non_text_id", "no_id", "not_a_mapping", "backslash_id"],
)
def test_a_listed_entry_without_a_usable_id_adds_no_workspace(
    tmp_path: Path, entry: object
) -> None:
    # Left as on the pin: the same id checks as ``agents.entries``.
    home, state = _home(tmp_path, [entry])
    _write_notes(state / "workspace-a\\b")
    _write_notes(state / "workspace-")

    assert _memory_count(home) == 0


def test_a_listed_agent_workspace_linked_out_of_the_state_root_is_not_read(
    tmp_path: Path,
) -> None:
    # Only the new agents.list probe is contained: its workspace-<id>/ must stay
    # inside the state root once links are resolved, else it reads as absent.
    home, state = _home(tmp_path, [{"id": "work"}])
    outside = tmp_path / "elsewhere"
    _write_notes(outside)
    platform_compat = importlib.import_module("kiro_crew.platform_compat")
    platform_compat.symlink_or_junction(outside, state / "workspace-work")

    assert _memory_count(home) == 0
