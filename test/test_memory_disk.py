"""Memory stops spending disk on bytes nobody reads, and deletes nothing a person can use.

Pinned below:

* An old V1 backup is compressed, still lists with its stamp, and restores to the
  same rows; the newest stays a plain database.
* A compressed copy that does not verify never replaces its original, and one that
  does not decode is refused at restore.
* A deleted row loses its vector and keeps its id, text, tombstone and events; a
  live row keeps its vector; a restored row is queued for a new one.
"""

from __future__ import annotations

import gzip
import json
import os
import struct
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import pytest

from kiro_crew import memory_backup as mb
from kiro_crew import memory_disk, memory_schema
from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.memory_stores import DEFAULT_MEMORY_STORE, resolve_store_path
from kiro_crew.vector_memory import VectorMemoryStore

pytestmark = pytest.mark.xdist_group("memory_backup")

_DAY = datetime(2026, 11, 1, 12, 0, 0, tzinfo=timezone.utc)
_VECTOR = struct.pack("<8f", *range(8))


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A data home declaring only the default store."""
    import kiro_crew.config.paths as paths
    from kiro_crew import memory_stores
    from kiro_crew.config.loader import _invalidate_config_cache

    resolved = tmp_path.resolve()
    (resolved / "config.json").write_text(json.dumps({"memory_stores": {}}), encoding="utf-8")
    monkeypatch.setenv("KIROCREW_HOME", str(resolved))
    monkeypatch.setattr(paths, "_resolved_home", None, raising=False)
    monkeypatch.setattr(paths, "_config_dir_memo", None, raising=False)
    monkeypatch.setattr(memory_stores, "_DECLARED_MEMO", None, raising=False)
    _invalidate_config_cache()
    return resolved


@pytest.fixture
def store(home: Path):
    vectors = VectorMemoryStore()
    vectors.init()
    try:
        yield vectors
    finally:
        vectors.close()


def _keys(db_file: Path) -> set[str]:
    with closing(sqlite3.connect(f"file:{db_file}?mode=ro", uri=True)) as db:
        return {k for (k,) in db.execute("SELECT key FROM semantic_memory WHERE is_deleted = 0")}


def _daily_backups(store: VectorMemoryStore, days: int) -> list[Path]:
    """One backup per day, each after a new fact, oldest first."""
    src = resolve_store_path(DEFAULT_MEMORY_STORE)
    taken = []
    for day in range(days):
        store.set_semantic(f"project.day{day}", f"v{day}", 1.0, "user_explicit")
        backup = mb.backup_store(src, now=_DAY + timedelta(days=day))
        assert backup is not None
        taken.append(backup)
    return taken


class TestOldBackupsAreCompressed:
    def test_all_but_the_newest_become_gzip_and_keep_their_stamps(self, store) -> None:
        src = resolve_store_path(DEFAULT_MEMORY_STORE)
        first, second, newest = _daily_backups(store, 3)
        now = _DAY + timedelta(days=3)
        assert mb.compress_old_backups(src, now=now) > 0
        listed = mb.list_backups(src, stamped_only=True)
        assert [p.name for p in listed] == [
            newest.name,
            second.name + mb.COMPRESSED_SUFFIX,
            first.name + mb.COMPRESSED_SUFFIX,
        ]
        assert not first.exists() and not second.exists()
        assert [mb.snapshot_time(p) for p in listed] == [
            _DAY + timedelta(days=d) for d in (2, 1, 0)
        ]
        assert sorted(p.name for p in mb.backup_dir_for(src).iterdir()) == sorted(
            p.name for p in listed
        )
        # A second pass finds nothing left to do.
        assert mb.compress_old_backups(src, now=now) == 0

    def test_a_compressed_backup_restores_the_rows_it_was_taken_with(self, home, store) -> None:
        src = resolve_store_path(DEFAULT_MEMORY_STORE)
        first, _newest = _daily_backups(store, 2)
        expected = _keys(first)
        mb.compress_old_backups(src, now=_DAY + timedelta(days=2))
        packed = first.with_name(first.name + mb.COMPRESSED_SUFFIX)
        assert packed.is_file()
        store.set_semantic("project.later", "after every backup", 1.0, "user_explicit")
        mb.restore_from_backup(packed)
        # The unpacked source is gone once the stage is written.
        assert not list(mb.backup_dir_for(src).glob(".*.partial*"))
        store.close()
        assert mb.apply_pending_member_restores() == {DEFAULT_MEMORY_STORE: mock.ANY}
        assert _keys(src) == expected == {"project.day0"}

    def test_a_copy_that_does_not_verify_keeps_the_original(self, store) -> None:
        src = resolve_store_path(DEFAULT_MEMORY_STORE)
        first, _newest = _daily_backups(store, 2)
        with mock.patch.object(mb, "_gunzip_digest_or_none", return_value="0" * 64):
            assert mb.compress_old_backups(src, now=_DAY + timedelta(days=2)) == 0
        assert first.is_file() and _keys(first) == {"project.day0"}
        assert not first.with_name(first.name + mb.COMPRESSED_SUFFIX).exists()
        assert not list(mb.backup_dir_for(src).glob(".*.partial"))

    def test_a_stream_that_does_not_decode_is_refused_at_restore(self, store) -> None:
        src = resolve_store_path(DEFAULT_MEMORY_STORE)
        first, _newest = _daily_backups(store, 2)
        bad = first.with_name(first.name + mb.COMPRESSED_SUFFIX)
        bad.write_bytes(b"not gzip at all")
        first.unlink()
        with pytest.raises(ValueError, match="not a readable memory database"):
            mb.restore_from_backup(bad)
        assert not mb.pending_restore_status(src)["pending"]
        assert not list(mb.backup_dir_for(src).glob(".*.partial*"))
        assert not list(mb.backup_dir_for(src).glob("restore-*.db"))

    def test_a_backup_stamped_in_the_future_is_left_alone(self, store) -> None:
        src = resolve_store_path(DEFAULT_MEMORY_STORE)
        first, second = _daily_backups(store, 2)
        mb.compress_old_backups(src, now=_DAY + timedelta(hours=12))
        assert first.is_file() and second.is_file()


class TestOneStampIsOneRecoveryPoint:
    """A compress pass that stopped between its rename and its unlink leaves both files."""

    @staticmethod
    def _leave_both(backup: Path) -> Path:
        packed = backup.with_name(backup.name + mb.COMPRESSED_SUFFIX)
        with backup.open("rb") as src, gzip.open(packed, "wb") as out:
            out.write(src.read())
        return packed

    def test_retention_counts_the_stamp_once_and_drops_both_files(self, store) -> None:
        src = resolve_store_path(DEFAULT_MEMORY_STORE)
        taken = _daily_backups(store, 8)
        packed = [self._leave_both(b) for b in taken[:2]]
        assert len(mb.list_backups(src, stamped_only=True)) == 8
        assert mb.prune_backups(src, keep=7, now=_DAY + timedelta(days=8)) == 1
        assert not taken[0].exists() and not packed[0].exists()
        assert taken[1].exists() and packed[1].exists()
        assert {mb.snapshot_time(b) for b in mb.list_backups(src, stamped_only=True)} == {
            _DAY + timedelta(days=d) for d in range(1, 8)
        }

    def test_a_compress_pass_keeps_the_verified_gz_only(self, store) -> None:
        src = resolve_store_path(DEFAULT_MEMORY_STORE)
        first, _newest = _daily_backups(store, 2)
        expected = _keys(first)
        packed = self._leave_both(first)
        mb.compress_old_backups(src, now=_DAY + timedelta(days=2))
        assert packed.exists() and not first.exists()
        mb.restore_from_backup(packed)
        store.close()
        mb.apply_pending_member_restores()
        assert _keys(src) == expected

    def test_a_gz_that_does_not_verify_never_costs_the_plain_copy(self, store) -> None:
        src = resolve_store_path(DEFAULT_MEMORY_STORE)
        first, _newest = _daily_backups(store, 2)
        packed = first.with_name(first.name + mb.COMPRESSED_SUFFIX)
        packed.write_bytes(b"truncated")
        with mock.patch.object(mb, "_gunzip_digest_or_none", return_value=None):
            mb.compress_old_backups(src, now=_DAY + timedelta(days=2))
        assert first.is_file() and _keys(first) == {"project.day0"}


def test_the_original_goes_only_after_the_gz_and_its_name_are_on_disk(store) -> None:
    src = resolve_store_path(DEFAULT_MEMORY_STORE)
    first, _newest = _daily_backups(store, 2)
    seen: list[tuple[str, bool]] = []
    real_fsync = os.fsync

    def file_sync(fd: int) -> None:
        seen.append(("file", first.exists()))
        real_fsync(fd)

    def dir_sync(path, **_kwargs) -> None:
        seen.append(("dir", first.exists()))

    with (
        mock.patch.object(mb.os, "fsync", side_effect=file_sync),
        mock.patch.object(mb, "fsync_dir", side_effect=dir_sync),
    ):
        assert mb.compress_old_backups(src, now=_DAY + timedelta(days=2)) > 0
    assert seen == [("file", True), ("dir", True)]
    assert not first.exists()


def test_a_store_a_provider_replaces_is_left_exactly_as_it_is(store) -> None:
    src = resolve_store_path(DEFAULT_MEMORY_STORE)
    first, _newest = _daily_backups(store, 2)
    store.set_semantic("project.gone", "deleted", 1.0, "user_explicit")
    _seed_vectors(src)
    store.delete_semantic("project.gone", "user_explicit")
    with mock.patch(
        "kiro_crew.memory_provider.resolver.builtin_background_allowed", return_value=False
    ):
        assert memory_disk.reclaim_all_stores() == {
            "vectors_cleared": 0,
            "backup_bytes_saved": 0,
            "failed": 0,
        }
    assert first.is_file()
    with closing(sqlite3.connect(f"file:{src}?mode=ro", uri=True)) as db:
        assert db.execute(
            "SELECT embedding IS NULL FROM semantic_memory WHERE key = 'project.gone'"
        ).fetchone() == (0,)


def _seed_vectors(db_file: Path) -> None:
    """Give every row a vector, as the repair loop would have."""
    with closing(sqlite3.connect(db_file)) as db, db:
        db.execute("UPDATE semantic_memory SET embedding = ?", (_VECTOR,))
        db.execute("UPDATE episodic_memories SET embedding = ?", (_VECTOR,))


class TestDeletedRowsLoseTheirVectors:
    def test_only_tombstones_are_cleared_and_nothing_else_moves(self, store) -> None:
        src = resolve_store_path(DEFAULT_MEMORY_STORE)
        for i in range(5):
            store.set_semantic(f"project.k{i}", f"value {i}", 1.0, "user_explicit")
        assert store.write_episodic("an episode the user deleted later on", defer_embedding=True)
        assert store.write_episodic("an episode that is still live today", defer_embedding=True)
        _seed_vectors(src)
        store.delete_semantic("project.k1", "user_explicit")
        store.delete_semantic("project.k3", "user_explicit")
        with closing(sqlite3.connect(f"file:{src}?mode=ro", uri=True)) as db:
            [(dead_id,)] = db.execute(
                "SELECT id FROM episodic_memories WHERE text LIKE '%deleted%'"
            ).fetchall()
        assert store.delete_episodic(dead_id)

        def snapshot() -> tuple:
            with closing(sqlite3.connect(f"file:{src}?mode=ro", uri=True)) as db:
                return (
                    db.execute(
                        "SELECT key, value_json, is_deleted FROM semantic_memory ORDER BY key"
                    ).fetchall(),
                    db.execute(
                        "SELECT id, text, is_deleted FROM episodic_memories ORDER BY id"
                    ).fetchall(),
                    db.execute("SELECT COUNT(*) FROM memory_events").fetchone()[0],
                )

        before = snapshot()
        assert memory_disk.purge_tombstone_vectors(src, batch=1) == 3
        assert snapshot() == before
        with closing(sqlite3.connect(f"file:{src}?mode=ro", uri=True)) as db:
            assert (
                db.execute(
                    "SELECT COUNT(*) FROM semantic_memory WHERE is_deleted = 1 AND embedding IS NOT NULL"
                ).fetchone()[0]
                == 0
            )
            assert (
                db.execute(
                    "SELECT COUNT(*) FROM episodic_memories WHERE is_deleted = 1 AND embedding IS NOT NULL"
                ).fetchone()[0]
                == 0
            )
            assert (
                db.execute(
                    "SELECT COUNT(*) FROM semantic_memory WHERE is_deleted = 0 AND embedding = ?",
                    (_VECTOR,),
                ).fetchone()[0]
                == 3
            )
            assert (
                db.execute(
                    "SELECT COUNT(*) FROM episodic_memories WHERE is_deleted = 0 AND embedding = ?",
                    (_VECTOR,),
                ).fetchone()[0]
                == 1
            )
        assert memory_disk.purge_tombstone_vectors(src) == 0

        # Restoring the episode brings it back without a vector, for the repair loop.
        assert not store.has_pending_embeddings()
        assert store.restore_episodic(dead_id)
        assert store.has_pending_embeddings()

    def test_a_crew_file_is_cleared_kind_by_kind(self, tmp_path: Path) -> None:
        db_file = tmp_path / "crew.db"
        with closing(sqlite3.connect(db_file)) as db, db:
            db.executescript(memory_schema.CREW_SCHEMA_SQL)
            columns = {row[1] for row in db.execute("PRAGMA table_info(memory_items)")}
            assert {"kind", "embedding", "is_deleted"} <= columns
            for i, kind in enumerate(("directive", "fact", "episode") * 2):
                db.execute(
                    "INSERT INTO memory_items (id, kind, key, text, value_json, source, created_at, "
                    "updated_at, embedding, is_deleted) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (
                        f"r{i}",
                        kind,
                        None if kind == "episode" else f"k{i}",
                        f"t{i}",
                        "{}",
                        "user_explicit",
                        "2026",
                        "2026",
                        _VECTOR,
                        i % 2,
                    ),
                )
        assert memory_disk.purge_tombstone_vectors(db_file, batch=1) == 3
        with closing(sqlite3.connect(db_file)) as db:
            rows = db.execute("SELECT is_deleted, embedding IS NULL FROM memory_items").fetchall()
        assert sorted(rows) == [(0, 0)] * 3 + [(1, 1)] * 3

    def test_a_stop_ends_the_pass_between_batches(self, store) -> None:
        src = resolve_store_path(DEFAULT_MEMORY_STORE)
        for i in range(4):
            store.set_semantic(f"project.k{i}", f"value {i}", 1.0, "user_explicit")
        _seed_vectors(src)
        for i in range(4):
            store.delete_semantic(f"project.k{i}", "user_explicit")
        calls = iter([False, True])
        assert (
            memory_disk.purge_tombstone_vectors(src, batch=1, should_stop=lambda: next(calls, True))
            == 1
        )


@pytest.mark.asyncio
async def test_the_daily_pass_reclaims_after_it_copies(home, store) -> None:
    """The newest backup is the one the pass just took, so it is left plain."""
    from unittest.mock import MagicMock

    from kiro_crew.heartbeat import HeartbeatService

    src = resolve_store_path(DEFAULT_MEMORY_STORE)
    [old] = _daily_backups(store, 1)
    store.set_semantic("project.gone", "deleted", 1.0, "user_explicit")
    _seed_vectors(src)
    store.delete_semantic("project.gone", "user_explicit")
    service = HeartbeatService(MagicMock())
    try:
        await service._back_up_memory()
    finally:
        service.stop()
    listed = mb.list_backups(src, stamped_only=True)
    assert len(listed) == 2 and not mb.is_compressed(listed[0])
    assert listed[1].name == old.name + mb.COMPRESSED_SUFFIX
    with closing(sqlite3.connect(f"file:{src}?mode=ro", uri=True)) as db:
        assert db.execute(
            "SELECT embedding IS NULL FROM semantic_memory WHERE key = 'project.gone'"
        ).fetchone() == (1,)
