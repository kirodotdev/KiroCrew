"""A live knowledge library whose ``-wal`` was deleted reopens, and loses no item.

Another opener's close, or a person, can delete ``knowledge.db-wal`` and ``-shm`` while
the gateway holds them. Its later commits then live only in an unlinked file. Every
test uses a real SQLite file under ``tmp_path`` and reads the outcome through a
separate connection, which sees only what is on disk.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
import sqlite3 as stdlib_sqlite3
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.knowledge.store import KnowledgeStore
from kiro_crew.testing.wait import default_timeout, wait_until

pytestmark = [
    pytest.mark.skipif(os.name == "nt", reason="Windows refuses to delete an open file"),
    pytest.mark.xdist_group(name="knowledge_wal_reopen"),
]

# One request per stdin line. It keeps every connection, so no close of its own tidies up
# the files it made.
_OTHER_PROGRAM = """
import json, sqlite3, sys
held = []
for line in sys.stdin:
    request = json.loads(line)
    if not request["same"]:
        held.append(sqlite3.connect(request["db"], isolation_level=None, timeout=0))
    answer = "done"
    try:
        for statement in request["statements"]:
            held[-1].execute(statement).fetchall()
    except sqlite3.Error as exc:
        answer = str(exc)
    print(answer, flush=True)
"""

# Runs each case in a fork of its own, with the SQLite driver named in argv[2], on a real
# library `<argv[1]>/<case>/knowledge.db` whose log holds items and was deleted.
_CASES = """
import json, os, resource, signal, subprocess, sys, time
folder, driver = sys.argv[1:3]
if driver == "stdlib":
    sys.modules["pysqlite3"] = None
from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.knowledge import store_connections as sc
from kiro_crew.knowledge.store import KnowledgeStore

def die(*args, **kwargs):
    os.kill(os.getpid(), signal.SIGKILL)

def other(db, *statements):
    code = "import sqlite3, sys; c = sqlite3.connect(sys.argv[1], isolation_level=None)"
    code += "; [c.execute(s).fetchall() for s in sys.argv[2:]]; import os; os._exit(0)"
    subprocess.run([sys.executable, "-c", code, db, *statements], check=True)

def digest(db):
    # In a child: closing a descriptor of the library here would drop SQLite's locks.
    code = "import hashlib, sys; print(hashlib.sha256(open(sys.argv[1], 'rb').read()).hexdigest())"
    return subprocess.check_output([sys.executable, "-c", code, db], text=True)

def refused(store):
    try:
        store.add_item("refused", "text", "document")
    except sqlite3.OperationalError as exc:
        return str(exc)

SECOND = '''
import sys
if sys.argv[2] == "stdlib":
    sys.modules["pysqlite3"] = None
from kiro_crew.knowledge.store import KnowledgeStore
store = KnowledgeStore(sys.argv[1])
print("open", flush=True)
sys.stdin.read()
store.add_item("second", "text", "document")
print("saved", flush=True)
'''
THEIRS = "UPDATE items SET title = 'theirs' WHERE title = 'settled'"

def order(store, db, tell):
    conns, seen, before = store._connections, [], digest(db)
    fsync, link, close = os.fsync, os.link, sc._Slot.close_raw
    def open_now():
        return sum(slot.raw is not None for slot in conns._slots)
    def on_fsync(fd):
        fsync(fd)
        seen.append(["synced", open_now()])
    def on_link(source, target):
        link(source, target)
        name = "named" if target == db + "-wal" else "whole"
        seen.append([name, open_now(), digest(db) == before])
        assert name == "whole" or conns._holder is None
    def on_close(slot, **kwargs):
        close(slot, **kwargs)
        seen.append(["closed", open_now(), digest(db) == before])
    os.fsync, os.link, sc._Slot.close_raw = on_fsync, on_link, on_close
    store.add_item("after", "text", "document")
    steps = [step for step in seen if step[0] != "synced"]
    tell(seen.index(["synced", 1]) < seen.index(["whole", 1, True]), steps[:3])

def part(store, db, tell):
    os.fsync = die
    store.add_item("after", "text", "document")

def whole(store, db, tell):
    written = store._connections._written_log
    store._connections._written_log = lambda name: (written(name), die())
    store.add_item("after", "text", "document")

def closed(store, db, tell):
    sc._placed = die
    store.add_item("after", "text", "document")

def named(store, db, tell):
    link = os.link
    def then_die(source, target):
        link(source, target)
        if target == db + "-wal":
            die()
    os.link = then_die
    store.add_item("after", "text", "document")

def recovered(store, db, tell):
    connect = store._connect
    def then_die():
        conn = connect()
        conn.execute("SELECT count(*) FROM items").fetchall()
        die()
    store._connect = then_die
    store.add_item("after", "text", "document")

def split_unconnected(store, db, tell):
    # After a reopen, a thread that ends can leave the store with no connection at all.
    import threading
    thread = threading.Thread(target=store.add_item, args=("late", "text", "document"))
    thread.start()
    thread.join(30)
    assert not thread.is_alive()
    deadline = time.monotonic() + 30
    while len(store._connections._slots) > 1:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    os.unlink(db + "-wal")
    os.unlink(db + "-shm")
    other(db, THEIRS, "PRAGMA wal_checkpoint(TRUNCATE)")
    tell(refused(store))
    os._exit(0)

def no_room(store, db, tell):
    limit, before = resource.getrlimit(resource.RLIMIT_FSIZE), digest(db)
    resource.setrlimit(resource.RLIMIT_FSIZE, (8192, limit[1]))
    first = refused(store)
    try:
        store.close()
    except sqlite3.OperationalError as exc:
        tell(first, str(exc), digest(db) == before)
    resource.setrlimit(resource.RLIMIT_FSIZE, limit)
    store.add_item("after", "text", "document")

def new_log(store, db, tell):
    other(db, THEIRS)
    tell(refused(store))
    store.close()

def changed_library(store, db, tell):
    other(db, THEIRS, "PRAGMA wal_checkpoint(TRUNCATE)")
    os.unlink(db + "-wal")
    os.unlink(db + "-shm")
    tell(refused(store))
    store.close()

def interpreter_exit(store, db, tell):
    import atexit
    atexit._run_exitfuncs()

def two_processes(store, db, tell):
    pass  # see the loop: both hold the log that is deleted

cases = [order, part, whole, closed, named, recovered, no_room, new_log, changed_library,
         interpreter_exit, two_processes, split_unconnected]
for case in cases:
    os.makedirs(os.path.join(folder, case.__name__))
    db = os.path.join(folder, case.__name__, "knowledge.db")
    pid = os.fork()
    if not pid:
        told = os.path.join(folder, case.__name__, "told.json")
        code = 1
        def tell(*answer):
            with open(told, "w") as out:
                json.dump(answer, out)
        try:
            store = KnowledgeStore(db)
            store.add_item("settled", "text", "document")
            store.db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
            for n in range(3):
                store.add_item(f"item-{n}", "text " * 2000, "document")
            if case is two_processes:
                second = subprocess.Popen([sys.executable, "-c", SECOND, db, driver],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
                assert second.stdout.readline().strip() == "open"
                os.unlink(db + "-wal")
                os.unlink(db + "-shm")
                store.add_item("first", "text", "document")
                out, _err = second.communicate("go")
                store.add_item("first again", "text", "document")
                tell(out.strip())
                os._exit(0)
            os.unlink(db + "-wal")
            os.unlink(db + "-shm")
            case(store, db, tell)
            code = 0
        finally:
            sys.stderr.flush()
            os._exit(code)
    _pid, status = os.waitpid(pid, 0)
    print(case.__name__, os.waitstatus_to_exitcode(status), flush=True)
"""
_ITEMS = {"settled", "item-0", "item-1", "item-2"}


class _Case:
    def __init__(self, folder: Path, exit_code: int) -> None:
        self.db, self.exit_code = folder / "knowledge.db", exit_code
        told = folder / "told.json"
        self.told = json.loads(told.read_text(encoding="utf-8")) if told.exists() else None


@pytest.fixture(scope="module", params=["pysqlite3", "stdlib"])
def driver(request):
    return request.param


@pytest.fixture(scope="module")
def cases(driver, tmp_path_factory):
    """Every case of ``_CASES`` with one driver, run once."""
    if driver == "pysqlite3":
        pytest.importorskip("pysqlite3.dbapi2")
    folder = tmp_path_factory.mktemp(driver)
    done = subprocess.run(
        [sys.executable, "-c", _CASES, str(folder), driver],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
        cwd=folder,
    )
    assert done.returncode == 0, done.stderr
    codes = dict(line.split() for line in done.stdout.splitlines())
    found = {name: _Case(folder / name, int(code)) for name, code in codes.items()}
    found["stderr"] = done.stderr
    return found


@pytest.fixture()
def db(tmp_path: Path) -> Path:
    return tmp_path / "knowledge.db"


@pytest.fixture()
def library(db: Path, opened) -> KnowledgeStore:
    store = opened(KnowledgeStore(str(db)))
    store.add_item("before", "written before", "document")
    return store


@pytest.fixture()
def worker():
    """One thread that stays alive, as the gateway's pool threads do."""
    with ThreadPoolExecutor(max_workers=1) as pool:
        yield lambda fn, *args: pool.submit(fn, *args).result(timeout=default_timeout())


def _delete(db: Path, *suffixes: str) -> None:
    for suffix in suffixes:
        Path(f"{db}{suffix}").unlink()


def _titles_on_disk(db: Path) -> set[str]:
    """What a process that opens the library now reads."""
    reader = stdlib_sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        assert reader.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        return {row[0] for row in reader.execute("SELECT title FROM items")}
    finally:
        reader.close()


@pytest.fixture(scope="module")
def other_program(tmp_path_factory):
    """Run statements on a library in another process, one for the whole module."""
    child = subprocess.Popen(
        [sys.executable, "-c", _OTHER_PROGRAM],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        cwd=tmp_path_factory.mktemp("other-program"),
    )
    assert child.stdin is not None and child.stdout is not None
    requests, answers = child.stdin, child.stdout

    def run(db: Path, *statements: str, same: bool = False) -> str:
        """*same* goes on with the connection of the last call."""
        request = {"db": str(db), "statements": statements, "same": same}
        requests.write(json.dumps(request) + "\n")
        requests.flush()
        return answers.readline().strip()

    try:
        yield run
    finally:
        child.kill()
        child.wait(timeout=default_timeout())
        requests.close()
        answers.close()


def _add(store: KnowledgeStore, title: str) -> None:
    store.add_item(title, f"text of {title}", "document")


@pytest.mark.parametrize("deleted", [("-wal",), ("-shm",), ("-wal", "-shm")], ids="+".join)
def test_items_added_after_the_log_was_deleted_are_on_disk(db, library, worker, deleted):
    worker(_add, library, "worker-before")  # a second connection, idle in a live thread
    _delete(db, *deleted)

    _add(library, "after")
    worker(_add, library, "worker-after")

    assert _titles_on_disk(db) == {"before", "worker-before", "after", "worker-after"}


def test_a_connection_held_in_a_variable_survives_the_reopen(db, library):
    conn = library.db
    _delete(db, "-wal", "-shm")
    _add(library, "after")
    assert conn.execute("SELECT count(*) FROM items").fetchone()[0] == 2


def test_the_event_loop_leaves_the_reopen_to_a_worker(db, library):
    _delete(db, "-wal", "-shm")

    async def on_the_loop() -> None:
        assert library.db.execute("SELECT title FROM items").fetchone()[0] == "before"
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            library.db.execute("UPDATE items SET title = 'refused'")
        await asyncio.to_thread(_add, library, "after")
        library.db.execute("UPDATE items SET title = 'renamed' WHERE title = 'before'")

    asyncio.run(on_the_loop())
    assert _titles_on_disk(db) == {"renamed", "after"}


def test_the_event_loop_does_not_wait_while_a_worker_copies(db, library, monkeypatch):
    monkeypatch.setattr("kiro_crew.knowledge.store_connections._LOOP_LOCK_SECS", 0.01)
    settling, go_on = threading.Event(), threading.Event()
    settled = library._connections._let_go

    def slow(*args, **kwargs):
        settling.set()
        assert go_on.wait(timeout=default_timeout())
        return settled(*args, **kwargs)

    monkeypatch.setattr(library._connections, "_let_go", slow)
    _delete(db, "-wal", "-shm")
    adding = threading.Thread(target=_add, args=(library, "after"))
    adding.start()
    assert settling.wait(timeout=default_timeout())

    async def on_the_loop() -> None:
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            library.db.execute("SELECT title FROM items")
        conn, library._thread_local.conn = library.db, None
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            library.db  # noqa: B018 - its first connection on this thread
        library._thread_local.conn = conn

    try:
        asyncio.run(on_the_loop())
    finally:
        go_on.set()
        adding.join(timeout=default_timeout())
    assert not adding.is_alive()
    assert _titles_on_disk(db) == {"before", "after"}


def test_a_running_transaction_is_waited_for_not_cut(db, library, worker):
    """The reopen starts while another thread is between BEGIN and COMMIT."""
    worker(lambda: library.db.execute("BEGIN IMMEDIATE"))
    _delete(db, "-wal", "-shm")
    adding = threading.Thread(target=_add, args=(library, "after"))
    adding.start()

    def finish() -> None:
        library.db.execute("UPDATE items SET title = 'renamed' WHERE title = 'before'")
        library.db.execute("COMMIT")

    worker(finish)
    adding.join(timeout=default_timeout())
    assert not adding.is_alive()
    assert _titles_on_disk(db) == {"renamed", "after"}


def test_a_commit_that_ran_across_the_deletion_is_on_disk_when_it_returns(db, library):
    """No later statement comes: a crash right after the commit must keep it."""
    library.db.execute("BEGIN IMMEDIATE")
    library.db.execute("UPDATE items SET title = 'renamed' WHERE title = 'before'")
    _delete(db, "-wal", "-shm")
    library.db.execute("COMMIT")
    assert _titles_on_disk(db) == {"renamed"}


def test_a_half_read_result_is_waited_for_not_cut(db, library, worker):
    for n in range(5):
        _add(library, f"row-{n}")
    held: list = []

    def start_reading() -> None:
        held.append(library.db.execute("SELECT title FROM items ORDER BY title"))
        held.append([held[0].fetchone()[0]])

    worker(start_reading)
    _delete(db, "-wal", "-shm")
    adding = threading.Thread(target=_add, args=(library, "zz-after"))
    adding.start()

    def finish_reading() -> list[str]:
        cursor, seen = held
        held.clear()
        return seen + [row[0] for row in cursor]

    assert worker(finish_reading) == ["before"] + [f"row-{n}" for n in range(5)]
    adding.join(timeout=default_timeout())
    assert not adding.is_alive()
    assert "zz-after" in _titles_on_disk(db)


def test_a_transaction_that_outlives_the_wait_keeps_everything_open(
    db, library, worker, monkeypatch
):
    """Nothing is reported as saved while only the deleted file would have it."""
    monkeypatch.setattr("kiro_crew.knowledge.store_connections._DRAIN_SECS", 0.05)
    worker(lambda: library.db.execute("BEGIN IMMEDIATE"))
    _delete(db, "-wal", "-shm")

    # An open connection still reads; a write and a connection to other files are refused.
    assert library.db.execute("SELECT count(*) FROM items").fetchone()[0] == 1
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        _add(library, "refused")
    with ThreadPoolExecutor(max_workers=1) as late:
        refused = late.submit(lambda: library.db).exception(timeout=default_timeout())
    assert isinstance(refused, sqlite3.OperationalError) and "locked" in str(refused)

    def finish() -> None:
        library.db.execute("UPDATE items SET title = 'renamed' WHERE title = 'before'")
        library.db.execute("COMMIT")

    worker(finish)
    _add(library, "after")
    assert _titles_on_disk(db) == {"renamed", "after"}


def test_a_commit_that_cannot_reach_the_disk_is_not_reported_as_saved(
    db, library, worker, monkeypatch
):
    monkeypatch.setattr("kiro_crew.knowledge.store_connections._DRAIN_SECS", 0.05)
    _add(library, "second")
    held = worker(lambda: [library.db.execute("SELECT title FROM items")])
    worker(lambda: held[0].fetchone())
    library.db.execute("BEGIN IMMEDIATE")
    library.db.execute("UPDATE items SET title = 'renamed' WHERE title = 'before'")
    _delete(db, "-wal", "-shm")
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        library.db.execute("COMMIT")
    worker(held.clear)
    library.db.execute("SELECT 1 FROM items").fetchall()
    _add(library, "after")
    assert _titles_on_disk(db) == {"renamed", "second", "after"}


@pytest.mark.parametrize(
    "then", [["PRAGMA wal_checkpoint(TRUNCATE)"], []], ids=["checkpointed", "in its own log"]
)
def test_another_programs_writes_are_not_overwritten(db, library, other_program, worker, then):
    """It wrote after the deletion, while this library's log still held a commit."""
    library.db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    _add(library, "held-only")
    _delete(db, "-wal", "-shm")
    theirs = "UPDATE items SET title = 'theirs' WHERE title = 'before'"
    assert other_program(db, theirs, *then) == "done"

    for _ in range(2):
        with pytest.raises(sqlite3.OperationalError, match="until Kiro Crew restarts"):
            _add(library, "refused")
    with pytest.raises(sqlite3.OperationalError, match="until Kiro Crew restarts"):
        worker(lambda: library.db)
    titles = {row["title"] for row in library.db.execute("SELECT title FROM items")}
    assert "held-only" in titles, "the open connection no longer reads"
    library.close()

    assert _titles_on_disk(db) == {"theirs"}
    (copy,) = db.parent.glob("knowledge.db.split-*")
    assert copy.stat().st_mode & 0o077 == 0
    assert "held-only" in _titles_on_disk(copy)


def test_another_programs_commits_in_the_same_log_are_kept(db, library, other_program):
    """Only the -shm was deleted, so both programs go on in the one -wal."""
    _delete(db, "-shm")
    theirs = "UPDATE items SET title = 'theirs' WHERE title = 'before'"
    assert other_program(db, theirs) == "done"
    _add(library, "after")
    assert _titles_on_disk(db) == {"theirs", "after"}


def test_another_programs_plain_close_leaves_no_copy(db, library, other_program):
    """The usual cause: its close copied every commit, then deleted the files."""
    _add(library, "second")
    library.db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    os.utime(db)  # its checkpoint wrote to the database
    _delete(db, "-wal", "-shm")
    _add(library, "after")
    assert _titles_on_disk(db) == {"before", "second", "after"}
    assert not list(db.parent.glob("knowledge.db.split-*"))


def test_a_checkpoint_during_a_transaction_does_not_explain_a_later_edit(
    db, library, worker, other_program
):
    _add(library, "second")
    library.db.execute("BEGIN IMMEDIATE")
    library.db.execute("UPDATE items SET title = 'renamed' WHERE title = 'before'")
    worker(lambda: library.db.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchall())
    _delete(db, "-wal", "-shm")
    theirs = "UPDATE items SET title = 'theirs' WHERE title = 'second'"
    assert other_program(db, theirs, "PRAGMA wal_checkpoint(TRUNCATE)") == "done"
    os.utime(db, ns=(1, 1))
    with pytest.raises(sqlite3.OperationalError, match="until Kiro Crew restarts"):
        library.db.execute("COMMIT")
    library.close()
    (copy,) = db.parent.glob("knowledge.db.split-*")
    assert _titles_on_disk(copy) == {"renamed", "second"}
    assert _titles_on_disk(db) == {"before", "theirs"}


def test_a_checkpoint_of_the_deleted_log_hides_no_other_programs_write(
    db, library, other_program, worker
):
    """Both changed the library since the deletion, so the change is not explained."""
    library.db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    library.add_item("early", "x" * 50_000, "document")
    held = worker(lambda: [library.db.execute("SELECT title FROM items")])
    worker(lambda: held[0].fetchone())
    _add(library, "held")
    _delete(db, "-wal", "-shm")
    before = db.read_bytes()
    # As another program that holds the same log would. The read stops it part way.
    library.db._slot.raw.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchall()
    assert db.read_bytes() != before, "the checkpoint wrote no page"
    worker(held.clear)
    theirs = "UPDATE items SET title = 'theirs' WHERE title = 'before'"
    assert other_program(db, theirs, "PRAGMA wal_checkpoint(TRUNCATE)") == "done"
    written = db.read_bytes()

    with pytest.raises(sqlite3.OperationalError, match="until Kiro Crew restarts"):
        _add(library, "refused")
    (copy,) = db.parent.glob("knowledge.db.split-*")
    library.close()
    assert db.read_bytes() == written, "older pages went over the other program's"
    assert _titles_on_disk(copy) == {"before", "early", "held"}


def _wait_to_be_put_back(store: KnowledgeStore, db: Path) -> str:
    from kiro_crew.knowledge.store_connections import _name_for_log

    st = db.stat()
    return store._connections._written_log(_name_for_log(str(db), (st.st_mtime_ns, st.st_size)))


def _left_beside(db: Path) -> list[str]:
    """Files that hold items, other than the library and its log."""
    return [file.name for file in db.parent.glob("knowledge.db*.*-*")]


def test_the_log_is_whole_before_the_close_and_named_after_it(cases):
    case = cases["order"]
    assert case.exit_code == 0, cases["stderr"]
    synced_first, steps = case.told
    assert synced_first
    # [step, connections still open, library untouched]
    assert steps == [["whole", 1, True], ["closed", 0, True], ["named", 0, True]]
    assert _titles_on_disk(case.db) == {*_ITEMS, "after"}
    assert not _left_beside(case.db)


@pytest.mark.parametrize("step", ["whole", "closed", "named", "recovered"])
def test_a_kill_after_the_log_is_written_loses_nothing(cases, opened, step):
    case = cases[step]
    assert case.exit_code == -signal.SIGKILL, cases["stderr"]
    assert Path(f"{case.db}-wal").exists() or _left_beside(case.db)
    store = opened(KnowledgeStore.open_recovering(str(case.db)))
    assert not store.warnings
    _add(store, "next start")
    assert _titles_on_disk(case.db) == {*_ITEMS, "next start"}
    assert not _left_beside(case.db)


def test_a_kill_while_the_log_is_written_leaves_the_library_whole(cases, opened):
    """A known limit: the kill takes the deleted file, and with it what only that held."""
    case = cases["part"]
    assert case.exit_code == -signal.SIGKILL, cases["stderr"]
    store = opened(KnowledgeStore.open_recovering(str(case.db)))
    assert not store.warnings
    assert _titles_on_disk(case.db) == {"settled"}


def test_no_room_for_the_log_leaves_the_library_untouched_until_there_is(cases):
    case = cases["no_room"]
    assert case.exit_code == 0, cases["stderr"]
    write, close, untouched = case.told
    assert "try again" in write and "try again" in close and untouched
    assert "Free some disk space" in cases["stderr"]
    assert _titles_on_disk(case.db) == {*_ITEMS, "after"}


@pytest.mark.parametrize("change", ["new_log", "changed_library"])
def test_another_programs_change_is_never_replayed_over(cases, change):
    case = cases[change]
    assert case.exit_code == 0, cases["stderr"]
    assert "until Kiro Crew restarts" in case.told[0]
    assert _titles_on_disk(case.db) == {"theirs"}
    (copy,) = case.db.parent.glob("knowledge.db.split-*")
    assert _titles_on_disk(copy) == _ITEMS


def test_two_kiro_crew_processes_put_the_same_log_back_once(cases):
    case = cases["two_processes"]
    assert case.exit_code == 0, cases["stderr"]
    assert case.told == ["saved"]
    assert _titles_on_disk(case.db) == {*_ITEMS, "first", "second", "first again"}
    assert not _left_beside(case.db)


def test_a_split_while_nothing_is_connected_keeps_the_other_programs_write(cases, opened):
    case = cases["split_unconnected"]
    assert case.exit_code == 0, cases["stderr"]
    assert "until Kiro Crew restarts" in case.told[0]
    store = opened(KnowledgeStore.open_recovering(str(case.db)))
    assert {row["title"] for row in store.db.execute("SELECT title FROM items")} == {"theirs"}
    assert len(list(case.db.parent.glob("knowledge.db.split-*"))) == 1


def test_an_interpreter_exit_puts_the_log_back(cases):
    assert _titles_on_disk(cases["interpreter_exit"].db) == _ITEMS


def test_another_programs_reader_holds_up_nothing(db, library, other_program):
    assert other_program(db, "BEGIN", "SELECT count(*) FROM items") == "done"
    _add(library, "held")
    _delete(db, "-wal", "-shm")
    _add(library, "after")
    assert _titles_on_disk(db) == {"before", "held", "after"}
    assert other_program(db, "COMMIT", same=True) == "done"


def test_a_deletion_right_after_the_put_back_loses_nothing(db, library):
    """No connection holds the log then, so only its second name does."""
    _add(library, "held")
    connect, deletions = library._connect, []

    def connect_after_a_deletion():
        if len(deletions) < 2:
            deletions.append(_delete(db, "-wal"))
        return connect()

    _delete(db, "-wal", "-shm")
    library._connect = connect_after_a_deletion
    _add(library, "after")
    assert len(deletions) == 2
    assert _titles_on_disk(db) == {"before", "held", "after"}
    assert not _left_beside(db)


def test_a_log_deleted_while_it_gets_its_second_name_is_written(db, library, monkeypatch):
    _delete(db, "-shm")
    with monkeypatch.context() as patched:
        patched.setattr(library._connections, "_second_name", lambda *_: _delete(db, "-wal") or "")
        _add(library, "after")
    assert _titles_on_disk(db) == {"before", "after"}


def test_a_half_written_library_is_not_opened_without_its_log(db, library, worker, monkeypatch):
    """The log is deleted again after the put-back, when no connection is open."""
    library.db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    for n in range(5):
        library.add_item(f"early-{n}", "x" * 50_000, "document")
    held = worker(lambda: [library.db.execute("SELECT title FROM items")])
    worker(lambda: held[0].fetchone())
    for n in range(5):
        _add(library, f"late-{n}")
    library.db._slot.raw.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchall()
    library._connections._ours = (db.stat().st_mtime_ns, db.stat().st_size)
    worker(held.clear)
    _delete(db, "-wal", "-shm")
    from kiro_crew.knowledge import store_connections

    placed, opened_without = store_connections._placed, []
    connect = library._connect
    monkeypatch.setattr(store_connections, "_placed", lambda *_: False)
    library._connect = lambda: opened_without.append(1) or connect()
    with pytest.raises(sqlite3.OperationalError, match="try again"):
        _add(library, "refused")
    assert not opened_without
    monkeypatch.setattr(store_connections, "_placed", placed)
    _add(library, "after")
    names = {f"{when}-{n}" for when in ("early", "late") for n in range(5)}
    assert _titles_on_disk(db) == {"before", "after", *names}


def test_a_deletion_while_every_connection_is_closed_loses_nothing(db, library):
    """After a reopen a short-lived thread can be the only one connected, and end."""
    _delete(db, "-wal", "-shm")
    thread = threading.Thread(target=_add, args=(library, "from a short thread"))
    thread.start()
    thread.join(default_timeout())
    assert not thread.is_alive()
    wait_until(lambda: len(library._connections._slots) == 1)
    assert library._connections._slots[0].raw is None
    _delete(db, "-wal", "-shm")
    _add(library, "after")
    assert _titles_on_disk(db) == {"before", "from a short thread", "after"}


def test_an_empty_log_that_another_close_left_is_no_obstacle(db, library):
    """Kiro Crew's own closes keep the files, so a short-lived reader leaves an empty log."""
    _add(library, "held")
    _delete(db, "-wal", "-shm")
    Path(f"{db}-wal").touch()
    _add(library, "after")
    assert _titles_on_disk(db) == {"before", "held", "after"}


@pytest.mark.parametrize("writes", [False, True], ids=["reads", "writes"])
def test_a_log_that_another_program_opened_is_not_replaced(db, library, other_program, writes):
    library.db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    _add(library, "held")
    _delete(db, "-wal", "-shm")
    assert other_program(db, "PRAGMA journal_mode", "SELECT count(*) FROM items") == "done"
    log = Path(f"{db}-wal").stat().st_ino
    with pytest.raises(sqlite3.OperationalError, match="try again"):
        _add(library, "refused")
    assert Path(f"{db}-wal").stat().st_ino == log
    (kept,) = db.parent.glob("knowledge.db-wal.held-*")
    if writes:
        theirs = "UPDATE items SET title = 'theirs' WHERE title = 'before'"
        assert other_program(db, theirs, same=True) == "done"
        with pytest.raises(sqlite3.OperationalError, match="until Kiro Crew restarts"):
            _add(library, "refused")
        assert kept.exists()
        assert _titles_on_disk(db) == {"theirs"}
    else:
        _delete(db, "-wal", "-shm")  # as its close does
        _add(library, "after")
        assert not kept.exists()
        assert _titles_on_disk(db) == {"before", "held", "after"}


def test_a_kept_log_is_not_replayed_over_a_changed_library(db, library, opened, caplog):
    library.db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    _add(library, "held")
    _delete(db, "-wal", "-shm")
    log = Path(_wait_to_be_put_back(library, db))
    library._connections._diverged = True  # closes without a put-back
    library.close()
    os.utime(db, ns=(1, 1))
    opened(KnowledgeStore.open_recovering(str(db)))
    assert log.exists() and log.name in caplog.text
    assert _titles_on_disk(db) == {"before"}


def test_a_deletion_after_the_last_close_loses_nothing(db, library, opened):
    _add(library, "held")
    _delete(db, "-wal", "-shm")
    library.close()
    _delete(db, "-wal")
    store = opened(KnowledgeStore(str(db)))
    assert {row["title"] for row in store.db.execute("SELECT title FROM items")} == {
        "before",
        "held",
    }
    assert not _left_beside(db)


def test_the_last_idle_thread_to_end_puts_the_log_back(db, library, opened, worker):
    """Its SQLite connection was closed by a reopen, so only the store holds the log."""
    idle = worker(lambda: library.db)
    _delete(db, "-wal", "-shm")
    _add(library, "saved")
    library.close()
    _delete(db, "-wal", "-shm")
    assert idle._slot.raw is None
    worker(idle.close)
    store = opened(KnowledgeStore(str(db)))
    assert {row["title"] for row in store.db.execute("SELECT title FROM items")} == {
        "before",
        "saved",
    }


@pytest.fixture()
def another_store_closes(db, library):
    """Another store on the library is in the middle of its last close."""
    from kiro_crew.knowledge import store_connections

    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        path = library._connections._path
        with store_connections._LAST_CLOSE.setdefault(path, threading.RLock()):
            held.set()
            assert release.wait(default_timeout()), "the close waited for this one"

    library.db  # noqa: B018 - settles the path
    with ThreadPoolExecutor(max_workers=1) as pool:
        holding = pool.submit(hold)
        try:
            assert held.wait(default_timeout())
            yield
        finally:
            release.set()
        holding.result(timeout=default_timeout())


def test_a_close_does_not_wait_for_stores_on_another_library(
    tmp_path, opened, another_store_closes
):
    first, second = (opened(KnowledgeStore(str(tmp_path / "other.db"))) for _ in range(2))
    _add(second, "other")
    first.close()
    second.close()


def test_a_close_on_the_event_loop_does_not_wait_for_another_stores_close(
    library, another_store_closes, monkeypatch
):
    monkeypatch.setattr("kiro_crew.knowledge.store_connections._LOOP_LOCK_SECS", 0.01)

    async def close() -> None:
        with pytest.raises(sqlite3.OperationalError, match="database is locked"):
            library.close()

    asyncio.run(close())


def test_a_read_only_open_that_a_put_back_crosses_is_repeated(db, library, opened):
    library.db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    _add(library, "held")
    _delete(db, "-wal", "-shm")
    reader = opened(KnowledgeStore.open_read_only(str(db)))
    connect, crossed = reader._connect, []

    def while_the_log_is_away():
        conn = connect()
        if not crossed:
            crossed.append(_wait_to_be_put_back(library, db))
        return conn

    reader._connect = while_the_log_is_away
    with pytest.raises(sqlite3.OperationalError, match="try again"):
        reader.db  # noqa: B018 - opens the connection
    library.close()
    titles = {row["title"] for row in reader.db.execute("SELECT title FROM items")}
    assert titles == {"before", "held"}


@pytest.mark.parametrize(
    ("method", "sql"),
    [
        ("executescript", "SELECT 1; UPDATE items SET title = 'renamed'"),
        (
            "execute",
            "WITH x(t) AS (SELECT 'renamed') UPDATE items SET title = (SELECT t FROM x)",
        ),
    ],
    ids=["script", "with"],
)
def test_a_write_that_starts_like_a_read_is_checked_too(db, library, other_program, method, sql):
    _delete(db, "-wal", "-shm")
    getattr(library.db, method)(sql)
    assert _titles_on_disk(db) == {"renamed"}
    library.db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    _add(library, "held")
    _delete(db, "-wal", "-shm")
    theirs = "UPDATE items SET title = 'theirs' WHERE title = 'renamed'"
    assert other_program(db, theirs, "PRAGMA wal_checkpoint(TRUNCATE)") == "done"
    for _ in range(2):
        with pytest.raises(sqlite3.OperationalError, match="until Kiro Crew restarts"):
            getattr(library.db, method)(sql)


def test_a_write_that_returns_rows_is_refused(library):
    """Its row would be handed out before the write can be checked."""
    with pytest.raises(sqlite3.NotSupportedError, match="RETURNING"):
        library.db.execute("UPDATE items SET title = 'renamed' RETURNING title")
    assert [row["title"] for row in library.db.execute("SELECT title FROM items")] == ["before"]


def test_a_read_only_store_does_not_read_past_a_log_that_waits(db, library, opened):
    library.db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    _add(library, "held")
    log = Path(_wait_to_be_put_back(library, db))
    library.close()
    _delete(db, "-wal", "-shm")
    with pytest.raises(sqlite3.OperationalError, match="try again"):
        opened(KnowledgeStore.open_read_only(str(db))).db
    opened(KnowledgeStore(str(db)))  # puts it back
    assert not log.exists()
    reader = opened(KnowledgeStore.open_read_only(str(db)))
    titles = {row["title"] for row in reader.db.execute("SELECT title FROM items")}
    assert titles == {"before", "held"}


def test_two_stores_that_close_at_once_do_not_leave_the_log_to_each_other(
    db, library, opened, monkeypatch
):
    second = opened(KnowledgeStore(str(db)))
    _add(library, "held")
    _delete(db, "-wal", "-shm")
    from kiro_crew.knowledge.store_connections import LibraryConnections

    looks = []
    others = LibraryConnections._others

    def close_the_other_now(self):
        found = others(self)
        if not looks:  # the second store closes between the first one's look and its close
            looks.append(threading.Thread(target=second._connections.close_all))
            looks[0].start()
            looks[0].join(0.2)  # flake-ok: a head start; the real join below decides
        return found

    monkeypatch.setattr(LibraryConnections, "_others", close_the_other_now)
    library.close()
    looks[0].join(default_timeout())
    assert not looks[0].is_alive()
    assert _titles_on_disk(db) == {"before", "held"}


def test_a_close_on_the_event_loop_does_not_wait_for_a_reopen(db, library, monkeypatch):
    monkeypatch.setattr("kiro_crew.knowledge.store_connections._LOOP_LOCK_SECS", 0.01)
    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        with library._connections._cond:
            held.set()
            assert release.wait(default_timeout())

    async def close_on_the_loop() -> None:
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            library.close()

    with ThreadPoolExecutor(max_workers=1) as pool:
        holding = pool.submit(hold)
        try:
            assert held.wait(default_timeout())
            asyncio.run(close_on_the_loop())
        finally:
            release.set()
        holding.result(timeout=default_timeout())
    library.close()
    assert _titles_on_disk(db) == {"before"}


def test_two_stores_here_wait_for_each_other(db, library, opened):
    """They share SQLite's index, so a new log may not come while the other is open."""
    second = opened(KnowledgeStore(str(db)))
    _delete(db, "-wal", "-shm")
    with pytest.raises(sqlite3.OperationalError, match="try again"):
        _add(library, "refused")
    second.close()
    _add(library, "after")
    assert _titles_on_disk(db) == {"before", "after"}


@pytest.mark.parametrize("deleted", ["before the commit", "during its checkpoint", "after it"])
def test_a_large_commit_during_a_read_is_no_other_programs_change(
    db, library, worker, monkeypatch, deleted
):
    """Its checkpoint can copy only the pages that the reader does not hold back."""
    monkeypatch.setattr("kiro_crew.knowledge.store_connections._DRAIN_SECS", 0.05)
    library.db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    _add(library, "second")
    held = worker(lambda: [library.db.execute("SELECT title FROM items")])
    worker(lambda: held[0].fetchone())
    before = db.read_bytes()
    library.db.execute("BEGIN IMMEDIATE")
    library.db.execute("UPDATE items SET content = ? WHERE title = 'before'", ("x" * 5_000_000,))
    if deleted == "before the commit":
        _delete(db, "-wal", "-shm")
        with pytest.raises(sqlite3.OperationalError, match="not safely saved yet"):
            library.db.execute("COMMIT")
        assert db.read_bytes() == before, "a deleted log was copied before its state was safe"
    elif deleted == "during its checkpoint":
        conns = library._connections
        checkpoint = conns._checkpoint_when_long

        class Deleting:
            def __init__(self, raw):
                self.raw = raw

            def execute(self, sql):
                done = self.raw.execute(sql)
                _delete(db, "-wal", "-shm")
                return done

        monkeypatch.setattr(conns, "_checkpoint_when_long", lambda raw: checkpoint(Deleting(raw)))
        with pytest.raises(sqlite3.OperationalError, match="not safely saved yet"):
            library.db.execute("COMMIT")
        assert db.read_bytes() != before, "the checkpoint wrote no page"
        monkeypatch.setattr(conns, "_checkpoint_when_long", checkpoint)
    else:
        library.db.execute("COMMIT")
        assert db.read_bytes() != before, "the checkpoint wrote no page"
        _delete(db, "-wal", "-shm")
    worker(held.clear)
    _add(library, "after")
    assert _titles_on_disk(db) == {"before", "second", "after"}
    assert not list(db.parent.glob("knowledge.db.split-*"))


def test_the_next_small_commit_finishes_a_partial_checkpoint(db, library, worker, monkeypatch):
    from kiro_crew.knowledge.store_connections import _backfilled, _last_frame

    library.db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    library.add_item("early", "x" * 200_000, "document")
    header = library._connections._index_header
    end = _last_frame(header())
    monkeypatch.setattr("kiro_crew.knowledge.store_connections._CHECKPOINT_PAGES", end)
    held = worker(lambda: [library.db.execute("SELECT title FROM items")])
    worker(lambda: held[0].fetchone())
    _add(library, "late")
    assert 0 < _backfilled(header()) == end < _last_frame(header())
    worker(held.clear)
    _add(library, "after")
    assert _backfilled(header()) == _last_frame(header())
    assert _titles_on_disk(db) == {"before", "early", "late", "after"}


@pytest.mark.parametrize("crashed", [False, True], ids=["clean", "crashed"])
def test_a_change_during_a_checkpoint_that_wrote_nothing_is_another_programs(
    db, library, opened, worker, monkeypatch, crashed
):
    from kiro_crew.knowledge.store_connections import _attempted, _backfilled

    monkeypatch.setattr("kiro_crew.knowledge.store_connections._DRAIN_SECS", 0.05)
    _add(library, "second")
    if crashed:  # the files as a killed process leaves them: SQLite rebuilds the index
        left = db.parent / "crashed" / db.name
        left.parent.mkdir()
        for suffix in ("", "-wal"):
            shutil.copy(f"{db}{suffix}", f"{left}{suffix}")
        db, library = left, opened(KnowledgeStore(str(left)))
        # SQLite refuses a checkpoint on a connection with an unread result.
        reading = lambda fn: fn()  # noqa: E731
    else:
        library.db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
        reading = worker  # it reads the library itself, so no page may go in
    conns = library._connections
    header = conns._index_header()
    assert (_attempted(header) > _backfilled(header)) == crashed
    held = reading(lambda: [library.db.execute("SELECT title FROM items")])
    reading(lambda: held[0].fetchone())
    checkpoint = conns._checkpoint_when_long

    before = db.read_bytes()

    def while_another_program_writes(raw) -> None:
        with monkeypatch.context() as patched:
            look = conns._index_header

            def then_it_writes() -> bytes:
                if conns._checkpointing.locked():
                    assert db.read_bytes() == before, "the checkpoint wrote a page"
                    os.utime(db, ns=(1, 1))
                    _delete(db, "-wal", "-shm")
                return look()

            patched.setattr(conns, "_index_header", then_it_writes)
            checkpoint(raw)

    monkeypatch.setattr(conns, "_checkpoint_when_long", while_another_program_writes)
    with pytest.raises(sqlite3.OperationalError, match="not safely saved yet"):
        library.db.execute(
            "UPDATE items SET content = ? WHERE title = 'before'", ("x" * 5_000_000,)
        )
    reading(held.clear)
    with pytest.raises(sqlite3.OperationalError, match="until Kiro Crew restarts"):
        _add(library, "refused")
    assert db.read_bytes() == before, "the library was written over"
    (copy,) = db.parent.glob("knowledge.db.split-*")
    assert _titles_on_disk(copy) == {"before", "second"}


def test_a_thread_that_ends_in_a_transaction_wakes_the_reopen(db, library, monkeypatch):
    monkeypatch.setattr("kiro_crew.knowledge.store_connections._DRAIN_SECS", 10 * default_timeout())
    begun, end, told = threading.Event(), threading.Event(), []

    def begin_and_end() -> None:
        library.db.execute("BEGIN IMMEDIATE")
        begun.set()
        told.append(end.wait(default_timeout()))

    thread = threading.Thread(target=begin_and_end)
    thread.start()
    assert begun.wait(default_timeout())
    _delete(db, "-wal", "-shm")
    adding = threading.Thread(target=_add, args=(library, "after"), daemon=True)
    adding.start()
    wait_until(lambda: library._connections._reopening)
    end.set()
    thread.join(default_timeout())
    adding.join(default_timeout())
    assert not thread.is_alive()
    assert not adding.is_alive()
    assert told == [True]
    assert _titles_on_disk(db) == {"before", "after"}


@pytest.mark.parametrize("unfinished", [False, True], ids=["idle", "in a transaction"])
def test_closing_the_last_connection_saves_what_only_the_deleted_log_holds(db, library, unfinished):
    _add(library, "last")
    if unfinished:
        library.db.execute("BEGIN IMMEDIATE")
        library.db.execute("UPDATE items SET title = 'never committed'")
    _delete(db, "-wal", "-shm")
    library.close()
    assert _titles_on_disk(db) == {"before", "last"}


@pytest.mark.parametrize("already_open", [False, True])
def test_last_close_saves_the_log_while_a_thread_connects(db, library, monkeypatch, already_open):
    library.db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    _add(library, "held-only")
    connect = library._connect
    connecting, resume = threading.Event(), threading.Event()

    def paused():
        raw = connect() if already_open else None
        connecting.set()
        assert resume.wait(default_timeout())
        return raw if raw is not None else connect()

    monkeypatch.setattr(library, "_connect", paused)
    with ThreadPoolExecutor(max_workers=1) as pool:
        adding = pool.submit(_add, library, "late")
        try:
            assert connecting.wait(default_timeout())
            _delete(db, "-wal", "-shm")
            library.close()
        finally:
            resume.set()
        adding.result(timeout=default_timeout())
    assert _titles_on_disk(db) == {"before", "held-only", "late"}


def test_event_loop_refuses_a_busy_open_lock(library, monkeypatch):
    monkeypatch.setattr("kiro_crew.knowledge.store_connections._LOOP_LOCK_SECS", 0)
    conns = library._connections
    held, release = threading.Event(), threading.Event()

    def hold_lock():
        with conns._open_lock:
            held.set()
            assert release.wait(default_timeout())

    async def open_on_loop():
        with pytest.raises(sqlite3.OperationalError, match="database is locked"):
            conns.open()

    with ThreadPoolExecutor(max_workers=1) as pool:
        holding = pool.submit(hold_lock)
        try:
            assert held.wait(default_timeout())
            asyncio.run(open_on_loop())
        finally:
            release.set()
        holding.result(timeout=default_timeout())


def test_failed_vacuum_leaves_no_recovery_copy(db, library):
    conns = library._connections
    raw = library.db._slot.raw
    raw.execute("BEGIN")
    try:
        with pytest.raises(sqlite3.OperationalError, match="VACUUM"):
            conns._set_aside(str(db))
    finally:
        raw.rollback()
    assert not conns._diverged
    assert not list(db.parent.glob("knowledge.db.split-*"))
    conns._set_aside(str(db))
    (copy,) = db.parent.glob("knowledge.db.split-*")
    assert not copy.name.endswith(".part")
    assert _titles_on_disk(copy) == {"before"}


def test_a_close_that_can_save_nowhere_keeps_the_connection(db, library, monkeypatch):
    _add(library, "last")
    _delete(db, "-wal", "-shm")
    with monkeypatch.context() as broken:
        broken.setattr(
            library._connections,
            "_written_log",
            lambda _path: (_ for _ in ()).throw(OSError("no space left on device")),
        )
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            library.close()
    library.close()
    assert _titles_on_disk(db) == {"before", "last"}


def test_files_replaced_while_the_first_connection_opens_are_not_taken_for_its_own(
    db, library, other_program
):
    """Another program deleted and made them anew between the open and the look at them."""
    library.db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    library.close()
    connect, replaced = library._connect, []

    def connect_across_a_replacement():
        conn = connect()
        if not replaced:
            conn.execute("SELECT count(*) FROM items").fetchone()
            _delete(db, "-wal", "-shm")
            replaced.append(other_program(db, "SELECT * FROM items"))
        return conn

    library._connect = connect_across_a_replacement
    _add(library, "after")
    assert replaced
    assert _titles_on_disk(db) == {"before", "after"}


@pytest.mark.parametrize("moment", ["before the open", "after the open"])
def test_a_deletion_while_a_thread_connects_splits_nothing(db, library, worker, moment):
    """The new connection must not keep a log that the connections already open do not read."""
    connect, deleted = library._connect, []

    def connect_across_a_deletion():
        if not deleted and moment == "before the open":
            deleted.append(_delete(db, "-wal", "-shm"))
        conn = connect()
        if not deleted:
            deleted.append(_delete(db, "-wal", "-shm"))
        return conn

    library._connect = connect_across_a_deletion
    worker(_add, library, "from-the-new-connection")
    _add(library, "after")
    assert deleted
    assert _titles_on_disk(db) == {"before", "from-the-new-connection", "after"}


@pytest.mark.parametrize("deleted", [("",), ("", "-wal", "-shm")], ids=["alone", "with its log"])
def test_a_deleted_library_file_is_not_replaced_by_an_empty_one(db, library, worker, deleted):
    _delete(db, *deleted)
    assert library.db.execute("SELECT title FROM items").fetchone()[0] == "before"
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        _add(library, "nowhere to go")
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        worker(lambda: library.db)
    assert not db.exists()


def test_a_library_deleted_while_a_thread_connects_is_not_replaced(db, library, worker):
    connect = library._connect

    def connect_after_the_deletion():
        if db.exists():
            _delete(db, "", "-wal", "-shm")
        return connect()

    library._connect = connect_after_the_deletion
    with pytest.raises(sqlite3.OperationalError):
        worker(lambda: library.db)
    assert not db.exists()


def test_a_commit_another_thread_reopened_after_is_reported_as_saved(db, library, worker):
    """The reopen closed its connection before it looked at the files."""
    check = library._connections._check_saved

    def check_after_a_reopen(slot):
        library._connections._check_saved = check
        _delete(db, "-wal", "-shm")
        worker(lambda: library.db.execute("SELECT 1").fetchall())
        check(slot)

    library._connections._check_saved = check_after_a_reopen
    _add(library, "after")
    assert _titles_on_disk(db) == {"before", "after"}


def test_a_cursor_refuses_another_thread(library, worker):
    cursor = library.db.cursor()
    cursor.execute("SELECT title FROM items")
    for misuse in (lambda: cursor.execute("DELETE FROM items"), lambda: next(cursor), cursor.close):
        with pytest.raises(sqlite3.ProgrammingError, match="same thread"):
            worker(misuse)
    assert cursor.fetchone()[0] == "before"


def test_a_write_through_a_cursor_is_on_disk_when_it_returns(db, library):
    cursor = library.db.cursor()
    library.db.execute("BEGIN IMMEDIATE")
    cursor.execute("UPDATE items SET title = 'renamed'")
    _delete(db, "-wal", "-shm")
    cursor.execute("COMMIT")
    assert _titles_on_disk(db) == {"renamed"}


@pytest.mark.parametrize(
    "read", [list, lambda c: (c.fetchone(), c.fetchone()), lambda c: c.fetchmany(9)]
)
def test_a_cursor_read_to_its_end_holds_up_no_reopen(db, library, worker, read):
    kept = library.db.execute("SELECT title FROM items")
    read(kept)
    _delete(db, "-wal", "-shm")
    worker(_add, library, "after")
    assert _titles_on_disk(db) == {"before", "after"}


def test_each_reopen_lets_go_of_the_files_before_it(db, library, monkeypatch):
    monkeypatch.setattr("kiro_crew.knowledge.store_connections._SHM_LINGER_SECS", -1.0)
    from kiro_crew.knowledge.store_connections import _SHM_FDS as watched

    for n in range(4):
        _delete(db, "-wal", "-shm")
        _add(library, f"after-{n}")
    _delete(db, "-wal", "-shm")
    library.db.execute("SELECT 1").fetchall()
    deleted = [fd for fd, _stores, _let_go in watched.values() if not os.fstat(fd).st_nlink]
    assert len(deleted) <= 1


def test_opening_another_library_drops_no_reader_lock_on_this_one(
    db, library, opened, other_program, monkeypatch
):
    """The descriptor of a library no store holds open may still share its file with a reader."""
    monkeypatch.setattr("kiro_crew.knowledge.store_connections._SHM_LINGER_SECS", -1.0)
    library.close()
    reader = opened(KnowledgeStore.open_read_only(str(db)))
    reader.db.execute("BEGIN")
    assert reader.db.execute("SELECT count(*) FROM items").fetchone()[0] == 1
    opened(KnowledgeStore(str(db.with_name("other.db"))))

    other_program(db, "UPDATE items SET title = 'theirs'", "PRAGMA wal_checkpoint(TRUNCATE)")

    assert reader.db.execute("SELECT title FROM items").fetchone()[0] == "before"
    reader.db.execute("COMMIT")


def test_a_second_store_on_the_file_keeps_its_lock_when_the_first_closes(
    db, library, opened, other_program
):
    """Closing any descriptor of the -shm would drop the lock this transaction stands on."""
    second = opened(KnowledgeStore(str(db)))
    library.db.execute("BEGIN IMMEDIATE")
    second.close()
    assert "locked" in other_program(db, "BEGIN IMMEDIATE")
    library.db.execute("ROLLBACK")


def test_concurrent_writers_and_readers_lose_nothing_across_deletions(db, library):
    """Four writers and two readers work while the files are deleted again and again."""
    writing = threading.Event()
    writing.set()
    saved: list[str] = []
    more = threading.Semaphore(0)

    def write(name: int) -> None:
        for n in range(25):
            _add(library, f"w{name}-{n}")
            saved.append(f"w{name}-{n}")
            more.release()

    def read() -> None:
        while writing.is_set():
            for _row in library.db.execute("SELECT title, content FROM items"):
                pass
            library.search_items_fts("text")

    with ThreadPoolExecutor(max_workers=6) as pool:
        readers = [pool.submit(read) for _ in range(2)]
        writers = [pool.submit(write, n) for n in range(4)]
        try:
            for _ in range(8):  # one deletion for every ten items saved
                for _item in range(10):
                    assert more.acquire(timeout=default_timeout()), [w for w in writers if w.done()]
                for suffix in ("-wal", "-shm"):
                    Path(f"{db}{suffix}").unlink(missing_ok=True)
            for writer in writers:
                writer.result(timeout=default_timeout())
        finally:
            writing.clear()
        for reader in readers:
            reader.result(timeout=default_timeout())
    assert len(saved) == 100
    assert _titles_on_disk(db) == {*saved, "before"}


def test_a_finished_thread_leaves_no_connection_to_reopen_around(library):
    thread = threading.Thread(target=lambda: library.db.execute("SELECT 1").fetchone())
    thread.start()
    thread.join(timeout=default_timeout())
    assert not thread.is_alive()
    wait_until(lambda: len(library._connections._slots) == 1)


def test_a_reopen_waits_for_a_thread_that_is_still_connecting(db, library):
    """Its connection already maps the deleted files, though it has run nothing yet."""
    connect, opened_raw, go_on = library._connect, threading.Event(), threading.Event()
    waiting, cond = threading.Event(), library._connections._cond
    wait = cond.wait

    def seen_waiting(timeout=None):
        waiting.set()
        return wait(timeout)

    def slow_connect():
        conn = connect()
        opened_raw.set()
        assert go_on.wait(timeout=default_timeout())
        return conn

    library._connect = slow_connect
    late = threading.Thread(target=_add, args=(library, "late"))
    late.start()
    assert opened_raw.wait(timeout=default_timeout())
    _delete(db, "-wal", "-shm")
    library._connect = connect
    cond.wait = seen_waiting
    adding = threading.Thread(target=_add, args=(library, "after"))
    # This thread's connection is idle, so only the connecting one can hold the reopen up.
    checking = threading.Thread(target=lambda: waiting.wait(default_timeout()) and go_on.set())
    checking.start()
    _add(library, "main")
    assert waiting.is_set(), "the reopen did not wait for the connecting thread"
    adding.start()
    for thread in (late, adding, checking):
        thread.join(timeout=default_timeout())
        assert not thread.is_alive()
    assert _titles_on_disk(db) == {"before", "late", "main", "after"}
