"""Switching a store into WAL survives another connection's lock.

The switch out of a rollback journal takes an exclusive lock by upgrading a read
lock, and SQLite answers a conflict on that upgrade at once, without calling the
busy handler. So ``busy_timeout`` alone leaves a second opener of a new file failing
with "database is locked". ``sqlite_wal.enable_wal`` retries the switch instead.
"""

from __future__ import annotations

import functools
import sqlite3 as stdlib_sqlite3
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from kiro_crew import sqlite_wal

# The library the stores open their files with: a second SQLite library in this
# process keeps its own lock table, so its locks would be invisible to the store.
from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS
from kiro_crew.vector_memory import VectorMemoryStore, create_member_database, open_member_database


class _FakeTime:
    """A clock that moves only when ``sleep`` is called, and can act on a sleep."""

    def __init__(self, on_sleep=None) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []
        self._on_sleep = on_sleep

    def clock(self) -> float:
        return self.now

    def sleep(self, secs: float) -> None:
        self.sleeps.append(secs)
        self.now += secs
        if self._on_sleep is not None:
            self._on_sleep(len(self.sleeps))


def _journal_mode(path: Path) -> str:
    conn = sqlite3.connect(path)
    try:
        return str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
    finally:
        conn.close()


def _rollback_file_held_for_write(path: Path, lib=sqlite3):
    """Create a rollback-journal database and return a connection holding its write lock."""
    holder = lib.connect(path, isolation_level=None)
    holder.execute("CREATE TABLE IF NOT EXISTS held (x)")
    holder.execute("BEGIN IMMEDIATE")
    holder.execute("INSERT INTO held VALUES (1)")
    return holder


class TestEnableWal:
    # Some app stores open their file with the stdlib module rather than the compat one.
    @pytest.mark.parametrize("lib", [sqlite3, stdlib_sqlite3], ids=["compat", "stdlib"])
    def test_a_held_write_lock_is_waited_out(self, tmp_path: Path, lib) -> None:
        db = tmp_path / "held.db"
        holder = _rollback_file_held_for_write(db, lib)
        conn = lib.connect(db, isolation_level=None)
        try:
            # The premise: busy_timeout does not cover the switch.
            conn.execute("PRAGMA busy_timeout=5000")
            with pytest.raises(lib.OperationalError, match="locked"):
                conn.execute("PRAGMA journal_mode=WAL")

            def release(n: int) -> None:
                if n == 2:
                    holder.execute("COMMIT")

            fake = _FakeTime(on_sleep=release)
            mode = sqlite_wal.enable_wal(conn, timeout_secs=5.0, clock=fake.clock, sleep=fake.sleep)
        finally:
            conn.close()
            holder.close()
        assert mode == "wal"
        assert len(fake.sleeps) == 2
        assert _journal_mode(db) == "wal"

    def test_a_lock_that_outlasts_the_deadline_is_raised(self, tmp_path: Path) -> None:
        db = tmp_path / "stuck.db"
        holder = _rollback_file_held_for_write(db)
        conn = sqlite3.connect(db, isolation_level=None)
        fake = _FakeTime()
        try:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                sqlite_wal.enable_wal(conn, timeout_secs=1.0, clock=fake.clock, sleep=fake.sleep)
        finally:
            conn.close()
            holder.close()
        assert fake.sleeps, "the switch was not retried"
        assert sum(fake.sleeps) == pytest.approx(1.0)
        assert max(fake.sleeps) <= sqlite_wal._MAX_WAIT_SECS

    def test_a_file_already_in_wal_is_not_switched_again(self, tmp_path: Path) -> None:
        db = tmp_path / "wal.db"
        setup = sqlite3.connect(db, isolation_level=None)
        setup.execute("PRAGMA journal_mode=WAL")
        setup.execute("CREATE TABLE t (x)")
        setup.close()
        conn = sqlite3.connect(db, isolation_level=None)
        statements: list[str] = []
        conn.set_trace_callback(statements.append)
        fake = _FakeTime()
        try:
            mode = sqlite_wal.enable_wal(conn, timeout_secs=5.0, clock=fake.clock, sleep=fake.sleep)
        finally:
            conn.close()
        assert mode == "wal"
        assert statements == ["PRAGMA journal_mode", "PRAGMA database_list"]
        assert fake.sleeps == []

    def test_an_error_that_is_not_a_lock_is_raised_at_once(self) -> None:
        class _Conn:
            calls = 0

            def execute(self, sql: str):
                self.calls += 1
                if sql == "PRAGMA journal_mode":
                    return sqlite3.connect(":memory:").execute("SELECT 'delete'")
                raise sqlite3.OperationalError("disk I/O error")

        conn = _Conn()
        fake = _FakeTime()
        with pytest.raises(sqlite3.OperationalError, match="disk I/O"):
            sqlite_wal.enable_wal(conn, timeout_secs=5.0, clock=fake.clock, sleep=fake.sleep)
        # The mode read, the file lookup (which fails and keeps the default), the switch.
        assert conn.calls == 3
        assert fake.sleeps == []


#: The real check, kept before the fixture below replaces it for every test.
_REAL_NETWORK_VERDICT = sqlite_wal._network_verdict


@pytest.fixture(autouse=True)
def _local_disk(_floor_monkeypatch):
    """Every file here is on a local disk unless a test says otherwise."""
    _floor_monkeypatch.setattr(sqlite_wal, "_network_verdict", lambda path: False)


@pytest.fixture
def mount_type(monkeypatch: pytest.MonkeyPatch):
    """Answer the network filesystem check with the verdict a test sets (remote first)."""
    answer: dict[str, bool | None] = {"verdict": True}
    monkeypatch.setattr(sqlite_wal, "_network_verdict", lambda path: answer["verdict"])
    return answer


def _enable(conn, fake: _FakeTime | None = None, timeout_secs: float = 1.0) -> str:
    """``enable_wal`` with a one-second window, on *fake*'s clock when one is given."""
    if fake is None:
        return sqlite_wal.enable_wal(conn, timeout_secs=timeout_secs)
    return sqlite_wal.enable_wal(
        conn, timeout_secs=timeout_secs, clock=fake.clock, sleep=fake.sleep
    )


class TestNetworkFilesystem:
    @pytest.mark.parametrize("verdict", [True, False, None])
    def test_the_check_is_the_task_stores_detector(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, verdict
    ) -> None:
        from kiro_crew.taskq import store as store_mod

        monkeypatch.setattr(store_mod, "detect_network_filesystem", lambda path: verdict)
        assert _REAL_NETWORK_VERDICT(tmp_path) is verdict

    def test_a_new_file_keeps_its_rollback_journal(self, tmp_path: Path, mount_type) -> None:
        db = tmp_path / "new.db"
        conn = sqlite3.connect(db, isolation_level=None)
        try:
            mode = _enable(conn)
            conn.execute("CREATE TABLE t (x)")
        finally:
            conn.close()
        assert mode == "delete"
        assert _journal_mode(db) == "delete"
        assert not Path(f"{db}-shm").exists()

    def test_a_file_in_wal_is_moved_back_to_the_rollback_journal(
        self, tmp_path: Path, mount_type, caplog: pytest.LogCaptureFixture
    ) -> None:
        db, setup = _wal_db(tmp_path)
        setup.close()
        conn = sqlite3.connect(db, isolation_level=None)
        try:
            with caplog.at_level("WARNING", logger=sqlite_wal.__name__):
                mode = _enable(conn)
            rows = conn.execute("SELECT x FROM t").fetchall()
        finally:
            conn.close()
        assert mode == "delete"
        assert rows == [(1,)]
        assert _journal_mode(db) == "delete"
        assert "network filesystem" in caplog.text

    def test_a_wal_file_another_connection_holds_is_not_served_through_wal(
        self, tmp_path: Path, mount_type
    ) -> None:
        db, setup = _wal_db(tmp_path)
        setup.close()
        holder = sqlite3.connect(db, isolation_level=None, timeout=0)
        holder.execute("SELECT count(*) FROM t").fetchone()
        conn = sqlite3.connect(db, isolation_level=None, timeout=0)
        fake = _FakeTime()
        try:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                _enable(conn, fake)
        finally:
            conn.close()
            holder.close()
        assert sum(fake.sleeps) == pytest.approx(1.0)

    def test_a_held_wal_file_moves_once_its_holder_closes(self, tmp_path: Path, mount_type) -> None:
        db, setup = _wal_db(tmp_path)
        setup.close()
        holder = sqlite3.connect(db, isolation_level=None, timeout=0)
        holder.execute("SELECT count(*) FROM t").fetchone()
        fake = _FakeTime(on_sleep=lambda n: holder.close() if n == 1 else None)
        conn = sqlite3.connect(db, isolation_level=None, timeout=0)
        try:
            mode = _enable(conn, fake)
        finally:
            conn.close()
            holder.close()
        assert mode == "delete"
        assert _journal_mode(db) == "delete"

    def test_a_mount_the_detector_cannot_classify_keeps_wal(
        self, tmp_path: Path, mount_type
    ) -> None:
        mount_type["verdict"] = None
        db = tmp_path / "unknown.db"
        conn = sqlite3.connect(db, isolation_level=None)
        try:
            mode = _enable(conn)
        finally:
            conn.close()
        assert mode == "wal"


class TestMemoryStoreOpen:
    @pytest.mark.parametrize("network", [True, False])
    def test_only_a_network_store_keeps_a_larger_page_cache(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, network: bool
    ) -> None:
        monkeypatch.setattr(sqlite_wal, "_network_verdict", lambda path: network)
        store = VectorMemoryStore(db_path=tmp_path / "memory.db")
        store.init()
        try:
            with store._db_lock:
                pages = store.db.execute("PRAGMA cache_size").fetchone()[0]
        finally:
            store.close()
        assert (pages == -256 * 1024) is network

    def test_concurrent_first_opens_of_a_fresh_file_all_succeed(self, tmp_path: Path) -> None:
        openers, rounds = 4, 20
        for n in range(rounds):
            db = tmp_path / f"round-{n}" / "memory.db"
            db.parent.mkdir()
            stores = [VectorMemoryStore(db_path=db) for _ in range(openers)]
            start = threading.Barrier(openers)

            def open_store(store: VectorMemoryStore) -> None:
                start.wait(timeout=30)
                store.init()

            try:
                with ThreadPoolExecutor(max_workers=openers) as pool:
                    futures = [pool.submit(open_store, s) for s in stores]
                    failures = []
                    for f in futures:
                        try:
                            f.result(timeout=60)
                        except Exception as exc:
                            failures.append(exc)
            finally:
                for s in stores:
                    s.close()
            assert failures == [], f"round {n}: {failures!r}"
            assert _journal_mode(db) == "wal"

    def test_an_open_waits_out_a_held_write_lock_then_switches(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db = tmp_path / "memory.db"
        holder = _rollback_file_held_for_write(db)
        fake = _FakeTime(on_sleep=lambda n: holder.execute("COMMIT") if n == 1 else None)
        monkeypatch.setattr(
            sqlite_wal,
            "enable_wal",
            functools.partial(sqlite_wal.enable_wal, clock=fake.clock, sleep=fake.sleep),
        )
        store = VectorMemoryStore(db_path=db)
        try:
            store.init()
            mode = store.db.execute("PRAGMA journal_mode").fetchone()[0]
        finally:
            store.close()
            holder.close()
        assert fake.sleeps, "the open did not wait for the lock"
        assert str(mode).lower() == "wal"

    def test_a_store_on_a_network_filesystem_opens_without_wal(
        self, tmp_path: Path, mount_type
    ) -> None:
        db = tmp_path / "memory.db"
        store = VectorMemoryStore(db_path=db)
        try:
            store.init()
            mode = store.db.execute("PRAGMA journal_mode").fetchone()[0]
        finally:
            store.close()
        assert str(mode).lower() == "delete"
        assert not Path(f"{db}-shm").exists()

    @pytest.mark.parametrize("verdict", [True, False, None])
    def test_an_existing_member_store_in_wal_reopens_in_wal_on_every_answer(
        self, tmp_path: Path, mount_type, verdict
    ) -> None:
        db = _member_db(tmp_path, made_on_network=False)
        assert _journal_mode(db) == "wal"
        mount_type["verdict"] = verdict
        store = open_member_database(db, member_id="alice", store_id="member-alice")
        try:
            mode = store.db.execute("PRAGMA journal_mode").fetchone()[0]
            assert (
                store.set_semantic("project.note", "kept", 1, "user_explicit", defer_embedding=True)
                is None
            )
            found = store.get_semantic("project.note")
        finally:
            store.close()
        assert str(mode).lower() == "wal"
        assert found is not None and found["key"] == "project.note"
        assert _journal_mode(db) == "wal"

    def test_a_held_member_store_on_a_network_mount_opens_in_wal(
        self, tmp_path: Path, mount_type
    ) -> None:
        db = _member_db(tmp_path, made_on_network=False)
        holder = sqlite3.connect(db, isolation_level=None, timeout=0)
        holder.execute("SELECT count(*) FROM member_database").fetchone()
        mount_type["verdict"] = True
        try:
            store = open_member_database(db, member_id="alice", store_id="member-alice")
            try:
                mode = store.db.execute("PRAGMA journal_mode").fetchone()[0]
            finally:
                store.close()
        finally:
            holder.close()
        assert str(mode).lower() == "wal"
        assert _journal_mode(db) == "wal"

    @pytest.mark.parametrize("verdict", [True, False, None])
    def test_a_member_store_in_the_rollback_journal_is_not_moved_into_wal(
        self, tmp_path: Path, mount_type, verdict
    ) -> None:
        db = _member_db(tmp_path, made_on_network=True)
        assert _journal_mode(db) == "delete"
        mount_type["verdict"] = verdict
        store = open_member_database(db, member_id="alice", store_id="member-alice")
        store.close()
        assert _journal_mode(db) == "delete"


def _member_db(tmp_path: Path, *, made_on_network: bool) -> Path:
    """A member store provisioned while the mount check answers *made_on_network*."""
    db = tmp_path / "member-alice" / "memory.db"
    db.parent.mkdir()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sqlite_wal, "_network_verdict", lambda path: made_on_network)
        create_member_database(db, member_id="alice", store_id="member-alice")
    return db


def _wal_db(tmp_path: Path) -> tuple[Path, stdlib_sqlite3.Connection]:
    db = tmp_path / "w.db"
    conn = stdlib_sqlite3.connect(db, isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE t(x)")
    conn.execute("INSERT INTO t VALUES (1)")
    return db, conn


@pytest.mark.skipif(
    not hasattr(stdlib_sqlite3.Connection, "setconfig"), reason="Python before 3.12"
)
def test_a_kept_connection_closes_without_deleting_its_wal(tmp_path: Path) -> None:
    db, conn = _wal_db(tmp_path)
    assert sqlite_wal.keep_wal_on_close(conn) is True
    conn.close()
    assert Path(f"{db}-wal").exists()


def test_keep_wal_on_close_reports_a_connection_that_refuses_the_option(
    tmp_path: Path,
) -> None:
    _db, conn = _wal_db(tmp_path)
    conn.close()  # setconfig on a closed connection raises ProgrammingError
    assert sqlite_wal.keep_wal_on_close(conn) is False


def test_truncate_wal_before_close_empties_the_wal_in_place(tmp_path: Path) -> None:
    db, conn = _wal_db(tmp_path)
    wal = Path(f"{db}-wal")
    assert wal.stat().st_size > 0
    sqlite_wal.truncate_wal_before_close(conn)
    assert wal.exists() and wal.stat().st_size == 0
    conn.close()


def test_truncate_wal_before_close_never_raises(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _db, conn = _wal_db(tmp_path)
    conn.close()
    with caplog.at_level("DEBUG", logger="kiro_crew.sqlite_wal"):
        sqlite_wal.truncate_wal_before_close(conn)  # a closed connection is logged, not raised
    logged = [r.getMessage() for r in caplog.records if r.name == "kiro_crew.sqlite_wal"]
    assert logged == ["WAL checkpoint before close did not run"]


def test_wal_truncated_empties_the_wal_and_says_so(tmp_path: Path) -> None:
    db, conn = _wal_db(tmp_path)
    assert sqlite_wal.wal_truncated(conn) is True
    assert Path(f"{db}-wal").stat().st_size == 0
    conn.close()


def test_a_busy_checkpoint_is_not_reported_as_truncated() -> None:
    calls: list[str] = []
    pauses: list[float] = []

    class _BusyConn:
        def execute(self, sql: str) -> "_BusyConn":
            calls.append(sql)
            return self

        def fetchone(self) -> tuple[int, int, int]:
            return (1, 5, 3)

    assert sqlite_wal.wal_truncated(_BusyConn(), sleep=pauses.append) is False
    assert len(calls) == sqlite_wal.WAL_TRUNCATE_ATTEMPTS
    assert len(pauses) == sqlite_wal.WAL_TRUNCATE_ATTEMPTS - 1


def test_a_pysqlite3_process_does_not_load_the_stdlib_driver(tmp_path: Path) -> None:
    """Importing ``sqlite_wal`` and ``sqlite_quarantine`` maps no second SQLite library."""
    try:
        import pysqlite3
    except ImportError:
        pytest.skip("pysqlite3 is not importable")
    if not hasattr(pysqlite3, "connect"):
        pytest.skip("pysqlite3 has no connect")

    probe = (
        "import sys\n"
        "from kiro_crew._sqlite_compat import sqlite3\n"
        "import kiro_crew.sqlite_quarantine, kiro_crew.sqlite_wal\n"
        "print(sqlite3.__name__, 'sqlite3' in sys.modules)\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-4000:]
    driver, stdlib_loaded = done.stdout.split()
    assert driver == "pysqlite3"
    assert stdlib_loaded == "False"


def test_errors_of_a_loaded_stdlib_driver_are_still_caught() -> None:
    """With the stdlib driver imported (this module does), its errors count too."""
    assert stdlib_sqlite3.OperationalError in sqlite_wal._errors("OperationalError")
    assert sqlite3.OperationalError in sqlite_wal._errors("OperationalError")
    from kiro_crew.sqlite_quarantine import is_damaged_database_error

    assert is_damaged_database_error(
        stdlib_sqlite3.DatabaseError("database disk image is malformed")
    )
    assert is_damaged_database_error(sqlite3.DatabaseError("database disk image is malformed"))
