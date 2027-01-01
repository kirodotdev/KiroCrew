"""Opening and closing a ``VectorMemoryStore``'s SQLite connections.

``init`` takes namespace admission and the named-store use lock, then ``_init_database``
opens SQLite: a member file through its canonical identity, every other file through the
schema ladder of its lineage. It binds the lineage, applies the migrations and the shared
record metadata, and restricts every memory-bearing file to its owner. ``close`` drops the
connection, every pooled read-only connection and every population derived from
them. ``StoreDbLock`` (the writer lock) and ``ReaderPool`` (the read-only
connections the fetch helpers use in WAL mode) live here too. The V1 schema (``_SCHEMA_V1``,
``_migrate_v2``, ``_MEMORY_META_TABLE``, ``_MIGRATIONS``) lives here with the code that
applies it, and :mod:`kiro_crew.vector_memory` re-exports it.

This module opens the connection, which ``vector_memory_runtime`` modules never do, so it
lives beside the facade. The functions are bound on ``VectorMemoryStore`` as the class
attributes of the same name and take the store as ``self``. Store fields written: ``_db``,
``_memory_version``, ``_store_use_lock_fd``, ``_space_generation``, ``_faiss_index``,
``_faiss_data_version``, ``_episodic_scoring(_refused)`` and
``_semantic_scoring(_refused)``, and the lineage fields through ``_bind_lineage``. Read:
``_db_path``, ``_faiss_path``, ``_faiss_id_map``, ``_memory_store_name``,
``_member_identity``, ``_db_lock`` and ``_readers``.
"""

from __future__ import annotations

import functools
import logging
import sys
import threading
from asyncio import events as asyncio_events
from pathlib import Path
from time import monotonic as _monotonic
from typing import TYPE_CHECKING

from kiro_crew import memory_reconcile_child
from kiro_crew import memory_record_metadata as record_meta
from kiro_crew import memory_schema, memory_stores, platform_compat, sqlite_wal
from kiro_crew.boot_timing import timed_step
from kiro_crew.memory_index import changelog as index_changelog
from kiro_crew.memory_index.store_index import index_log_unwanted
from kiro_crew.owner_only_files import prepare_owner_only_sqlite
from kiro_crew.sqlite_uri import read_only_uri, read_write_uri

if TYPE_CHECKING:
    from types import FrameType
    from typing import Callable

    from kiro_crew._sqlite_compat import sqlite3
    from kiro_crew.vector_memory import VectorMemoryStore

# The store's own logger: callers and tests filter on it by name.
logger = logging.getLogger("kiro_crew.vector_memory")

#: How long a statement of an open waits for another connection's lock.
_BUSY_TIMEOUT_MS = 5000

#: Idle read-only connections a store keeps open for reuse. More can be open while
#: more threads read at once; a returned one past this many is closed.
_MAX_IDLE_READERS = 4

#: How long ``close()`` waits for in-flight reads to return their connections after
#: interrupting them.
_READER_DRAIN_SECS = 5.0

#: Tests set this to make taking the writer lock on a thread with a running event
#: loop raise instead of logging once per call site.
LOOP_THREAD_LOCK_RAISES = False

_loop_lock_sites: set[str] = set()
_loop_lock_sites_guard = threading.Lock()
_MAX_LOOP_LOCK_SITES = 64
# The store's own wrappers: the site worth naming is their caller.
_LOCK_HELPER_FRAMES = frozenset({"_fetch_all_locked", "_fetch_one_locked"})


#: PROBE (throwaway A/B, never merged): per-thread step timers and lock wait/hold.
_PROBE = threading.local()


def probe_reset() -> None:
    from time import perf_counter

    _PROBE.steps = {}
    _PROBE.wait = 0.0
    _PROBE.hold = 0.0
    _PROBE.start = perf_counter()


class probe_step:
    """PROBE: add this block's time, lock wait and lock hold to the step *name*."""

    __slots__ = ("_name", "_t", "_w", "_h")

    def __init__(self, name: str) -> None:
        self._name = name

    def __enter__(self) -> None:
        from time import perf_counter

        self._t = perf_counter()
        self._w = getattr(_PROBE, "wait", 0.0)
        self._h = getattr(_PROBE, "hold", 0.0)

    def __exit__(self, *exc: object) -> None:
        from time import perf_counter

        steps = getattr(_PROBE, "steps", None)
        if steps is None:
            return
        row = steps.setdefault(self._name, [0.0, 0.0, 0.0, 0])
        row[0] += perf_counter() - self._t
        row[1] += getattr(_PROBE, "wait", 0.0) - self._w
        row[2] += getattr(_PROBE, "hold", 0.0) - self._h
        row[3] += 1


def probe_report(label: str) -> None:
    import os
    from time import perf_counter

    steps = getattr(_PROBE, "steps", None)
    if steps is None:
        return
    total = perf_counter() - getattr(_PROBE, "start", perf_counter())
    parts = " ".join(
        f"{name}={row[0] * 1000:.0f}/{row[1] * 1000:.0f}/{row[2] * 1000:.0f}x{row[3]}"
        for name, row in steps.items()
    )
    logger.warning(
        "PROBE recall %s pid=%d thread=%s total=%.0f lockwait=%.0f lockhold=%.0f steps %s",
        label,
        os.getpid(),
        threading.current_thread().name,
        total * 1000,
        getattr(_PROBE, "wait", 0.0) * 1000,
        getattr(_PROBE, "hold", 0.0) * 1000,
        parts,
    )
    _PROBE.steps = None


class LoopThreadLockError(RuntimeError):
    """The store's writer lock was taken on a thread running an event loop."""


def _note_loop_thread_acquire() -> None:
    """Log (or, under test, raise) when the writer lock is taken on a loop thread.

    A blocked acquisition there stalls every coroutine on that loop for as long as
    the current holder keeps the lock. The check is one C call when no loop runs.
    """
    if asyncio_events._get_running_loop() is None:
        return
    frame: FrameType | None = sys._getframe(2)
    while frame is not None and (
        frame.f_code.co_filename == __file__ or frame.f_code.co_name in _LOCK_HELPER_FRAMES
    ):
        frame = frame.f_back
    site = f"{frame.f_code.co_filename}:{frame.f_lineno}" if frame is not None else "?"
    if LOOP_THREAD_LOCK_RAISES:
        raise LoopThreadLockError(f"memory store lock taken on an event loop thread at {site}")
    with _loop_lock_sites_guard:
        if site in _loop_lock_sites or len(_loop_lock_sites) >= _MAX_LOOP_LOCK_SITES:
            return
        _loop_lock_sites.add(site)
    logger.warning("Memory store lock taken on an event loop thread at %s", site)


class StoreDbLock:
    """The store's writer lock: reentrant, and it knows whether this thread holds it.

    Every write and every statement on the shared connection still runs under it.
    ``held_by_current_thread`` lets the read helpers keep a read that runs inside a
    locked section on the shared connection, where it sees that section's own
    uncommitted writes.
    """

    __slots__ = ("_lock", "_local")

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._local = threading.local()

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        if blocking:
            _note_loop_thread_acquire()
        from time import perf_counter

        acquired = self._lock.acquire(False)
        if not acquired and blocking:
            # Only a real wait is recorded, so a timed-out recall can name the lock.
            from kiro_crew.embeddings import work_phase

            waited = perf_counter()
            with work_phase("store_lock"):
                acquired = self._lock.acquire(True, timeout)
            _PROBE.wait = getattr(_PROBE, "wait", 0.0) + perf_counter() - waited
        if acquired:
            depth = getattr(self._local, "depth", 0)
            if depth == 0:
                self._local.held_at = perf_counter()
            self._local.depth = depth + 1
        return acquired

    def release(self) -> None:
        from time import perf_counter

        if self._local.depth == 1:
            _PROBE.hold = (
                getattr(_PROBE, "hold", 0.0) + perf_counter() - getattr(self._local, "held_at", 0.0)
            )
        self._lock.release()
        self._local.depth -= 1

    def held_by_current_thread(self) -> bool:
        return getattr(self._local, "depth", 0) > 0

    def __enter__(self) -> bool:
        return self.acquire()

    def __exit__(self, *exc: object) -> None:
        self.release()


class ReaderPool:
    """Read-only connections to one WAL database, handed to one thread at a time.

    SQLite in WAL mode lets any number of readers run beside one writer, each on
    its own connection, so a read here never waits for another read or for the
    writer lock. A connection is used by one thread at a time (sqlite3 caches
    prepared statements per connection) and returned after the rows are
    materialized, so it never holds a read snapshot between calls.
    """

    def __init__(self) -> None:
        self._mutex = threading.Lock()
        self._returned = threading.Condition(self._mutex)
        self._uri: str | None = None
        self._generation = 0
        self._idle: list[sqlite3.Connection] = []
        self._busy: dict[sqlite3.Connection, int] = {}
        self._open_failed_logged = False

    @property
    def enabled(self) -> bool:
        return self._uri is not None

    def enable(self, db_path: Path) -> None:
        with self._mutex:
            self._generation += 1
            self._uri = read_only_uri(db_path.resolve())

    def disable(self) -> None:
        """Stop handing out connections, interrupt in-flight reads, close them all."""
        with self._mutex:
            self._uri = None
            self._generation += 1
            idle, self._idle = self._idle, []
            for conn in self._busy:
                conn.interrupt()
            deadline = _monotonic() + _READER_DRAIN_SECS
            while self._busy:
                remaining = deadline - _monotonic()
                if remaining <= 0:
                    break
                self._returned.wait(remaining)
            left = len(self._busy)
        for conn in idle:
            conn.close()
        if left:
            logger.warning("%d memory reads still running after close", left)

    def checkout(self) -> sqlite3.Connection | None:
        """A connection for this thread's read, or None to use the shared one."""
        with self._mutex:
            uri, generation = self._uri, self._generation
            if uri is None:
                return None
            if self._idle:
                conn = self._idle.pop()
                self._busy[conn] = generation
                return conn
        try:
            conn = _open_reader(uri)
        except Exception:
            if not self._open_failed_logged:
                self._open_failed_logged = True
                logger.warning("Memory read connection failed to open", exc_info=True)
            return None
        with self._mutex:
            if self._generation == generation:
                self._busy[conn] = generation
                return conn
        conn.close()
        return None

    def checkin(self, conn: sqlite3.Connection, *, broken: bool = False) -> None:
        with self._mutex:
            generation = self._busy.pop(conn, None)
            keep = (
                not broken
                and generation == self._generation
                and self._uri is not None
                and len(self._idle) < _MAX_IDLE_READERS
            )
            if keep:
                self._idle.append(conn)
            self._returned.notify_all()
        if not keep:
            conn.close()

    def open_count(self) -> int:
        with self._mutex:
            return len(self._idle) + len(self._busy)


def _open_reader(uri: str) -> sqlite3.Connection:
    from kiro_crew import vector_memory as vm  # circular import: the facade imports this module

    conn = vm.sqlite3.connect(
        uri,
        uri=True,
        check_same_thread=False,
        isolation_level=None,
        timeout=_BUSY_TIMEOUT_MS / 1000,
    )
    try:
        conn.row_factory = vm.sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout={_BUSY_TIMEOUT_MS}")
        conn.execute("PRAGMA query_only=1")
    except BaseException:
        conn.close()
        raise
    return conn


_SCHEMA_V1 = f"""
CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS semantic_memory (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    confidence REAL DEFAULT 0.5,
    source TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    is_deleted INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_semantic_deleted ON semantic_memory(is_deleted);

CREATE TABLE IF NOT EXISTS episodic_memories (
    id TEXT PRIMARY KEY,
    conversation_id TEXT,
    text TEXT NOT NULL,
    embedding BLOB,
    tags TEXT DEFAULT '[]',
    importance REAL DEFAULT 0.5,
    created_at TEXT NOT NULL,
    last_accessed_at TEXT,
    is_deleted INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_episodic_deleted ON episodic_memories(is_deleted);
CREATE INDEX IF NOT EXISTS idx_episodic_created ON episodic_memories(created_at);
CREATE INDEX IF NOT EXISTS idx_episodic_conversation ON episodic_memories(conversation_id);
{memory_schema.MEMORY_EVENTS_SQL}"""


def _migrate_v2(db: sqlite3.Connection) -> None:
    """Add embedding BLOB column (idempotent; SQLite lacks IF NOT EXISTS for ADD COLUMN)."""

    from kiro_crew import vector_memory as vm  # circular import: the facade imports this module

    sqlite3 = vm.sqlite3

    try:
        db.execute("ALTER TABLE semantic_memory ADD COLUMN embedding BLOB")
    except sqlite3.OperationalError as exc:
        if "duplicate column" not in str(exc).lower():
            raise


# Named separately because it is v1's THIRD migration, applied to files that
# already carry v1's first two. The DDL itself is lineage-agnostic and lives with
# ``memory_events`` in ``memory_schema``.
_MEMORY_META_TABLE = memory_schema.MEMORY_META_SQL


# Every step runs inside the one setup transaction ``_init_database`` opens, so a
# step must not commit: no ``db.commit()`` and no ``executescript`` (which commits
# first). A step that does fails the open at the closing COMMIT.
_MIGRATIONS: list[tuple[int, str, "Callable[[sqlite3.Connection], None] | None"]] = [
    (1, _SCHEMA_V1, None),
    (2, "", _migrate_v2),
    (3, _MEMORY_META_TABLE, None),
]


def _secret_bearing_files(self: VectorMemoryStore) -> tuple[Path, ...]:
    """Every file beside the DB that carries the user's memories.

    All of them, not just the DB, because on Windows the owner-only DIRECTORY is
    not sufficient for a file that already exists: **Bypass Traverse Checking** is
    granted to Everyone by default, so a permissive DACL on the file itself stays
    reachable even inside a tightened directory. The directory governs what SQLite
    and FAISS create from now on; this list is what repairs an existing install.

    - ``-wal`` / ``-shm``: a COMMITTED row lives in the ``-wal`` until a
      checkpoint moves it. Same suffix set ``memory.py`` uses to drop a corrupt
      index.
    - ``memory.faiss`` / ``memory.ids.json``: the embedding index and its
      id map, written with no lockdown of their own.

    Not exhaustive for the data home as a whole -- ``memory.py``'s FTS index
    (``memory_index.db``) and its sidecars carry the same secrets; ``memory.py``
    restricts those itself in ``MemoryStore._restrict_index_files``.
    """
    return (
        Path(f"{self._db_path}-wal"),
        Path(f"{self._db_path}-shm"),
        self._faiss_path,
        self._faiss_path.with_suffix(".ids.json"),
    )


def _restrict_memory_files(self: VectorMemoryStore) -> None:
    """Make every memory-bearing file that exists owner-only.

    Called TWICE by :meth:`init` -- once before the connect and once after -- and
    the ordering is the point of the first call. The owner-only directory does not
    cover a file that already EXISTS on Windows, because Bypass Traverse Checking
    is granted to Everyone by default, so a permissive DACL on the file itself
    stays reachable inside a tightened directory. Restricting before
    ``sqlite3.connect`` means the migrations do not run against a file another
    local user can still write; restricting again after covers whatever SQLite
    just created.

    Missing files are skipped BY AN EXISTENCE CHECK, not by catching the failure:
    on Windows ``restrict_to_owner`` raises plain ``OSError`` for a missing path
    (the in-process DACL write's failure is translated to ``OSError``) rather
    than ``FileNotFoundError``, which only ever comes from the POSIX
    ``os.chmod``. Catching alone would log a false "may be readable by other
    users" warning for each missing file, twice per init. The race between
    the check and the call is benign: a file that appears in between is created by
    SQLite or FAISS inside the already-tightened directory, so it inherits
    owner-only access on both platforms and the next init covers it regardless.

    Any other failure warns rather than raising -- memory being unavailable is a
    supported degraded state, and ``restrict_to_owner`` documents this
    warn-and-continue handler as its caller contract.
    """
    for path in (self._db_path, *self._secret_bearing_files()):
        if not path.exists():
            continue  # SQLite and FAISS create theirs on demand
        try:
            platform_compat.restrict_to_owner(path)
        except OSError:
            logger.warning(
                "SECURITY: Cannot restrict %s to owner; it may be readable by other users",
                path,
                exc_info=True,
            )


@memory_stores.named_store_operation
def init(self: VectorMemoryStore) -> None:
    """Open under namespace admission, then hold the named generation until close."""
    from kiro_crew.memory_startup import require_memory_ready

    require_memory_ready(self._memory_store_name)
    if self._memory_store_name and self._store_use_lock_fd is None:
        from kiro_crew import member_memory_backup

        # Named V1 and V2 stores are both replaced as whole directories.
        # Take admission before opening SQLite so restore cannot replace a live handle.
        self._store_use_lock_fd = member_memory_backup.acquire_store_use_lock(self._db_path)
    # A repeated init() replaces the handle. Close the one it replaces, or the
    # orphan keeps its descriptors until the cyclic collector runs: on CPython
    # 3.11+ an unclosed sqlite3.Connection is a reference cycle (its statement
    # cache is an lru_cache wrapping the connection), so refcounting never
    # frees it.
    with self._db_lock:
        # Reads stay on the shared connection until the new one is migrated.
        self._readers.disable()
        if self._db is not None:
            db, self._db = self._db, None
            _close_shared(db, wal_kept_on_close=self._wal_kept_on_close)
            # The validity token is per-connection (data_version), so a
            # fresh connection's baseline can equal a retained snapshot's;
            # drop both resident scoring sets on the swap or a stale one
            # survives the reconnect. Matches close()'s clears.
            self._episodic_scoring = None
            self._episodic_scoring_refused = None
            self._semantic_scoring = None
            self._semantic_scoring_refused = None
            # The lesson candidate index is current by the same token. Imported
            # here: it loads the lesson runtime, which importing this module alone
            # leaves out.
            from kiro_crew.vector_memory_runtime import lesson_candidates

            lesson_candidates.drop(self)
            # The row counts' token is per-connection too (see close()).
            self._connection_generation += 1
            self._count_cache = {}
            self._count_cache_ignored = 0
            self._fact_rows_ignored = 0
    try:
        self._init_database()
        # Hand plain reads to the pool only once the file is open, migrated and in
        # WAL mode. A file in another journal mode (a filesystem without shared
        # memory, an old copy) keeps every read on the shared connection.
        with self._db_lock:
            row = self.db.execute("PRAGMA journal_mode").fetchone()
            main = self.db.execute("PRAGMA database_list").fetchone()
            in_wal = row is not None and str(row[0]).lower() == "wal"
            if not in_wal:
                # That one connection serves every read, so it keeps what it read.
                sqlite_wal.widen_page_cache_on_network(self.db)
        # SQLite names the -wal and -shm after the path it opened, which database_list gives.
        opened = str(main[2]) if in_wal and main is not None and main[2] else ""
        self._wal_files = (opened, sqlite_wal.wal_files_on_disk(opened)) if opened else None
        if in_wal:
            self._readers.enable(self._db_path)
    except BaseException:
        try:
            self.close()
        except Exception:
            logger.warning("Failed to close a partially initialized memory store", exc_info=True)
        raise


def _init_database(self: VectorMemoryStore) -> None:
    """Create DB, apply migrations, and set permissions under admission."""

    from kiro_crew import vector_memory as vm  # circular import: the facade imports this module

    _member_identity = vm._member_identity
    sqlite3 = vm.sqlite3

    from kiro_crew.memory_startup import require_memory_ready

    require_memory_ready(self._memory_store_name)
    expected = getattr(self, "_member_identity", None)
    if expected is not None:
        # mode=rw is intentional: admission never provisions a missing file.
        self._db = sqlite3.connect(
            read_write_uri(self._db_path.resolve()),
            uri=True,
            check_same_thread=False,
        )
        self._db.row_factory = sqlite3.Row
        if _member_identity(self._db) != expected:
            raise ValueError("Member memory database identity does not match admission")
        self._bind_lineage(memory_schema.LINEAGE_CREW)
        self._memory_version = 2
        self._db.execute("PRAGMA busy_timeout=5000")
        # Neither this reopen nor its close deletes the -wal, which a process that lost its
        # POSIX locks may still be writing through: no enable_wal here (on a network
        # filesystem it would move the file out of WAL), and keep_wal_on_close for the close.
        self._wal_kept_on_close = sqlite_wal.keep_wal_on_close(self._db)
        # A store provisioned before the search path index gets it once, here. Every
        # statement is correct without it, so a busy store keeps the next open's try.
        if not self._db.execute(
            "SELECT 1 FROM sqlite_schema WHERE name='memory_fts_path'"
        ).fetchone():
            try:
                self._db.execute(memory_schema.MEMBER_FTS_PATH_INDEX_SQL)
            except sqlite3.OperationalError as exc:
                logger.warning(
                    "member memory: could not add the search path index to %s; will retry: %s",
                    self._db_path,
                    exc,
                )
        # A store provisioned before records kept an incarnation token gets the table
        # here, before any write: every accepted write records a token in it. This path
        # never reconciles, so the triggers that start and keep a life are installed here.
        if not record_meta.life_trigger_is_current(self._db):
            try:
                with self._db:
                    self._db.execute("BEGIN IMMEDIATE")  # no writer lands between the DDL
                    self._db.execute(record_meta.INCARNATION_TABLE_SQL)
                    record_meta.install_life_trigger(self._db)
            except sqlite3.OperationalError as exc:
                logger.warning(
                    "member memory: could not add the incarnation table or its triggers "
                    "to %s; will retry: %s",
                    self._db_path,
                    exc,
                )
        # This path skips _schema_steps, so it strips a switched-off index's log here.
        if index_log_unwanted(self):
            index_changelog.strip_now(self.db)
        return
    # Private files must never enter the legacy schema/migration path.
    if self._db_path.exists():
        probe = sqlite3.connect(read_only_uri(self._db_path.resolve()), uri=True)
        try:
            if probe.execute("SELECT 1 FROM sqlite_schema WHERE name='member_database'").fetchone():
                raise ValueError("Private memory requires canonical member admission")
        finally:
            probe.close()
    if self._memory_store_name:
        from kiro_crew.config.loader import KiroCrewConfig

        declaration = KiroCrewConfig.load().memory_stores.get(self._memory_store_name)
        if declaration is not None and declaration.memory_version == 2:
            raise ValueError("Private memory requires explicit provisioning and member admission")
    # Owner-only lockdown, in two halves. This directory call covers everything
    # SQLite and FAISS create from here on -- inheritable on Windows, because
    # `make_owner_only_dir` routes through `restrict_dir_to_owner`. The per-file
    # pass below repairs what already EXISTS, which a tightened parent cannot do:
    # Windows grants *Bypass Traverse Checking* to Everyone by default, so a
    # pre-lockdown file stays reachable through it. Full reasoning -- the sidecar
    # file set, the every-init rationale, the Windows lockdown cost, the fail-soft
    # contract -- lives in docs/guides/windows-install.md, "The memory store".
    #
    # SCOPE: this covers the DB's own directory and nothing above it. With the
    # default `db_path` that directory happens to BE the data home
    # (`config_dir()`); with a named memory store it is that store's own
    # directory under `memory_stores/`. The whole-home guarantee does not rest
    # on which of those it is -- `config.paths.ensure_data_home` tightens the
    # home where the home is established, so a home whose crews all use named
    # stores is covered too.
    platform_compat.make_owner_only_dir(self._db_path.parent)
    # BEFORE the connect so the migrations do not run against a file another
    # local user can still write; repeated after it to cover what SQLite created.
    self._restrict_memory_files()
    # And a NEW database is created 0600 before SQLite opens it, so none of
    # its files exists readable even briefly (SQLite copies the database's
    # mode onto -wal/-shm).
    prepare_owner_only_sqlite(self._db_path)
    self._db = sqlite3.connect(str(self._db_path), check_same_thread=False, isolation_level=None)
    self._db.row_factory = sqlite3.Row
    self._db.execute(f"PRAGMA busy_timeout={_BUSY_TIMEOUT_MS}")
    # The switch into WAL is not covered by busy_timeout; see kiro_crew.sqlite_wal.
    sqlite_wal.enable_wal(self._db, timeout_secs=_BUSY_TIMEOUT_MS / 1000)
    # Another process (the gateway, while this is a CLI command) may be writing
    # through this -wal with locks it lost to a closed descriptor; this close must
    # not delete the file under it. See kiro_crew.sqlite_wal.keep_wal_on_close.
    self._wal_kept_on_close = sqlite_wal.keep_wal_on_close(self._db)
    # synchronous stays at the sqlite default (FULL). NORMAL would drop the
    # per-commit fsync, but under WAL that only survives a process crash --
    # an OS crash or power loss can still lose the unsynced WAL tail, and
    # here that tail is acknowledged semantic memories, lessons and episodic
    # rows. The write-volume problem it was meant to address is handled by
    # debouncing the last_accessed_at touch instead, which removes the
    # commits rather than weakening the ones that remain.

    # Schema setup reads first and writes only when something is pending. The
    # first pass runs with no transaction, so the schema step of an up-to-date
    # file takes no write lock.
    # Anything pending is built in ONE transaction: a new file pays one durable
    # commit, not one per DDL statement (outside a transaction every statement
    # is its own FULL-sync commit), and a failure part-way leaves the file
    # exactly as it was. The plan is derived again under BEGIN IMMEDIATE,
    # because another connection may have built the same steps in between.
    # ``journal_mode`` cannot change inside a transaction, so it stays above.
    # A step that commits ends the transaction early, and the COMMIT below then
    # raises "no transaction is active", so such a step fails the open loudly.
    migrated: list[int] = []
    try:
        with timed_step("vector_init.schema"):
            if self._schema_steps(migrated):
                self._db.execute("BEGIN IMMEDIATE")
                try:
                    self._db.execute(
                        "CREATE TABLE IF NOT EXISTS schema_version "
                        "(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
                    )
                    for step in self._schema_steps(migrated):
                        step()
                    self._db.execute("COMMIT")
                except BaseException:
                    self._db.rollback()
                    raise
    finally:
        self._db.isolation_level = ""  # Restore implicit transaction handling
    for ver in migrated:
        logger.info("Applied memory schema migration v%s", ver)

    # The metadata backfill keeps its own transaction: it reads every row, and
    # the write lock the schema transaction holds must not wait on that scan.
    # A full pass (no trusted marker) runs in a child process so the GIL cannot
    # starve it; the parent holds no transaction while the child works.
    child_done = False
    if not self._db.in_transaction and record_meta.full_pass_needed(self._db):
        with timed_step("vector_init.record_meta_reconcile"):
            child_done = memory_reconcile_child.run_full_pass_in_child(str(self._db_path))
    with self._db:
        if not child_done:
            with timed_step("vector_init.record_meta_reconcile"):
                record_meta.reconcile(self._db)
        if self.algorithm_version == "v1":
            with timed_step("vector_init.limit_v1_accepted_history"):
                record_meta.limit_v1_accepted_history(self._db)

    # Second pass, after the connect: covers what SQLite has just created. Runs
    # on EVERY init, not only when init created the files -- an existing DB is
    # exactly the one that may have lost its protection since (restored backup,
    # home migration, manual edit, or an install predating this lockdown).
    # ``restrict_to_owner`` rather than ``chmod_safe``, which is a documented
    # no-op on Windows. Cost, file set and fail-soft contract:
    # docs/guides/windows-install.md, "The memory store".
    #
    # CALLER CONTRACT: an async caller must offload this. ``init()`` is
    # blocking end to end — the sqlite connect, the schema migrations, and
    # this lockdown pass (in-process on Windows since the advapi32
    # conversion, but still filesystem work that can stall on a slow
    # volume) — so calling it directly on an event loop stalls every task.
    # All async callers offload: ``eval.runner``, ``slack.gateway`` and
    # ``cli_server._run_task`` via ``asyncio.to_thread``;
    # ``dashboard/handlers/memory_services.py``'s standalone fallback routes
    # through ``_get_vector_store_async``, which offloads the init-bearing
    # path.
    self._restrict_memory_files()

    # Load persisted FAISS index (or rebuild from SQLite embeddings)
    try:
        with timed_step("vector_init.load_faiss_index"):
            self.load_faiss_index()
    except Exception:
        logger.warning("FAISS index not loaded (faiss-cpu may not be installed yet)", exc_info=True)


def _schema_steps(self: VectorMemoryStore, migrated: list[int]) -> list[Callable[[], object]]:
    """Every schema write this file still needs, in order. Reads only.

    Empty for an up-to-date file. Also binds the lineage, which a file that
    needs nothing still has to know. *migrated* collects the version of each
    migration step as it runs, for the log line after COMMIT.
    """
    with self._db_lock:
        if self.db.execute(
            "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'schema_version'"
        ).fetchone():
            applied = {row[0] for row in self.db.execute("SELECT version FROM schema_version")}
        else:
            applied = set()
        # WHICH lineage, decided here and nowhere else. This is the single gate:
        # nine call sites construct a store, one of which (security.scan_memory)
        # sits outside the memory subsystem entirely and reaches the default store
        # as a bare VectorMemoryStore(), so a per-call-site check could not cover it.
        #
        # A file that already holds product tables answers itself, so no path is
        # consulted for it and the operator's running memory.db cannot take the
        # crew branch however the predicate below is later edited. Only a file
        # with no product tables asks where it lives.
        detected = memory_schema.detect_lineage(self.db)
        self._bind_lineage(detected or memory_schema.lineage_for_new_file(self._db_path))
        named_store = memory_stores.named_store_of_db(self._db_path)
        self._memory_version = 1
        migrations = (
            memory_schema.MIGRATIONS_CREW
            if self._lineage == memory_schema.LINEAGE_CREW
            else _MIGRATIONS
        )
        steps: list[Callable[[], object]] = [
            functools.partial(self._apply_migration, ver, sql, fn, migrated)
            for ver, sql, fn in migrations
            if ver not in applied
        ]
        # Additive revision metadata is shared by both lineages. It never changes
        # their physical rows or version series; old binaries remain readable.
        if not record_meta.schema_is_current(self.db):
            steps.append(functools.partial(record_meta.ensure_schema, self.db))
        # A store with no rows is marked in the same one commit that builds it, so a
        # later start has nothing to scan. The step only joins schema work that is
        # already pending: an up-to-date file must not take the write lock for it, so
        # any other store is marked by reconcile, which never waits for the lock.
        if steps and record_meta.marker_wanted_for_empty_store(self.db):
            steps.append(functools.partial(record_meta.install_marker_if_empty, self.db))
        # The index change log exists only while memory.index is on: with nothing
        # trimming it, an index that was turned off would let it grow forever.
        # Only a store built from the install's config decides: a store opened
        # with no config must not strip the log another process relies on.
        if index_log_unwanted(self):
            steps.append(functools.partial(index_changelog.strip, self.db))
        if self._lineage == memory_schema.LINEAGE_CREW:
            # Before its migrations run, a crew file has no memory_meta to read,
            # so the stamp step is planned and reads the stamps when it runs.
            if steps or self._crew_stamps_missing(named_store):
                steps.append(functools.partial(self._stamp_crew_lineage, named_store))
        return steps


def _apply_migration(
    self: VectorMemoryStore,
    ver: int,
    sql: str,
    fn: Callable[[sqlite3.Connection], None] | None,
    migrated: list[int],
) -> None:
    """Run one migration and record its version, inside the setup transaction."""
    from kiro_crew import vector_memory as vm  # circular import: the facade imports this module

    with self._db_lock:
        if sql:
            memory_schema.execute_script(self.db, sql)
        if fn:
            fn(self.db)
        self.db.execute(
            "INSERT OR IGNORE INTO schema_version (version, applied_at) VALUES (?, ?)",
            (ver, vm._now_iso()),
        )
    migrated.append(ver)


def _crew_stamps_missing(self: VectorMemoryStore, named_store: str | None) -> bool:
    """Whether a crew file still lacks its lineage or store-name stamp."""
    if self._read_meta(memory_schema.LINEAGE_META_KEY) != self._lineage:
        return True
    return bool(named_store) and self._read_meta(memory_schema.STORE_NAME_META_KEY) is None


def _stamp_crew_lineage(self: VectorMemoryStore, named_store: str | None) -> None:
    """Write whichever crew stamp is missing, inside the setup transaction."""
    if self._read_meta(memory_schema.LINEAGE_META_KEY) != self._lineage:
        self._write_meta_in_transaction(memory_schema.LINEAGE_META_KEY, self._lineage)
    if named_store and self._read_meta(memory_schema.STORE_NAME_META_KEY) is None:
        self._write_meta_in_transaction(memory_schema.STORE_NAME_META_KEY, named_store)


def close(self: VectorMemoryStore) -> None:
    with self._db_lock:
        try:
            # Before the shared connection and the store-use lock go: no read
            # connection may outlive the admission that opened the file.
            self._readers.disable()
            # The index saves its vectors and gives up its owner lock, so the
            # next handle on this store can own the index again.
            index = getattr(self, "_memory_index", None)
            if index is not None:
                self._memory_index = None
                try:
                    index.close()
                except Exception:
                    # The index is derived: it must never keep the store open.
                    logger.warning("memory index: close failed", exc_info=True)
            if self._db:
                db, self._db = self._db, None
                _close_shared(db, wal_kept_on_close=self._wal_kept_on_close)
            self._wal_files = None
            self._space_generation += 1
            self._faiss_index = None
            self._faiss_id_map.clear()
            self._faiss_data_version = None
            self._episodic_scoring = None
            self._episodic_scoring_refused = None
            # Clear the semantic twin too: init() can swap the connection on
            # a live object in a long-lived process, and the validity token
            # is per-connection, so a fresh connection's baseline
            # data_version can equal a retained snapshot's — the snapshot
            # must not survive a connection swap.
            self._semantic_scoring = None
            self._semantic_scoring_refused = None
            # And for the lesson candidate index, which a later init() would find.
            from kiro_crew.vector_memory_runtime import lesson_candidates

            lesson_candidates.drop(self)
            # Same reason for the row counts: a reopened (or restored) file starts
            # its change counters again, so an old token could match it.
            self._connection_generation += 1
            self._count_cache = {}
            self._count_cache_ignored = 0
            self._fact_rows_ignored = 0
        finally:
            self._release_store_use_lock()


def reopen_if_wal_unlinked(self: VectorMemoryStore) -> None:
    """Reopen the store when the ``-wal`` or ``-shm`` it holds is not the one on disk.

    Another opener's close can delete both while this process still holds them
    (``sqlite_wal.keep_wal_on_close`` says how). Commits then go to a file no new
    connection reads, and closing it loses them. A checkpoint through the held
    connection copies them into the database first. A file missing when the store
    opened means another connection here still maps the deleted one, so the next
    call tries again, as it does when the checkpoint cannot finish.
    """
    held = self._wal_files
    if not sqlite_wal.wal_files_replaced(held):
        return
    logger.error(
        "memory store %s: its -wal or -shm was deleted while open; reopening", self._db_path
    )
    from contextlib import nullcontext

    # The namespace lock before _db_lock, the order init() and every other caller take them.
    named = self._memory_store_name
    with memory_stores.memory_store_namespace_lock() if named else nullcontext():
        with self._db_lock:
            if self._wal_files != held:  # closed or reopened meanwhile
                return
            if not sqlite_wal.wal_truncated(self.db):
                logger.error("memory store %s: checkpoint busy; kept open for now", self._db_path)
                return
            self.init()


def _close_shared(db: sqlite3.Connection, *, wal_kept_on_close: bool) -> None:
    """Close the store's shared connection without deleting a ``-wal`` another process uses.

    A connection set up by ``sqlite_wal.keep_wal_on_close`` does not checkpoint on
    close. On a driver where that option could not be set, the close goes through
    ``sqlite_wal.close_keeping_wal``, which does not checkpoint either. Either way
    the ``-wal`` is emptied here first. That keeps a stopped store's ``-wal`` at
    zero bytes, so a later replace of the database file never meets a ``-wal``
    full of the old file's pages.
    """
    try:
        sqlite_wal.truncate_wal_before_close(db)
    finally:
        if wal_kept_on_close:
            db.close()
        else:
            sqlite_wal.close_keeping_wal(db)


def _release_store_use_lock(self: VectorMemoryStore) -> None:
    fd, self._store_use_lock_fd = self._store_use_lock_fd, None
    if fd is not None:
        from kiro_crew.member_memory_backup import release_store_use_lock

        release_store_use_lock(fd)
