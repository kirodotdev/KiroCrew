"""A Global V1 migration keeps every preference and project bullet it counts.

``migrate_from_markdown`` maps each "I prefer X" bullet to the one key ``pref.general``
and each project to ``project.name``. Writing each one there in turn kept only the last,
while the counts it returns (printed by ``kirocrew memory migrate``) counted every one.
These tests hold what it reports against what the store holds afterwards.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from pathlib import Path

import pytest
from vector_memory_coverage_helpers import _fixed_embed

from kiro_crew import vector_memory as vm
from kiro_crew.vector_memory import VectorMemoryStore


def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "crew-home"
    (home / "workspace" / "memory").mkdir(parents=True)
    monkeypatch.setattr(vm, "config_dir", lambda: home)
    return home


def _store(tmp_path: Path) -> VectorMemoryStore:
    store = VectorMemoryStore(db_path=tmp_path / "mem.db", embedding_dim=8)
    store.init()
    return store


def _live_semantic(store: VectorMemoryStore) -> dict[str, object]:
    return {
        row["key"]: json.loads(row["value_json"])
        for row in store.db.execute(
            "SELECT key, value_json FROM semantic_memory WHERE is_deleted = 0"
        ).fetchall()
    }


def _episodes(store: VectorMemoryStore, *, retired: bool = False) -> list[str]:
    query = "SELECT text FROM episodic_memories WHERE is_deleted = ?"
    return sorted(row["text"] for row in store.db.execute(query, (int(retired),)).fetchall())


_PREFS, _PROJECTS = "preferences.md", "projects.md"


@pytest.mark.parametrize(
    ("name", "lines", "kept", "fact"),
    [
        (
            _PREFS,
            ["I prefer dark mode", "I prefer tabs over spaces", "I prefer short answers"],
            ["dark mode", "tabs over spaces", "short answers"],
            {"pref.general": "short answers"},
        ),
        (
            _PROJECTS,
            [
                "Redwood: the ingestion rewrite",
                "Uses Postgres 16 for the staging store",
                "Atlas: the dashboard",
                "Deploys with a blue green switch nightly",
            ],
            ["Redwood", "Atlas"],
            {"project.name": "Atlas"},
        ),
    ],
    ids=["i-prefer", "projects"],
)
def test_every_bullet_on_a_shared_key_survives_and_the_count_matches(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    opened: Callable[[VectorMemoryStore], VectorMemoryStore],
    name: str,
    lines: list[str],
    kept: list[str],
    fact: dict[str, str],
) -> None:
    (_home(tmp_path, monkeypatch) / "workspace" / "memory" / name).write_text(
        "# Notes\n\n" + "".join(f"- {line}\n" for line in lines), encoding="utf-8"
    )
    store = opened(_store(tmp_path))
    counts = store.migrate_from_markdown()

    rows = (_live_semantic(store), _episodes(store))
    assert counts["semantic"] + counts["episodic"] == len(rows[0]) + len(rows[1]), counts
    held = [str(value) for value in rows[0].values()] + rows[1]
    for text in kept:
        assert any(text in row for row in held), f"migration lost {text!r}"
    # The fact itself is what it was: the last bullet.
    assert rows[0] == fact
    # `kirocrew memory migrate` run again by hand holds the same rows.
    store.migrate_from_markdown()
    assert (_live_semantic(store), _episodes(store)) == rows


def test_with_an_embedder_bound_no_migration_write_retires_an_episode_it_keeps(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    opened: Callable[[VectorMemoryStore], VectorMemoryStore],
) -> None:
    """The boot migration and ``POST /api/memory/migrate`` bind an embedder when the model
    is present; a fact write that changes a value then retires every episode whose vector
    is close to the old one, here every live episode, as all texts share one vector."""
    # One vector for every text trips FAISS's near-duplicate check.
    monkeypatch.setattr(vm, "_HAS_FAISS", False)
    memory = _home(tmp_path, monkeypatch) / "workspace" / "memory"
    (memory / "preferences.md").write_text(
        "- I prefer dark mode\n"
        "- editor: vim\n"
        "- a freeform note that has no key and no favourite phrasing\n"
        "- I prefer tabs over spaces\n"
        "- editor: neovim\n"
        "- I prefer short answers\n",
        encoding="utf-8",
    )
    (memory / "projects.md").write_text(
        "- Redwood: the ingestion rewrite\n"
        "- Uses Postgres 16 for the staging store\n"
        "- Atlas: the dashboard\n",
        encoding="utf-8",
    )
    store = opened(_store(tmp_path))
    store.embed_fn = _fixed_embed()
    counts = store.migrate_from_markdown()

    rows = (_live_semantic(store), _episodes(store))
    # The restated key counts both its bullets, as every restatement does.
    assert counts["semantic"] + counts["episodic"] == len(rows[0]) + len(rows[1]) + 1
    assert _episodes(store, retired=True) == []
    # Run again by hand, it writes no episode and retires none.
    assert store.migrate_from_markdown()["episodic"] == 0
    assert (_live_semantic(store), _episodes(store)) == rows
    assert _episodes(store, retired=True) == []


# Past the fact's byte bound (three UTF-8 bytes a character), within the episode's length
# bound: whether the migration still offers it to the store shows in what it keeps.
_BIG = "記" * (vm._MAX_VALUE_BYTES // 3 + 1)
_DARK, _SHORT = "I prefer dark mode", "I prefer short answers"
_BIG_PREF, _BIG_NOTE, _BIG_PROJECT = f"I prefer {_BIG}", f"notes: {_BIG}", f"{_BIG}: a name"
assert max(map(len, (_BIG_PREF, _BIG_NOTE, _BIG_PROJECT))) <= vm._EPISODIC_TEXT_MAX


@pytest.mark.parametrize(
    ("name", "lines", "facts", "episodes", "refused", "skipped"),
    [
        # A bullet repeated word for word re-affirms the fact.
        (_PREFS, [_DARK] * 2, {"pref.general": "dark mode"}, [], 0, 0),
        # The fact's own value again later keeps no episode that restates it.
        (_PREFS, [_DARK, _SHORT, _DARK], {"pref.general": "dark mode"}, [_SHORT], 0, 0),
        # A bullet naming its own key restates it: the later value replaces the earlier.
        (_PREFS, ["editor: vim", "editor: neovim"], {"pref.editor": "neovim"}, [], 0, 0),
        # A refused value, last or earlier, is refused and kept as an episode as before;
        # a refused last value leaves the one before it as the fact.
        (_PREFS, [_DARK, _BIG_PREF], {"pref.general": "dark mode"}, [_BIG_PREF], 1, 0),
        (_PREFS, [_BIG_PREF, _DARK], {"pref.general": "dark mode"}, [_BIG_PREF], 1, 0),
        # A refused value before its key's fact is still refused, not a restatement.
        (_PREFS, [_BIG_NOTE, "notes: short"], {"pref.notes": "short"}, [_BIG_NOTE], 1, 0),
        # A refused project before the fact is still skipped, not kept as an episode.
        (_PROJECTS, [_BIG_PROJECT, "Atlas: the dashboard"], {"project.name": "Atlas"}, [], 1, 1),
    ],
    ids=[
        "repeated",
        "fact-value-again",
        "own-key-restated",
        "last-preference-refused",
        "earlier-preference-refused",
        "earlier-own-key-refused",
        "earlier-project-refused",
    ],
)
def test_a_bullet_that_replaces_no_other_value_keeps_no_episode(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    opened: Callable[[VectorMemoryStore], VectorMemoryStore],
    name: str,
    lines: list[str],
    facts: dict[str, str],
    episodes: list[str],
    refused: int,
    skipped: int,
) -> None:
    (_home(tmp_path, monkeypatch) / "workspace" / "memory" / name).write_text(
        "".join(f"- {line}\n" for line in lines), encoding="utf-8"
    )
    store = opened(_store(tmp_path))
    with caplog.at_level(logging.INFO, logger="kiro_crew.vector_memory"):
        counts = store.migrate_from_markdown()
    assert (_live_semantic(store), _episodes(store)) == (facts, episodes)
    logged = [r for r in caplog.records if r.getMessage().startswith("Semantic write rejected")]
    assert (len(logged), counts["skipped"]) == (refused, skipped)
