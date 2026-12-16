"""The whole-install export carries the Knowledge library as one consistent copy.

The library (`workspace/knowledge/knowledge.db`) is held open under WAL by the running
gateway. A raw file copy of the database and then of its `-wal` races a checkpoint: the
archive then holds a main file from before it and a log from after it, which the import
refuses as unsound, and a log archived beside the library is replayed over whichever
library a Merge keeps. The export copies the pair through the walk's own descriptors into
a private directory, backs the pair up into one file there, and archives it; a pair whose
log restarted, or whose empty log hid a change to the database, is copied again.
"""

from __future__ import annotations

import io
import os
import sqlite3
import zipfile
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest

from kiro_crew import portability, portability_stream
from kiro_crew.knowledge.store import KnowledgeStore


def _facts(db: Path) -> tuple[str, list[str]]:
    with closing(sqlite3.connect(str(db))) as conn:
        return (
            conn.execute("PRAGMA integrity_check").fetchone()[0],
            sorted(row[0] for row in conn.execute("SELECT title FROM items")),
        )


def _library(home: Path) -> tuple[KnowledgeStore, str, Path]:
    folder = home / "workspace" / "knowledge"
    folder.mkdir(parents=True)
    db = folder / "knowledge.db"
    store = KnowledgeStore(str(db))
    return store, store.add_source("Docs", "file", "file:///srv/docs"), db


def _export(tmp_path: Path) -> Path:
    data, _manifest = portability.create_export_zip()
    zpath = tmp_path / "export.zip"
    zpath.write_bytes(data)
    return zpath


@pytest.fixture
def stores() -> Iterator[list[KnowledgeStore]]:
    opened: list[KnowledgeStore] = []
    yield opened
    for store in opened:
        store._close_all_for_tests()


@pytest.mark.parametrize("mode", ["merge", "replace"])
def test_a_library_written_during_the_export_arrives_intact(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stores: list[KnowledgeStore],
    mode: str,
) -> None:
    src = tmp_path / "src"
    monkeypatch.setenv("KIROCREW_HOME", str(src))
    store, sid, db = _library(src)
    stores.append(store)
    for i in range(20):
        store.add_item(f"first-{i}", "x" * 2000, "text", source_id=sid)
    written_first = sorted(f"first-{i}" for i in range(20))
    ran: list[bool] = []

    def sync_commits_and_checkpoints() -> None:
        # A sync that commits, checkpoints and commits again while the archive is written.
        if ran:
            return
        ran.append(True)
        for i in range(20):
            store.add_item(f"during-{i}", "y" * 2000, "text", source_id=sid)
        store.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        store.add_item("after-checkpoint", "z" * 2000, "text", source_id=sid)

    real_add = portability._add_from_fd
    real_backup = portability._backup_sqlite

    def add_then_sync(zf: zipfile.ZipFile, fd: int, arcname: str) -> None:
        real_add(zf, fd, arcname)
        if arcname.endswith("workspace/knowledge/knowledge.db"):
            sync_commits_and_checkpoints()

    def backup_then_sync(source: Path, dest) -> int:  # noqa: ANN001
        size = real_backup(source, dest)
        if Path(source).name == "knowledge.db":
            sync_commits_and_checkpoints()
        return size

    with monkeypatch.context() as mp:
        mp.setattr(portability, "_add_from_fd", add_then_sync)
        mp.setattr(portability, "_backup_sqlite", backup_then_sync)
        zpath = _export(tmp_path)
    assert ran, "the library was never copied"

    dst = tmp_path / "dst"
    dst.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(dst))
    portability.apply_import_zip(zpath, mode=mode)

    integrity, titles = _facts(dst / "workspace" / "knowledge" / "knowledge.db")
    assert integrity == "ok"
    assert titles == written_first, "the copy is not the library as of one moment"


def test_a_quiet_library_round_trips_and_its_log_files_do_not_travel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stores: list[KnowledgeStore]
) -> None:
    src = tmp_path / "src"
    monkeypatch.setenv("KIROCREW_HOME", str(src))
    store, sid, db = _library(src)
    stores.append(store)
    for i in range(20):
        store.add_item(f"item-{i}", "x" * 2000, "text", source_id=sid)
    zpath = _export(tmp_path)
    with zipfile.ZipFile(zpath) as zf:
        carried = [n.split("/", 1)[1] for n in zf.namelist() if "knowledge" in n]
    assert carried == ["workspace/knowledge/knowledge.db"]

    dst = tmp_path / "dst"
    dst.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(dst))
    portability.apply_import_zip(zpath, mode="replace")
    assert _facts(dst / "workspace" / "knowledge" / "knowledge.db") == (
        "ok",
        sorted(f"item-{i}" for i in range(20)),
    )


def test_a_merge_keeps_the_local_library_and_installs_no_log_files_beside_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stores: list[KnowledgeStore]
) -> None:
    src = tmp_path / "src"
    monkeypatch.setenv("KIROCREW_HOME", str(src))
    store, sid, _db = _library(src)
    stores.append(store)
    for i in range(10):
        store.add_item(f"theirs-{i}", "x" * 2000, "text", source_id=sid)
    zpath = _export(tmp_path)

    dst = tmp_path / "dst"
    monkeypatch.setenv("KIROCREW_HOME", str(dst))
    mine, mine_sid, mine_db = _library(dst)
    stores.append(mine)
    for i in range(5):
        mine.add_item(f"mine-{i}", "m" * 500, "text", source_id=mine_sid)
    mine._close_all_for_tests()

    portability.apply_import_zip(zpath, mode="merge")

    assert _facts(mine_db) == ("ok", sorted(f"mine-{i}" for i in range(5)))
    assert sorted(p.name for p in mine_db.parent.iterdir()) == ["knowledge.db"]


def _carried(zpath: Path) -> list[str]:
    with zipfile.ZipFile(zpath) as zf:
        return [n.split("/", 1)[1] for n in zf.namelist() if "knowledge" in n]


def _restart_the_log(store: KnowledgeStore, sid: str, tag: str) -> None:
    # A sync that commits, checkpoints (which restarts the log) and commits again.
    for i in range(20):
        store.add_item(f"{tag}-{i}", "y" * 2000, "text", source_id=sid)
    store.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    store.add_item(f"{tag}-after", "z" * 2000, "text", source_id=sid)


@pytest.mark.parametrize("mode", ["merge", "replace"])
def test_a_log_restarted_between_the_two_copies_is_copied_again(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stores: list[KnowledgeStore],
    mode: str,
) -> None:
    src = tmp_path / "src"
    monkeypatch.setenv("KIROCREW_HOME", str(src))
    store, sid, _db = _library(src)
    stores.append(store)
    for i in range(20):
        store.add_item(f"first-{i}", "x" * 2000, "text", source_id=sid)
    ran: list[bool] = []
    real_copy = portability_stream._copy_out

    def copy_then_sync(fd: int, dest: Path) -> None:
        # The sync lands after the library's main file is copied and before its log is.
        real_copy(fd, dest)
        if dest.name == "knowledge.db" and not ran:
            ran.append(True)
            _restart_the_log(store, sid, "during")

    with monkeypatch.context() as mp:
        mp.setattr(portability_stream, "_copy_out", copy_then_sync)
        zpath = _export(tmp_path)
    assert ran, "the library was never copied"
    assert _carried(zpath) == ["workspace/knowledge/knowledge.db"]

    dst = tmp_path / "dst"
    dst.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(dst))
    portability.apply_import_zip(zpath, mode=mode)

    expected = sorted(
        [*(f"first-{i}" for i in range(20)), *(f"during-{i}" for i in range(20)), "during-after"]
    )
    assert _facts(dst / "workspace" / "knowledge" / "knowledge.db") == ("ok", expected)


def test_a_log_checkpointed_empty_again_under_the_copy_is_copied_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stores: list[KnowledgeStore]
) -> None:
    src = tmp_path / "src"
    monkeypatch.setenv("KIROCREW_HOME", str(src))
    store, sid, _db = _library(src)
    stores.append(store)
    for i in range(20):
        store.add_item(f"first-{i}", "x" * 2000, "text", source_id=sid)
    store.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    ran: list[bool] = []
    real_copy = portability_stream._copy_out

    def copy_then_sync(fd: int, dest: Path) -> None:
        # The log is empty before the copy and again after it: the sync left only the main file.
        real_copy(fd, dest)
        if dest.name == "knowledge.db" and not ran:
            ran.append(True)
            for i in range(20):
                store.add_item(f"during-{i}", "y" * 2000, "text", source_id=sid)
            store.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    with monkeypatch.context() as mp:
        mp.setattr(portability_stream, "_copy_out", copy_then_sync)
        zpath = _export(tmp_path)
    assert ran, "the library was never copied"
    assert _carried(zpath) == ["workspace/knowledge/knowledge.db"]

    dst = tmp_path / "dst"
    dst.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(dst))
    portability.apply_import_zip(zpath, mode="replace")

    expected = sorted([*(f"first-{i}" for i in range(20)), *(f"during-{i}" for i in range(20))])
    assert _facts(dst / "workspace" / "knowledge" / "knowledge.db") == ("ok", expected)


def test_an_export_fails_when_the_log_restarts_under_every_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stores: list[KnowledgeStore]
) -> None:
    src = tmp_path / "src"
    monkeypatch.setenv("KIROCREW_HOME", str(src))
    store, sid, _db = _library(src)
    stores.append(store)
    for i in range(20):
        store.add_item(f"first-{i}", "x" * 2000, "text", source_id=sid)
    restarts: list[int] = []
    real_copy = portability_stream._copy_out

    def copy_then_restart(fd: int, dest: Path) -> None:
        real_copy(fd, dest)
        if dest.name == "knowledge.db":
            restarts.append(len(restarts))
            _restart_the_log(store, sid, f"during{len(restarts)}")

    monkeypatch.setattr(portability_stream, "_copy_out", copy_then_restart)
    with pytest.raises(OSError, match="kept changing while it was copied"):
        _export(tmp_path)
    assert len(restarts) == portability_stream._TREE_DATABASE_COPY_ATTEMPTS


def test_the_size_pre_pass_counts_the_library_as_the_one_member_it_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stores: list[KnowledgeStore]
) -> None:
    src = tmp_path / "src"
    monkeypatch.setenv("KIROCREW_HOME", str(src))
    store, sid, _db = _library(src)
    stores.append(store)
    for i in range(20):
        store.add_item(f"item-{i}", "x" * 2000, "text", source_id=sid)

    members, nbytes = portability_stream._measure_nonsession_footprint(
        os.path.realpath(src), memory_only=True, include_agent_templates=False
    )
    data, _manifest = portability.create_export_zip(memory_only=True)
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        written = [i for i in zf.infolist() if not i.filename.endswith("/MANIFEST.json")]

    assert members == len(written) == 1
    assert nbytes >= written[0].file_size
