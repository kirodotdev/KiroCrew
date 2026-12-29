"""A Global V1 retirement books its own revision through the V2 helper.

Each tombstone is booked in ``memory_revisions`` in the write's one transaction,
with its ``conflict_retire`` event: the history shows the retirement at the time of
the change, a restore before the next start is booked too, the next start books no
untracked ``legacy_sync`` forget, and a retirement whose booking or event fails
retires nothing, on either version.
"""

from __future__ import annotations

import struct
from datetime import datetime, timezone

import pytest
from member_memory_helpers import declare_v2_store

from kiro_crew import memory_edit, memory_record_metadata, memory_stores
from kiro_crew.vector_memory import VectorMemoryStore, open_member_database
from kiro_crew.vector_memory_constants import _MAX_EPISODIC_RETIRED_PER_WRITE

_CHANGE_AT = datetime(2026, 1, 1, 9, 0, tzinfo=timezone.utc)
_RESTORE_AT = datetime(2026, 1, 1, 10, 0, tzinfo=timezone.utc)
_RESTART_AT = datetime(2026, 1, 2, 9, 0, tzinfo=timezone.utc)


def _open(path):
    store = VectorMemoryStore(db_path=path, embedding_dim=2)
    store.init()
    return store


def _history(store, mem_id):
    return memory_edit.record_history(store, {"kind": "episode", "id": mem_id})["entries"]


def _ops(store, mem_id):
    return [(entry["operation"], entry["source"]) for entry in _history(store, mem_id)]


@pytest.mark.parametrize("episodes", [1, 3, 5])
def test_v1_retirement_books_each_tombstone_as_this_binarys_supersede(
    tmp_path, monkeypatch, episodes
):
    clock = {"now": _CHANGE_AT}

    class _Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock["now"]

    # The record metadata's own clock binding: revisions and reconcile read it.
    monkeypatch.setattr(memory_record_metadata, "datetime", _Clock)
    monkeypatch.setattr(memory_stores, "memory_stores_root", lambda: tmp_path / "stores")
    path = tmp_path / "memory.db"
    store = _open(path)
    try:
        assert store.set_semantic("pref.color", "red", 1, "user_explicit") is None
        for index in range(episodes):
            assert store.write_episodic(f"Deployment {index}: color: red.", defer_embedding=True)
        assert store.write_episodic("Deployment x: color: green.", defer_embedding=True)
        ids = {
            row["text"]: row["id"]
            for row in store.db.execute("SELECT id, text FROM episodic_memories").fetchall()
        }
        restating = [ids[f"Deployment {index}: color: red."] for index in range(episodes)]
        unrelated = ids["Deployment x: color: green."]
        # A changed value runs the V1 heuristic (text fallback: "color: red").
        assert store.set_semantic("pref.color", "blue", 1, "user_explicit") is None
        retired = [row["id"] for row in store.get_retired_episodic()]
        assert len(retired) == min(episodes, _MAX_EPISODIC_RETIRED_PER_WRITE)
        assert set(retired) <= set(restating)

        for mem_id in retired:
            newest = _history(store, mem_id)[0]
            assert (newest["operation"], newest["source"]) == ("supersede", "semantic_update")
            assert datetime.fromisoformat(newest["created_at"]) == _CHANGE_AT
        assert {
            memory_record_metadata.get_record_metadata(store.db, mem_id)["status"]
            for mem_id in retired
        } == {"superseded"}
        # An episode the change does not retire gets no history row from it.
        kept = [mem_id for mem_id in restating if mem_id not in retired] + [unrelated]
        for mem_id in kept:
            assert [op for op, _source in _ops(store, mem_id)] == ["create"]

        # Undo one retirement before any restart: the restore is booked too.
        clock["now"] = _RESTORE_AT
        assert store.restore_episodic(retired[0])
        newest = _history(store, retired[0])[0]
        assert (newest["operation"], newest["source"]) == ("restore", "user_explicit")
        assert datetime.fromisoformat(newest["created_at"]) == _RESTORE_AT
        before_restart = {mem_id: _ops(store, mem_id) for mem_id in retired + kept}
    finally:
        store.close()

    # The next start's reconcile finds nothing this binary left unbooked.
    clock["now"] = _RESTART_AT
    store = _open(path)
    try:
        untracked = store.db.execute(
            "SELECT COUNT(*) FROM memory_revisions WHERE source = 'legacy_untracked'"
        ).fetchone()[0]
        assert untracked == 0
        assert {mem_id: _ops(store, mem_id) for mem_id in retired + kept} == before_restart
        stamps = store.db.execute("SELECT created_at FROM memory_revisions").fetchall()
        assert _RESTART_AT not in {datetime.fromisoformat(row[0]) for row in stamps}
    finally:
        store.close()


def _episode_with_vector(store, text, vector=(1.0, 0.0)):
    assert store.write_episodic(text, defer_embedding=True)
    mem_id = next(r["id"] for r in store.get_episodic_list() if r["text"] == text)
    blob = struct.pack(f"{len(vector)}f", *vector)
    with store._db_lock, store.db:
        store.db.execute(f"UPDATE {store._epi_rel} SET embedding = ? WHERE id = ?", (blob, mem_id))
    store._invalidate_episodic_scoring()
    return mem_id


def test_v1_vector_arm_books_its_retirement_too(tmp_path, monkeypatch):
    monkeypatch.setattr(memory_stores, "memory_stores_root", lambda: tmp_path / "stores")
    store = _open(tmp_path / "memory.db")
    try:
        # No literal "color: red", so only the vector arm (cosine > 0.7) can retire it.
        rephrased = _episode_with_vector(store, "The user went with a crimson theme.", [1.0, 0.0])
        far = _episode_with_vector(store, "The build ran on a Tuesday.", [0.0, 1.0])
        store._retire_stale_episodic_v1(
            "pref.color", "red", query_embedding=[1.0, 0.0], embedding_resolved=True
        )
        assert [row["id"] for row in store.get_retired_episodic()] == [rephrased]
        assert _ops(store, rephrased)[0] == ("supersede", "semantic_update")
        assert [op for op, _source in _ops(store, far)] == ["create"]
    finally:
        store.close()


def test_a_failed_booking_retires_nothing_and_leaves_no_open_transaction(tmp_path, monkeypatch):
    monkeypatch.setattr(memory_stores, "memory_stores_root", lambda: tmp_path / "stores")
    store = _open(tmp_path / "memory.db")
    try:
        assert store.set_semantic("pref.color", "red", 1, "user_explicit") is None
        for index in range(3):
            assert store.write_episodic(f"Deployment {index}: color: red.", defer_embedding=True)
        real_sync = memory_record_metadata.sync_record
        calls = []

        def _fails_on_the_second_episode(db, **kwargs):
            if kwargs.get("operation") == "supersede":
                calls.append(kwargs["record_id"])
                if len(calls) == 2:
                    raise ValueError("booking refused")
            return real_sync(db, **kwargs)

        monkeypatch.setattr(memory_record_metadata, "sync_record", _fails_on_the_second_episode)
        # The semantic write is kept; its retirement is best-effort and rolls back whole.
        assert store.set_semantic("pref.color", "blue", 1, "user_explicit") is None
        assert len(calls) == 2
        assert not store.db.in_transaction
        assert store.get_retired_episodic() == []
        assert len(store.get_episodic_list()) == 3
        assert [e for e in store.get_events() if e["event_type"] == "conflict_retire"] == []
        monkeypatch.setattr(memory_record_metadata, "sync_record", real_sync)
        assert store.set_semantic("pref.size", "large", 1, "user_explicit") is None
    finally:
        store.close()


# Text each version's rule retires for pref.color = red: V1's phrase fallback
# ("color: red") and V2's literal assertion of the full key.
_RESTATING = {"v1": "Deployment {}: color: red.", "v2": "pref.color = red (run {})"}


@pytest.fixture(params=["v1", "v2"])
def either_store(request, tmp_path, monkeypatch):
    monkeypatch.setattr(memory_stores, "memory_stores_root", lambda: tmp_path / "stores")
    if request.param == "v2":
        directory = declare_v2_store(tmp_path, "member-alice")
        store = open_member_database(
            directory / "memory.db", member_id="alice", store_id="member-alice", embedding_dim=2
        )
    else:
        store = _open(tmp_path / "memory.db")
    assert store.algorithm_version == request.param
    try:
        yield store
    finally:
        store.close()


def _ranked(store):
    return {r["id"] for r in store.search_episodic([1.0, 0.0], "", limit=10, mmr=False)}


def test_an_unwritten_retirement_event_rolls_the_whole_retirement_back(either_store, monkeypatch):
    store = either_store
    template = _RESTATING[store.algorithm_version]
    ids = {_episode_with_vector(store, template.format(index)) for index in range(3)}
    assert _ranked(store) == ids
    revisions = store.db.execute("SELECT COUNT(*) FROM memory_revisions").fetchone()[0]
    # Only the retirement's event INSERT fails; every other write still lands.
    store.db.execute(
        "CREATE TEMP TRIGGER refuse_conflict_retire BEFORE INSERT ON memory_events "
        "WHEN NEW.event_type = 'conflict_retire' BEGIN SELECT RAISE(ABORT, 'refused'); END"
    )

    def retire():
        store._retire_stale_episodic("pref.color", "red", embedding_resolved=True)

    with pytest.raises(RuntimeError, match="conflict_retire event INSERT failed"):
        retire()

    assert not store.db.in_transaction
    deleted = "SELECT COUNT(*) FROM episodic_memories WHERE is_deleted = 1"
    assert store.db.execute(deleted).fetchone()[0] == 0
    assert store.db.execute("SELECT COUNT(*) FROM memory_revisions").fetchone()[0] == revisions
    assert store.get_retired_episodic() == []
    assert _ranked(store) == ids

    # The same retirement with its event written lands whole, and the scoring set
    # is dropped inside the transaction, before any reader can see the tombstones.
    store.db.execute("DROP TRIGGER refuse_conflict_retire")
    invalidate, open_at_call = store._invalidate_episodic_scoring, []

    def recording():
        open_at_call.append(store.db.in_transaction)
        invalidate()

    monkeypatch.setattr(store, "_invalidate_episodic_scoring", recording)
    retire()
    assert open_at_call == [True]
    assert {row["id"] for row in store.get_retired_episodic()} == ids
    assert _ranked(store) == set()
