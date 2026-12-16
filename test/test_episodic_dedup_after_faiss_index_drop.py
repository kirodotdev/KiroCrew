"""A V1 store keeps deduplicating episodes by vector after its FAISS index is dropped.

With ``faiss`` installed, a V1 write refuses a paraphrase of a live episode, or merges a
longer one into it, by searching the in-memory FAISS index. A restore, an edit, a model swap,
a rollback or another connection's commit drops that index or leaves it stale, and nothing in
a long-lived store rebuilt it. A forgotten or replaced episode keeps its vector in the index
until the next rebuild, so the dedup also has to read past any number of those that sit
nearer than the live episode. FAISS is replaced by an exact inner-product stand-in (numpy).
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pytest

from kiro_crew import vector_memory as vm
from kiro_crew.vector_memory import EpisodicWriteOutcome, VectorMemoryStore

FIRST = "Ran the full test suite on the auth service and every test passed."
PARAPHRASE = "The auth service test suite ran in full; all of its tests passed."
LONGER = (
    "The full auth service test suite ran this morning, and every one of its 412 tests "
    "passed on the first try."
)
OTHER = "Moved the team standup from Monday to Tuesday at ten."
COSINE = 0.95  # above the default dedup threshold (0.88)
DUPLICATE, WRITTEN = EpisodicWriteOutcome.DUPLICATE, EpisodicWriteOutcome.WRITTEN
NEAR_FIRST = [COSINE, math.sqrt(1 - COSINE**2)]
HALVED = "UPDATE episodic_memories SET importance = importance / 2"
EDIT = "UPDATE episodic_memories SET text = 'Edited.', embedding = NULL WHERE text LIKE 'Ran%'"
KEPT = (WRITTEN, ["Edited.", OTHER, PARAPHRASE])  # the paraphrase lands beside the edit


class _Index:
    """``faiss.IndexFlatIP``: exact inner product over the added rows."""

    def __init__(self, dim: int) -> None:
        self.dim = dim
        self.rows = np.zeros((0, dim), dtype=np.float32)

    @property
    def ntotal(self) -> int:
        return int(self.rows.shape[0])

    def add(self, vectors) -> None:
        self.rows = np.vstack(
            [self.rows, np.asarray(vectors, dtype=np.float32).reshape(-1, self.dim)]
        )

    def search(self, query, k: int):
        sims = self.rows @ np.asarray(query, dtype=np.float32).reshape(-1)
        order = np.argsort(-sims, kind="stable")[:k]
        distances = np.full((1, k), -3.4e38, dtype=np.float32)
        indices = np.full((1, k), -1, dtype=np.int64)
        distances[0, : len(order)] = sims[order]
        indices[0, : len(order)] = order
        return distances, indices


class _Faiss:
    # No test writes the 100 episodes that save the index, so nothing reads one back.
    IndexFlatIP = _Index


@pytest.fixture
def store(tmp_path: Path, monkeypatch, opened):
    monkeypatch.setattr(vm, "faiss", _Faiss, raising=False)
    monkeypatch.setattr(vm, "_HAS_FAISS", True)
    tier = opened(VectorMemoryStore(db_path=tmp_path / "memory.db", embedding_dim=2))
    tier.init()
    assert tier.algorithm_version == "v1" and tier._faiss_index is not None
    return tier


def _live(store: VectorMemoryStore) -> list[str]:
    with store._db_lock:
        rows = store.db.execute("SELECT text FROM episodic_memories WHERE is_deleted = 0")
        return sorted(row[0] for row in rows.fetchall())


def _id_of(store: VectorMemoryStore, text: str) -> str:
    with store._db_lock:
        return store.db.execute(
            "SELECT id FROM episodic_memories WHERE text = ?", (text,)
        ).fetchone()[0]


def _write_two_and_restore_one(store: VectorMemoryStore) -> None:
    assert store.write_episodic_outcome(FIRST, embedding=[1.0, 0.0]) is WRITTEN
    assert store.write_episodic_outcome(OTHER, embedding=[0.0, 1.0]) is WRITTEN
    # A person forgets OTHER and then restores it from the Memory page.
    other = _id_of(store, OTHER)
    assert store.delete_episodic(other)
    assert store.restore_episodic(other)


def test_a_paraphrase_is_refused_after_an_episode_is_restored(store) -> None:
    _write_two_and_restore_one(store)

    outcome = store.write_episodic_outcome(PARAPHRASE, embedding=NEAR_FIRST)

    assert (outcome, _live(store)) == (DUPLICATE, sorted([FIRST, OTHER]))


def test_a_paraphrase_is_refused_after_another_connection_commits(store, tmp_path) -> None:
    from kiro_crew import memory_disk

    assert store.write_episodic_outcome(FIRST, embedding=[1.0, 0.0]) is WRITTEN
    assert store.write_episodic_outcome(OTHER, embedding=[0.0, 1.0]) is WRITTEN
    assert store.delete_episodic(_id_of(store, OTHER))
    # The daily reclaim clears the tombstone's vector on its own connection, and the
    # next turn's recall sees that commit and drops the index.
    assert memory_disk.purge_tombstone_vectors(tmp_path / "memory.db") == 1
    store.search_episodic([1.0, 0.0], limit=3)

    outcome = store.write_episodic_outcome(PARAPHRASE, embedding=NEAR_FIRST)

    assert (outcome, _live(store)) == (DUPLICATE, [FIRST])


def test_a_paraphrase_of_an_episode_another_connection_wrote_is_refused(store, tmp_path) -> None:
    assert store.write_episodic_outcome(OTHER, embedding=[0.0, 1.0]) is WRITTEN
    # Another process (a CLI import, the consolidation write child) writes FIRST on its
    # own connection. This store's index stays loaded, without FIRST, until a search.
    writer = VectorMemoryStore(db_path=tmp_path / "memory.db", embedding_dim=2)
    writer.init()
    try:
        assert writer.write_episodic_outcome(FIRST, embedding=[1.0, 0.0]) is WRITTEN
    finally:
        writer.close()
    assert store._faiss_index is not None

    outcome = store.write_episodic_outcome(PARAPHRASE, embedding=NEAR_FIRST)

    assert (outcome, _live(store)) == (DUPLICATE, sorted([FIRST, OTHER]))


def test_a_longer_paraphrase_replaces_the_shorter_one_after_a_restore(store) -> None:
    _write_two_and_restore_one(store)

    outcome = store.write_episodic_outcome(LONGER, embedding=NEAR_FIRST)

    assert (outcome, _live(store)) == (WRITTEN, sorted([LONGER, OTHER]))


@pytest.mark.parametrize(
    ("seam", "change", "expected"),
    [("add", HALVED, (DUPLICATE, [OTHER, FIRST])), ("add", EDIT, KEPT), ("search", EDIT, KEPT)],
    ids=["another-change", "owner-edit", "owner-edit-during-search"],
)
def test_the_dedup_sees_a_concurrent_commit(store, monkeypatch, seam, change, expected) -> None:
    _write_two_and_restore_one(store)
    # The store's own SQLite library: two copies of SQLite in one process share no locks.
    outside = vm.sqlite3.connect(str(store._db_path), timeout=0)
    original, landed, before = getattr(_Index, seam), [], store._sqlite_data_version()

    def commit_first(index: _Index, *args):  # during the rebuild's add, or the dedup's search
        if not landed:  # in WAL, the rebuild's read snapshot holds no other writer back
            outside.execute(change)
            outside.commit()
            landed.append(True)
        return original(index, *args)

    monkeypatch.setattr(_Index, seam, commit_first)
    try:
        outcome = store.write_episodic_outcome(PARAPHRASE, embedding=NEAR_FIRST)
    finally:
        outside.close()
    assert landed and store._sqlite_data_version() != before, "no commit landed"
    assert (outcome, _live(store)) == expected


def test_a_failed_rebuild_still_writes_the_episode(store, monkeypatch) -> None:
    _write_two_and_restore_one(store)

    def refuse(index: _Index, vectors) -> None:
        raise MemoryError("no room for the index")

    # The restore dropped the index; the rebuild fails after it made a new one.
    monkeypatch.setattr(_Index, "add", refuse)
    outcome = store.write_episodic_outcome(PARAPHRASE, embedding=NEAR_FIRST)

    assert outcome is WRITTEN
    assert _live(store) == sorted([FIRST, OTHER, PARAPHRASE])
    assert store._faiss_index is None and store._faiss_id_map == []


@pytest.mark.parametrize("written", [False, True], ids=["empty-store", "after-a-restore"])
def test_a_vector_the_index_cannot_hold_is_written_without_a_rebuild(store, written) -> None:
    if written:
        _write_two_and_restore_one(store)
    store._faiss_index = None
    # Three wide in a two-wide store: an index built for it could neither search nor add it.
    outcome = store.write_episodic_outcome(PARAPHRASE, embedding=[0.6, 0.0, 0.8])

    assert (outcome, store._faiss_index) == (WRITTEN, None)
    assert PARAPHRASE in _live(store)


def test_an_index_without_a_stamp_keeps_the_dedup(store, monkeypatch) -> None:
    assert store.write_episodic_outcome(FIRST, embedding=[1.0, 0.0]) is WRITTEN
    # No stamp and no faiss to rebuild: the write uses the index as the search does.
    monkeypatch.setattr(vm, "_HAS_FAISS", False)
    store._faiss_data_version = None

    outcome = store.write_episodic_outcome(PARAPHRASE, embedding=NEAR_FIRST)

    assert (outcome, _live(store)) == (DUPLICATE, [FIRST])


def _forget_nearer_phrasings(store: VectorMemoryStore, count: int) -> None:
    # Each phrasing is written, then forgotten from the Memory page: its vector stays in
    # the index at [1, 0], nearer to the restatements below than FIRST at NEAR_FIRST is.
    for n in range(count):
        text = f"Old note {n}: the auth service suite ran and passed"
        assert store.write_episodic_outcome(text, embedding=[1.0, 0.0]) is WRITTEN
        assert store.delete_episodic(_id_of(store, text))


@pytest.mark.parametrize("count", [5, 12], ids=["five", "twelve"])
def test_forgotten_phrasings_nearer_than_the_live_episode_do_not_hide_it(store, count) -> None:
    _forget_nearer_phrasings(store, count)
    assert store.write_episodic_outcome(FIRST, embedding=NEAR_FIRST) is WRITTEN
    assert store._faiss_index.ntotal == count + 1

    outcome = store.write_episodic_outcome(PARAPHRASE, embedding=[1.0, 0.0])

    assert (outcome, _live(store)) == (DUPLICATE, [FIRST])


def test_rewrites_that_replaced_each_other_do_not_hide_the_last_one(store) -> None:
    # Each rewrite is over 1.2 times longer than the one before, so it replaces it and
    # leaves the replaced row's vector behind: five of them, nearer than the last.
    texts = [
        f"Rewrite {n}: the auth service suite passed" + ", noted again" * (2**n - 1)
        for n in range(6)
    ]
    for n, text in enumerate(texts):
        vector = NEAR_FIRST if n == len(texts) - 1 else [1.0, 0.0]
        assert store.write_episodic_outcome(text, embedding=vector) is WRITTEN
    assert (_live(store), store._faiss_index.ntotal) == ([texts[-1]], 6)

    outcome = store.write_episodic_outcome("The auth suite passed again", embedding=[1.0, 0.0])

    assert (outcome, _live(store)) == (DUPLICATE, [texts[-1]])


def test_an_episode_only_forgotten_ones_resemble_is_written(store) -> None:
    _forget_nearer_phrasings(store, 5)

    assert store.write_episodic_outcome(FIRST, embedding=[1.0, 0.0]) is WRITTEN
    assert store.write_episodic_outcome(OTHER, embedding=[0.0, 1.0]) is WRITTEN
    assert _live(store) == sorted([FIRST, OTHER])


def test_the_dedup_holds_while_the_index_was_never_dropped(store) -> None:
    # Control: the same two writes on a store whose index is still the loaded one.
    assert store.write_episodic_outcome(FIRST, embedding=[1.0, 0.0]) is WRITTEN
    assert store.write_episodic_outcome(PARAPHRASE, embedding=NEAR_FIRST) is DUPLICATE
    assert _live(store) == [FIRST]
