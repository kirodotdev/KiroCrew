"""V1 episodic dedup refuses a repeat whatever script the episode is written in.

``duplicate_episode_id`` documents the V1 rule as "the same first 80 characters
ignoring case". It lowers the new text with Python's ``str.lower`` (Unicode) but the
stored text with SQLite's ``LOWER()``, which folds ASCII only. Any uppercase letter
outside ASCII in the first 80 characters (a Cyrillic or Greek sentence start, an
``Ü``, an ``É``) makes the two sides differ, so the SAME text is never matched and a
store without FAISS (the stock install: faiss is optional) keeps every repeat.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kiro_crew.vector_memory import EpisodicWriteOutcome, VectorMemoryStore
from kiro_crew.vector_memory_runtime import episodic_write as _episodic_write

REPEATS = [
    "Развернули API на стенде, smoke-тесты прошли успешно.",
    "Über den Release: die Migration lief ohne Fehler durch.",
    "Équipe : la migration de la base est terminée sans erreur.",
    "Η μετάβαση της βάσης ολοκληρώθηκε χωρίς σφάλματα.",
]


def _live_rows(store: VectorMemoryStore) -> int:
    with store._db_lock:
        return store.db.execute(
            "SELECT COUNT(*) FROM episodic_memories WHERE is_deleted = 0"
        ).fetchone()[0]


@pytest.fixture
def store(tmp_path: Path, opened) -> VectorMemoryStore:
    vm = opened(VectorMemoryStore(db_path=tmp_path / "mem.db"))
    vm.init()
    assert vm.algorithm_version == "v1"
    return vm


@pytest.mark.parametrize("text", REPEATS)
def test_writing_the_same_episode_twice_keeps_one_row(store: VectorMemoryStore, text: str) -> None:
    assert store.write_episodic_outcome(text) is EpisodicWriteOutcome.WRITTEN
    second = store.write_episodic_outcome(text)
    rows = _live_rows(store)
    assert second is EpisodicWriteOutcome.DUPLICATE and rows == 1, (
        f"the same episode written twice was answered {second!r} and the store holds "
        f"{rows} live rows; the V1 dedup matches the first 80 characters ignoring case"
    )


@pytest.mark.parametrize("text", REPEATS)
def test_the_dedup_probe_finds_the_stored_episode(store: VectorMemoryStore, text: str) -> None:
    # The pin-a-message route and the provider import ask this probe directly.
    assert store.write_episodic_outcome(text) is EpisodicWriteOutcome.WRITTEN
    assert store.duplicate_episode_id(text) is not None


def test_a_case_variant_of_a_stored_episode_is_a_repeat(store: VectorMemoryStore) -> None:
    assert store.write_episodic_outcome("ÜBER DEN RELEASE: DIE MIGRATION LIEF DURCH.") is (
        EpisodicWriteOutcome.WRITTEN
    )
    assert store.write_episodic_outcome("über den release: die migration lief durch.") is (
        EpisodicWriteOutcome.DUPLICATE
    )


def test_importing_the_same_export_twice_skips_the_second_time(store: VectorMemoryStore) -> None:
    export = {"episodic": [{"text": text} for text in REPEATS]}
    assert store.import_memory(export)["episodic"] == len(REPEATS)
    second = store.import_memory(export)
    assert (second["episodic"], second["skipped"]) == (0, len(REPEATS))
    assert _live_rows(store) == len(REPEATS)


def test_the_pin_route_finds_the_stored_episode(store: VectorMemoryStore) -> None:
    from kiro_crew.dashboard.handlers.pinned_memory import _existing_episode

    text = REPEATS[0]
    assert store.write_episodic_outcome(text) is EpisodicWriteOutcome.WRITTEN
    episode = _existing_episode(store, text)
    assert episode != "" and episode == store.duplicate_episode_id(text)


def test_ascii_repeats_and_distinct_texts_keep_their_answers(store: VectorMemoryStore) -> None:
    text = "Deployed the API to staging and the smoke tests passed."
    assert store.write_episodic_outcome(text) is EpisodicWriteOutcome.WRITTEN
    assert store.write_episodic_outcome(text.upper()) is EpisodicWriteOutcome.DUPLICATE
    assert store.write_episodic_outcome("Развернули другой сервис на стенде.") is (
        EpisodicWriteOutcome.WRITTEN
    )
    assert _live_rows(store) == 2


def test_an_ascii_probe_folds_in_sqlite_and_a_non_ascii_one_in_python(
    store: VectorMemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[object] = []
    lower = _episodic_write._lower_text

    def counting_lower(value):
        calls.append(value)
        return lower(value)

    monkeypatch.setattr(_episodic_write, "_lower_text", counting_lower)
    text = "Deployed the API to staging and the smoke tests passed."
    assert store.write_episodic_outcome(text) is EpisodicWriteOutcome.WRITTEN
    assert store.write_episodic_outcome(text.upper()) is EpisodicWriteOutcome.DUPLICATE
    assert calls == []
    assert store.write_episodic_outcome(REPEATS[0]) is EpisodicWriteOutcome.WRITTEN
    assert store.write_episodic_outcome(REPEATS[0]) is EpisodicWriteOutcome.DUPLICATE
    assert calls
