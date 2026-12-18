"""A record's incarnation token tells two lives of one id apart.

A fact deleted and later saved again under the same key comes back as the same row
with the same id. A pinned memory refers to one life, so the token must change when a
record comes back to life and must stay the same across an ordinary edit.
"""

from __future__ import annotations

import json
import shutil
from contextlib import closing
from types import SimpleNamespace

import pytest

from kiro_crew import memory_record_metadata, memory_stores
from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.config import loader
from kiro_crew.vector_memory import VectorMemoryStore, create_member_database, open_member_database


@pytest.fixture(params=["v1", "v2"])
def store(tmp_path, monkeypatch, request):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    if request.param == "v2":
        name = "member-alice"
        record = {"memory_version": 2, "owner_member": "alice", "owner_member_id": "alice"}
        directory = tmp_path / "memory_stores" / name
        directory.mkdir(parents=True)
        create_member_database(directory / "memory.db", member_id="alice", store_id=name)
        (tmp_path / "config.json").write_text(
            json.dumps(
                {
                    "memory_stores": {"default": {}, name: record},
                    "agents": {"alice": {"memory_store": name, "member_id": "alice"}},
                }
            ),
            encoding="utf-8",
        )
    else:
        directory = tmp_path
    loader._invalidate_config_cache()
    monkeypatch.setattr(memory_stores, "_DECLARED_MEMO", None)
    if request.param == "v2":
        instance = open_member_database(directory / "memory.db", member_id="alice", store_id=name)
    else:
        instance = VectorMemoryStore(db_path=directory / "memory.db")
        instance.init()
    try:
        yield instance
    finally:
        instance.close()
        loader._invalidate_config_cache()


def _token(store) -> str:
    return memory_record_metadata.incarnation_of(store.db, "key:user.target")


def test_a_new_record_gets_a_token_and_an_edit_keeps_it(store):
    store.set_semantic("user.target", "staging-2", 1.0, "user_explicit")
    first = _token(store)
    assert first

    store.set_semantic("user.target", "staging-3", 1.0, "user_explicit")

    assert _token(store) == first


def test_a_record_saved_again_after_a_delete_gets_a_new_token(store):
    store.set_semantic("user.target", "staging-2", 1.0, "user_explicit")
    first = _token(store)

    store.delete_semantic("user.target", source="user_explicit")
    store.set_semantic("user.target", "something unrelated", 1.0, "user_explicit")

    assert _token(store) not in ("", first)


def test_a_record_with_no_token_reads_as_empty(store):
    assert memory_record_metadata.incarnation_of(store.db, "key:user.never") == ""


def test_a_member_database_made_before_tokens_gets_the_table_and_saves(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    name = "member-bob"
    record = {"memory_version": 2, "owner_member": "bob", "owner_member_id": "bob"}
    directory = tmp_path / "memory_stores" / name
    directory.mkdir(parents=True)
    path = directory / "memory.db"
    create_member_database(path, member_id="bob", store_id=name)
    with sqlite3.connect(path) as db:
        db.execute("DROP TABLE memory_record_incarnation")
    (tmp_path / "config.json").write_text(
        json.dumps(
            {
                "memory_stores": {"default": {}, name: record},
                "agents": {"bob": {"memory_store": name, "member_id": "bob"}},
            }
        ),
        encoding="utf-8",
    )
    loader._invalidate_config_cache()
    monkeypatch.setattr(memory_stores, "_DECLARED_MEMO", None)
    store = open_member_database(path, member_id="bob", store_id=name)
    try:
        assert store.set_semantic("user.target", "staging-2", 1.0, "user_explicit") is None
        assert _token(store)
    finally:
        store.close()
        loader._invalidate_config_cache()


def test_a_write_without_the_table_still_lands():
    db = sqlite3.connect(":memory:")
    memory_record_metadata.ensure_schema(db)
    db.execute("DROP TABLE memory_record_incarnation")
    memory_record_metadata.sync_record(
        db, kind="fact", record_id="user.target", before=None, after={"key": "user.target"}
    )
    assert memory_record_metadata.get_record_metadata(db, "key:user.target")["status"] == "active"
    assert memory_record_metadata.incarnation_of(db, "key:user.target") == ""


def test_a_restored_backup_does_not_repeat_a_token_for_other_content(tmp_path):
    path = tmp_path / "memory.db"
    store = VectorMemoryStore(db_path=path)
    store.init()
    store.close()
    shutil.copyfile(path, tmp_path / "backup.db")
    store = VectorMemoryStore(db_path=path)
    store.init()
    store.set_semantic("user.target", "staging-2", 1.0, "user_explicit")
    pinned = _token(store)
    store.close()
    # Restore the copy taken before the key existed, then save other content under it.
    shutil.copyfile(tmp_path / "backup.db", path)
    for leftover in (tmp_path / "memory.db-wal", tmp_path / "memory.db-shm"):
        if leftover.exists():
            leftover.unlink()
    store = VectorMemoryStore(db_path=path)
    store.init()
    try:
        store.set_semantic("user.target", "something unrelated", 1.0, "user_explicit")
        assert _token(store) not in ("", pinned)
    finally:
        store.close()


def test_an_undelete_keeps_the_life_id(tmp_path):
    store = VectorMemoryStore(db_path=tmp_path / "memory.db")
    store.init()
    try:
        assert store.write_episodic("We shipped the pinned memory preview off by default.")
        (episode,) = store.db.execute("SELECT id FROM episodic_memories").fetchone()
        life = memory_record_metadata.incarnation_of(store.db, episode)
        assert life
        assert store.delete_episodic(episode)
        assert store.restore_episodic(episode)
        assert memory_record_metadata.incarnation_of(store.db, episode) == life
    finally:
        store.close()


def test_a_life_id_is_random_not_derived(store, monkeypatch):
    ids = iter(["aaaa", "bbbb"])
    monkeypatch.setattr(memory_record_metadata, "_new_life_id", lambda: next(ids))
    store.set_semantic("user.target", "staging-2", 1.0, "user_explicit")
    assert _token(store) == "aaaa"
    store.delete_semantic("user.target", source="user_explicit")
    store.set_semantic("user.target", "staging-2", 1.0, "user_explicit")
    assert _token(store) == "bbbb"


def _as_an_older_release(monkeypatch, *, keeps_life_ids: bool = False) -> list[str]:
    """Write as an older release does: the same rows and metadata. 0.14.3 and older keep
    no life id; 0.15.0 and later ones keep it in the table alone and never read the notes."""
    written: list[str] = []

    def begin_life(db, record_id, token):
        if keeps_life_ids:
            written.append(token)
            db.execute(
                "INSERT OR REPLACE INTO memory_record_incarnation VALUES (?, ?)", (record_id, token)
            )

    monkeypatch.setattr(memory_record_metadata, "_begin_life", begin_life)
    return written


@pytest.mark.parametrize("value", ["something unrelated", "staging-2"])
def test_a_record_an_older_release_saves_again_after_a_delete_gets_a_new_token(
    store, monkeypatch, value
):
    store.set_semantic("user.target", "staging-2", 1.0, "user_explicit")
    first = _token(store)
    _as_an_older_release(monkeypatch)

    store.delete_semantic("user.target", source="user_explicit")
    store.set_semantic("user.target", value, 1.0, "user_explicit")
    saved_again = _token(store)
    for _start in range(2):
        with store.db:
            memory_record_metadata.reconcile(store.db, full=True)

    assert saved_again not in ("", first)
    assert _token(store) == saved_again


def test_a_release_that_keeps_life_ids_in_the_table_alone_keeps_the_one_it_writes(
    store, monkeypatch
):
    store.set_semantic("user.target", "staging-2", 1.0, "user_explicit")
    written = _as_an_older_release(monkeypatch, keeps_life_ids=True)

    store.delete_semantic("user.target", source="user_explicit")
    store.set_semantic("user.target", "something unrelated", 1.0, "user_explicit")

    assert _token(store) == written[-1]


def test_an_edit_by_an_older_release_keeps_the_token(store, monkeypatch):
    store.set_semantic("user.target", "staging-2", 1.0, "user_explicit")
    first = _token(store)
    _as_an_older_release(monkeypatch)

    store.set_semantic("user.target", "staging-3", 1.0, "user_explicit")

    assert _token(store) == first


def test_a_failed_read_of_the_notes_never_names_the_ended_life(store, monkeypatch):
    store.set_semantic("user.target", "staging-2", 1.0, "user_explicit")
    ended = _token(store)
    _as_an_older_release(monkeypatch)
    store.delete_semantic("user.target", source="user_explicit")
    store.set_semantic("user.target", "something unrelated", 1.0, "user_explicit")
    current = _token(store)
    assert current and current != ended
    seen = []

    def read(error):
        def execute(sql, params):
            seen.append(sql)
            if error and "memory_record_life_note" in sql:
                raise sqlite3.OperationalError(error)
            return store.db.execute(sql, params)

        db = SimpleNamespace(execute=execute)
        return memory_record_metadata.incarnation_of(db, "key:user.target")

    # One statement reads the notes and the table: no fault fails one and spares the other.
    assert read("") == current
    assert len(seen) == 1 and "memory_record_incarnation" in seen[0]
    # Only a store without the notes reads the table alone.
    assert read("no such table: memory_record_life_note") == ended
    assert read("database is locked") == ""


def test_a_status_written_back_to_active_starts_a_new_life(store):
    store.set_semantic("user.target", "staging-2", 1.0, "user_explicit")
    first = _token(store)

    for status in ("active", "forgotten", "expired"):
        store.db.execute(
            "UPDATE memory_record_meta SET status = ? WHERE record_id = 'key:user.target'",
            (status,),
        )
        assert _token(store) == first
    store.db.execute(
        "UPDATE memory_record_meta SET status = 'active' WHERE record_id = 'key:user.target'"
    )

    assert _token(store) not in ("", first)


@pytest.mark.parametrize("older", [False, True], ids=["this-build", "an-older-release"])
def test_an_undelete_keeps_the_life_id_in_either_store(store, monkeypatch, older):
    assert store.write_episodic("We shipped the pinned memory preview off by default.")
    (episode,) = store.db.execute("SELECT id FROM episodic_memories").fetchone()
    life = memory_record_metadata.incarnation_of(store.db, episode)
    if older:
        _as_an_older_release(monkeypatch)
    assert store.delete_episodic(episode)
    assert store.restore_episodic(episode)
    assert memory_record_metadata.incarnation_of(store.db, episode) == life != ""


def _reopen(path):
    """The next start of the store the ``store`` fixture opened at *path*."""
    if path.parent.name == "member-alice":
        return open_member_database(path, member_id="alice", store_id="member-alice")
    reopened = VectorMemoryStore(db_path=path)
    reopened.init()
    return reopened


def test_a_store_made_before_the_life_triggers_gets_them_when_opened(store, monkeypatch):
    store.set_semantic("user.target", "staging-2", 1.0, "user_explicit")
    store.db.execute("DROP TRIGGER memory_reconcile_new_life")
    store.db.commit()
    first, path = _token(store), store._db_path
    store.close()
    reopened = _reopen(path)
    try:
        _as_an_older_release(monkeypatch)
        reopened.delete_semantic("user.target", source="user_explicit")
        reopened.set_semantic("user.target", "something unrelated", 1.0, "user_explicit")
        assert _token(reopened) not in ("", first)
    finally:
        reopened.close()


def _upload(stage) -> None:
    """What the snapshot upload does with a staged tree; it raises where it refuses."""
    from kiro_crew import snapshot_redact

    report = snapshot_redact.redact_bundle_for_egress(stage)
    assert (report.dropped, report.skipped_unreadable) == ([], [])


def _copy(source, target) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(source)) as src, closing(sqlite3.connect(target)) as dst:
        src.backup(dst)


def test_the_snapshot_upload_takes_every_copy_of_a_store_as_without_the_triggers(
    store, tmp_path, monkeypatch
):
    store.set_semantic("user.target", "staging-2", 1.0, "user_explicit")
    with monkeypatch.context() as older:
        _as_an_older_release(older)
        store.delete_semantic("user.target", source="user_explicit")
        store.set_semantic("user.target", "something unrelated", 1.0, "user_explicit")
    life, path = _token(store), store._db_path
    store.close()
    own = path.relative_to(tmp_path).as_posix()
    copies = {own, "memory_stores/notes/memory.db", "memory_stores/notes/memory-copy.db"}
    copies |= {"workspace/memory-copy.db"}
    for name in copies:
        _copy(path, tmp_path / "stage" / name)

    _upload(tmp_path / "stage")

    for name in copies:
        with closing(sqlite3.connect(tmp_path / "stage" / name)) as db:
            assert memory_record_metadata.incarnation_of(db, "key:user.target") == life
    _copy(tmp_path / "stage" / own, path)  # restored, then its next start
    restored = _reopen(path)
    try:
        assert _token(restored) == life
    finally:
        restored.close()
    _copy(path, tmp_path / "again" / own)
    _upload(tmp_path / "again")


def test_a_copy_that_leaves_the_host_drops_the_triggers_and_its_next_start_restores_them(tmp_path):
    store = VectorMemoryStore(db_path=tmp_path / "memory.db")
    store.init()
    store.close()
    staged = tmp_path / "stage" / "memory.db"
    _copy(tmp_path / "memory.db", staged)

    _upload(tmp_path / "stage")

    with closing(sqlite3.connect(staged)) as db:
        assert not memory_record_metadata.life_trigger_is_current(db)
    restored = VectorMemoryStore(db_path=staged)
    restored.init()
    try:
        assert memory_record_metadata.life_trigger_is_current(restored.db)
    finally:
        restored.close()
