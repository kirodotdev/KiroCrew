"""A second process's close must not delete the -wal the gateway still writes through.

POSIX drops every record lock a process holds on a file when it closes ANY
descriptor of that file. A gateway that lost its locks that way keeps writing
through its open ``memory.db-wal``. When another process (a CLI command) then
closed its own last connection, SQLite saw no lock, checkpointed, and deleted
``-wal`` and ``-shm``. The gateway's later commits went to an unlinked file no
other process could read: the database split, and pages were later written from
two different logs. A reopen that moves the file out of WAL deletes the ``-wal``
the same way. Every test uses a real SQLite file under ``tmp_path``.
"""

from __future__ import annotations

import contextlib
import json
import os
import queue
import signal
import sqlite3 as stdlib_sqlite3
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import _sqlite_compat, diagnose_probes, sqlite_wal
from kiro_crew.slack.gateway import GatewayOrchestrator
from kiro_crew.sqlite_uri import read_only_uri
from kiro_crew.testing.wait import default_timeout
from kiro_crew.vector_memory import (
    VectorMemoryStore,
    create_member_database,
    open_member_database,
)

pytestmark = pytest.mark.xdist_group(name="vector_memory_wal_split")

# One case file path per stdin line. Each case runs in a fork of this one interpreter,
# which opens the store, reads it, closes it and exits, as a separate process would.
_SECOND_PROCESS = """
import json
import os
import sys
import traceback
from pathlib import Path
from kiro_crew import sqlite_wal
from kiro_crew.vector_memory import VectorMemoryStore, open_member_database

for line in sys.stdin:
    case = json.loads(Path(line.strip()).read_text(encoding="utf-8"))
    pid = os.fork()
    if pid == 0:
        code = 1
        try:
            os.dup2(2, 1)  # stdout carries the verdicts; the case's own output goes to stderr
            os.environ.clear()
            os.environ.update(case["env"])
            os.chdir(case["cwd"])
            if case["driver"] == "without-setconfig":
                # What a driver with no Connection.setconfig (pysqlite3) reports.
                sqlite_wal.keep_wal_on_close = lambda conn: False
            if case["network"]:
                sqlite_wal._network_verdict = lambda path: True
            db = Path(case["db"])
            if case["member"]:
                store = open_member_database(db, member_id="alice", store_id="member-alice")
            else:
                store = VectorMemoryStore(db_path=db)
                store.init()
            try:
                store.get_all_semantic()
            finally:
                store.close()
            code = 0
        except BaseException:
            traceback.print_exc()
        sys.stderr.flush()
        sys.exit(code)
    _, status = os.waitpid(pid, 0)
    reply = {"id": case["id"], "returncode": os.waitstatus_to_exitcode(status)}
    print(json.dumps(reply), flush=True)
"""


class _SecondProcess:
    """The module's one second-process interpreter (_SECOND_PROCESS): a fork per case."""

    def __init__(self, workdir: Path) -> None:
        self._workdir = workdir
        self._log = workdir / "stderr.log"
        self._errors = self._log.open("wb")
        self._proc: subprocess.Popen[str] | None = subprocess.Popen(
            [sys.executable, "-c", _SECOND_PROCESS],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self._errors,
            text=True,
            encoding="utf-8",
            cwd=workdir,
            env=os.environ.copy(),
            start_new_session=True,
        )
        self._next_id = 0
        self._replies: queue.Queue[str] = queue.Queue()
        replies, stdout = self._replies, self._proc.stdout
        assert stdout is not None

        def pump() -> None:
            for line in stdout:
                replies.put(line)
            replies.put("")  # end of file: the process is gone

        self._pump = threading.Thread(target=pump, daemon=True)
        self._pump.start()

    def open_and_close(
        self, db: Path, *, cwd: Path, driver: str, member: bool, network: bool
    ) -> None:
        """Open *db* in a second process, read it, close it and exit; fail on its error."""
        proc = self._proc
        assert proc is not None and proc.stdin is not None, "an earlier case stopped the child"
        self._next_id += 1
        case = {
            "id": self._next_id,
            "db": str(db),
            "cwd": str(cwd),
            "env": dict(os.environ),
            "driver": driver,
            "member": member,
            "network": network,
        }
        # A file, so the stdin write stays a few bytes and never fills the pipe.
        case_file = self._workdir / f"case-{self._next_id}.json"
        case_file.write_text(json.dumps(case), encoding="utf-8")
        try:
            proc.stdin.write(f"{case_file}\n")
            proc.stdin.flush()
            line = self._replies.get(timeout=default_timeout())
        except (OSError, queue.Empty) as exc:
            self.close(kill=True)
            raise AssertionError(f"no verdict for {db} ({exc!r}); stderr: {self._tail()}") from None
        try:
            reply = json.loads(line) if line else None
        except ValueError:
            reply = None
        if not isinstance(reply, dict) or reply.get("id") != case["id"]:
            self.close(kill=True)
            raise AssertionError(f"no verdict for {db} (got {line!r}); stderr: {self._tail()}")
        assert reply["returncode"] == 0, f"the case for {db} failed; stderr: {self._tail()}"

    def _tail(self) -> str:
        return self._log.read_text(encoding="utf-8", errors="replace")[-2000:]

    def close(self, kill: bool = False) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        budget = default_timeout() / 3  # three waits share one lost-run ceiling
        try:
            if not kill and proc.stdin is not None:
                with contextlib.suppress(OSError):
                    proc.stdin.close()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=budget)
        finally:
            # The whole session, so a fork still running a case goes too.
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=budget)
            self._pump.join(timeout=budget)
            for stream in (proc.stdin, proc.stdout):
                if stream is not None:
                    with contextlib.suppress(OSError):
                        stream.close()
            self._errors.close()
        assert not self._pump.is_alive(), "the child's stdout stayed open"


@pytest.fixture(scope="module")
def second_process(tmp_path_factory):
    child = _SecondProcess(tmp_path_factory.mktemp("second-process"))
    yield child
    child.close()


def _drop_this_process_locks(db: Path) -> None:
    """What a plain open + read + close of the live files does to their locks.

    Losing the lock on ``memory.db`` alone is not enough: the ``-shm`` lock still
    stops the other process's close from deleting the ``-wal``.
    """
    for name in (str(db), f"{db}-shm"):
        with open(name, "rb") as handle:
            handle.read(16)


@pytest.mark.skipif(os.name == "nt", reason="POSIX record-lock semantics")
@pytest.mark.parametrize("second_driver", ["store-driver", "without-setconfig"])
def test_another_process_close_keeps_the_wal_a_lockless_writer_uses(
    tmp_path: Path, opened, second_process: _SecondProcess, second_driver: str
):
    db = tmp_path / "memory.db"
    gateway = opened(VectorMemoryStore(db_path=db))
    gateway.init()
    gateway.set_semantic("pref.before", "1", 0.9, "user_explicit")
    wal = Path(f"{db}-wal")
    wal_inode = wal.stat().st_ino
    _drop_this_process_locks(db)

    second_process.open_and_close(
        db, cwd=tmp_path, driver=second_driver, member=False, network=False
    )

    assert wal.exists(), "the second process deleted the -wal the gateway writes through"
    assert wal.stat().st_ino == wal_inode
    gateway.set_semantic("pref.after", "2", 0.9, "user_explicit")
    reader = stdlib_sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        keys = {row[0] for row in reader.execute("SELECT key FROM semantic_memory")}
        assert reader.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        reader.close()
    assert {"pref.before", "pref.after"} <= keys


@pytest.mark.skipif(os.name == "nt", reason="POSIX record-lock semantics")
@pytest.mark.parametrize("second_driver", ["store-driver", "without-setconfig"])
def test_a_member_reopen_on_a_network_mount_keeps_the_wal_a_lockless_writer_uses(
    tmp_path: Path,
    opened,
    monkeypatch: pytest.MonkeyPatch,
    second_process: _SecondProcess,
    second_driver: str,
):
    monkeypatch.setattr(sqlite_wal, "_network_verdict", lambda path: False)
    db = tmp_path / "member-alice" / "memory.db"
    db.parent.mkdir()
    create_member_database(db, member_id="alice", store_id="member-alice")
    writer = opened(open_member_database(db, member_id="alice", store_id="member-alice"))
    writer.set_semantic("pref.before", "1", 0.9, "user_explicit", defer_embedding=True)
    wal = Path(f"{db}-wal")
    wal_inode = wal.stat().st_ino
    _drop_this_process_locks(db)

    second_process.open_and_close(db, cwd=tmp_path, driver=second_driver, member=True, network=True)

    assert wal.exists(), "the member reopen deleted the -wal the writer writes through"
    assert wal.stat().st_ino == wal_inode
    writer.set_semantic("pref.after", "2", 0.9, "user_explicit", defer_embedding=True)
    reader = stdlib_sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        keys = {row[0] for row in reader.execute("SELECT key FROM semantic_memory")}
        assert reader.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        reader.close()
    assert {"pref.before", "pref.after"} <= keys


def _member_keys(db: Path) -> set[str]:
    """A new connection from the store's own SQLite library, as the next open makes one."""
    reader = _sqlite_compat.sqlite3.connect(read_only_uri(db.resolve()), uri=True)
    try:
        assert reader.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        return {row[0] for row in reader.execute("SELECT key FROM semantic_memory")}
    finally:
        reader.close()


@pytest.mark.skipif(os.name == "nt", reason="Windows cannot delete a file a process holds open")
def test_a_repair_visit_reopens_a_store_whose_wal_was_deleted_and_keeps_its_commits(
    tmp_path: Path, opened, monkeypatch: pytest.MonkeyPatch
):
    db = tmp_path / "member-alice" / "memory.db"
    db.parent.mkdir()
    create_member_database(db, member_id="alice", store_id="member-alice")
    store = opened(open_member_database(db, member_id="alice", store_id="member-alice"))
    store.set_semantic("pref.before", "1", 0.9, "user_explicit", defer_embedding=True)
    with store._db_lock:
        store.db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    shm = Path(f"{db}-shm")
    os.unlink(f"{db}-wal")  # what another opener's close did
    os.unlink(shm)
    assert _member_keys(db) == {"pref.before"}  # leaves a new, empty -wal on disk
    store.set_semantic("pref.split", "2", 0.9, "user_explicit", defer_embedding=True)
    monkeypatch.setattr(
        "kiro_crew.context.cached_vector_store_entries", lambda: (("member-alice", store),)
    )
    monkeypatch.setattr(
        "kiro_crew.slack.gateway.reembed_progress", lambda: SimpleNamespace(is_active=lambda: False)
    )
    monkeypatch.setattr(GatewayOrchestrator, "_repair_store_once", lambda *a, **k: True)
    gateway = object.__new__(GatewayOrchestrator)
    gateway.vector_memory = None
    gateway._auto_migrate_task = None
    gateway._memory_repair_cursor = ""
    gateway._memory_repair_stop = threading.Event()
    reopens: list[None] = []
    reopen = store.init
    monkeypatch.setattr(store, "init", lambda: reopens.append(None) or reopen())

    gateway._repair_member_memory_once()
    gateway._repair_member_memory_once()  # the store holds the files on disk again

    store.set_semantic("pref.after", "3", 0.9, "user_explicit", defer_embedding=True)
    assert _member_keys(db) == {"pref.before", "pref.split", "pref.after"}
    assert len(reopens) == 1 and shm.exists()


@pytest.mark.parametrize("driver", ["store-driver", "without-setconfig"])
def test_a_closed_store_leaves_no_wal_content_behind(
    tmp_path: Path, opened, monkeypatch, driver: str
):
    if driver == "without-setconfig":
        monkeypatch.setattr(sqlite_wal, "keep_wal_on_close", lambda conn: False)
    db = tmp_path / "memory.db"
    store = opened(VectorMemoryStore(db_path=db))
    store.init()
    store.set_semantic("pref.editor", "vim", 0.9, "user_explicit")
    store.close()

    wal = Path(f"{db}-wal")
    assert not wal.exists() or wal.stat().st_size == 0
    reader = stdlib_sqlite3.connect(db.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    try:
        keys = [row[0] for row in reader.execute("SELECT key FROM semantic_memory")]
    finally:
        reader.close()
    assert keys == ["pref.editor"]


def test_close_keeping_wal_still_closes_when_the_holder_cannot_open(tmp_path: Path, monkeypatch):
    conn = stdlib_sqlite3.connect(tmp_path / "plain.db")
    conn.execute("CREATE TABLE t(x)")

    def _refuse(*_args, **_kwargs):
        raise stdlib_sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr(stdlib_sqlite3, "connect", _refuse)
    sqlite_wal.close_keeping_wal(conn)

    with pytest.raises(stdlib_sqlite3.ProgrammingError):
        conn.execute("SELECT 1")


def test_close_keeping_wal_closes_an_in_memory_connection():
    conn = stdlib_sqlite3.connect(":memory:")
    sqlite_wal.close_keeping_wal(conn)

    with pytest.raises(stdlib_sqlite3.ProgrammingError):
        conn.execute("SELECT 1")


def test_keep_wal_on_close_reports_a_driver_without_setconfig():
    class _NoSetconfig:
        pass

    assert sqlite_wal.keep_wal_on_close(_NoSetconfig()) is False


def test_diagnose_probes_open_memory_with_the_store_driver():
    # A second SQLite copy in the gateway would drop the store's locks on close.
    assert diagnose_probes.sqlite3 is _sqlite_compat.sqlite3
