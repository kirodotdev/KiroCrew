"""The whole-install export carries the Knowledge library as one consistent copy.

The library (`workspace/knowledge/knowledge.db`) is held open under WAL by the running
gateway. A raw file copy of the database and then of its `-wal` races a checkpoint: the
archive then holds a main file from before it and a log from after it, which the import
refuses as unsound. The export copies it through SQLite's backup API, as it does the
named memory stores, so the archive holds the library as of one moment.
"""

from __future__ import annotations

import os
import sqlite3
import zipfile
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest

from kiro_crew import portability
from kiro_crew.knowledge.store import KnowledgeStore
from kiro_crew.portability_stream import _measure_nonsession_footprint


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

    with monkeypatch.context() as scoped:
        scoped.setattr(portability, "_add_from_fd", add_then_sync)
        scoped.setattr(portability, "_backup_sqlite", backup_then_sync)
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


def test_a_user_file_named_like_a_sidecar_travels_and_the_pre_pass_sizes_the_archive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stores: list[KnowledgeStore]
) -> None:
    src = tmp_path / "src"
    monkeypatch.setenv("KIROCREW_HOME", str(src))
    store, sid, _db = _library(src)
    stores.append(store)
    for i in range(10):
        store.add_item(f"item-{i}", "x" * 2000, "text", source_id=sid)
    notes = src / "workspace" / "notes"
    notes.mkdir()
    (notes / "knowledge.db-wal").write_bytes(b"my own notes")

    members, nbytes = _measure_nonsession_footprint(
        os.path.realpath(src), memory_only=False, include_agent_templates=False
    )
    zpath = _export(tmp_path)

    with zipfile.ZipFile(zpath) as zf:
        infos = [i for i in zf.infolist() if not i.filename.endswith("/MANIFEST.json")]
        carried = {i.filename.split("/", 1)[1]: i for i in infos}
        assert zf.read(carried["workspace/notes/knowledge.db-wal"]) == b"my own notes"
    assert "workspace/knowledge/knowledge.db-wal" not in carried
    assert (members, nbytes) == (len(infos), sum(i.file_size for i in infos))


def _intruder(path: Path) -> None:
    with closing(sqlite3.connect(str(path))) as conn:
        conn.execute("CREATE TABLE items (title TEXT)")
        conn.execute("INSERT INTO items VALUES ('intruder')")
        conn.commit()


@pytest.mark.skipif(os.name == "nt", reason="needs POSIX rename semantics")
@pytest.mark.parametrize("when", ["before_the_backup", "during_the_backup"])
def test_a_library_swapped_after_the_walk_is_left_out(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stores: list[KnowledgeStore],
    when: str,
) -> None:
    src = tmp_path / "src"
    monkeypatch.setenv("KIROCREW_HOME", str(src))
    store, sid, db = _library(src)
    stores.append(store)
    store.add_item("mine", "x" * 2000, "text", source_id=sid)
    (src / "workspace" / "note.txt").write_text("kept", encoding="utf-8")
    other = tmp_path / "other.db"
    _intruder(other)
    swapped: list[bool] = []
    backed_up: list[str] = []

    def swap() -> None:
        if not swapped:
            swapped.append(True)
            os.replace(other, db)

    real_walk = portability._walk_contained
    real_backup = portability._backup_sqlite

    def walk_then_swap(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        for rel, fd in real_walk(*args, **kwargs):
            if when == "before_the_backup" and rel.name == "knowledge.db":
                swap()
            yield rel, fd

    def backup_then_swap(source: Path, dest) -> int:  # noqa: ANN001
        backed_up.append(Path(source).name)
        size = real_backup(source, dest)
        if when == "during_the_backup" and Path(source).name == "knowledge.db":
            swap()
        return size

    with monkeypatch.context() as scoped:
        scoped.setattr(portability, "_walk_contained", walk_then_swap)
        scoped.setattr(portability, "_backup_sqlite", backup_then_swap)
        zpath = _export(tmp_path)
    assert swapped, "the library was never swapped"
    # A swap before the backup is caught before SQLite opens the name at all.
    assert ("knowledge.db" in backed_up) == (when == "during_the_backup")

    with zipfile.ZipFile(zpath) as zf:
        carried = [n.split("/", 1)[1] for n in zf.namelist()]
    assert "workspace/note.txt" in carried
    assert not [n for n in carried if n.startswith("workspace/knowledge/")]
