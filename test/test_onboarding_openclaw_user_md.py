"""An OpenClaw workspace's USER.md is imported as a memory, as the spec's row says.

OpenClaw keeps its notes about its person in ``USER.md`` beside ``MEMORY.md`` in each
agent workspace. These tests drive the real ``preview_import`` (and ``apply_import``
for the notes landing) on a scratch home and count the memory items the plan offers.
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from types import ModuleType

import pytest
from onboarding_import_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _categories,
    _register_predecessor_source,
    _select,
)

from kiro_crew.vector_memory import VectorMemoryStore

# Keep apply_import's MCP sidecar lock off the real ~/.kiro/settings.
pytestmark = pytest.mark.usefixtures("isolate_mcp_host_paths")

DEPLOYS = "The deploy window is Tuesday mornings."
PROFILE = "Ada prefers short answers and works in London."


def _api() -> ModuleType:
    return importlib.import_module("kiro_crew.onboarding_import")


def _openclaw_state(tmp_path: Path, config: dict | None = None) -> tuple[Path, Path]:
    home = tmp_path / "home"
    state = home / ".openclaw"
    state.mkdir(parents=True)
    (state / "openclaw.json").write_text(json.dumps(config or {}), encoding="utf-8")
    return home, state


def _default_workspace(state: Path) -> Path:
    workspace = state / "workspace"
    workspace.mkdir()
    return workspace


def _preview(home: Path) -> dict:
    return _api().preview_import(["openclaw"], home=home, env={})


def _memory_count(home: Path) -> int:
    return _categories(_preview(home), "openclaw").get("memories", 0)


def _live_texts(store: VectorMemoryStore) -> list[str]:
    with store._db_lock:
        rows = store.db.execute(
            "SELECT text FROM episodic_memories WHERE is_deleted = 0"
        ).fetchall()
    return sorted(row[0] for row in rows)


def test_the_default_workspace_user_md_lands_once(tmp_path: Path, opened) -> None:
    home, state = _openclaw_state(tmp_path)
    workspace = _default_workspace(state)
    (workspace / "MEMORY.md").write_text(f"{DEPLOYS}\n", encoding="utf-8")
    (workspace / "USER.md").write_text(f"{PROFILE}\n", encoding="utf-8")
    store = opened(VectorMemoryStore(db_path=tmp_path / "destination" / "memory.db"))
    store.init()
    store.embed_fn = None

    def apply() -> dict:
        return _api().apply_import(
            _select(_preview(home), ("openclaw", "memories")),
            data_home=tmp_path / "destination",
            vector_store=store,
        )

    assert _memory_count(home) == 2
    assert apply()["imported"].get("memories", 0) == 2
    assert _live_texts(store) == sorted([DEPLOYS, PROFILE])
    # A second import of the same home adds nothing.
    assert apply()["imported"].get("memories", 0) == 0
    assert _live_texts(store) == sorted([DEPLOYS, PROFILE])


def test_an_agent_workspace_user_md_is_offered_as_a_memory(tmp_path: Path) -> None:
    home, state = _openclaw_state(tmp_path)
    (state / "agents" / "review").mkdir(parents=True)
    workspace = state / "workspace-review"
    workspace.mkdir()
    (workspace / "USER.md").write_text("Ada reviews every pull request on the day it opens.\n")

    assert _memory_count(home) == 1


def test_a_configured_workspace_user_md_is_offered_as_a_memory(tmp_path: Path) -> None:
    workspace = tmp_path / "elsewhere"
    workspace.mkdir()
    (workspace / "USER.md").write_text("Ada keeps her notes in Markdown files.\n")
    home, _state = _openclaw_state(
        tmp_path, {"agents": {"defaults": {"workspace": str(workspace)}}}
    )

    assert _memory_count(home) == 1


def test_a_linked_user_md_is_refused(tmp_path: Path) -> None:
    """A USER.md that links outside the workspace is refused, as a linked MEMORY.md is."""
    home, state = _openclaw_state(tmp_path)
    workspace = _default_workspace(state)
    outside = tmp_path / "outside.md"
    outside.write_text(f"{PROFILE}\n", encoding="utf-8")
    # A file link needs a real symlink: listed in test/requires-real-symlinks.txt.
    (workspace / "USER.md").symlink_to(outside)

    plan = _preview(home)

    assert "memories" not in _categories(plan, "openclaw")
    assert ("memories", "symlink_rejected") in {
        (row["category_id"], row["reason"])
        for row in plan["skipped"]
        if row["source_id"] == "openclaw"
    }


def test_a_large_user_md_does_not_push_out_a_later_memory_md(
    tmp_path: Path, monkeypatch, opened
) -> None:
    """Every MEMORY.md is read before any USER.md, so the shared byte budget keeps them."""
    from kiro_crew import onboarding_scan

    home, state = _openclaw_state(tmp_path)
    profile = "Ada keeps every note she writes in plain Markdown files. " * 4
    (_default_workspace(state) / "USER.md").write_text(profile, encoding="utf-8")
    main_workspace = state / "workspace-main"
    main_workspace.mkdir()
    (main_workspace / "MEMORY.md").write_text(f"{DEPLOYS}\n", encoding="utf-8")
    # Room for workspace-main/MEMORY.md, but not for it and USER.md together.
    budget = len(profile.encode()) + len(DEPLOYS) // 2
    monkeypatch.setattr(onboarding_scan, "_MAX_TOTAL_BYTES", budget)

    store = opened(VectorMemoryStore(db_path=tmp_path / "destination" / "memory.db"))
    store.init()
    store.embed_fn = None

    _api().apply_import(
        _select(_preview(home), ("openclaw", "memories")),
        data_home=tmp_path / "destination",
        vector_store=store,
    )

    assert _live_texts(store) == [DEPLOYS]


# Inputs the change leaves alone: they read as on main.


def test_other_bootstrap_files_are_still_not_read(tmp_path: Path) -> None:
    home, state = _openclaw_state(tmp_path)
    workspace = _default_workspace(state)
    for name in ("IDENTITY.md", "TOOLS.md", "HEARTBEAT.md", "BOOTSTRAP.md"):
        (workspace / name).write_text(f"Text kept in {name} for the agent.\n")

    assert _categories(_preview(home), "openclaw") == {}


def test_agents_md_is_still_one_instruction(tmp_path: Path) -> None:
    home, state = _openclaw_state(tmp_path)
    workspace = _default_workspace(state)
    (workspace / "AGENTS.md").write_text("Always run the tests before you commit.\n")

    assert _categories(_preview(home), "openclaw") == {"instructions": 1}
