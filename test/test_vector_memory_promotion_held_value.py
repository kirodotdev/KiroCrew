"""Promotion never replaces a value another cluster, an earlier pass or a person put on a key.

Every "user prefers ..." cluster infers ``pref.general`` and every tool fact of a project
infers one ``project.<name>.tool``, and a promoted cluster's episodes are tombstoned. A
cluster whose key holds a different value keeps its episodes instead.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path

import pytest

from kiro_crew import vector_memory as vm
from kiro_crew.vector_memory import VectorMemoryStore

pytestmark = pytest.mark.skipif(not vm._HAS_NUMPY, reason="clustering needs numpy")

_DIM = 8
_COUNT = 5  # episodes per preference, and the promotion threshold
_TABS = "user prefers tabs over spaces in every repository"
_DARK = "user prefers dark mode across every dashboard surface"


def _family_embed(text: str) -> list[float]:
    """One unit vector per preference, so each preference is its own cluster."""
    vector = [0.0] * _DIM
    vector[0 if "tabs" in text else 1 if "dark" in text else 2] = 1.0
    return vector


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, opened) -> VectorMemoryStore:
    # Every member of a family has one vector, which FAISS's near-duplicate check drops.
    monkeypatch.setattr(vm, "_HAS_FAISS", False)
    return _open(tmp_path / "mem.db", opened)


def _open(db_path: Path, opened) -> VectorMemoryStore:
    store = opened(VectorMemoryStore(db_path=db_path, embedding_dim=_DIM))
    store.init()
    store._dedup_threshold = 1.01  # identical vectors are kept as separate episodes
    store.embed_fn = _family_embed
    return store


def _write(store: VectorMemoryStore, statement: str) -> None:
    for i in range(_COUNT):
        assert store.write_episodic(f"Note {i}: {statement}")


def _live(store: VectorMemoryStore, word: str) -> int:
    row = store.db.execute(
        "SELECT COUNT(*) FROM episodic_memories WHERE is_deleted = 0 AND text LIKE ?",
        (f"%{word}%",),
    ).fetchone()
    return row[0]


def _held(store: VectorMemoryStore) -> str:
    entry = store.get_semantic("pref.general")
    assert entry is not None
    return entry["value_json"]


def test_a_second_preference_keeps_its_episodes(store: VectorMemoryStore) -> None:
    _write(store, _TABS)
    _write(store, _DARK)

    assert store.promote_episodic_patterns(min_count=_COUNT) == 1

    assert "dark mode" in _held(store)
    assert _live(store, "dark mode") == 0
    # The other preference is still in memory: none of its episodes was tombstoned or retired.
    assert _live(store, "tabs") == _COUNT
    assert store.get_retired_episodic() == []


def test_a_value_held_before_the_pass_stays_and_is_skipped_quietly(
    store: VectorMemoryStore, caplog: pytest.LogCaptureFixture
) -> None:
    assert store.set_semantic("pref.general", "vim keybindings", 0.85, "migration") is None
    _write(store, _DARK)

    with caplog.at_level(logging.INFO, logger="kiro_crew.vector_memory"):
        assert store.promote_episodic_patterns(min_count=_COUNT) == 0
        assert store.promote_episodic_patterns(min_count=_COUNT) == 0

    assert "vim keybindings" in _held(store)
    assert _live(store, "dark mode") == _COUNT
    ours = [
        r
        for r in caplog.records
        if r.name == "kiro_crew.vector_memory" and r.thread == threading.get_ident()
    ]
    warnings = [r.getMessage() for r in ours if r.levelno == logging.WARNING]
    assert len([m for m in warnings if "Promotion skipped pref.general" in m]) == 1, warnings
    summaries = [r.getMessage() for r in ours if "promoted," in r.getMessage()]
    assert summaries == ["Promotion pass: 0 promoted, 1 skipped"] * 2


def test_a_value_a_person_set_is_still_recorded_as_a_conflict(store: VectorMemoryStore) -> None:
    """The store refuses this one itself, and its event feeds the dashboard's rejection counts."""
    assert store.set_semantic("pref.general", "vim keybindings", 1.0, "user_explicit") is None
    _write(store, _DARK)

    assert store.promote_episodic_patterns(min_count=_COUNT) == 0

    assert "vim keybindings" in _held(store)
    assert _live(store, "dark mode") == _COUNT
    events = store.db.execute(
        "SELECT source FROM memory_events WHERE event_type = 'conflict_skip'"
    ).fetchall()
    assert [row[0] for row in events] == ["promotion"]


def test_the_kept_preference_does_not_depend_on_write_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, opened
) -> None:
    monkeypatch.setattr(vm, "_HAS_FAISS", False)
    held = []
    for name, order in (("first", (_TABS, _DARK)), ("second", (_DARK, _TABS))):
        store = _open(tmp_path / f"{name}.db", opened)
        for statement in order:
            _write(store, statement)
        assert store.promote_episodic_patterns(min_count=_COUNT) == 1
        held.append(_held(store))

    assert held[0] == held[1]


def test_a_value_written_after_the_read_is_not_replaced(
    store: VectorMemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another writer lands between promotion's read of the key and its write."""
    _write(store, _DARK)
    write = store.set_semantic

    def write_after_another(key, value, *args, **kwargs):
        assert write(key, "vim keybindings", 0.9, "promotion") is None
        return write(key, value, *args, **kwargs)

    monkeypatch.setattr(store, "set_semantic", write_after_another)

    assert store.promote_episodic_patterns(min_count=_COUNT) == 0

    assert "vim keybindings" in _held(store)
    assert _live(store, "dark mode") == _COUNT


def test_a_blank_held_value_is_repaired(store: VectorMemoryStore) -> None:
    """A blank row from before the write gate refused one is the store's to replace."""
    store.db.execute(
        "INSERT INTO semantic_memory (key, value_json, confidence, source, created_at,"
        " updated_at) VALUES ('pref.general', '\"   \"', 0.85, 'migration', 'x', 'x')"
    )
    store.db.commit()
    _write(store, _DARK)

    assert store.promote_episodic_patterns(min_count=_COUNT) == 1

    assert "dark mode" in _held(store)


def test_a_cluster_restating_the_held_value_still_promotes(store: VectorMemoryStore) -> None:
    assert (
        store.set_semantic("pref.general", f"Note {_COUNT - 1}: {_DARK}", 0.9, "promotion") is None
    )
    _write(store, _DARK)

    assert store.promote_episodic_patterns(min_count=_COUNT) == 1

    assert _live(store, "dark mode") == 0
