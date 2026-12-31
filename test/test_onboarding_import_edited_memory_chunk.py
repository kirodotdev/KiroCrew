"""Re-importing an edited memory file lands the edited chunk in Global memory.

The agent import dedups episodic memory by exact text (onboarding-import spec), but a V1
store refuses any text whose first 80 characters match a live episode ignoring case. A
memory paragraph edited past its first line, or re-capitalised, was refused as a repeat of
its older version and counted as skipped on every re-import.
"""

from __future__ import annotations

import importlib
from pathlib import Path
from types import ModuleType

import pytest
from onboarding_import_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _register_predecessor_source,
    _select,
)

from kiro_crew.vector_memory import VectorMemoryStore

# Keep apply_import's MCP sidecar lock off the real ~/.kiro/settings (see the
# shared fixture in test/conftest.py).
pytestmark = pytest.mark.usefixtures("isolate_mcp_host_paths")

ORIGINAL = (
    "## Deploy notes\n\nThe staging cluster lives in the Frankfurt region and deploys go "
    "through the release pipeline every Tuesday."
)
EDITS = {
    "sentence-added": ORIGINAL + " Since March the database runs on Postgres 15.",
    "case-only": ORIGINAL.upper(),
}


def _api() -> ModuleType:
    return importlib.import_module("kiro_crew.onboarding_import")


def _live_texts(store: VectorMemoryStore) -> list[str]:
    with store._db_lock:
        rows = store.db.execute(
            "SELECT text FROM episodic_memories WHERE is_deleted = 0"
        ).fetchall()
    return sorted(row[0] for row in rows)


@pytest.fixture
def store(tmp_path: Path, opened):
    tier = opened(VectorMemoryStore(db_path=tmp_path / "destination" / "memory.db"))
    tier.init()
    tier.embed_fn = None
    assert tier.algorithm_version == "v1"
    return tier


@pytest.mark.parametrize("edited", list(EDITS.values()), ids=list(EDITS))
def test_an_edited_memory_file_imports_its_edited_chunk(tmp_path, store, edited) -> None:
    home = tmp_path / "home"
    memory_file = home / ".hermes" / "memories" / "MEMORY.md"
    memory_file.parent.mkdir(parents=True)
    memory_file.write_text(ORIGINAL, encoding="utf-8")

    def run_import() -> dict:
        plan = _select(_api().preview_import(home=home, env={}), ("hermes", "memories"))
        return _api().apply_import(plan, data_home=tmp_path / "destination", vector_store=store)

    assert run_import()["imported"]["memories"] == 1
    memory_file.write_text(edited, encoding="utf-8")
    again = run_import()

    assert (again["imported"]["memories"], _live_texts(store)) == (1, sorted([ORIGINAL, edited])), (
        f"the edited chunk was imported {again['imported']['memories']} time(s), skipped as "
        f"{[item.get('reason') for item in again['skipped']]}, and memory holds "
        f"{len(_live_texts(store))} episode(s); the import dedups by exact text"
    )
    assert run_import()["imported"]["memories"] == 0
    # The exact-text dedup still refuses the same text.
    assert not store.write_episodic(
        edited, preserve_existing=True, defer_embedding=True, exact_text=True
    )


def test_a_byte_identical_chunk_still_reads_as_already_there(tmp_path, store) -> None:
    item = _api()._Item(
        "hermes", "memories", "MEMORY.md", {"kind": "episodic", "text": ORIGINAL, "importance": 0.5}
    )
    assert _api()._write_memory(item, tmp_path, store).status == "imported"
    assert _api()._write_memory(item, tmp_path, store).status == "existing"
    # The store's own writers keep the first-80-characters rule.
    assert not store.write_episodic(EDITS["sentence-added"], defer_embedding=True)
    assert _live_texts(store) == [ORIGINAL]


def test_remember_and_pin_names_the_episode_with_the_same_text(tmp_path, store) -> None:
    from kiro_crew.dashboard.handlers.pinned_memory import _existing_episode

    for text in (ORIGINAL, EDITS["sentence-added"]):
        payload = {"kind": "episodic", "text": text, "importance": 0.5}
        item = _api()._Item("hermes", "memories", "MEMORY.md", payload)
        assert _api()._write_memory(item, tmp_path, store).status == "imported"
    # Both chunks are live and share their first 80 characters; asking to remember and
    # pin either one again pins that one, not the other.
    for text in (ORIGINAL, EDITS["sentence-added"]):
        episode = _existing_episode(store, text)
        assert episode and store._get_episodic(episode)["text"] == text, (text, episode)
