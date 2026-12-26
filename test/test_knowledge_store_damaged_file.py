"""A damaged knowledge.db is moved aside so the gateway still starts.

The gateway builds the Knowledge Library store before its listener binds, so a
file SQLite reports as damaged must not raise out of that build.
"""

from __future__ import annotations

import logging
import os
import types
from collections.abc import Iterator
from pathlib import Path

import pytest

from kiro_crew import platform_compat
from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.knowledge.store import KnowledgeStore
from kiro_crew.platform_compat import IS_WINDOWS
from kiro_crew.sqlite_quarantine import quarantine_sqlite_file

_GARBAGE = b"this is not a sqlite file " * 400
# Python's ``open`` does not share delete access, so while the handle lives
# Windows refuses to rename the file (WinError 32); POSIX renames it anyway.
_WINDOWS_HOLD = pytest.mark.skipif(
    not IS_WINDOWS, reason="only Windows refuses to rename a file another handle holds"
)


@pytest.fixture
def stores() -> Iterator[list[KnowledgeStore]]:
    opened: list[KnowledgeStore] = []
    yield opened
    for s in opened:
        s._close_all_for_tests()


def _damaged_library(path: Path) -> None:
    """A real library whose pages past the header are overwritten."""
    s = KnowledgeStore(str(path))
    s.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    s._close_all_for_tests()
    data = bytearray(path.read_bytes())
    data[4096:] = b"\xab" * (len(data) - 4096)
    path.write_bytes(bytes(data))
    for suffix in ("-wal", "-shm"):
        path.with_name(path.name + suffix).unlink(missing_ok=True)


def _quarantined(path: Path) -> list[Path]:
    return sorted(p for p in path.parent.iterdir() if p.name.startswith(path.name + ".corrupt-"))


def test_a_file_that_is_not_a_database_is_moved_aside(tmp_path: Path, stores) -> None:
    db = tmp_path / "knowledge.db"
    db.write_bytes(_GARBAGE)
    with pytest.raises(sqlite3.DatabaseError):
        KnowledgeStore(str(db))

    store = KnowledgeStore.open_recovering(str(db))
    stores.append(store)

    assert store.db.execute("SELECT count(*) FROM items").fetchone()[0] == 0
    kept = [p for p in _quarantined(db) if not p.name.endswith(("-wal", "-shm", "-journal"))]
    assert len(kept) == 1
    assert kept[0].read_bytes() == _GARBAGE


def test_a_malformed_library_is_moved_aside(tmp_path: Path, stores) -> None:
    db = tmp_path / "knowledge.db"
    _damaged_library(db)
    with pytest.raises(sqlite3.DatabaseError, match="malformed"):
        KnowledgeStore(str(db))

    store = KnowledgeStore.open_recovering(str(db))
    stores.append(store)

    assert store.db.execute("SELECT count(*) FROM sources").fetchone()[0] == 0
    assert _quarantined(db)


def test_a_healthy_library_is_left_in_place(tmp_path: Path, stores) -> None:
    db = tmp_path / "knowledge.db"
    first = KnowledgeStore(str(db))
    first.db.execute(
        "INSERT INTO sources (id, name, source_type, uri, created_at, updated_at) "
        "VALUES ('s1', 'n', 'local_file', 'file:///x', 't', 't')"
    )
    first._close_all_for_tests()

    store = KnowledgeStore.open_recovering(str(db))
    stores.append(store)

    assert store.db.execute("SELECT count(*) FROM sources").fetchone()[0] == 1
    assert _quarantined(db) == []


@pytest.mark.parametrize("suffix", ["-wal", "-shm"])
def test_by_default_a_sidecar_that_will_not_move_is_reported_and_the_file_still_moves(
    tmp_path: Path, monkeypatch, suffix: str
) -> None:
    """The task store's contract: a stuck sidecar never stops its recreate."""
    import kiro_crew.sqlite_quarantine as q

    db = tmp_path / "knowledge.db"
    db.write_bytes(_GARBAGE)
    (tmp_path / f"knowledge.db{suffix}").write_bytes(b"side")

    def _refuse(src: Path, dst: Path) -> None:
        raise PermissionError("held open")

    monkeypatch.setattr(q, "move_without_overwrite", _refuse)
    moved = quarantine_sqlite_file(db)

    assert not db.exists()
    assert moved.target.read_bytes() == _GARBAGE
    assert moved.left and f"knowledge.db{suffix}" in moved.left[0]


def test_a_wal_that_will_not_move_keeps_everything_in_place(tmp_path: Path, monkeypatch) -> None:
    """Another opener holds a real WAL with committed, unmerged writes.

    The WAL cannot move (Windows refuses while it is open). A new library
    beside it would overwrite those pages, so nothing may move or be created.
    """
    import kiro_crew.sqlite_quarantine as q

    db = tmp_path / "knowledge.db"
    wal_path = tmp_path / "knowledge.db-wal"
    s = KnowledgeStore(str(db))
    s.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    s.db.execute("PRAGMA wal_autocheckpoint=0")
    for n in range(50):
        s.db.execute(
            "INSERT INTO sources (id, name, source_type, uri, created_at, updated_at) "
            "VALUES (?, 'n', 'local_file', ?, 't', 't')",
            (f"s{n}", f"file:///x{n}"),
        )
    # The store's own driver: two SQLite libraries in one process do not see
    # each other's locks, so a stdlib opener would not stop the WAL's removal.
    other = sqlite3.connect(str(db))
    other.execute("SELECT count(*) FROM sources").fetchone()
    try:
        s._close_all_for_tests()
        wal = wal_path.read_bytes()
        assert len(wal) > 4096
        with db.open("r+b") as fh:
            fh.write(b"\xab" * 100)
        db_before = db.read_bytes()
        real_move = q.move_without_overwrite

        def _refuse_wal(src: Path, dst: Path) -> None:
            if src.name.endswith("-wal"):
                raise PermissionError("held open by another process")
            real_move(src, dst)

        monkeypatch.setattr(q, "move_without_overwrite", _refuse_wal)
        with pytest.raises(OSError, match="kept in place"):
            KnowledgeStore.open_recovering(str(db))

        assert db.read_bytes() == db_before
        assert wal_path.read_bytes() == wal
        assert _quarantined(db) == []
    finally:
        other.close()


def test_a_journal_that_will_not_move_puts_moved_files_back(tmp_path: Path, monkeypatch) -> None:
    import kiro_crew.sqlite_quarantine as q

    db = tmp_path / "knowledge.db"
    db.write_bytes(_GARBAGE)
    wal = tmp_path / "knowledge.db-wal"
    journal = tmp_path / "knowledge.db-journal"
    wal.write_bytes(b"wal pages")
    journal.write_bytes(b"journal pages")
    real_move = q.move_without_overwrite

    def _refuse_journal(src: Path, dst: Path, **kwargs) -> None:
        if src.name.endswith("-journal"):
            raise PermissionError("held open")
        real_move(src, dst, **kwargs)

    monkeypatch.setattr(q, "move_without_overwrite", _refuse_journal)
    with pytest.raises(OSError, match="kept in place"):
        quarantine_sqlite_file(db, data_sidecars_must_move=True)

    assert db.read_bytes() == _GARBAGE
    assert wal.read_bytes() == b"wal pages"
    assert journal.read_bytes() == b"journal pages"
    assert _quarantined(db) == []


def test_a_recovered_library_carries_the_notice(tmp_path: Path, stores) -> None:
    db = tmp_path / "knowledge.db"
    db.write_bytes(_GARBAGE)

    store = KnowledgeStore.open_recovering(str(db))
    stores.append(store)

    (kept,) = [p for p in _quarantined(db) if not p.name.endswith(("-wal", "-shm", "-journal"))]
    (notice,) = store.warnings
    assert kept.name in notice
    # The user's words: no path and no SQLite error text on screen.
    assert str(tmp_path) not in notice and "not a database" not in notice


def test_a_database_that_will_not_move_leaves_no_placeholder(tmp_path: Path, monkeypatch) -> None:
    import kiro_crew.sqlite_quarantine as q

    db = tmp_path / "knowledge.db"
    db.write_bytes(_GARBAGE)

    def _refuse(src, dst) -> None:
        raise PermissionError("held open")

    monkeypatch.setattr(q.os, "replace", _refuse)
    with pytest.raises(PermissionError):
        quarantine_sqlite_file(db)

    assert db.read_bytes() == _GARBAGE
    assert _quarantined(db) == []


@_WINDOWS_HOLD
def test_a_held_damaged_library_stays_in_place_and_a_warning_names_it(
    tmp_path: Path, caplog
) -> None:
    db = tmp_path / "knowledge.db"
    db.write_bytes(_GARBAGE)

    with db.open("rb"), caplog.at_level(logging.WARNING, logger="kiro_crew.knowledge.store"):
        with pytest.raises(PermissionError):
            KnowledgeStore.open_recovering(str(db))

    assert db.read_bytes() == _GARBAGE
    assert _quarantined(db) == []
    messages = [r.getMessage() for r in caplog.records if r.name == "kiro_crew.knowledge.store"]
    assert len(messages) == 1, messages
    assert str(db) in messages[0] and "kept in place" in messages[0]


@_WINDOWS_HOLD
def test_a_short_hold_on_a_damaged_library_clears_inside_the_retry(
    tmp_path: Path, monkeypatch, stores
) -> None:
    import kiro_crew.atomic_write as aw

    db = tmp_path / "knowledge.db"
    db.write_bytes(_GARBAGE)
    with db.open("rb") as holder:
        # The other program lets go during the rename retry's first back-off.
        monkeypatch.setattr(aw, "time", types.SimpleNamespace(sleep=lambda _s: holder.close()))
        try:
            store = KnowledgeStore.open_recovering(str(db))
        except PermissionError as exc:
            pytest.fail(f"the short hold was not retried: {exc}")
        stores.append(store)
        assert holder.closed

    (kept,) = [p for p in _quarantined(db) if not p.name.endswith(("-wal", "-shm", "-journal"))]
    assert kept.read_bytes() == _GARBAGE
    (notice,) = store.warnings
    assert kept.name in notice


def test_a_locked_database_is_not_moved(tmp_path: Path, monkeypatch) -> None:
    db = tmp_path / "knowledge.db"
    db.write_bytes(b"placeholder")

    def _locked(self, *_a, **_k):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(KnowledgeStore, "__init__", _locked)
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        KnowledgeStore.open_recovering(str(db))
    assert db.read_bytes() == b"placeholder"
    assert _quarantined(db) == []


def test_the_gateway_store_opens_over_a_damaged_file(tmp_path: Path, monkeypatch, stores) -> None:
    import kiro_crew.dashboard.state as state_mod

    monkeypatch.setattr(state_mod, "config_dir", lambda: tmp_path)
    db_dir = tmp_path / "workspace" / "knowledge"
    db_dir.mkdir(parents=True)
    (db_dir / "knowledge.db").write_bytes(_GARBAGE)

    notes: list[tuple[str, str, str]] = []
    holder = types.SimpleNamespace(
        _knowledge_store=None,
        notify=lambda kind, title, body, **k: notes.append((kind, body, k.get("url"))),
    )
    store = state_mod.DashboardState.knowledge_store.fget(holder)
    stores.append(store)

    assert store.db.execute("SELECT count(*) FROM items").fetchone()[0] == 0
    (kept,) = [
        p
        for p in _quarantined(db_dir / "knowledge.db")
        if not p.name.endswith(("-wal", "-shm", "-journal"))
    ]
    # The user sees it on the dashboard, not only in the log.
    (note,) = notes
    assert kept.name in note[1] and note[2] == "/knowledge"


def test_the_gateway_store_sends_no_notice_for_a_healthy_file(
    tmp_path: Path, monkeypatch, stores
) -> None:
    import kiro_crew.dashboard.state as state_mod

    monkeypatch.setattr(state_mod, "config_dir", lambda: tmp_path)
    notes: list[object] = []
    holder = types.SimpleNamespace(_knowledge_store=None, notify=lambda *a, **k: notes.append(a))
    stores.append(state_mod.DashboardState.knowledge_store.fget(holder))

    assert notes == []


def _windows_renames_refuse(monkeypatch, folder: Path, held) -> None:
    real_rename, real_link = os.rename, os.link

    def _ours(path) -> bool:
        return Path(os.fspath(path)).parent == folder

    def _link(src, dst, *args, **kwargs) -> None:
        if _ours(src) and ".corrupt-" not in os.fspath(src):
            raise AssertionError("a move on Windows made a hard link")
        real_link(src, dst, *args, **kwargs)

    def _rename(src, dst, *args, **kwargs) -> None:
        if _ours(src) and held(Path(os.fspath(src))):
            raise PermissionError(13, "used by another process", os.fspath(src))
        real_rename(src, dst, *args, **kwargs)

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(os, "link", _link)
    monkeypatch.setattr(os, "rename", _rename)


def _unlink_refused(monkeypatch, refuse) -> None:
    real_unlink = Path.unlink

    def _unlink(self: Path, missing_ok: bool = False) -> None:
        if refuse(self):
            raise PermissionError(13, "held open", str(self))
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", _unlink)


@pytest.mark.parametrize("held", ["-wal", "-journal"])
def test_a_held_data_sidecar_on_windows_leaves_the_folder_as_it_was(
    tmp_path: Path, monkeypatch, held: str
) -> None:
    db = tmp_path / "knowledge.db"
    db.write_bytes(_GARBAGE)
    for suffix in ("-wal", "-journal", "-shm"):
        (tmp_path / f"knowledge.db{suffix}").write_bytes(suffix.encode())
    before = sorted(os.listdir(tmp_path))
    _windows_renames_refuse(monkeypatch, tmp_path, lambda p: p.name.endswith(held))

    with pytest.raises(OSError, match=f"knowledge.db{held} could not be moved.*kept in place"):
        quarantine_sqlite_file(db, data_sidecars_must_move=True)

    assert sorted(os.listdir(tmp_path)) == before
    assert db.read_bytes() == _GARBAGE
    for suffix in ("-wal", "-journal", "-shm"):
        assert (tmp_path / f"knowledge.db{suffix}").read_bytes() == suffix.encode()


def test_a_held_shm_on_windows_is_reported_and_leaves_no_copy_beside_it(
    tmp_path: Path, monkeypatch
) -> None:
    db = tmp_path / "knowledge.db"
    db.write_bytes(_GARBAGE)
    (shm := tmp_path / "knowledge.db-shm").write_bytes(b"index")
    _windows_renames_refuse(monkeypatch, tmp_path, lambda p: p.name.endswith("-shm"))

    result = quarantine_sqlite_file(db)

    assert [left.split()[0] for left in result.left] == ["knowledge.db-shm"]
    assert sorted(os.listdir(tmp_path)) == sorted([result.target.name, shm.name])
    assert shm.read_bytes() == b"index"


@pytest.mark.parametrize("windows", [False, True])
def test_a_put_back_whose_copy_will_not_unlink_still_restores_the_live_name(
    tmp_path: Path, monkeypatch, windows: bool
) -> None:
    db = tmp_path / "knowledge.db"
    db.write_bytes(_GARBAGE)
    (wal := tmp_path / "knowledge.db-wal").write_bytes(b"wal pages")
    (journal := tmp_path / "knowledge.db-journal").write_bytes(b"journal pages")

    def _held(p: Path) -> bool:
        return p == journal or (".corrupt-" in p.name and p.name.endswith("-wal"))

    if windows:
        _windows_renames_refuse(monkeypatch, tmp_path, _held)
    else:
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    _unlink_refused(monkeypatch, _held)

    with pytest.raises(OSError, match="kept in place"):
        quarantine_sqlite_file(db, data_sidecars_must_move=True)

    assert db.read_bytes() == _GARBAGE
    assert wal.read_bytes() == b"wal pages"
    assert journal.read_bytes() == b"journal pages"
    assert not [p for p in _quarantined(db) if p.name.endswith("-journal")]


def test_a_source_another_process_removed_counts_as_moved(tmp_path: Path, monkeypatch) -> None:
    import kiro_crew.sqlite_quarantine as q

    src, dst = tmp_path / "x.db-wal", tmp_path / "x.db.corrupt-1-wal"
    src.write_bytes(b"wal pages")
    real_unlink = Path.unlink

    def _unlink(self: Path, missing_ok: bool = False) -> None:
        real_unlink(self, missing_ok=missing_ok)
        if self == src:
            raise FileNotFoundError(2, "No such file or directory", str(self))

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(Path, "unlink", _unlink)
    q.move_without_overwrite(src, dst)

    assert dst.read_bytes() == b"wal pages" and not src.exists()


@_WINDOWS_HOLD
def test_a_wal_another_handle_holds_leaves_no_link_beside_the_database(tmp_path: Path) -> None:
    (db := tmp_path / "knowledge.db").write_bytes(_GARBAGE)
    (wal := tmp_path / "knowledge.db-wal").write_bytes(b"wal pages")
    before = sorted(os.listdir(tmp_path))

    with wal.open("rb"):
        with pytest.raises(OSError, match="kept in place"):
            quarantine_sqlite_file(db, data_sidecars_must_move=True)
        assert sorted(os.listdir(tmp_path)) == before
