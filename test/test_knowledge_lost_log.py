"""A knowledge library whose ``-wal`` was deleted while open saves a copy and stops writing.

Every case uses the real store on a real file, with both SQLite drivers, and reads the
outcome through a separate connection. The usual deletion is made the way it happens: this
process loses its file locks, and another program's close then takes the log for its own.
"""

from __future__ import annotations

import argparse
import asyncio
import gc
import importlib
import json
import logging
import os
import sqlite3 as stdlib_sqlite3
import subprocess
import sys
import threading
import weakref
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from kiro_crew import cli_knowledge, mcp_core
from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.knowledge import store as store_module
from kiro_crew.knowledge.store import KnowledgeStore
from kiro_crew.mcp_tools import knowledge as knowledge_tools
from kiro_crew.testing.wait import default_timeout, wait_until

pytestmark = [
    pytest.mark.skipif(os.name == "nt", reason="Windows refuses to delete an open file"),
    pytest.mark.xdist_group(name="knowledge_lost_log"),
]

# Runs each case in a fork of its own, with the SQLite driver named in argv[2], on a library
# `<argv[1]>/<case>/knowledge.db` with one item in the file and three only in its log.
_CASES = """
import gc, hashlib, json, os, resource, subprocess, sys, threading
folder, driver, seconds = sys.argv[1], sys.argv[2], float(sys.argv[3])
if driver == "stdlib":
    sys.modules["pysqlite3"] = None
from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.knowledge.store import KnowledgeStore

OTHER = '''
import sqlite3, sys
c = sqlite3.connect(sys.argv[1], isolation_level=None)
c.execute("SELECT count(*) FROM items").fetchall()
for statement in sys.argv[2:]:
    c.execute(statement).fetchall()
c.close()
'''
READER = '''
import sqlite3, sys
c = sqlite3.connect(sys.argv[1], isolation_level=None)
c.execute("BEGIN")
c.execute("SELECT count(*) FROM items").fetchall()
print("reading", flush=True)
sys.stdin.read()
'''

def digest(db):
    # In a fork: closing a descriptor of the library here would drop SQLite's locks.
    out, into = os.pipe()
    pid = os.fork()
    if not pid:
        os.write(into, hashlib.sha256(open(db, "rb").read()).digest())
        os._exit(0)
    os.waitpid(pid, 0)
    os.close(into)
    try:
        return os.read(out, 32).hex()
    finally:
        os.close(out)

def another_program_closes(db, *statements):
    for name in (db, db + "-shm"):  # any close of a descriptor drops this process's locks
        os.close(os.open(name, os.O_RDONLY))
    subprocess.run([sys.executable, "-c", OTHER, db, *statements], check=True, timeout=seconds)
    assert not os.path.exists(db + "-wal"), "its close did not delete the log"

def unlinked(db):
    os.unlink(db + "-wal")
    os.unlink(db + "-shm")

def refused(store, title="refused"):
    try:
        store.add_item(title, "text", "document")
    except sqlite3.OperationalError as exc:
        return str(exc)

def titles(store):
    return sorted(row["title"] for row in store.db.execute("SELECT title FROM items"))

def in_thread(fn, *args):
    box = []
    thread = threading.Thread(target=lambda: box.append(fn(*args)))
    thread.start()
    thread.join(seconds)
    assert not thread.is_alive()
    return box[0]

FREE, HARD = resource.getrlimit(resource.RLIMIT_FSIZE)
def limit_files(size):
    resource.setrlimit(resource.RLIMIT_FSIZE, (size, HARD))

# The three ways in which an earlier design damaged the library.

def disk_full_then_freed(store, db):
    unlinked(db)
    limit_files(4096)
    full, before = refused(store), digest(db)
    limit_files(FREE)
    store._watch._save(again=True)
    return {"full": full, "said": refused(store), "before": before}

def read_by_another_program(store, db):
    reader = subprocess.Popen([sys.executable, "-c", READER, db], stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, text=True)
    try:
        assert reader.stdout.readline() == "reading\\n"
        unlinked(db)
        before = digest(db)
        return {"said": refused(store), "before": before}
    finally:
        reader.kill()
        reader.wait(seconds)

def large_commit_during_a_read(store, db):
    reading, go_on = threading.Event(), threading.Event()
    def read():
        rows = store.db.execute("SELECT * FROM items")
        rows.fetchone()
        reading.set()
        assert go_on.wait(seconds)
        return len(rows.fetchall())
    thread = threading.Thread(target=read)
    thread.start()
    assert reading.wait(seconds)
    store.add_item("large", "x" * 6_000_000, "document")
    another_program_closes(db)
    before = digest(db)
    said = refused(store)
    go_on.set()
    thread.join(seconds)
    assert not thread.is_alive()
    return {"said": said, "before": before}

# What the store promises.

def no_room_for_a_copy(store, db):
    unlinked(db)
    limit_files(os.stat(db).st_size // 2)
    before = digest(db)
    return {"said": refused(store), "before": before, "here": titles(store),
            "elsewhere": in_thread(lambda: refused(store))}

def another_program_writes(store, db):
    other = "UPDATE items SET title = 'theirs' WHERE title = 'settled'"
    another_program_closes(db, other)
    before = digest(db)
    said = refused(store)
    return {"said": said, "again": refused(store), "before": before, "here": titles(store),
            "elsewhere": in_thread(titles, store)}

def transaction_across_the_loss(store, db):
    held = store.db
    held.execute("BEGIN IMMEDIATE")
    held.execute("UPDATE items SET title = 'never' WHERE title = 'settled'")
    unlinked(db)
    before = digest(db)
    told = {"before": before, "said": in_thread(refused, store), "here": titles(store)}
    for name, end in (("commit", held.commit), ("sql", lambda: held.execute("COMMIT"))):
        try:
            end()
        except sqlite3.OperationalError as exc:
            told[name] = str(exc)
    held.rollback()
    try:
        held.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    except sqlite3.OperationalError as exc:
        told["checkpoint"] = str(exc)
    told["after"] = titles(store)
    return told

def read_transaction_across_the_loss(store, db):
    held = store.db
    held.execute("BEGIN")
    held.execute("SELECT count(*) FROM items").fetchone()
    unlinked(db)
    before = digest(db)
    rows = len(held.execute("SELECT title FROM items").fetchall())
    held.execute("COMMIT")
    return {"before": before, "rows": rows, "said": refused(store)}

def found_at_close(store, db):
    unlinked(db)
    before = digest(db)
    store.close()
    return {"before": before}

def found_when_the_thread_ends(store, db):
    in_thread(titles, store)
    store.close()
    in_thread(titles, store)
    kept = []
    def work():
        store.db
        unlinked(db)
        kept.append(digest(db))
    in_thread(work)
    gc.collect()
    return {"before": kept[0]}

def found_when_the_store_goes(store, db):
    # Connections of ended threads go together with it. See the loop: nothing else holds it.
    together = threading.Barrier(3)
    threads = [threading.Thread(target=lambda: (titles(store), together.wait(seconds)))
               for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(seconds)
        assert not thread.is_alive()

def found_at_exit(store, db):
    return None

endings = [found_when_the_store_goes, found_at_exit]
cases = [disk_full_then_freed, read_by_another_program, large_commit_during_a_read,
         no_room_for_a_copy, another_program_writes, transaction_across_the_loss,
         read_transaction_across_the_loss, found_at_close, found_when_the_thread_ends, *endings]
if sys.platform != "linux":  # a file size limit stands in for a full disk there only
    cases = [case for case in cases if case not in (disk_full_then_freed, no_room_for_a_copy)]
for case in cases:
    home = os.path.join(folder, case.__name__)
    os.makedirs(home)
    db = os.path.join(home, "knowledge.db")
    pid = os.fork()
    if pid:
        _pid, status = os.waitpid(pid, 0)
        print(case.__name__, os.waitstatus_to_exitcode(status), flush=True)
        continue
    store = KnowledgeStore(db)
    store.add_item("settled", "x" * 200_000, "document")
    store.db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    for n in range(3):
        store.add_item(f"item-{n}", "text", "document")
    told = case(store, db)
    if case in endings:
        unlinked(db)
        told = {"before": digest(db)}
    if case is found_when_the_store_goes:
        del store
        gc.collect()
    elif case is not found_at_exit:
        store.close()
    with open(os.path.join(home, "told.json"), "w") as out:
        json.dump(told, out)
    if case is found_at_exit:
        sys.exit()
    os._exit(0)
"""
_ITEMS = {"settled", "item-0", "item-1", "item-2"}
_RESTART = "nothing can be saved until you restart Kiro Crew"
_limits_file_size = pytest.mark.skipif(
    sys.platform != "linux", reason="RLIMIT_FSIZE stands in for a full disk on Linux only"
)


def _titles(db: Path) -> set[str]:
    """What a program that opens *db* now reads, once the file proved whole."""
    reader = stdlib_sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        assert reader.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        return {row[0] for row in reader.execute("SELECT title FROM items")}
    finally:
        reader.close()


class _Case:
    def __init__(self, folder: Path) -> None:
        self.db = folder / "knowledge.db"
        self.told = json.loads((folder / "told.json").read_text(encoding="utf-8"))

    def side_file(self) -> Path:
        (found,) = self.db.parent.glob("knowledge.db.unsaved-*")
        return found

    def check_library_untouched(self) -> None:
        import hashlib

        assert hashlib.sha256(self.db.read_bytes()).hexdigest() == self.told["before"]


@pytest.fixture(scope="module", params=["pysqlite3", "stdlib"])
def driver(request):
    return request.param


@pytest.fixture(scope="module")
def case(driver, tmp_path_factory):
    """Every case of ``_CASES`` with one driver, run once."""
    if driver == "pysqlite3":
        pytest.importorskip("pysqlite3.dbapi2")
    folder = tmp_path_factory.mktemp(driver)
    done = subprocess.run(
        [sys.executable, "-c", _CASES, str(folder), driver, str(default_timeout() / 4)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
        cwd=folder,
    )
    assert done.returncode == 0, done.stderr
    codes = dict(line.split() for line in done.stdout.splitlines())

    def get(name: str) -> _Case:
        assert codes[name] == "0", done.stderr
        return _Case(folder / name)

    return get


@pytest.mark.parametrize(
    ("name", "items"),
    [
        pytest.param("disk_full_then_freed", _ITEMS, marks=_limits_file_size),
        ("read_by_another_program", _ITEMS),
        ("large_commit_during_a_read", _ITEMS | {"large"}),
    ],
)
def test_the_three_ways_leave_two_whole_files(case, name, items):
    """The library as it was on disk, and a copy with every saved item."""
    ran = case(name)
    ran.check_library_untouched()
    assert "settled" in _titles(ran.db) <= items
    assert _titles(ran.side_file()) == items
    assert _RESTART in ran.told["said"] and ran.side_file().name in ran.told["said"]


@_limits_file_size
def test_a_full_disk_is_named_while_nothing_can_be_kept(case):
    assert "free some disk space before you restart" in case("disk_full_then_freed").told["full"]


@_limits_file_size
def test_without_room_for_a_copy_the_log_is_kept(case, tmp_path):
    """The log and the untouched library together still hold every item."""
    ran = case("no_room_for_a_copy")
    ran.check_library_untouched()
    log = ran.side_file()
    assert log.suffix == ".log" and log.name in ran.told["said"]
    assert "knowledge.db elsewhere before you restart" in ran.told["said"]
    assert set(ran.told["here"]) == _ITEMS
    assert ran.told["elsewhere"] == ran.told["said"]
    together = tmp_path / "knowledge.db"
    together.write_bytes(ran.db.read_bytes())
    Path(f"{together}-wal").write_bytes(log.read_bytes())
    assert _titles(together) == _ITEMS


def test_another_programs_write_is_never_covered(case):
    ran = case("another_program_writes")
    ran.check_library_untouched()
    assert _titles(ran.db) == {"theirs", "item-0", "item-1", "item-2"}
    assert ran.told["again"] == ran.told["said"]
    assert set(ran.told["here"]) == set(ran.told["elsewhere"]) == _titles(ran.side_file())


def test_a_transaction_open_across_the_loss_cannot_commit(case):
    ran = case("transaction_across_the_loss")
    ran.check_library_untouched()
    assert ran.told["commit"] == ran.told["sql"] == ran.told["checkpoint"] == ran.told["said"]
    assert set(ran.told["after"]) == _titles(ran.side_file()) == _ITEMS


def test_a_read_transaction_open_across_the_loss_ends_well(case):
    ran = case("read_transaction_across_the_loss")
    assert ran.told["rows"] == len(_ITEMS)
    assert ran.side_file().name in ran.told["said"]


@pytest.mark.parametrize(
    "name",
    [
        "found_at_close",
        "found_when_the_thread_ends",
        "found_when_the_store_goes",
        "found_at_exit",
    ],
)
def test_the_last_close_keeps_what_only_the_deleted_log_holds(case, name):
    ran = case(name)
    ran.check_library_untouched()
    assert _titles(ran.db) == {"settled"}
    assert _titles(ran.side_file()) == _ITEMS


@pytest.fixture()
def db(tmp_path: Path) -> Path:
    return tmp_path / "knowledge.db"


@pytest.fixture()
def library(db: Path, opened) -> KnowledgeStore:
    store = opened(KnowledgeStore(str(db)))
    store.add_item("before", "text", "document")
    return store


def _delete(db: Path) -> None:
    for suffix in ("-wal", "-shm"):
        Path(f"{db}{suffix}").unlink()


@pytest.fixture()
def store_lost_log():
    """Imported here, so that these tests also load, and fail, without the module."""
    return importlib.import_module("kiro_crew.knowledge.store_lost_log")


def _no_room(_watch, *_args) -> None:
    raise OSError("no room")


def _side_files(db: Path) -> list[str]:
    return sorted(file.name for file in db.parent.glob("*unsaved*"))


def test_a_library_in_place_gets_no_side_file(db, library, opened):
    library.close()
    store = opened(KnowledgeStore.open_recovering(str(db)))
    store.add_item("after", "text", "document")
    assert _titles(db) == {"before", "after"}
    assert _side_files(db) == [] == store.side_files


def test_who_deletes_the_library_itself_gets_no_copy(db, library):
    _delete(db)
    db.unlink()
    library.close()
    assert _side_files(db) == []


def test_the_next_start_names_the_file_once(db, library, opened, caplog):
    _delete(db)
    with pytest.raises(sqlite3.OperationalError, match=_RESTART):
        library.add_item("refused", "text", "document")
    (name,) = _side_files(db)
    library._close_all_for_tests()
    with caplog.at_level(logging.WARNING):
        store = opened(KnowledgeStore.open_recovering(str(db)))
    assert [file.name for file in store.side_files] == [name]
    assert name in caplog.text
    store_module.mark_told(store.side_files[0])  # the dashboard does, once it is in the bell
    store.add_item("after", "text", "document")
    store.close()
    assert opened(KnowledgeStore.open_recovering(str(db))).side_files == []


def test_the_event_loop_starts_a_thread_that_makes_the_copy(db, library):
    """No later statement is needed."""
    told = []
    library.tell_when_log_is_lost(lambda text: told.append((text, threading.get_ident())))
    _delete(db)

    async def write() -> None:
        with pytest.raises(sqlite3.OperationalError, match=_RESTART):
            library.add_item("on the loop", "text", "document")

    asyncio.run(write())
    wait_until(lambda: told)
    ((text, thread),) = told
    (name,) = _side_files(db)
    assert name in text and thread != threading.get_ident()
    assert _titles(db.parent / name) == {"before"}


_REPLACE = """
import os, sqlite3, sys
db = sys.argv[1]
os.unlink(db + "-wal")
os.unlink(db + "-shm")
other = sqlite3.connect(db)
other.execute("SELECT count(*) FROM items").fetchone()
os._exit(0)  # without a close, which would delete the new files
"""


def test_files_replaced_while_the_library_opens_are_not_taken_for_its_own(
    db, library, opened, monkeypatch
):
    """Another program closes and opens it between this open and the look at the files."""
    library.db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    library.close()
    opens = []
    enable = store_module.enable_wal

    def replace(conn, **kwargs):
        mode = enable(conn, **kwargs)
        opens.append(conn.execute("SELECT count(*) FROM items").fetchone())
        if len(opens) == 1:
            subprocess.run(
                [sys.executable, "-c", _REPLACE, str(db)],
                check=True,
                timeout=default_timeout(),
                cwd=db.parent,
            )
        return mode

    monkeypatch.setattr(store_module, "enable_wal", replace)
    store = opened(KnowledgeStore(str(db)))
    store.add_item("after", "text", "document")
    assert len(opens) == 2
    assert _titles(db) == {"before", "after"}


@pytest.mark.parametrize("closed", [False, True], ids=["idle", "closed"])
def test_a_later_try_keeps_the_items_without_another_statement(
    db, library, store_lost_log, monkeypatch, closed
):
    """The disk was full, and nobody uses the library when there is room again."""
    monkeypatch.setattr(store_lost_log, "_RETRY_SECS", 0.01)  # flake-ok: a retry pause, no wait
    with monkeypatch.context() as full:
        full.setattr(store_lost_log.LogWatch, "_copy_library", _no_room)
        full.setattr(store_lost_log.LogWatch, "_copy_log", _no_room)
        _delete(db)
        with pytest.raises(sqlite3.OperationalError, match="could not be kept either"):
            library.add_item("refused", "text", "document")
        if closed:
            library.close()
        (mark,) = _side_files(db)  # empty: it stops the two dedup commands
        assert mark.endswith(".lost") and not (db.parent / mark).stat().st_size
        assert "before you restart" in store_module.waits_for_restart(str(db))
    wait_until(lambda: [name for name in _side_files(db) if name[-1].isdigit()] == _side_files(db))
    (name,) = _side_files(db)
    assert _titles(db.parent / name) == {"before"}
    assert "Restart Kiro Crew first" in store_module.waits_for_restart(str(db))


@pytest.mark.parametrize("closed", [False, True], ids=["idle", "closed"])
def test_a_later_full_copy_takes_the_place_of_the_log(
    db, library, store_lost_log, monkeypatch, closed
):
    monkeypatch.setattr(store_lost_log, "_RETRY_SECS", 0.01)  # flake-ok: a retry pause, no wait
    told = []
    library.tell_when_log_is_lost(told.append)
    with monkeypatch.context() as full:
        full.setattr(store_lost_log.LogWatch, "_copy_library", _no_room)
        _delete(db)
        with pytest.raises(sqlite3.OperationalError, match="elsewhere before you restart"):
            library.add_item("refused", "text", "document")
        (log,) = _side_files(db)
        assert log.endswith(".log")
        if closed:
            library.close()
    wait_until(lambda: len(told) == 2)
    wait_until(lambda: len(_side_files(db)) == 1)
    (name,) = _side_files(db)
    assert name in told[1] and not name.endswith(".log")
    assert _titles(db.parent / name) == {"before"}


def test_tries_that_change_nothing_write_and_tell_nothing(db, library, store_lost_log, monkeypatch):
    """Each error names another file, and a disk that is nearly full is not filled up."""
    told, opened_parts = [], []
    library.tell_when_log_is_lost(told.append)
    monkeypatch.setattr(store_lost_log.shutil, "disk_usage", lambda _path: MagicMock(free=4096))
    monkeypatch.setattr(store_lost_log, "prepare_owner_only_sqlite", opened_parts.append)
    monkeypatch.setattr(store_lost_log.threading, "Timer", MagicMock())  # tried by hand below
    _delete(db)
    with pytest.raises(sqlite3.OperationalError, match="could not be kept either"):
        library.add_item("refused", "text", "document")
    library._watch._save(again=True)
    monkeypatch.setattr(store_lost_log.shutil, "disk_usage", lambda _path: MagicMock(free=1 << 40))
    monkeypatch.setattr(store_lost_log.LogWatch, "_copy_library", _no_room)

    def no_file(_watch, name) -> None:
        raise OSError(28, "No space left on device", name)

    monkeypatch.setattr(store_lost_log.LogWatch, "_copy_log", no_file)
    library._watch._save(again=True)
    library._watch._save(again=True)
    assert len(told) == 1 and opened_parts == []
    assert [name.rpartition(".")[2] for name in _side_files(db)] == ["lost"]


def test_a_folder_that_cannot_be_read_is_not_a_deleted_library(
    db, library, store_lost_log, monkeypatch
):
    """The handles stay open, and the items are kept once it can be read again."""
    monkeypatch.setattr(store_lost_log.threading, "Timer", MagicMock())  # tried by hand below
    _delete(db)
    with monkeypatch.context() as shut:
        shut.setattr(store_lost_log.LogWatch, "_copy_library", _no_room)
        shut.setattr(store_lost_log.LogWatch, "_copy_log", _no_room)

        def refuse(_path, **_kwargs):
            raise PermissionError("no search permission")

        shut.setattr(store_lost_log.os, "stat", refuse)
        library._watch._save(again=True)
        library.close()
    library._watch._save(again=True)
    (name,) = _side_files(db)
    assert _titles(db.parent / name) == {"before"}


def test_the_last_two_closes_together_keep_the_items(db, library, store_lost_log, monkeypatch):
    """Both SQLite connections are closed before either is counted out."""
    both, open_now = threading.Barrier(2), threading.Barrier(3)
    deleted = threading.Event()
    drop = store_lost_log.LogWatch.drop

    def drop_together(watch) -> None:
        both.wait(default_timeout())
        drop(watch)

    def close() -> None:
        library.db  # noqa: B018 - a connection of its own
        open_now.wait(default_timeout())
        assert deleted.wait(default_timeout())
        library.close()

    threads = [threading.Thread(target=close) for _ in range(2)]
    for thread in threads:
        thread.start()
    open_now.wait(default_timeout())
    library.close()
    monkeypatch.setattr(store_lost_log.LogWatch, "drop", drop_together)
    _delete(db)
    deleted.set()
    for thread in threads:
        thread.join(default_timeout())
        assert not thread.is_alive()
    (name,) = _side_files(db)
    assert _titles(db.parent / name) == {"before"}


def test_a_last_close_on_the_event_loop_makes_no_copy_there(
    db, library, store_lost_log, monkeypatch
):
    made_in = []
    copy_library = store_lost_log.LogWatch._copy_library

    def note(watch, *args) -> None:
        made_in.append(threading.get_ident())
        copy_library(watch, *args)

    monkeypatch.setattr(store_lost_log.LogWatch, "_copy_library", note)
    _delete(db)

    async def close() -> None:
        library.close()

    asyncio.run(close())
    wait_until(lambda: library._watch.copy is not None)
    assert made_in and threading.get_ident() not in made_in
    (name,) = _side_files(db)
    assert _titles(db.parent / name) == {"before"}


def test_a_deleted_library_is_not_written_again(db, library):
    """Who deletes the library itself wants it gone, also when a search comes next."""
    _delete(db)
    db.unlink()
    with pytest.raises(sqlite3.OperationalError, match="library was deleted"):
        library.add_item("refused", "text", "document")
    assert library.db.execute("SELECT count(*) FROM items").fetchone()[0] == 1
    assert [file.name for file in db.parent.iterdir()] == []
    db.touch()  # another library in its place gets no copy of the deleted one beside it
    library._watch.at_exit()
    assert _side_files(db) == []


@pytest.mark.parametrize("moved", [True, False], ids=["moved", "removed"])
def test_a_new_thread_opens_the_library_the_others_have(tmp_path, opened, moved):
    """A link that is moved meanwhile does not split the store over two libraries."""
    for name in ("a", "b"):
        KnowledgeStore(str(tmp_path / f"{name}.db")).close()
    link = tmp_path / "knowledge.db"
    link.symlink_to(tmp_path / "a.db")
    store = opened(KnowledgeStore(str(link)))
    link.unlink()
    if moved:
        link.symlink_to(tmp_path / "b.db")
    writer = threading.Thread(target=store.add_item, args=("new", "text", "document"))
    writer.start()
    writer.join(default_timeout())
    assert not writer.is_alive()
    assert _titles(tmp_path / "a.db") == {"new"}
    assert link.exists() == moved  # an empty file there would be the next start's library


@pytest.mark.parametrize(
    ("kept", "first"),
    [("", "Restart Kiro Crew first"), (".log", "knowledge.db elsewhere"), (".lost", "Free some")],
)
def test_another_program_deletes_nothing_until_the_restart(
    db, library, monkeypatch, capsys, kept, first
):
    """A kept log fits only the library as it is now, and no restart may come before a copy."""
    home = db.parent / "home"
    inside = home / "workspace" / "knowledge" / "knowledge.db"
    inside.parent.mkdir(parents=True)
    library.close()
    replace_with_retry(db, inside)
    Path(f"{inside}.unsaved-20270102T030405000006Z-7{kept}").touch()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setattr(mcp_core, "sel", MagicMock())
    monkeypatch.setattr(cli_knowledge, "sel", MagicMock())
    before = inside.read_bytes()
    assert first in knowledge_tools.knowledge_dedup("knowledge_dedup", {})
    assert cli_knowledge._knowledge(argparse.Namespace(knowledge_action="dedup", apply=True)) == 1
    assert first in capsys.readouterr().out
    assert inside.read_bytes() == before


def test_another_program_sees_the_loss_while_the_log_takes_the_place_of_the_mark(
    db, library, store_lost_log, monkeypatch
):
    """The gateway keeps the log between the two looks of the other program."""
    name = Path(f"{db}.unsaved-20270102T030405000006Z-7")
    Path(f"{name}.lost").touch()
    listdir = os.listdir

    def then_keep_the_log(path):
        names = listdir(path)
        Path(f"{name}.log").touch()
        Path(f"{name}.lost").unlink(missing_ok=True)
        return names

    monkeypatch.setattr(store_lost_log.os, "listdir", then_keep_the_log)
    assert store_module.waits_for_restart(str(db))


def test_a_start_removes_only_its_own_empty_marks(db, library, opened):
    """A side file that a person renamed may hold the only copy of an item."""
    library.close()
    name = f"{db}.unsaved-20270102T030405000006Z-"
    kept = [Path(f"{name}7.lost"), Path(f"{name}8.old.lost")]
    kept[0].write_bytes(b"items")
    kept[1].touch()
    Path(f"{name}9.lost").touch()
    opened(KnowledgeStore.open_recovering(str(db)))
    assert _side_files(db) == [file.name for file in kept]
    assert store_module.waits_for_restart(str(db)) == ""


def test_a_folder_that_cannot_be_listed_does_not_stop_the_start(db, library, opened, monkeypatch):
    library.close()

    def refuse(_path):
        raise PermissionError("not listed")

    monkeypatch.setattr("kiro_crew.knowledge.store_lost_log.os.listdir", refuse)
    store = opened(KnowledgeStore.open_recovering(str(db)))
    assert store.side_files == []


def test_a_start_names_only_whole_files(db, library, opened):
    """A kill while the copy is made leaves parts of it."""
    library.close()
    name = f"{db}.unsaved-20270102T030405000006Z-7"
    for suffix in (".part", ".part-journal", ".log.part", ".lost", ".log", ""):
        Path(f"{name}{suffix}").touch()
    link = db.parent / "link.db"
    link.symlink_to(db)
    store = opened(KnowledgeStore.open_recovering(str(link)))
    assert [str(file) for file in store.side_files] == [name, f"{name}.log"]
    assert not os.path.exists(f"{name}.lost")  # its process is gone


def test_a_commit_that_went_to_the_deleted_log_raises_and_is_in_the_copy(db, library):
    """The log goes while the statement runs, so only the look after the commit can tell."""
    library.db.create_function("delete_the_log", 0, lambda: _delete(db))
    with pytest.raises(sqlite3.OperationalError, match=_RESTART):
        library.db.execute("UPDATE items SET title = 'after' || coalesce(delete_the_log(), '')")
    (name,) = _side_files(db)
    assert _titles(db.parent / name) == {"after"}


def test_a_dashboard_that_goes_away_is_freed_with_its_store(tmp_path, store_lost_log):
    """It holds the store, and the store's notice reaches back to it."""

    class Dashboard:
        def __init__(self) -> None:
            self.store = KnowledgeStore(str(tmp_path / "knowledge.db"))
            self.store.tell_when_log_is_lost(lambda text: self.notify(text))

        def notify(self, text: str) -> None:
            raise AssertionError(text)

    gc.collect()
    before = set(store_lost_log._WATCHES)
    gone = weakref.ref(Dashboard())
    gc.collect()
    assert gone() is None
    assert store_lost_log._WATCHES <= before


def test_many_threads_make_one_copy(db, library):
    """Eight writers find the loss at once; each is refused with the same file."""
    ready, said, told = threading.Barrier(8), [], []
    library.tell_when_log_is_lost(told.append)

    def write(n: int) -> None:
        library.db  # noqa: B018 - a connection of its own before the deletion
        if ready.wait(default_timeout()) == 0:
            _delete(db)
        ready.wait(default_timeout())
        try:
            library.add_item(f"refused-{n}", "text", "document")
        except sqlite3.OperationalError as exc:
            said.append(str(exc))

    threads = [threading.Thread(target=write, args=(n,)) for n in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(default_timeout())
        assert not thread.is_alive()
    (name,) = _side_files(db)
    assert len(said) == 8 and set(said) == set(told) and len(told) == 1 and name in said[0]
    assert _titles(db.parent / name) == {"before"}
