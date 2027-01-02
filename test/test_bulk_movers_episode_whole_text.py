"""The two bulk movers of episodes compare the whole text before they call a row a repeat.

``import_memory`` replays the episodes of an export file, and ``migrate_from_markdown``
the bullets and paragraphs of the older Markdown files. Each row was a row of its own
where it came from, so both pass ``exact_text`` to the writer: on a Global (V1) store a
row is a text repeat only of a live episode with the same text, not of one that shares
its first 80 characters. Every case drives the real mover on a made-up store under
``tmp_path``. The last cases turn the write-time similarity check on (the repository's
exact index stand-in), where a row that is not a text repeat meets the rule that check
applies to any row.
"""

from __future__ import annotations

import math
from pathlib import Path

import pytest
from test_episodic_dedup_after_faiss_index_drop import _Faiss

from kiro_crew import vector_memory as vm
from kiro_crew.vector_memory import VectorMemoryStore

_PREFIX = (
    "The made-up heron service keeps its nightly batch in three stages that run in a fixed order"
)
_ONE = _PREFIX + " and the first stage loads the ledger"
_TWO = _PREFIX + " and the second stage mails the summary"
_UPPER = _PREFIX.upper() + " and the third stage packs the folder"
_SHORT = _PREFIX + " daily"
_OTHER = "A made-up note on another subject, the orchid team moved its standup to the afternoon"
_ALL = sorted([_ONE, _TWO, _OTHER])
_AXIS = {_ONE: 0, _TWO: 1, _OTHER: 2}
# Cosine 0.95 to [1, 0], above the default dedup threshold (0.88), and cosine 0 to it.
_NEAR, _FAR = [0.95, math.sqrt(1 - 0.95**2)], [0.0, 1.0]


def _store(tmp_path: Path, opened, *, dim: int = 8) -> VectorMemoryStore:
    store = opened(VectorMemoryStore(db_path=tmp_path / "mem.db", embedding_dim=dim))
    store.init()
    return store


def _live(store: VectorMemoryStore) -> list[str]:
    rows = store._fetch_all_locked("SELECT text FROM episodic_memories WHERE is_deleted = 0")
    return sorted(str(row["text"]) for row in rows)


def _file(*texts: str) -> dict:
    return {"episodic": [{"text": text} for text in texts]}


def _counts(episodic: int, skipped: int, semantic: int = 0) -> dict[str, int]:
    return {"semantic": semantic, "episodic": episodic, "skipped": skipped}


def _own_axis(text: str) -> list[float]:
    """One axis a text: no two of the made-up texts are similar."""
    vector = [0.0] * 8
    vector[_AXIS[text]] = 1.0
    return vector


@pytest.mark.parametrize("embedder", [False, True], ids=["no-embedder", "with-an-embedder"])
def test_an_import_writes_two_rows_that_share_their_first_80_characters(
    tmp_path: Path, opened, embedder: bool
) -> None:
    store = _store(tmp_path, opened)
    if embedder:
        store.embed_fn = _own_axis

    counts = store.import_memory(_file(_ONE, _TWO, _OTHER))

    assert (counts, _live(store)) == (_counts(3, 0), _ALL)


def test_an_import_writes_a_row_that_shares_its_first_80_characters_with_a_stored_episode(
    tmp_path: Path, opened
) -> None:
    store = _store(tmp_path, opened)
    assert store.write_episodic(_ONE)

    counts = store.import_memory(_file(_TWO))

    assert (counts, _live(store)) == (_counts(1, 0), sorted([_ONE, _TWO]))


def test_an_import_writes_a_row_whose_first_80_characters_differ_only_in_case(
    tmp_path: Path, opened
) -> None:
    store = _store(tmp_path, opened)

    counts = store.import_memory(_file(_ONE, _UPPER))

    assert (counts, _live(store)) == (_counts(2, 0), sorted([_ONE, _UPPER]))


def test_an_import_skips_a_row_whose_text_a_live_episode_holds(tmp_path: Path, opened) -> None:
    store = _store(tmp_path, opened)

    counts = store.import_memory(_file(_ONE, _ONE, "  " + _ONE + "\n"))

    assert (counts, _live(store)) == (_counts(1, 2), [_ONE])


def test_a_second_import_of_the_same_file_writes_nothing(tmp_path: Path, opened) -> None:
    store = _store(tmp_path, opened)
    store.import_memory(_file(_ONE, _TWO, _OTHER))

    counts = store.import_memory(_file(_ONE, _TWO, _OTHER))

    assert (counts, _live(store)) == (_counts(0, 3), _ALL)


def _memory_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "crew-home"
    (home / "workspace" / "memory" / "history").mkdir(parents=True)
    monkeypatch.setattr(vm, "config_dir", lambda: home)
    return home / "workspace" / "memory"


_STAMPED = "#### 09:00\n" + _ONE + "\n\n#### 10:00\n" + _TWO + "\n\n#### 11:00\n" + _OTHER + "\n"
_BULLETS = "".join(f"- {text}\n" for text in (_ONE, _TWO, _OTHER))


@pytest.mark.parametrize(
    ("name", "body", "facts"),
    [
        ("history/2026-01-05.md", "# 2026-01-05\n\n" + _STAMPED, 0),
        ("preferences.md", "# Preferences\n" + _BULLETS, 0),
        ("projects.md", "# Projects\n- Heron: a made-up service\n" + _BULLETS, 1),
    ],
    ids=["history-paragraphs", "preference-bullets", "project-details"],
)
def test_a_migration_writes_two_rows_that_share_their_first_80_characters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, opened, name: str, body: str, facts: int
) -> None:
    (_memory_dir(tmp_path, monkeypatch) / name).write_text(body, encoding="utf-8", newline="\n")
    store = _store(tmp_path, opened)

    counts = store.migrate_from_markdown()

    assert (counts, _live(store)) == (_counts(3, 0, facts), _ALL)


def test_a_second_migration_writes_no_episode_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, opened
) -> None:
    day = _memory_dir(tmp_path, monkeypatch) / "history" / "2026-01-05.md"
    day.write_text("# 2026-01-05\n\n" + _STAMPED, encoding="utf-8", newline="\n")
    store = _store(tmp_path, opened)
    store.migrate_from_markdown()

    counts = store.migrate_from_markdown()

    assert (counts, _live(store)) == (_counts(0, 3), _ALL)


@pytest.fixture
def similarity_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, opened) -> VectorMemoryStore:
    """A Global store whose writes run the similarity check, as on a host with faiss."""
    monkeypatch.setattr(vm, "faiss", _Faiss, raising=False)
    monkeypatch.setattr(vm, "_HAS_FAISS", True)
    store = _store(tmp_path, opened, dim=2)
    assert store.algorithm_version == "v1" and store._faiss_index is not None
    return store


@pytest.mark.parametrize(
    ("stored", "vector", "counts", "live"),
    [
        (_ONE, _FAR, _counts(1, 0), sorted([_ONE, _TWO])),
        (_ONE, _NEAR, _counts(0, 1), [_ONE]),
        (_SHORT, _NEAR, _counts(1, 0), [_TWO]),
    ],
    ids=["not-similar-is-written", "similar-is-refused", "similar-and-1.2-times-as-long-replaces"],
)
def test_the_similarity_check_judges_a_row_that_only_shares_its_first_80_characters(
    similarity_store: VectorMemoryStore,
    stored: str,
    vector: list[float],
    counts: dict[str, int],
    live: list[str],
) -> None:
    assert similarity_store.write_episodic(stored, embedding=[1.0, 0.0])
    similarity_store.embed_fn = lambda _text: vector

    assert (similarity_store.import_memory(_file(_TWO)), _live(similarity_store)) == (counts, live)
