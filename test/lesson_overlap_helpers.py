"""Shared set-up for the lesson topic-overlap tests: one store, index on or off.

``mode="index"`` builds the resident candidate index (``lesson_candidates``) before
the write under test, so the write takes the index path; ``mode="scan"`` turns the
index off, so the write reads every row (the no-numpy path).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kiro_crew.vector_memory import VectorMemoryStore
from kiro_crew.vector_memory_runtime import lesson_candidates

MODES = ("index", "scan")


def open_store(path: Path, mode: str, monkeypatch: pytest.MonkeyPatch) -> VectorMemoryStore:
    store = VectorMemoryStore(db_path=path)
    store.init()
    if mode == "scan":
        monkeypatch.setattr(lesson_candidates, "candidate_lesson_rows", lambda *a, **k: None)
    else:
        # The first write scans and the second builds the index.
        for warm in ("warm-up rule about kettles", "warm-up rule about teapots"):
            store.write_lesson(warm, source="user_explicit")
    return store


def assert_mode(store: VectorMemoryStore, mode: str) -> None:
    built = lesson_candidates._state(store).index is not None
    assert built is (mode == "index")


def lesson_rules(store: VectorMemoryStore) -> list[str]:
    return sorted(json.loads(e["value_json"])["rule"] for e in store.get_lessons())
