"""Accepted-work rows in tasks.db: idempotent insert, compare-and-set, filters, purge, storage."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Iterator

import pytest

from kiro_crew.taskq.store import TaskStore, TaskStoreUnavailable, WorkRow, release_work_bytes


@pytest.fixture
def store(tmp_path: Path) -> Iterator[TaskStore]:
    s = TaskStore(tmp_path / "tasks.db", network_fs=False).open()
    try:
        yield s
    finally:
        s.close()


def _row(work_id: str = "w1", **kw: object) -> WorkRow:
    base: dict[str, object] = dict(
        work_id=work_id,
        scope=f"scope-{work_id}",
        budget_key="p1",
        session_key="chat-1",
        state="queued",
        revision=0,
        accepted_at=100.0,
        updated_at=100.0,
        record_json='{"v":0}',
        payload_json='{"prompt":"hi"}',
    )
    base.update(kw)
    return WorkRow(**base)  # type: ignore[arg-type]


def test_tables_exist_on_open(tmp_path: Path) -> None:
    s = TaskStore(tmp_path / "tasks.db", network_fs=False).open()
    s.close()
    conn = sqlite3.connect(tmp_path / "tasks.db")
    counts = [
        conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        for t in ("accepted_work", "principal_storage")
    ]
    conn.close()
    assert counts == [0, 0]


def test_insert_is_idempotent_on_scope(store: TaskStore) -> None:
    first, inserted = store.work_insert_or_get(_row("w1"))
    assert inserted and first == _row("w1")
    again, inserted = store.work_insert_or_get(_row("w2", scope="scope-w1"))
    assert not inserted
    assert again.work_id == "w1"
    assert store.work_by_scope("scope-w1") == "w1"
    assert store.work_by_scope("missing") is None
    assert store.work_get("w2") is None


def test_duplicate_work_id_is_a_store_error(store: TaskStore) -> None:
    store.work_insert_or_get(_row("w1"))
    with pytest.raises(TaskStoreUnavailable):
        store.work_insert_or_get(_row("w1", scope="other"))


def test_compare_and_set_refuses_a_stale_revision(store: TaskStore) -> None:
    store.work_insert_or_get(_row("w1"))
    assert store.work_compare_and_set(
        "w1", expected_revision=0, state="running", revision=1, updated_at=110.0, record_json="{}"
    )
    assert not store.work_compare_and_set(
        "w1", expected_revision=0, state="failed", revision=1, updated_at=120.0, record_json="{}"
    )
    got = store.work_get("w1")
    assert got is not None and got.state == "running" and got.revision == 1
    assert got.payload_json == '{"prompt":"hi"}'
    assert store.work_compare_and_set(
        "w1",
        expected_revision=1,
        state="completed",
        revision=2,
        updated_at=130.0,
        record_json="{}",
        clear_payload=True,
    )
    got = store.work_get("w1")
    assert got is not None and got.payload_json is None and got.updated_at == 130.0


def test_rows_filter_and_order(store: TaskStore) -> None:
    store.work_insert_or_get(_row("b", accepted_at=200.0, budget_key="p2"))
    store.work_insert_or_get(_row("a", accepted_at=100.0, session_key="chat-2"))
    store.work_insert_or_get(_row("c", accepted_at=300.0, state="running"))
    assert [r.work_id for r in store.work_rows()] == ["a", "b", "c"]
    assert [r.work_id for r in store.work_rows(states=["running"])] == ["c"]
    assert store.work_rows(states=[]) == []
    assert [r.work_id for r in store.work_rows(session_key="chat-2")] == ["a"]
    assert [r.work_id for r in store.work_rows(budget_key="p2")] == ["b"]
    assert [r.work_id for r in store.work_rows(limit=1)] == ["a"]


def test_purge_removes_only_old_rows_in_named_states(store: TaskStore) -> None:
    store.work_insert_or_get(_row("old", state="completed", updated_at=10.0))
    store.work_insert_or_get(_row("new", state="completed", updated_at=500.0))
    store.work_insert_or_get(_row("live", state="running", updated_at=10.0))
    assert store.work_purge(states=[], updated_before=1000.0) == 0
    assert store.work_purge(states=["completed"], updated_before=100.0) == 1
    assert {r.work_id for r in store.work_rows()} == {"new", "live"}


def test_storage_bytes_follow_the_kept_rows(store: TaskStore) -> None:
    assert store.storage_bytes("p1") == 0
    store.work_insert_or_get(_row("a", request_bytes=100, state="completed", updated_at=10.0))
    store.work_insert_or_get(_row("b", request_bytes=50, session_key="chat-2"))
    store.work_insert_or_get(_row("c", request_bytes=7, budget_key="p2"))
    # A replay of a stored scope counts nothing more.
    store.work_insert_or_get(_row("d", request_bytes=50, scope="scope-b"))
    assert (store.storage_bytes("p1"), store.storage_bytes("p2")) == (150, 7)
    assert store.work_purge(states=["completed"], updated_before=100.0) == 1
    assert store.storage_bytes("p1") == 50
    release_work_bytes(store, lambda key: key == "chat-2")
    assert (store.storage_bytes("p1"), store.storage_bytes("p2")) == (0, 7)
    assert store.work_get("b") is not None


def test_release_work_bytes_reports_a_store_error(store: TaskStore) -> None:
    store.work_insert_or_get(_row("a", request_bytes=9))
    store._c().execute(
        "CREATE TRIGGER refuse BEFORE UPDATE ON accepted_work BEGIN SELECT RAISE(ABORT, 'no'); END"
    )
    with pytest.raises(TaskStoreUnavailable):
        release_work_bytes(store, lambda key: True)
    assert store.storage_bytes("p1") == 9


def test_a_store_from_before_the_bytes_column_gains_it_on_open(tmp_path: Path) -> None:
    path = tmp_path / "tasks.db"
    TaskStore(path, network_fs=False).open().close()
    conn = sqlite3.connect(path)
    conn.execute("DROP INDEX accepted_work_bytes")
    conn.execute("ALTER TABLE accepted_work DROP COLUMN request_bytes")
    # The lifetime total an earlier build kept: over any limit, and never credited.
    conn.execute("INSERT INTO principal_storage VALUES('p1', 99999999999, 1)")
    conn.execute(
        "INSERT INTO accepted_work(work_id, scope, budget_key, session_key, state, revision, "
        "accepted_at, updated_at, record_json) VALUES('old','s','p1','chat-1','queued',0,1,1,'{}')"
    )
    conn.commit()
    conn.close()
    reopened = TaskStore(path, network_fs=False).open()
    try:
        old = reopened.work_get("old")
        assert old is not None and old.request_bytes == 0
        assert reopened.storage_bytes("p1") == 0
        reopened.work_insert_or_get(_row("new", request_bytes=5))
        assert reopened.storage_bytes("p1") == 5
    finally:
        reopened.close()
