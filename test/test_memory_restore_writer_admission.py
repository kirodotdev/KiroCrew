"""Exercise actual writer entry points against the boot fence on a synthetic local home."""

import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest

from kiro_crew import (
    member_memory_backup,
    memory_backup,
    memory_copy_job,
    memory_disk,
    memory_reconcile_child,
)
from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.archive_layout import ArchiveLayoutError
from kiro_crew.learn import Lesson, LessonStore
from kiro_crew.memory import MemoryStore
from kiro_crew.memory_cloud_sync.restore_layout import _global_use, _sidecar, destination_fence
from kiro_crew.memory_cloud_sync.restore_live import LoadRefused, _Store
from kiro_crew.memory_paths import RetiredMemoryPath
from kiro_crew.snapshot_components import UnsafeComponentRoot
from kiro_crew.snapshot_merge_driver import _do_merge
from kiro_crew.snapshot_restore import _do_replace
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS
from kiro_crew.vector_memory import VectorMemoryStore

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX restore writer protocol")


@pytest.fixture
def stores(tmp_path, monkeypatch):
    home = tmp_path.resolve()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    (home / "config.json").write_text(json.dumps({"memory_stores": {"team": {}}}))
    team = home / "memory_stores/team"
    team.mkdir(parents=True)
    targets = [
        _Store("default", "", "global", home / "memory.db", home / "workspace/memory"),
        _Store("team", "", None, team / "memory.db", team / "memory"),
    ]
    for target in targets:
        with closing(sqlite3.connect(target.database)) as db:
            db.execute("CREATE TABLE fixture(value)")
    return targets


def test_idle_global_connections_share_admission_until_last_close(stores):
    one, two = VectorMemoryStore(), VectorMemoryStore()
    try:
        one.init()
        two.init()
        one.init()  # Reopening must neither leak nor drop admission.
        one.close()
        home = stores[0].database.parent
        with pytest.raises(LoadRefused, match="in_progress"), _sidecar(home, _global_use(home)):
            pytest.fail("Global lifetime admission was released before the last close")
        with pytest.raises(LoadRefused, match="in_progress"), destination_fence(stores):
            pytest.fail("second idle connection still owns a lifetime hold")
    finally:
        one.close()
        two.close()
    with destination_fence(stores):
        pass


def test_facade_selected_global_holds_its_own_lock(stores, tmp_path, monkeypatch):
    from kiro_crew import vector_memory

    home = tmp_path / "selected"
    home.mkdir(mode=0o700)
    monkeypatch.setattr(vector_memory, "config_dir", lambda: home)
    with closing(VectorMemoryStore()) as tier:
        tier.init()
        with pytest.raises(LoadRefused, match="in_progress"), _sidecar(home, _global_use(home)):
            pytest.fail("selected home was not fenced")
        assert not _global_use(stores[0].database.parent).exists()
    with _sidecar(home, _global_use(home)):
        pass


def test_standalone_member_shares_use_lock_but_is_not_a_backup_target(stores, tmp_path):
    from kiro_crew import memory_stores, vector_memory

    installed = stores[1].database
    name = installed.parent.name
    path = tmp_path / "standalone" / name / "memory.db"
    vector_memory.create_member_database(path, member_id="alice", store_id=name)
    with closing(vector_memory.open_member_database(path, member_id="alice", store_id=name)):
        with (
            pytest.raises(member_memory_backup.StoresInUse),
            member_memory_backup.hold_stores_for_replace(installed.parent.parent, [name]),
        ):
            pytest.fail("standalone opener lost its lifetime lock")
        with pytest.raises(memory_stores.UnknownMemoryStore, match="outside the active store root"):
            member_memory_backup.backup_directory(path)
    with member_memory_backup.hold_stores_for_replace(installed.parent.parent, [name]):
        pass


def test_pending_member_is_not_a_standalone_lock_source(stores):
    home = stores[0].database.parent
    generation = home / "memory-generation"
    generation.mkdir(mode=0o700)
    db = generation / "pending/memory_stores/team/memory.db"
    db.parent.mkdir(parents=True)
    with pytest.raises(ArchiveLayoutError, match="outside the active memory generation"):
        member_memory_backup.acquire_store_use_lock(db)
    assert not (home / "memory_stores/.member-backups").exists()


def test_failed_close_keeps_lifetime_admission(stores, monkeypatch):
    from kiro_crew import vector_memory_lifecycle

    store = VectorMemoryStore()
    store.init()
    home = stores[0].database.parent

    def fail(*args, **kwargs):
        raise OSError("synthetic close failure")

    try:
        with monkeypatch.context() as patch:
            patch.setattr(vector_memory_lifecycle, "_close_shared", fail)
            with pytest.raises(OSError, match="synthetic close failure"):
                store.close()
            with pytest.raises(LoadRefused, match="in_progress"), _sidecar(home, _global_use(home)):
                pytest.fail("released admission for a handle that did not close")
    finally:
        store.close()
    with destination_fence(stores):
        pass


def test_partial_open_does_not_leak_lifetime_hold(stores, monkeypatch):
    store = VectorMemoryStore()

    def fail():
        raise ValueError("synthetic open failure")

    monkeypatch.setattr(store, "_init_database", fail)
    with pytest.raises(ValueError, match="synthetic open failure"):
        store.init()
    with destination_fence(stores):
        pass


@pytest.mark.parametrize(
    "writer",
    [
        "global open",
        "named open",
        "init docs",
        "write docs",
        "append history",
        "named docs",
        "rebuild index",
        "lesson",
        "backup",
        "purge",
        "copy epoch",
        "reconcile",
        "named lifetime",
        "merge archive",
        "replace archive",
    ],
)
def test_queued_writer_refuses_retired_binding(stores, monkeypatch, writer):
    import fcntl

    global_db, team_db = (s.database for s in stores)
    home = global_db.parent
    docs, named_docs, lessons = MemoryStore(), MemoryStore(team_db.parent), LessonStore()
    tier = VectorMemoryStore(team_db if writer == "named open" else global_db)
    action = {
        "named lifetime": lambda: member_memory_backup.acquire_store_use_lock(team_db),
        "merge archive": lambda: _do_merge(home / "fixture", home, ["memory"]),
        "replace archive": lambda: _do_replace(home / "fixture", home, ["workspace"]),
        "global open": tier.init,
        "named open": tier.init,
        "init docs": docs.init,
        "write docs": lambda: docs.write_preferences("unpublished"),
        "append history": lambda: docs.append_history("unpublished"),
        "named docs": lambda: named_docs.write_preferences("unpublished"),
        "rebuild index": docs.rebuild_index,
        "lesson": lambda: lessons.save(Lesson("now", "unpublished", "preference")),
        "backup": lambda: memory_backup.backup_store(global_db),
        "purge": lambda: memory_disk.purge_tombstone_vectors(global_db),
        "copy epoch": lambda: memory_copy_job.hold_file(global_db, "restored"),
        "reconcile": lambda: memory_reconcile_child.run_child(str(global_db)),
    }[writer]
    blocked = threading.Event()
    flock = fcntl.flock
    before = [s.database.read_bytes() for s in stores]

    def observe(fd, mode):
        try:
            return flock(fd, mode)
        except BlockingIOError:
            blocked.set()  # The kernel actually refused the writer's lock.
            raise

    try:
        with ThreadPoolExecutor(1) as pool:
            with destination_fence(stores):
                monkeypatch.setattr(fcntl, "flock", observe)
                future = pool.submit(action)
                assert blocked.wait(5), writer
                parent = home / "memory-generation"
                parent.mkdir(mode=0o700, exist_ok=True)
                pending = parent / "pending"
                pending.mkdir(mode=0o700)
                (pending / "config.json").write_text("{}")
                pending.rename(parent / "active")  # rename-ok: a freshly staged directory
            refusal = {
                "named lifetime": ArchiveLayoutError,
                "merge archive": UnsafeComponentRoot,
                "replace archive": UnsafeComponentRoot,
            }.get(writer, RetiredMemoryPath)
            with pytest.raises(refusal):
                future.result(timeout=FALLBACK_TIMEOUT_SECS)
    finally:
        tier.close()
    assert [s.database.read_bytes() for s in stores] == before
    assert not (home / "lessons.jsonl").exists()
    assert not (home / "backups").exists()
    assert not (home / "memory_index.db").exists()
    assert not any(doc for s in stores for doc in s.documents.rglob("*.md"))


def test_masked_legacy_lesson_writer_cannot_take_a_stand_in_lock(stores, monkeypatch):
    from kiro_crew.sandbox_launch_mark import SANDBOX_MARKER

    home = stores[0].database.parent
    lessons = LessonStore()
    (home / "memory-generation").mkdir(mode=0o700)
    monkeypatch.setenv(SANDBOX_MARKER, "1")
    with pytest.raises(ValueError):
        lessons.save(Lesson("now", "unpublished", "preference"))
    assert not _global_use(home).exists()
    assert not lessons.path.exists()


def test_case_variant_on_case_insensitive_volume_is_a_legacy_binding(stores):
    home = stores[0].database.parent
    alias = home / "MEMORY.DB"
    if not alias.exists():
        pytest.skip("test volume distinguishes filename case")
    tier = VectorMemoryStore(alias)
    assert tier._legacy_memory_home == home
