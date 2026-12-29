"""Changing a workspace's folder in Settings reaches its memory and lesson stores.

The Workspaces page says the workspace "will read its memory, lessons, history and
knowledge base from the new folder". The gateway's ``ContextBuilder`` keeps the
stores it built for each workspace name, so a store opened before the change has
to be dropped when the folder moves, or it keeps reading and writing the old one.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_workspace_crud_handlers import _req

from kiro_crew import context
from kiro_crew.config import live
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.context import ContextBuilder
from kiro_crew.dashboard.handlers import api_workspaces_update
from kiro_crew.memory import MemoryStore
from kiro_crew.skills import SkillsLoader


@pytest.fixture(name="home")
def home_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    live.reset_for_tests()
    home = tmp_path / "data"
    for folder in ("acme-old", "acme-new", "other", "gone"):
        (home / folder).mkdir(parents=True)
    (home / "config.json").write_text(
        json.dumps(
            {
                "workspaces": {
                    "default": {"dir": "workspace"},
                    "acme": {"dir": "acme-old"},
                    "other": {"dir": "other"},
                    "gone": {"dir": "gone"},
                },
                "default_workspace": "default",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    yield home
    live.reset_for_tests()


def _builder(tmp_path: Path) -> ContextBuilder:
    return ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "global"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
    )


@pytest.mark.asyncio
async def test_a_folder_change_reaches_the_open_workspace_stores(
    home: Path, tmp_path: Path
) -> None:
    builder = _builder(tmp_path)
    await live.watch().refresh_now()
    old_memory = builder.get_memory_for("acme")
    old_lessons = builder.get_lessons_for("acme")
    other_memory = builder.get_memory_for("other")
    other_lessons = builder.get_lessons_for("other")
    assert Path(old_memory._workspace) == home / "acme-old"

    resp = await api_workspaces_update(_req({"dir": "acme-new"}, match_info={"name": "acme"}))
    assert resp.status == 200
    await live.watch().refresh_now()

    assert Path(builder.get_memory_for("acme")._workspace) == home / "acme-new"
    assert Path(builder.get_lessons_for("acme")._dir) == home / "acme-new"
    assert builder.get_memory_for("acme") is not old_memory
    assert builder.get_lessons_for("acme") is not old_lessons
    # A workspace whose folder did not change keeps its open stores.
    assert builder.get_memory_for("other") is other_memory
    assert builder.get_lessons_for("other") is other_lessons


@pytest.mark.asyncio
async def test_a_removed_workspace_drops_its_open_stores(home: Path, tmp_path: Path) -> None:
    builder = _builder(tmp_path)
    await live.watch().refresh_now()
    old_memory = builder.get_memory_for("gone")
    old_lessons = builder.get_lessons_for("gone")
    default_memory = builder.get_memory_for()

    data = json.loads((home / "config.json").read_text(encoding="utf-8"))
    del data["workspaces"]["gone"]
    (home / "config.json").write_text(json.dumps(data), encoding="utf-8")
    await live.watch().refresh_now()

    assert builder.get_memory_for("gone") is not old_memory
    assert builder.get_lessons_for("gone") is not old_lessons
    # The default store does not follow ``workspaces``.
    assert builder.get_memory_for() is default_memory


class _SharedVectors:
    closed = False

    def close(self) -> None:
        self.closed = True


@pytest.mark.asyncio
async def test_the_reopened_store_borrows_the_still_open_global_vectors(
    home: Path, tmp_path: Path
) -> None:
    builder = _builder(tmp_path)
    shared = _SharedVectors()
    builder.memory.vector_store = shared  # type: ignore[assignment]
    await live.watch().refresh_now()
    old_memory = builder.get_memory_for("acme")
    assert old_memory.vector_store is shared

    resp = await api_workspaces_update(_req({"dir": "acme-new"}, match_info={"name": "acme"}))
    assert resp.status == 200
    await live.watch().refresh_now()

    assert builder.get_memory_for("acme").vector_store is shared
    assert not shared.closed


@pytest.mark.asyncio
async def test_a_degraded_workspaces_section_keeps_the_open_stores(
    home: Path, tmp_path: Path
) -> None:
    builder = _builder(tmp_path)
    await live.watch().refresh_now()
    old_memory = builder.get_memory_for("acme")

    data = json.loads((home / "config.json").read_text(encoding="utf-8"))
    data["workspaces"] = "typo"
    (home / "config.json").write_text(json.dumps(data), encoding="utf-8")
    await live.watch().refresh_now()

    assert "workspaces" in KiroCrewConfig.load().degraded_sections
    assert builder.get_memory_for("acme") is old_memory


@pytest.mark.asyncio
async def test_a_retried_apply_still_drops_the_moved_workspace(home: Path, tmp_path: Path) -> None:
    builder = _builder(tmp_path)
    cfg = KiroCrewConfig.load()
    old_memory = builder.get_memory_for("acme")
    other_memory = builder.get_memory_for("other")

    # A retry of a failed apply hands over one snapshot as both old and new.
    await context.forget_moved_workspace_stores(
        live.ConfigChange(old=cfg, new=cfg, changed=frozenset({"workspaces.acme.dir"}))
    )

    assert builder.get_memory_for("acme") is not old_memory
    assert builder.get_memory_for("other") is other_memory
