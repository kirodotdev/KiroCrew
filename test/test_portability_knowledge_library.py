"""The whole-install export carries the Knowledge library as one consistent copy.

The library (`workspace/knowledge/knowledge.db`) is held open under WAL by the running
gateway. A raw file copy of the database and then of its `-wal` races a checkpoint, which
the import refuses as unsound, and a log archived beside the library is replayed over
whichever library a Merge keeps. The export backs the live library up through SQLite into
one file and archives that.
"""

from __future__ import annotations

import io
import os
import shutil
import sqlite3
import subprocess
import sys
import zipfile
from collections.abc import Iterator
from contextlib import closing, contextmanager, nullcontext
from pathlib import Path, PurePath

import pytest

from kiro_crew import (
    pinned_fs,
    platform_compat,
    portability,
    portability_export,
    portability_stream,
)
from kiro_crew.knowledge.store import KnowledgeStore
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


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

    real_copy = portability_stream._copy_database_consistently

    def copy_then_sync(source: Path, dest: Path, **kwargs) -> str:  # noqa: ANN003
        outcome = real_copy(source, dest, **kwargs)
        if source.name == db.name:
            sync_commits_and_checkpoints()
        return outcome

    with monkeypatch.context() as mp:
        mp.setattr(portability_stream, "_copy_database_consistently", copy_then_sync)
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


def test_a_library_replaced_after_its_check_fails_the_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "src"
    monkeypatch.setenv("KIROCREW_HOME", str(src))
    store, _sid, db = _library(src)
    store._close_all_for_tests()  # Windows replaces no open file
    other = tmp_path / "other.db"
    with closing(sqlite3.connect(other)) as conn:
        conn.execute("CREATE TABLE items(title)")
    real_add = portability_stream._add_tree_database

    def swap_then_add(*args) -> int:  # noqa: ANN002
        os.replace(other, db)  # rename-ok: the test swap
        return real_add(*args)

    monkeypatch.setattr(portability_stream, "_add_tree_database", swap_then_add)
    with pytest.raises(OSError, match="was replaced while it was copied"):
        _export(tmp_path)


@pytest.mark.parametrize(
    ("spelled", "live", "member"),
    [
        (
            "workspace/Knowledge/Knowledge.db",
            "workspace/knowledge/knowledge.db",
            "workspace/knowledge/knowledge.db",
        ),
        # A store keeps the folder that its other files are archived under.
        (
            "memory_stores/Helper/Memory.db",
            "memory_stores/helper/memory.db",
            "memory_stores/Helper/memory.db",
        ),
    ],
)
@pytest.mark.parametrize("same_file", [True, False])
@pytest.mark.parametrize("suffix", ["", "-wal", "-shm", "-journal"])
def test_case_variant_is_canonical_only_when_it_is_the_same_file(
    tmp_path: Path, monkeypatch, same_file: bool, suffix: str, spelled, live, member
) -> None:
    """Emulate a case-insensitive volume without requiring one on the test host."""
    home = tmp_path / "home"
    mixed = home / f"{spelled}{suffix}"
    mixed.parent.mkdir(parents=True)
    mixed.write_bytes(b"ordinary bytes")
    lower = home / f"{live}{suffix}"
    other = home / "different"
    other.write_bytes(b"different inode")
    real_lstat = os.lstat

    def case_lstat(path, *args, **kwargs):
        if os.fspath(path) == str(lower):
            assert platform_compat.IS_POSIX, "Windows must not look up the lower-case path"
            return real_lstat(mixed if same_file else other)
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(portability_export.os, "lstat", case_lstat)
    # The real walk pins the mixed-case directory; this seam emulates only the
    # canonical spelling's directory lookup on a case-insensitive filesystem.
    monkeypatch.setattr(portability_export, "_chain_is_link_free", lambda *args: True)
    databases = []
    ordinary = []
    for rel, fd in portability_export._walk_contained(
        str(home),
        PurePath(PurePath(spelled).parts[0]),
        lambda rel: True,
        fenced_ok=True,
        on_database=lambda rel, src, checked: databases.append(rel.as_posix()),
    ):
        os.close(fd)
        ordinary.append(rel.as_posix())
    canonical = platform_compat.IS_POSIX and same_file
    assert databases == ([member] if canonical and not suffix else [])
    assert ordinary == ([] if canonical else [f"{spelled}{suffix}"])


@pytest.mark.skipif(
    not platform_compat.IS_POSIX or os.geteuid() == 0, reason="needs a mode that binds this user"
)
@pytest.mark.parametrize("o_path", [True, False])
def test_an_export_passes_a_folder_above_the_data_home_that_it_may_not_list(
    tmp_path: Path, monkeypatch, stores: list[KnowledgeStore], o_path: bool
) -> None:
    """A real folder that may be passed through but not read, as a 0711 /home is to its users."""
    if not o_path:  # as on macOS, which has the other flag instead
        monkeypatch.delattr(os, "O_PATH", raising=False)
        if not hasattr(os, "O_NOFOLLOW_ANY"):
            monkeypatch.setattr(os, "O_NOFOLLOW_ANY", os.O_NOFOLLOW, raising=False)
    above = tmp_path / "above"
    src = above / "home"
    monkeypatch.setenv("KIROCREW_HOME", str(src))
    store, sid, _db = _library(src)
    stores.append(store)
    store.add_item("kept", "a saved note", "text", source_id=sid)
    named = src / "memory_stores" / "helper" / "memory.db"
    named.parent.mkdir(parents=True)
    with closing(sqlite3.connect(named)) as conn:
        conn.execute("CREATE TABLE notes(v)")
    sized: list[str] = []
    real_size = portability._sqlite_logical_size

    def size(path: Path) -> int:
        sized.append(path.parent.name)
        return real_size(path)

    monkeypatch.setattr(portability, "_sqlite_logical_size", size)
    above.chmod(0o311)
    try:
        with pytest.raises(PermissionError):
            os.listdir(above)
        sent: list[bytes] = []
        plan = portability.plan_export(include_sessions=True)
        assert sized == ["knowledge", "helper"]
        streamed = portability.stream_export_zip(sent.append, plan)
        data, manifest = portability.create_export_zip()
    finally:
        above.chmod(0o755)
    for archive, listed in ((data, manifest), (b"".join(sent), streamed)):
        with zipfile.ZipFile(io.BytesIO(archive)) as zf:
            carried = {n.split("/", 1)[1] for n in zf.namelist()}
        assert {"workspace/knowledge/knowledge.db", "memory_stores/helper/memory.db"} <= carried
        assert listed["contents"]["memory_store_count"] == 1


@pytest.mark.parametrize(
    "rel", ["workspace/knowledge/knowledge.db", "memory_stores/helper/memory.db"]
)
def test_a_database_whose_way_cannot_be_verified_stops_the_export_by_name(
    tmp_path: Path, monkeypatch, rel: str
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    db = home / rel
    db.parent.mkdir(parents=True)
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("CREATE TABLE notes(v)")
    monkeypatch.setattr(portability_export, "_chain_is_link_free", lambda *args: False)
    with pytest.raises(OSError, match=f"the database {rel} cannot be reached"):
        portability.create_export_zip()


@pytest.mark.skipif(not platform_compat.IS_POSIX, reason="needs a symlink without a privilege")
@pytest.mark.parametrize("kind", ["link", "folder"])
@pytest.mark.parametrize(
    "rel",
    [
        "workspace/knowledge/knowledge.db",
        "memory_stores/helper/memory.db",
        "memory_stores/helper/memory_index.db",
    ],
)
def test_a_database_name_that_is_no_regular_file_stops_the_export_by_name(
    tmp_path: Path, monkeypatch, rel: str, kind: str
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    db = home / rel
    db.parent.mkdir(parents=True)
    if kind == "folder":
        db.mkdir()
    else:
        elsewhere = tmp_path / "elsewhere.db"
        elsewhere.touch()
        db.symlink_to(elsewhere)
    with pytest.raises(OSError, match=f"the database {rel} is a link or not a regular file"):
        portability.create_export_zip()


@pytest.mark.skipif(not platform_compat.IS_POSIX, reason="needs POSIX links and modes")
@pytest.mark.parametrize("api", ["plan", "plan-no-chats", "plan-memory", "zip", "stream"])
@pytest.mark.parametrize(
    ("folder", "database", "kind"),
    [
        ("workspace", "workspace/knowledge/knowledge.db", "link"),
        ("workspace/knowledge", "workspace/knowledge/knowledge.db", "link"),
        ("memory_stores", "memory_stores/<name>/memory.db", "link"),
        ("memory_stores/helper", "memory_stores/helper/memory.db", "link"),
        ("workspace/knowledge", "workspace/knowledge/knowledge.db", "unreadable"),
        ("memory_stores/helper", "memory_stores/helper/memory.db", "unreadable"),
        ("workspace/Knowledge", "workspace/knowledge/knowledge.db", "case-link"),
    ],
)
def test_an_unwalkable_database_folder_stops_each_export(
    tmp_path: Path, monkeypatch, folder: str, database: str, kind: str, api: str
) -> None:
    if kind == "unreadable" and os.geteuid() == 0:
        pytest.skip("root can read mode-0 folders")
    if kind == "case-link" and api == "plan-memory":
        pytest.skip("it opens workspace/knowledge by name, which only a case-blind volume finds")
    home = tmp_path / "home"
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    here = home / folder
    actual_database = database.replace("<name>", "helper")
    if kind == "case-link":
        actual_database = actual_database.replace("knowledge/", "Knowledge/")
    db = home / actual_database
    db.parent.mkdir(parents=True)
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("CREATE TABLE notes(v)")
    # Plan while the tree is intact so the streaming case exercises the writer itself.
    plan = portability.plan_export(include_sessions=True)
    old_mode = here.stat().st_mode
    if kind == "unreadable":
        here.chmod(0)
    else:
        elsewhere = tmp_path / "elsewhere"
        here.rename(elsewhere)  # rename-ok: the test swap
        here.symlink_to(elsewhere, target_is_directory=True)
    try:
        with monkeypatch.context() as mp:
            if kind == "case-link":
                mp.setattr(portability_export, "_same_entry", lambda *args: True)
            with pytest.raises(OSError) as error:
                if api.startswith("plan"):
                    portability.plan_export(
                        include_sessions=api == "plan", memory_only=api == "plan-memory"
                    )
                elif api == "zip":
                    portability.create_export_zip()
                else:
                    portability.stream_export_zip(lambda _chunk: None, plan)
            assert f"the database {database} " in str(error.value)
            assert folder in str(error.value)
    finally:
        if kind == "unreadable":
            here.chmod(old_mode)


@pytest.mark.parametrize(
    ("folder", "database"),
    [
        ("workspace", "workspace/knowledge/knowledge.db"),
        ("workspace/knowledge", "workspace/knowledge/knowledge.db"),
        ("memory_stores", "memory_stores/<name>/memory.db"),
        ("memory_stores/helper", "memory_stores/helper/memory.db"),
    ],
)
@pytest.mark.parametrize("missing", [False, True])
def test_a_database_folder_listing_failure_is_not_silent(
    tmp_path: Path, monkeypatch, folder: str, database: str, missing: bool
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    here = home / folder
    here.mkdir(parents=True)
    real_scan = os.scandir

    def scan(path):
        if os.fspath(path) == str(here):
            raise FileNotFoundError() if missing else PermissionError()
        return real_scan(path)

    with monkeypatch.context() as mp:
        mp.setattr(os, "scandir", scan)
        # The export locks the stores before it lists anything, and Python 3.14 lists
        # them for that through ``os.scandir`` too. The listing under test comes after.
        mp.setattr(portability_stream, "hold_stores_for_read", lambda _root: nullcontext())
        if missing:
            portability.plan_export(include_sessions=True)
        else:
            with pytest.raises(OSError) as error:
                portability.plan_export(include_sessions=True)
            assert f"the database {database} " in str(error.value)
            assert f"{folder} cannot be listed" in str(error.value)


@pytest.mark.skipif(not platform_compat.IS_POSIX, reason="needs a symlink without a privilege")
def test_an_unrelated_folder_link_keeps_the_library_in_the_export(
    tmp_path: Path, monkeypatch, stores: list[KnowledgeStore]
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    store, _sid, _db = _library(home)
    stores.append(store)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "private.txt").write_text("not exported", encoding="utf-8")
    (home / "workspace" / "unrelated").symlink_to(elsewhere, target_is_directory=True)
    data, _manifest = portability.create_export_zip()
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        carried = {n.split("/", 1)[1] for n in zf.namelist()}
    assert "workspace/knowledge/knowledge.db" in carried
    assert not any("unrelated" in name for name in carried)


@pytest.mark.skipif(not platform_compat.IS_POSIX, reason="needs a symlink without a privilege")
@pytest.mark.parametrize("folder", ["workspace/knowledge", "workspace"])
def test_a_memory_tree_walk_ignores_a_link_outside_its_tree(
    tmp_path: Path, monkeypatch, folder: str
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    note = home / "workspace" / "memory" / "note.md"
    note.parent.mkdir(parents=True)
    note.write_text("kept", encoding="utf-8")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    link = home / folder
    if folder == "workspace":
        link.rename(tmp_path / "original-workspace")  # rename-ok: the test swap
    link.symlink_to(elsewhere, target_is_directory=True)
    carried: set[str] = set()
    for rel, fd in portability_export._walk_contained(
        str(home),
        PurePath("workspace/memory"),
        portability_export._keep_for_export,
        on_database=lambda *_args: pytest.fail("the selected tree contains no database"),
    ):
        try:
            carried.add(rel.as_posix())
        finally:
            os.close(fd)
    assert "workspace/knowledge/knowledge.db" not in carried
    if folder == "workspace/knowledge":
        assert "workspace/memory/note.md" in carried

    # The public memory-only bundle also selects workspace/knowledge, so it must stop.
    with pytest.raises(OSError, match="the database workspace/knowledge/knowledge.db "):
        portability.create_export_zip(memory_only=True)


@pytest.mark.parametrize("name", ["uploads", "outbox", "snapshots"])
def test_a_store_named_like_an_excluded_folder_is_exported(
    tmp_path: Path, monkeypatch, name: str
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    db = home / "memory_stores" / name / "memory.db"
    (db.parent / "uploads").mkdir(parents=True)
    (db.parent / "uploads" / "left-out.txt").write_text("x", encoding="utf-8")
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("CREATE TABLE notes(v)")
    data, manifest = portability.create_export_zip()
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        carried = {n.split("/", 1)[1] for n in zf.namelist()}
    assert f"memory_stores/{name}/memory.db" in carried
    assert not any("left-out" in n for n in carried)
    assert manifest["contents"]["memory_store_count"] == 1


@pytest.mark.skipif(not platform_compat.IS_POSIX, reason="needs a symlink without a privilege")
@pytest.mark.parametrize("name", ["memory.db", "memory_index.db"])
def test_a_linked_root_database_stops_the_export_by_name(
    tmp_path: Path, monkeypatch, name: str
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    elsewhere = tmp_path / "elsewhere.db"
    with closing(sqlite3.connect(elsewhere)) as conn:
        conn.execute("CREATE TABLE notes(v)")
    (home / name).symlink_to(elsewhere)
    for export in (
        lambda: portability.plan_export(include_sessions=True),
        portability.create_export_zip,
    ):
        with pytest.raises(OSError, match=f"the database {name} is a link"):
            export()


@contextmanager
def _row_only_in_the_wal(db: Path, build: Path, state: str) -> Iterator[None]:
    """Put a database at *db* whose newest row is only in its ``-wal``.

    ``open``: the store that wrote it stays open. ``left``: it is gone, as after a crash,
    and only the database and its ``-wal`` are on disk.
    """
    made = db if state == "open" else build / "made.db"
    made.parent.mkdir(parents=True, exist_ok=True)
    # The export's own driver: two SQLite libraries in one process share no locks.
    with closing(portability.sqlite3.connect(str(made), isolation_level=None)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA wal_autocheckpoint=0")
        conn.execute("CREATE TABLE notes(v)")
        conn.execute("INSERT INTO notes VALUES ('folded')")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.execute("INSERT INTO notes VALUES ('wal only')")
        if state == "left":
            for suffix in ("", "-wal"):
                shutil.copyfile(f"{made}{suffix}", f"{db}{suffix}")
        yield


def _copied_outside(folder: Path, dest: Path) -> dict[str, bytes]:
    """The files of *folder*, read by another process: a close here drops the store's locks."""
    code = "import shutil, sys; shutil.copytree(sys.argv[1], sys.argv[2])"
    subprocess.run(
        [sys.executable, "-c", code, str(folder), str(dest)],
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    return {path.name: path.read_bytes() for path in dest.iterdir() if path.is_file()}


def _notes(db: Path) -> list[str]:
    with closing(sqlite3.connect(str(db))) as conn:
        return [row[0] for row in conn.execute("SELECT v FROM notes ORDER BY rowid")]


@pytest.mark.skipif(not platform_compat.IS_POSIX, reason="needs a symlink without a privilege")
@pytest.mark.parametrize("state", ["open", "left"])
@pytest.mark.parametrize("name", ["memory.db", "memory_index.db"])
@pytest.mark.parametrize("api", ["plan", "zip", "stream"])
def test_a_refused_linked_database_keeps_its_target_byte_for_byte(
    tmp_path: Path, monkeypatch, api: str, name: str, state: str
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    target = elsewhere / "target.db"
    (home / name).symlink_to(target)
    with _row_only_in_the_wal(target, tmp_path / "build", state):
        before = _copied_outside(elsewhere, tmp_path / "before")
        assert before["target.db-wal"]
        with pytest.raises(OSError, match=f"the database {name} is a link"):
            if api == "plan":
                portability.plan_export(include_sessions=True)
            elif api == "zip":
                portability.create_export_zip()
            else:
                plan = portability.plan_export()
                portability.stream_export_zip(lambda _chunk: None, plan)
        assert _copied_outside(elsewhere, tmp_path / "after") == before


@pytest.mark.parametrize("state", ["open", "left"])
@pytest.mark.parametrize("name", ["memory.db", "memory_index.db"])
@pytest.mark.parametrize("scope", ["memory", "no chats", "chats"])
@pytest.mark.parametrize("api", ["zip", "stream"])
def test_a_row_that_is_only_in_the_wal_is_exported(
    tmp_path: Path, monkeypatch, api: str, scope: str, name: str, state: str
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    options = {"include_sessions": scope == "chats", "memory_only": scope == "memory"}
    with _row_only_in_the_wal(home / name, tmp_path / "build", state):
        outside = _copied_outside(home, tmp_path / "before")
        alone = tmp_path / "alone.db"
        alone.write_bytes(outside[name])
        assert _notes(alone) == ["folded"]  # the database file itself lacks the newest row
        if api == "zip":
            data, _manifest = portability.create_export_zip(**options)
        else:
            sent = bytearray()
            portability.stream_export_zip(sent.extend, portability.plan_export(**options))
            data = bytes(sent)
    exported = tmp_path / "exported.db"
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        (member,) = [n for n in zf.namelist() if n.split("/", 1)[1] == name]
        exported.write_bytes(zf.read(member))
    assert _notes(exported) == ["folded", "wal only"]


@pytest.mark.parametrize("name", ["memory.db", "memory_index.db"])
@pytest.mark.parametrize("scope", ["memory", "no chats", "chats"])
@pytest.mark.parametrize("api", ["zip", "stream"])
def test_a_database_left_in_the_middle_of_a_write_is_exported(
    tmp_path: Path, monkeypatch, api: str, scope: str, name: str
) -> None:
    """A killed writer's rollback journal needs a writable open before a read can start."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    db = home / name
    die_writing = (
        "import os, sqlite3, sys\n"
        "conn = sqlite3.connect(sys.argv[1], isolation_level=None)\n"
        "conn.execute('PRAGMA journal_mode=DELETE')\n"
        "conn.execute('CREATE TABLE notes(v)')\n"
        "conn.execute('CREATE TABLE filler(b)')\n"
        "conn.executemany('INSERT INTO filler VALUES (?)', [(b'x' * 3000,)] * 200)\n"
        "conn.execute(\"INSERT INTO notes VALUES ('kept')\")\n"
        "conn.execute('PRAGMA cache_size=5')\n"
        "conn.execute('BEGIN')\n"
        "conn.execute(\"INSERT INTO notes VALUES ('interrupted')\")\n"
        "conn.execute('UPDATE filler SET b = randomblob(3000)')\n"
        "os._exit(0)\n"
    )
    subprocess.run(
        [sys.executable, "-c", die_writing, str(db)], check=True, timeout=FALLBACK_TIMEOUT_SECS
    )
    assert Path(f"{db}-journal").stat().st_size
    options = {"include_sessions": scope == "chats", "memory_only": scope == "memory"}
    if api == "zip":
        data, _manifest = portability.create_export_zip(**options)
    else:
        sent = bytearray()
        portability.stream_export_zip(sent.extend, portability.plan_export(**options))
        data = bytes(sent)
    exported = tmp_path / "exported.db"
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        (member,) = [n for n in zf.namelist() if n.split("/", 1)[1] == name]
        exported.write_bytes(zf.read(member))
    assert _notes(exported) == ["kept"]


def test_a_store_folder_in_another_case_counts_where_case_tells_nothing(monkeypatch) -> None:
    with monkeypatch.context() as mp:
        mp.setattr(platform_compat, "IS_POSIX", False)
        below = portability_export._database_below(PurePath("memory_stores/Helper"))
    assert below is not None and below.as_posix() == "memory_stores/helper/memory.db"


def test_a_spelling_that_cannot_be_compared_stops_the_export(monkeypatch) -> None:
    def refuse(error: type[OSError]):
        def lstat(*_args, **_kwargs):
            raise error()

        with monkeypatch.context() as mp:
            mp.setattr(os, "lstat", lstat)
            return portability_export._same_entry("Knowledge", "knowledge")

    with pytest.raises(PermissionError):
        refuse(PermissionError)
    assert refuse(FileNotFoundError) is False
    assert refuse(NotADirectoryError) is False


def test_a_folder_named_like_a_sidecar_keeps_its_files(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    note = home / "workspace" / "knowledge" / "Knowledge.db-WAL" / "note.md"
    note.parent.mkdir(parents=True)
    note.write_text("mine", encoding="utf-8")
    monkeypatch.setattr(portability_export, "_same_entry", lambda *args: True)
    data, _manifest = portability.create_export_zip()
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        assert any(n.endswith("/Knowledge.db-WAL/note.md") for n in zf.namelist())


@pytest.mark.skipif(not hasattr(os, "O_PATH"), reason="Linux only")
def test_a_traversal_only_pin_never_asks_to_read_a_folder(tmp_path: Path, monkeypatch) -> None:
    """The first folder, ``/``, included: it may refuse listing like any other."""
    flags: list[int] = []
    real_open = os.open

    def record(path, flag, *args, **kwargs):
        flags.append(flag)
        return real_open(path, flag, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(os, "open", record)
        fd = pinned_fs.pin_parent(os.path.realpath(tmp_path), what="test", traverse_only=True)
    os.close(fd)
    assert flags and all(flag & os.O_PATH for flag in flags)


@pytest.mark.skipif(not platform_compat.IS_POSIX, reason="only POSIX matches a case variant")
def test_a_link_at_a_case_variant_of_the_library_stops_the_export(
    tmp_path: Path, monkeypatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    db = home / "workspace" / "knowledge" / "Knowledge.db"
    db.parent.mkdir(parents=True)
    (tmp_path / "elsewhere.db").touch()
    db.symlink_to(tmp_path / "elsewhere.db")
    monkeypatch.setattr(portability_export, "_same_entry", lambda *args: True)
    with pytest.raises(OSError, match="workspace/knowledge/knowledge.db is a link"):
        portability.create_export_zip()


@pytest.mark.parametrize("name", ["memory.db", "memory_index.db"])
@pytest.mark.parametrize("state", ["rows", "empty", "new"])
def test_named_store_databases_still_export(tmp_path, monkeypatch, name, state) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    db = home / "memory_stores" / "helper" / name
    db.parent.mkdir(parents=True)
    if state == "new":
        db.touch()
    else:
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("CREATE TABLE notes(v)")
            if state == "rows":
                conn.execute("INSERT INTO notes VALUES ('kept')")
                conn.commit()
    data, manifest = portability.create_export_zip()
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        member = next(n for n in zf.namelist() if n.endswith(f"/helper/{name}"))
        assert zf.getinfo(member).external_attr >> 16 == 0o600
        copy = tmp_path / "copy.db"
        copy.write_bytes(zf.read(member))
    with closing(sqlite3.connect(copy)) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        if state != "new":
            assert conn.execute("SELECT v FROM notes").fetchall() == (
                [("kept",)] if state == "rows" else []
            )
    assert manifest["contents"]["memory_store_count"] == 1


def test_a_replaced_named_store_never_reaches_the_archive(tmp_path, monkeypatch) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    db = home / "memory_stores" / "helper" / "memory.db"
    db.parent.mkdir(parents=True)
    other = tmp_path / "foreign.db"
    for path, value in ((db, "kept"), (other, "foreign")):
        with closing(sqlite3.connect(path)) as conn:
            conn.execute("CREATE TABLE notes(v)")
            conn.execute("INSERT INTO notes VALUES (?)", (value,))
            conn.commit()
    real_backup = portability._backup_sqlite
    real_copy = portability_stream._copy_database_consistently
    sent = []

    def replace_then_backup(src, dest):
        if src.name == db.name:
            os.replace(other, db)  # rename-ok: the test swap
        return real_backup(src, dest)

    def replace_then_copy(src, dest, **kwargs):
        if src.name == db.name:
            os.replace(other, db)  # rename-ok: the test swap
        return real_copy(src, dest, **kwargs)

    monkeypatch.setattr(portability, "_backup_sqlite", replace_then_backup)
    monkeypatch.setattr(portability_stream, "_copy_database_consistently", replace_then_copy)
    plan = portability.plan_export()
    with pytest.raises(OSError, match="was replaced while it was copied"):
        portability.stream_export_zip(sent.append, plan)
    # Even a ZIP member header must not go out before the copy has been verified.
    assert b"memory_stores/helper/memory.db" not in b"".join(sent)


@pytest.mark.parametrize(
    ("suffix", "kind"),
    [
        *((s, k) for s in ("-wal", "-shm", "-journal") for k in ("hardlink", "directory")),
        ("-wal", "replacement"),
        ("-shm", "replacement"),
    ],
)
def test_unsafe_database_sidecars_fail_before_archiving(
    tmp_path, monkeypatch, suffix, kind
) -> None:
    home = tmp_path / "home"
    db = home / "workspace" / "knowledge" / "knowledge.db"
    db.parent.mkdir(parents=True)
    db.touch()
    sidecar = Path(f"{db}{suffix}")
    if kind == "directory":
        sidecar.mkdir()
    else:
        sidecar.touch()
        if kind == "hardlink":
            (tmp_path / "alias").hardlink_to(sidecar)
    copied = []
    archive = zipfile.ZipFile(io.BytesIO(), "w")

    def copy(src, dest, **kwargs):
        copied.append(src)
        if kind == "replacement":
            replacement = tmp_path / "replacement"
            replacement.touch()
            os.replace(replacement, sidecar)  # rename-ok: the test swap
        return portability_stream.DB_COPIED

    monkeypatch.setattr(portability_stream, "_copy_database_consistently", copy)
    with pytest.raises(OSError, match="sidecar|replaced"):
        portability_stream._add_tree_database(
            archive, str(home), PurePath("workspace/knowledge/knowledge.db"), db, db.lstat(), "db"
        )
    assert copied == ([db] if kind == "replacement" else [])
    assert archive.namelist() == []


def test_the_size_pass_refuses_a_hard_linked_log_before_sqlite_reads_it(
    tmp_path, monkeypatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    db = home / "workspace" / "knowledge" / "knowledge.db"
    db.parent.mkdir(parents=True)
    db.touch()
    log = Path(f"{db}-wal")
    log.touch()
    (tmp_path / "alias").hardlink_to(log)
    measured = []
    monkeypatch.setattr(portability, "_sqlite_logical_size", measured.append)
    with pytest.raises(OSError, match="sidecar"):
        portability.plan_export(include_sessions=True)
    assert db not in measured


@pytest.mark.parametrize("change", ["appear", "grow", "checkpoint", "disappear", "new journal"])
def test_normal_wal_changes_do_not_refuse_a_copy(tmp_path, monkeypatch, change) -> None:
    home = tmp_path / "home"
    db = home / "workspace" / "knowledge" / "knowledge.db"
    db.parent.mkdir(parents=True)
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("CREATE TABLE notes(v)")
    wal = Path(f"{db}{'-journal' if change == 'new journal' else '-wal'}")
    if change != "appear":
        wal.write_bytes(b"old")

    def copy(src, dest, **kwargs):
        # Model a consistent copy and the sidecar's lifecycle without giving
        # synthetic WAL bytes to SQLite or replacing a grow/truncate's inode.
        with closing(sqlite3.connect(dest)) as conn:
            conn.execute("CREATE TABLE notes(v)")
        if change == "disappear":
            wal.unlink()
        elif change == "new journal":
            fresh = tmp_path / "fresh"
            fresh.touch()
            os.replace(fresh, wal)  # rename-ok: the test swap
        else:
            wal.write_bytes(b"new pages" if change != "checkpoint" else b"")
        return portability_stream.DB_COPIED

    monkeypatch.setattr(portability_stream, "_copy_database_consistently", copy)
    with zipfile.ZipFile(io.BytesIO(), "w") as zf:
        portability_stream._add_tree_database(
            zf, str(home), PurePath("workspace/knowledge/knowledge.db"), db, db.lstat(), "db"
        )
        assert zf.namelist() == ["db"]


@pytest.mark.parametrize("failed_lookup", ["spelled", "lower"])
@pytest.mark.parametrize("error", [FileNotFoundError, NotADirectoryError, PermissionError, OSError])
def test_same_entry_lookup_errors_are_not_matches(
    tmp_path, monkeypatch, failed_lookup, error
) -> None:
    entry = tmp_path / "entry"
    entry.touch()
    checked = entry.lstat()

    def lstat(path):
        if path == failed_lookup:
            raise error("lookup refused")
        return checked

    with monkeypatch.context() as mp:
        mp.setattr(os, "lstat", lstat)
        if error in (FileNotFoundError, NotADirectoryError):
            assert portability_export._same_entry("spelled", "lower") is False
        else:
            with pytest.raises(error, match="lookup refused"):
                portability_export._same_entry("spelled", "lower")


@pytest.mark.skipif(not platform_compat.IS_POSIX, reason="POSIX case comparison")
def test_distinct_knowledge_folder_keeps_its_wal_named_file(tmp_path, monkeypatch) -> None:
    home = tmp_path / "home"
    workspace = home / "workspace"
    workspace.mkdir(parents=True)
    regular = workspace / "knowledge"
    regular.write_bytes(b"ordinary file")
    folder = workspace / "Knowledge"
    if folder.exists():
        pytest.skip("this volume ignores case for these entries")
    folder.mkdir()
    note = folder / "knowledge.db-wal"
    note.write_bytes(b"ordinary WAL-named file")
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    data, _manifest = portability.create_export_zip()
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        carried = {n.split("/", 1)[1]: zf.read(n) for n in zf.namelist()}
    assert carried["workspace/knowledge"] == b"ordinary file"
    assert carried["workspace/Knowledge/knowledge.db-wal"] == b"ordinary WAL-named file"


@pytest.mark.skipif(not platform_compat.IS_POSIX, reason="POSIX case comparison")
def test_store_readme_keeps_its_listed_case(tmp_path, monkeypatch) -> None:
    home = tmp_path / "home"
    readme = home / "memory_stores" / "README"
    readme.parent.mkdir(parents=True)
    readme.write_bytes(b"store notes")
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    with monkeypatch.context() as mp:
        mp.setattr(portability_export, "_same_entry", lambda *args: True)
        data, _manifest = portability.create_export_zip()
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        carried = {n.split("/", 1)[1] for n in zf.namelist()}
    assert "memory_stores/README" in carried
    assert "memory_stores/readme" not in carried


def test_invalid_store_cache_is_excluded_and_not_counted(tmp_path, monkeypatch) -> None:
    home = tmp_path / "home"
    cache = home / "memory_stores" / "__pycache__" / "x.pyc"
    cache.parent.mkdir(parents=True)
    cache.write_bytes(b"rebuildable")
    db = home / "memory_stores" / "uploads" / "memory.db"
    db.parent.mkdir()
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("CREATE TABLE notes(v)")
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    data, manifest = portability.create_export_zip()
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        carried = {n.split("/", 1)[1] for n in zf.namelist()}
    assert "memory_stores/uploads/memory.db" in carried
    assert "memory_stores/__pycache__/x.pyc" not in carried
    assert manifest["contents"]["memory_store_count"] == 1


def test_windows_live_store_check_never_stats_library_or_task_paths(tmp_path, monkeypatch) -> None:
    from kiro_crew.dashboard.handlers import files

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(files, "config_dir", lambda: home)
    monkeypatch.setattr(platform_compat, "IS_POSIX", False)
    target = home / "notes.txt"
    target.touch()
    memory = home / "memory.db"
    memory.touch()
    real_stat = os.stat
    asked = []

    def guarded_stat(path, *args, **kwargs):
        asked.append(str(path))
        assert not str(path).startswith((str(home / "workspace"), str(home / "tasks")))
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", guarded_stat)
    assert not files._is_live_store_file(str(target))
    assert files._is_live_store_file(str(memory))
    assert str(memory) in asked
