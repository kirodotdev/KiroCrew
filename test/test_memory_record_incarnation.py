"""A record's incarnation token tells two lives of one id apart.

A fact deleted and later saved again under the same key comes back as the same row
with the same id. A pinned memory refers to one life, so the token must change when a
record comes back to life and must stay the same across an ordinary edit.
"""

from __future__ import annotations

import json
import shutil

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
