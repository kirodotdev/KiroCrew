"""A follower (a recall child) reads the owner's saved index generation read-only
and keeps what changed since in memory, instead of building its own copy."""

from __future__ import annotations

import hashlib
import os
import time

import pytest
from test_memory_edit import store  # noqa: F401  (the v1 / v2 store fixture)
from test_memory_index_store import _built, _embed, _keys, _seed

from kiro_crew.memory_index import changelog, local
from kiro_crew.memory_index.contract import EmbeddingSpace, IndexDoc, IndexQuery, StoreRef
from kiro_crew.memory_index.store_index import IndexSettings, index_for
from kiro_crew.vector_memory import open_member_database

pytest.importorskip("usearch")
pytestmark = [
    pytest.mark.parametrize("store", ["v2"], indirect=True),
    pytest.mark.skipif(os.name == "nt", reason="Windows readers build their own index"),
]


def _index_files(store) -> dict[str, str]:  # noqa: F811
    """Every file under the store's index directory, by content hash."""
    root = str(store._db_path) + ".index"
    seen = {}
    for folder, _dirs, names in os.walk(root):
        for name in names:
            path = os.path.join(folder, name)
            with open(path, "rb") as handle:
                seen[os.path.relpath(path, root)] = hashlib.sha256(handle.read()).hexdigest()
    return seen


def _follower(store):  # noqa: F811
    """A second handle on the store's file, opened the way a recall child opens it."""
    other = open_member_database(store._db_path, member_id="alice", store_id="member-alice")
    other._index_follower = True
    other._embedding_dim = 3
    other.embed_fn = _embed
    other._index_settings = IndexSettings(mode="on")
    index = index_for(other)
    index._building = True
    index._build()
    assert index._ready, index._failed
    return other, index


def test_a_follower_answers_from_the_saved_generation_and_writes_nothing(store):  # noqa: F811
    _seed(store)
    owner = _built(store)
    owner._backend.save_saved_vectors()
    before = _index_files(store)
    other, index = _follower(store)
    try:
        gen = index._backend._gen
        assert gen.overlay == {} and gen.path is not None, "the saved generation, read-only"
        query = "keep the live checkout clean"
        assert _keys(other._semantic_candidates_v2(query)) == _keys(
            store._semantic_candidates_v2(query)
        )
        assert _index_files(store) == before
    finally:
        other.close()
    assert _index_files(store) == before, "closing a follower saves nothing either"


def test_a_follower_follows_writes_made_after_the_save(store):  # noqa: F811
    _seed(store)
    _built(store)
    other, index = _follower(store)
    try:
        query = "keep the live checkout clean"
        store.delete_semantic("project.checkout", "user_explicit")
        assert (
            store.set_semantic("project.worktree", "one worktree per checkout", 0.8, "taskrunner")
            is None
        )
        followed = _keys(other._semantic_candidates_v2(query))
        assert "project.checkout" not in followed
        assert "project.worktree" in followed
        assert followed == _keys(store._semantic_candidates_v2(query))
        assert index._backend.overlay_size() == 2
    finally:
        other.close()


def test_the_owner_saves_its_vectors_before_it_trims_the_log(store):  # noqa: F811
    _seed(store)
    owner = _built(store)
    assert (
        store.set_semantic("project.worktree", "one worktree per checkout", 0.8, "taskrunner")
        is None
    )
    assert owner._usable() is not None  # caught up: the write is applied, not saved
    gen = owner._backend._gen
    applied = gen.meta("applied_seq")
    assert gen.meta("vectors_seq") != applied
    owner._trim(int(applied))
    assert gen.meta("vectors_seq") == applied
    assert changelog.oldest_seq(store.db) == 0, "the log is trimmed"
    other, index = _follower(store)
    try:
        assert index._backend._gen.overlay == {}, "the save covers the trimmed change"
        assert "project.worktree" in _keys(
            other._semantic_candidates_v2("one worktree per checkout")
        )
    finally:
        other.close()


def test_a_follower_with_nothing_saved_builds_its_own(store):  # noqa: F811
    _seed(store)  # the owner installs the log but never builds an index
    with store._db_lock:
        changelog.install(store.db, store._lineage)
        store.db.commit()
    other, follower = _follower(store)
    try:
        assert follower._backend._gen.overlay is None, "an in-memory build of its own"
        assert follower._backend._gen.path is None
        assert not os.path.exists(str(store._db_path) + ".index")
    finally:
        other.close()


def test_a_follower_that_built_its_own_moves_to_the_owner_save(store, monkeypatch):  # noqa: F811
    from kiro_crew.memory_index import store_index

    monkeypatch.setattr(store_index, "SAVED_PROBE_SECS", 0.0)
    _seed(store)
    with store._db_lock:
        changelog.install(store.db, store._lineage)
        store.db.commit()
    other, follower = _follower(store)
    try:
        assert follower._backend._gen.overlay is None
        _built(store)  # the owner saves its index now
        assert follower._usable() is None, "a rebuild onto the save is scheduled"
        for _ in range(600):  # the scheduled build runs on its own thread
            if not follower._building:
                break
            time.sleep(0.05)  # flake-ok: bounded wait for a background build
        assert follower._backend._gen.overlay == {}, "the owner's save, read-only"
        query = "keep the live checkout clean"
        assert _keys(other._semantic_candidates_v2(query)) == _keys(
            store._semantic_candidates_v2(query)
        )
    finally:
        other.close()


def _doc(ident: str, rel: str, vector: list[float]) -> IndexDoc:
    import struct

    return IndexDoc(
        (rel, ident), rel, struct.pack(f"{len(vector)}f", *vector), "", "", {"rel": rel}
    )


def test_far_overlay_docs_never_hide_a_nearer_saved_one(store, tmp_path):  # noqa: F811
    import struct

    space = EmbeddingSpace(signature="s", dim=2)
    root = tmp_path / "x.index"
    root.mkdir()
    near = [_doc(f"e{i}", "episodic", [1.0, 0.0]) for i in range(40)]
    fact = _doc("fact", "semantic", [0.9, 0.43589])
    name = local.build_generation(str(root), space, iter([*near, fact]), 1)
    (root / "current").write_text(name, encoding="utf-8")
    index = local.LocalIndex()
    index.open(StoreRef(store_id="x", index_dir=None), space, {})
    index.swap(local.open_saved(str(root), space))
    far = [_doc(f"o{i}", "semantic", [-1.0, 0.0]) for i in range(8)]
    index.upsert(far, seq=2)
    query = struct.pack("2f", 1.0, 0.0)
    hits = index.search(IndexQuery("vector", 4, vector=query, filters={"rel": "semantic"}))
    assert hits[0].ident == ("semantic", "fact"), "the saved fact outranks far overlay docs"
    index.close()


def test_moving_off_a_save_deletes_nothing_and_warns_nothing(store, caplog):  # noqa: F811
    _seed(store)
    _built(store)
    other, index = _follower(store)
    try:
        before = _index_files(store)
        saved = index._backend._gen.path
        with caplog.at_level("WARNING", logger="kiro_crew.memory_index.local"):
            index._backend.swap(index._backend.rebuild(iter(()), build_seq=0))
        assert saved.is_dir() and _index_files(store) == before
        assert not [r for r in caplog.records if "refusing to delete" in r.getMessage()]
    finally:
        other.close()


def test_a_follower_never_waits_on_a_save_it_refused(store, monkeypatch):  # noqa: F811
    _seed(store)
    _built(store)
    other, index = _follower(store)
    try:
        calls = []

        def refused():
            calls.append(1)
            return None

        monkeypatch.setattr(index, "_owner_saved", refused)
        assert index._await_owner_save() is None
        assert calls == [1], "a saved but refused generation is not polled again"
    finally:
        other.close()


def test_a_saved_generation_for_another_space_is_not_read(store, tmp_path):  # noqa: F811
    _seed(store)
    owner = _built(store)
    space = owner._space
    root = str(store._db_path) + ".index"
    saved = local.open_saved(root, space)
    assert saved is not None
    saved.gen.close()
    other = type(space)(signature=space.signature + ":other", dim=space.dim)
    assert local.open_saved(root, other) is None
    assert local.open_saved(str(tmp_path / "nothing.index"), space) is None
