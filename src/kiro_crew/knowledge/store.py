"""KnowledgeStore -- SQLite backed knowledge graph with lightweight in-memory graph."""

from __future__ import annotations

# Bound for tests that patch ``kiro_crew.knowledge.store.json.loads``.
import json  # noqa: F401
import logging
import threading
import time
import weakref
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import cast

from kiro_crew import sqlite_wal
from kiro_crew.on_loop_db import STORE_STRICT_ENV, OnLoopDBGuard
from kiro_crew.owner_only_files import prepare_owner_only_sqlite
from kiro_crew.sqlite_uri import read_only_uri, read_write_uri
from kiro_crew.sqlite_wal import enable_wal

from .._sqlite_compat import fts5_cjk_match_groups, fts5_segment_for_index, sqlite3  # noqa: F401
from ..sqlite_quarantine import (  # noqa: F401 - SidecarNotMovable is re-exported
    SidecarNotMovable,
    is_damaged_database_error,
    quarantine_sqlite_file,
)
from .store_connections import LibraryConnections, kept_copies
from .store_parts import bundle_ownership as _bundle_ownership
from .store_parts import bundle_transfer as _bundle_transfer
from .store_parts import content_stats as _content_stats
from .store_parts import entity_graph as _entity_graph
from .store_parts import fulltext_index as _fulltext_index
from .store_parts import item_ownership as _item_ownership
from .store_parts import item_rows as _item_rows
from .store_parts import maintenance_sweeps as _maintenance_sweeps
from .store_parts import schema_migrations as _schema_migrations
from .store_parts import source_rows as _source_rows
from .store_parts.bundle_ownership import _BUNDLE_STATE_CARRIED_COLS  # noqa: F401
from .store_parts.bundle_ownership import _BUNDLE_STATE_REQUIRED_COLS  # noqa: F401
from .store_parts.bundle_ownership import _BUNDLE_STATE_RESTORED_TABLES  # noqa: F401
from .store_parts.bundle_ownership import _MAX_SQL_PARAMS  # noqa: F401
from .store_parts.bundle_ownership import _bundle_state_restores  # noqa: F401
from .store_parts.bundle_ownership import _bundle_state_text  # noqa: F401
from .store_parts.bundle_ownership import _sql_param_chunks  # noqa: F401
from .store_parts.bundle_transfer import _MAX_ITEM_GROUP_MEMBERS  # noqa: F401
from .store_parts.bundle_transfer import _MAX_ITEM_ID_CHARS  # noqa: F401
from .store_parts.bundle_transfer import BUNDLE_STATE_KEY_COL  # noqa: F401
from .store_parts.bundle_transfer import NOT_IN_BUNDLE  # noqa: F401
from .store_parts.bundle_transfer import KnowledgeBundleError  # noqa: F401
from .store_parts.bundle_transfer import _bundle_item_group  # noqa: F401
from .store_parts.bundle_transfer import _validated_aliases  # noqa: F401
from .store_parts.bundle_transfer import _validated_embedding_sig  # noqa: F401
from .store_parts.bundle_transfer import _validated_json_column  # noqa: F401
from .store_parts.bundle_transfer import _validated_properties  # noqa: F401
from .store_parts.bundle_transfer import join_bot_sources  # noqa: F401
from .store_parts.bundle_transfer import split_bot_sources  # noqa: F401
from .store_parts.content_stats import ContentStats  # noqa: F401
from .store_parts.content_stats import SourceContentStats  # noqa: F401
from .store_parts.entity_graph import MAX_ENTITY_ALIAS_LEN  # noqa: F401
from .store_parts.entity_graph import MAX_ENTITY_ALIASES  # noqa: F401
from .store_parts.entity_graph import SimpleDiGraph  # noqa: F401
from .store_parts.entity_graph import _EdgeView  # noqa: F401
from .store_parts.entity_graph import _NodeView  # noqa: F401
from .store_parts.fulltext_index import FTS_INDEX_VERSION  # noqa: F401
from .store_parts.item_ownership import _DOC_STATE_KEY_COL  # noqa: F401
from .store_parts.item_ownership import _DOC_STATE_TABLES  # noqa: F401
from .store_parts.item_ownership import _OWNERSHIP_HASH_COL  # noqa: F401
from .store_parts.item_ownership import LiveSourceHoldsNoItems  # noqa: F401
from .store_parts.maintenance_sweeps import _RECLAIM_CHUNK  # noqa: F401
from .store_parts.schema_migrations import has_own_text_writers  # noqa: F401
from .store_parts.schema_migrations import mark_items_fts_rebuilt_from_rows  # noqa: F401
from .store_parts.schema_migrations import own_counter_triggers  # noqa: F401
from .store_parts.source_rows import _ACCOUNT_BOUND_SOURCE_TYPE  # noqa: F401
from .store_parts.source_rows import _ACCOUNT_BOUND_URI_PREFIX  # noqa: F401
from .store_parts.source_rows import _WALKING_SOURCE_TYPES  # noqa: F401
from .store_parts.source_rows import AUTO_ADDED_PROP  # noqa: F401
from .store_parts.source_rows import AUTO_REGISTRATION_RETIRED_PROP  # noqa: F401
from .store_parts.source_rows import MOUNT_POINT_PROP  # noqa: F401
from .store_parts.source_rows import PENDING_REASON_IMPORT_BUDGET  # noqa: F401
from .store_parts.source_rows import PENDING_REASON_PROP  # noqa: F401
from .store_parts.source_rows import _without_sync_status  # noqa: F401
from .store_parts.source_rows import is_auto_registered  # noqa: F401

#: The ``store_parts`` owners ``KnowledgeStore`` binds its methods from, lowest layer
#: first: each imports only the owners listed before it (``store_parts/__init__.py``).
_STORE_OWNERS: tuple[str, ...] = (
    "kiro_crew.knowledge.store_parts.entity_graph",
    "kiro_crew.knowledge.store_parts.fulltext_index",
    "kiro_crew.knowledge.store_parts.source_rows",
    "kiro_crew.knowledge.store_parts.item_ownership",
    "kiro_crew.knowledge.store_parts.item_rows",
    "kiro_crew.knowledge.store_parts.schema_migrations",
    "kiro_crew.knowledge.store_parts.maintenance_sweeps",
    "kiro_crew.knowledge.store_parts.content_stats",
    "kiro_crew.knowledge.store_parts.bundle_transfer",
    "kiro_crew.knowledge.store_parts.bundle_ownership",
)

#: Test-only switch for ``_close_all_for_tests()``, which closes handles other threads
#: may still use. ``test/conftest.py`` sets it; the app test trees under
#: ``src/kiro_crew/apps/builtins`` do not load that conftest. Nothing in production may
#: set it.
_ALLOW_CROSS_THREAD_CLOSE_FOR_TESTS = False


logger = logging.getLogger(__name__)

#: How long ``maintenance_window`` waits for in-flight ingestion to drain
#: before giving the sweep up for this launch.
MAINTENANCE_WAIT_SECS = 600.0


class IngestionGate:
    """Reader/writer gate between ingestion and store maintenance.

    Ingestion writes a source in several autocommit steps, and the orphan
    sweep would read those half-states (a source without items, an entity
    without a mention) as orphans. ``ingestion_in_flight()`` brackets one
    ingest or ``.knowledge`` bundle import (many may hold it);
    ``maintenance_window()`` waits until no holder remains, and new ingests
    wait at entry meanwhile, so a stream of ingests cannot starve the sweep.

    The wait is bounded: if ingestion never drains inside ``timeout`` the
    window yields ``False``, the caller skips its sweep and the next launch
    retries.
    """

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._ingesting = 0
        self._maintenance = False

    @contextmanager
    def ingestion_in_flight(self, *, admitted: bool = False) -> Iterator[None]:
        """Hold the gate for one ingest.

        *admitted* is for a hold handed from a current holder to a task it
        starts: it skips the wait for a pending maintenance window, which
        would deadlock (the window waits for the parent, the parent for this
        entry) until the window's timeout. It skips that wait only while some
        hold is still open: the window cannot have started its body then, so
        this hold is counted and the window waits for it too. Once every hold
        is gone the window may be running, and an admitted entrant waits like
        any other. An admitted hold still counts.
        """
        with self._cond:
            while self._maintenance and not (admitted and self._ingesting):
                self._cond.wait()
            self._ingesting += 1
        try:
            yield
        finally:
            with self._cond:
                self._ingesting -= 1
                if self._ingesting == 0:
                    self._cond.notify_all()

    @contextmanager
    def maintenance_window(self, timeout: float = MAINTENANCE_WAIT_SECS) -> Iterator[bool]:
        """Yield ``True`` with the store quiescent, ``False`` if it never drained."""
        deadline = time.monotonic() + timeout
        with self._cond:
            while self._maintenance:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not self._cond.wait(remaining):
                    break
            if self._maintenance:
                logger.warning(
                    "Knowledge maintenance skipped: another maintenance window " "held for %.0fs",
                    timeout,
                )
                yield False
                return
            self._maintenance = True
            while self._ingesting > 0:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not self._cond.wait(remaining):
                    break
            if self._ingesting > 0:
                self._maintenance = False
                self._cond.notify_all()
                logger.warning(
                    "Knowledge maintenance skipped: %d ingestion(s) still in flight " "after %.0fs",
                    self._ingesting,
                    timeout,
                )
                yield False
                return
        try:
            yield True
        finally:
            with self._cond:
                self._maintenance = False
                self._cond.notify_all()


# Every query funnels through the ``db`` property, so one check there covers
# callers a lexical ``async def`` scan cannot see.
#
# The dashboard's lazy knowledge_store property can construct the store on its
# caller's thread. Constructor migrations have a scoped allow_on_loop() there.
# Keep strict checks opt-in for this store, separate from history's shared
# switch and from dev mode. The watcher finalizes rebuilds on a worker.
_ON_LOOP_DB_GUARD = OnLoopDBGuard(
    label="knowledge store",
    remedy=(
        "Offload the call (await asyncio.to_thread(...), or a named lane from "
        "kiro_crew.executors) so the busy wait runs off the loop."
    ),
    strict_env=STORE_STRICT_ENV,
    dev_mode_arms_strict=False,
)


class KnowledgeStore:
    def __init__(self, db_path: str, *, read_only: bool = False):
        self._db_path = db_path
        # Notices for the user about how this library was opened (a damaged
        # file moved aside), the same channel ``TaskStore.warnings`` is. The
        # gateway shows each one on the dashboard.
        self.warnings: list[str] = []
        # The name the damaged file was kept under, which that notice names.
        self.kept_as = ""
        # A read-only store runs neither the schema DDL nor `_migrate()` and opens
        # every connection with SQLite `mode=ro`, so a write is refused by the
        # engine rather than by convention -- see `open_read_only`.
        self._read_only = read_only
        # One connection PER THREAD: sqlite3 connections are thread-affine and
        # readers such as HybridRetriever.search() run on worker threads. WAL
        # allows concurrent readers; busy_timeout serializes rare cross-thread
        # writes. `_connections` holds them all, so they can be closed together
        # when the -wal is deleted under them (`store_connections`).
        self._thread_local = threading.local()
        store = weakref.ref(self)  # no cycle: a dropped store closes its connections

        def connect() -> sqlite3.Connection:
            live = store()
            if live is None:
                raise sqlite3.ProgrammingError("The knowledge store of this connection is gone.")
            return live._connect()

        watch = not read_only and db_path != ":memory:"
        self._connections = LibraryConnections(db_path, connect, watch=watch)
        # Only the constructor may create the file: a later connection that did would
        # start an empty library in place of one deleted under the open ones.
        self._may_create = True
        # The data-scaled FTS rebuild is left to the first reader
        # (`ensure_fts_index_current`, on a worker) so it never stalls boot.
        #
        # Guards the rebuild ONLY. Not taken on the FTS write path: the rebuild
        # takes this then SQLite's writer lock, so a writer doing the reverse
        # would deadlock until busy_timeout.
        self._fts_lock = threading.Lock()
        self._fts_index_current = False
        # Which term representation `items_fts` currently holds: True once it is
        # known to be CJK-segmented, None while unknown. Never cached as False --
        # see `_fts_terms_segmented`.
        self._fts_segmented: bool | None = None
        # The entity graph is built on first READ (`ensure_graph_loaded`); only
        # `_load_graph` and the `graph` property touch `_graph`. The lock is
        # re-entrant because the accessor holds it across `_load_graph`, which
        # takes it again so every rebuild, including mutation refreshes that
        # hold no lock, serializes.
        self._graph = SimpleDiGraph()
        self._graph_loaded = False
        self._graph_lock = threading.RLock()
        # Orders ingestion against the deferred orphan sweep -- see
        # `IngestionGate`, `ingestion_in_flight` and `maintenance_window`.
        self._ingestion_gate = IngestionGate()
        # The constructor runs on every launch before the socket binds, and
        # some callers (CLI, tests) build a store on an event-loop thread on
        # purpose, so the guard is suppressed for this block only. Nothing
        # data-scaled runs here: the graph load and the orphan sweep
        # (`reclaim_orphans()`, started after the listener is up) are deferred,
        # leaving O(schema) DDL and ALTERs.
        if read_only:
            return
        try:
            with _ON_LOOP_DB_GUARD.allow_on_loop():
                self._init_schema()
                self._migrate()
        except BaseException:
            # The store is never handed out, so its connection would only be
            # freed by the cyclic collector -- and an open handle keeps the
            # file from being moved aside on Windows.
            self.close()
            raise
        self._may_create = db_path == ":memory:"

    @classmethod
    def open_recovering(cls, db_path: str) -> "KnowledgeStore":
        """Open the library, moving a damaged file aside instead of failing.

        The gateway builds its store before the listener binds, so a file SQLite
        reports as damaged (``file is not a database``, ``database disk image is
        malformed``) would stop every start. Such a file and its sidecars are
        renamed to ``knowledge.db.corrupt-<utc>`` and an empty library is
        created. The old file is kept, never deleted, and one warning names it,
        in the log and on :attr:`warnings` for the dashboard. When its
        ``-wal`` or ``-journal`` will not move, nothing moves and the error is
        raised: a new library would overwrite those pages. When the file itself
        will not move (another program keeps it open on Windows), it stays in
        place with its ``-wal`` and ``-journal``, one warning names it, and the
        error is raised. Any other error -- a locked, busy, read-only or full
        database -- is raised unchanged.

        A file with items that the library may lack (`store_connections`) is named in
        the log, and in :attr:`kept_as` when the library itself is damaged.
        """
        try:
            store = cls(db_path)
            copies = kept_copies(db_path)
            if copies:
                logger.warning(
                    "knowledge: %s holds items that %s may lack; delete it when none is missing",
                    copies[-1],
                    db_path,
                )
            return store
        except sqlite3.DatabaseError as exc:
            if not is_damaged_database_error(exc):
                raise
            reason = str(exc)
        try:
            moved = quarantine_sqlite_file(Path(db_path), data_sidecars_must_move=True)
        except OSError as exc:
            logger.warning(
                "knowledge: %s is damaged (%s) and was kept in place, not replaced: %s",
                db_path,
                reason,
                exc,
            )
            raise
        logger.warning(
            "knowledge: %s was damaged (%s); moved aside as %s and started an empty library. "
            "Sources must be added again; documents added inline exist only in the kept copy.%s",
            db_path,
            reason,
            moved.target.name,
            f" Sidecar(s) left in place: {', '.join(moved.left)}." if moved.left else "",
        )
        copies = kept_copies(db_path)
        store = cls(db_path)
        store.kept_as = ", ".join([moved.target.name, *copies[-1:]])
        # Plain words for the dashboard; the path, the SQLite error and any
        # sidecar detail stay in the log above.
        store.warnings.append(
            "Your knowledge library file was damaged, so a new empty library was started. "
            f"The old file was kept as {store.kept_as}. Add your sources again."
        )
        return store

    @classmethod
    def open_read_only(cls, db_path: str) -> "KnowledgeStore":
        """Open an EXISTING library for reading only: no DDL, no migration, no reap.

        `_migrate()` takes the writer lock and deletes unreferenced itemless
        sources, which a read-only verb such as `kirocrew knowledge stats` must
        not do. The file opens with SQLite `mode=ro`, so the engine refuses any
        write. A schema behind the code is reported, not repaired: a missing
        table or column raises `sqlite3.OperationalError` until a migrating
        open (the gateway, `kirocrew knowledge dedup --apply`) runs.
        """
        return cls(db_path, read_only=True)

    def _connect(self) -> sqlite3.Connection:
        # `LibraryConnection` keeps the thread-affinity guard; SQLite's own would refuse
        # the close from another thread that a reopen needs.
        connect_kwargs: dict = {
            "timeout": 30,
            "isolation_level": None,
            "check_same_thread": False,
        }
        if self._read_only:
            # `as_uri()` percent-encodes the path, which is the escaping SQLite
            # undoes when it parses a URI filename, so a path holding `?` or `#`
            # cannot be read as the start of the query string. journal_mode is
            # left alone: a read-only connection may not change it, and a WAL
            # file is readable as-is.
            uri = read_only_uri(Path(self._db_path).resolve())
            conn = sqlite3.connect(uri, uri=True, **connect_kwargs)
        else:
            # Owner-only before SQLite creates anything: the library holds the
            # user's ingested documents, and SQLite gives -wal/-shm the database
            # file's own mode.
            if self._may_create:
                prepare_owner_only_sqlite(self._db_path)
                conn = sqlite3.connect(self._db_path, **connect_kwargs)
            else:
                uri = read_write_uri(Path(self._db_path))
                conn = sqlite3.connect(uri, uri=True, **connect_kwargs)
            try:
                # The store's own busy window, not the 30 s connect timeout: some
                # callers still open it on the event loop, where a wait past the
                # loop-stall exit budget kills the gateway.
                enable_wal(conn, timeout_secs=10)
            except sqlite3.Error:
                # A file that is not a database fails here; release the handle so
                # the caller can move the file aside.
                conn.close()
                raise
            # With a driver that has the option, no close of this connection deletes a
            # -wal another process still writes through, the garbage collector's
            # included; on a driver without it (pysqlite3) only close() keeps the files.
            sqlite_wal.keep_wal_on_close(conn)
        conn.execute("PRAGMA busy_timeout=10000")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.row_factory = sqlite3.Row
        conn.create_function("casefold", 1, str.casefold, deterministic=True)
        return conn

    @property
    def db(self) -> sqlite3.Connection:
        """The calling thread's connection, created lazily on first use."""
        _ON_LOOP_DB_GUARD.check()
        conn = getattr(self._thread_local, "conn", None)
        if conn is None or conn.closed:
            conn = self._thread_local.conn = self._connections.open()
        # LibraryConnection implements the SQLite connection calls the store uses.
        return cast(sqlite3.Connection, conn)

    def ingestion_in_flight(self, *, admitted: bool = False):
        """Bracket one whole ingest so the deferred sweep never sees it half-written.

        Held from the source row through the last mention commit; entering
        waits while :meth:`maintenance_window` holds the sweep's turn.
        """
        return self._ingestion_gate.ingestion_in_flight(admitted=admitted)

    def maintenance_window(self, timeout: float = MAINTENANCE_WAIT_SECS):
        """Wait for ingestion to drain, then hold new ingestion off for the body.

        Yields ``True`` once the store is quiescent; ``False`` -- logged -- when
        ingestion does not drain within ``timeout``, in which case the caller
        skips its sweep. See :class:`IngestionGate`.
        """
        return self._ingestion_gate.maintenance_window(timeout)

    @property
    def graph(self) -> SimpleDiGraph:
        """The entity graph, materialised on first access.

        A backstop, not the intended entry point. Every reader that can run on
        the event loop should call :meth:`ensure_graph_loaded` from a worker
        thread first; this property exists so that a caller nobody found is
        served a CORRECT graph -- and flagged by the on-loop guard if it is on
        the loop -- rather than a silently empty one. An empty graph returned to
        a reader is indistinguishable from "this entity has no neighbours",
        which is the failure mode worth paying a stall to avoid.
        """
        return self.ensure_graph_loaded()

    # States a sources row may legitimately START in: the DURABLE ones, which a
    # caller (or a restored bundle) can assert about a source before any work has
    # run. The transient and outcome states -- syncing/synced/error/missing --
    # are claims about work, so only the operation that did the work may write
    # them: persisting a caller-supplied 'syncing' would make the sync endpoint
    # report a conflict forever for a source whose sync never started.
    _INITIAL_SYNC_STATUSES = frozenset({"pending", "pending_confirmation", "active", "paused"})

    @staticmethod
    def _initial_sync_status(properties) -> str:
        """The sync_status column value a new sources row starts with.

        The dashboard reads the sync_status COLUMN (list_sources serves
        SELECT s.*), while callers express the intended initial state inside
        the properties JSON. Both insert paths persist the column from the
        same value so a freshly-added source renders the control matching its
        state: a column left at its 'pending' default while properties says
        'pending_confirmation' hides the Confirm button that starts the scan.
        Values outside the initial-state allowlist fall back to 'pending'.
        """
        if isinstance(properties, dict):
            return KnowledgeStore._initial_status_or_default(properties.get("sync_status"))
        return "pending"

    @staticmethod
    def _initial_status_or_default(status) -> str:
        """*status* if a row may legitimately start there, else 'pending'.

        The allowlist itself, shared by every insert path so a status arriving
        through the properties blob and one restored from a bundle's column are
        held to the same rule.
        """
        if isinstance(status, str) and status in KnowledgeStore._INITIAL_SYNC_STATUSES:
            return status
        return "pending"

    def close(self):
        """Close the CALLING thread's connection; other threads' stay live.

        Per-thread by contract (see `test_knowledge_cross_thread`): a worker
        mid-query must never have its handle closed from under it. In production
        the process exit is what closes the other threads' handles; a test
        teardown uses `_close_all_for_tests()` instead.
        """
        conn = getattr(self._thread_local, "conn", None)
        if conn is not None:
            conn.close()
            self._thread_local.conn = None

    def _close_all_for_tests(self):
        """Close EVERY connection this store opened, on any thread.

        A test seam, and nothing in production may call it: unlike the reopen in
        `store_connections`, it waits for no thread, and closing a handle from
        under a worker mid-query is undefined. Idempotent, and not final: the
        store stays usable, each thread reopening lazily on its next `db` take.
        Callers must ensure no thread is mid-query.
        """
        if not _ALLOW_CROSS_THREAD_CLOSE_FOR_TESTS:
            raise RuntimeError(
                "KnowledgeStore._close_all_for_tests is a test seam: set "
                "kiro_crew.knowledge.store._ALLOW_CROSS_THREAD_CLOSE_FOR_TESTS before any "
                "store is built (test/conftest.py does, for the test/ testpath only; the app "
                "test trees under src/kiro_crew/apps/builtins do not activate the flip "
                "themselves); production closes by exiting"
            )
        self._connections.close_all()
        self._thread_local.conn = None

    # The entity graph and its in-memory copy: ``kiro_crew.knowledge.store_parts.entity_graph``.
    _prune_orphan_entities = _entity_graph._prune_orphan_entities
    ensure_graph_loaded = _entity_graph.ensure_graph_loaded
    _load_graph = _entity_graph._load_graph
    reload_graph = _entity_graph.reload_graph
    mark_graph_stale = _entity_graph.mark_graph_stale
    add_entity = _entity_graph.add_entity
    add_entity_aliases = _entity_graph.add_entity_aliases
    entity_alias_index_ready = _entity_graph.entity_alias_index_ready
    find_entity = _entity_graph.find_entity
    entity_identity_candidates = _entity_graph.entity_identity_candidates
    split_entity_candidates = _entity_graph.split_entity_candidates
    merge_entities = _entity_graph.merge_entities
    add_entity_relation = _entity_graph.add_entity_relation
    add_mention = _entity_graph.add_mention
    get_neighbors = _entity_graph.get_neighbors
    get_entity_subgraph = _entity_graph.get_entity_subgraph

    # The full-text index: ``kiro_crew.knowledge.store_parts.fulltext_index``.
    _FTS_REBUILD_BATCH = _fulltext_index._FTS_REBUILD_BATCH
    ensure_fts_index_current = _fulltext_index.ensure_fts_index_current
    _migrate_fts_index = _fulltext_index._migrate_fts_index
    _fts_terms_segmented = _fulltext_index._fts_terms_segmented
    _fts_terms = _fulltext_index._fts_terms
    _fts_index = _fulltext_index._fts_index
    _fts_unindex = _fulltext_index._fts_unindex
    search_items_fts = _fulltext_index.search_items_fts
    _sanitize_fts5 = staticmethod(_fulltext_index._sanitize_fts5)

    # Source rows: ``kiro_crew.knowledge.store_parts.source_rows``.
    _retire_one_in_txn = _source_rows._retire_one_in_txn
    retire_auto_registered_folder = _source_rows.retire_auto_registered_folder
    remove_auto_registered_folders = _source_rows.remove_auto_registered_folders
    merge_source_properties = _source_rows.merge_source_properties
    revise_source_properties = _source_rows.revise_source_properties
    add_source = _source_rows.add_source
    get_source_by_uri = _source_rows.get_source_by_uri
    _SOURCE_COLUMNS = _source_rows._SOURCE_COLUMNS
    update_source = _source_rows.update_source

    # Item locations and document ownership: ``kiro_crew.knowledge.store_parts.item_ownership``.
    agent_owned_item_ids = _item_ownership.agent_owned_item_ids
    _adopt_reassigned_item = _item_ownership._adopt_reassigned_item
    detach_source_location_by_hash = _item_ownership.detach_source_location_by_hash
    release_stale_claim = _item_ownership.release_stale_claim
    surviving_group_in_txn = _item_ownership.surviving_group_in_txn
    add_source_location = _item_ownership.add_source_location
    add_source_location_in_txn = _item_ownership.add_source_location_in_txn
    sources_holding_item = _item_ownership.sources_holding_item
    _refuse_live_source = _item_ownership._refuse_live_source
    _reassignment_candidates = _item_ownership._reassignment_candidates
    reassign_item_source = _item_ownership.reassign_item_source

    # Item rows and deletes: ``kiro_crew.knowledge.store_parts.item_rows``.
    find_doc_by_content_hash = _item_rows.find_doc_by_content_hash
    add_item = _item_rows.add_item
    get_item = _item_rows.get_item
    _serialize_item = staticmethod(_item_rows._serialize_item)
    _ITEM_COLUMNS = _item_rows._ITEM_COLUMNS
    update_item = _item_rows.update_item
    _delete_item_cascade = _item_rows._delete_item_cascade
    delete_item = _item_rows.delete_item
    delete_items_batch = _item_rows.delete_items_batch
    delete_items_batch_in_txn = _item_rows.delete_items_batch_in_txn
    items_updated_at = _item_rows.items_updated_at
    delete_group_unless_edited = _item_rows.delete_group_unless_edited
    delete_source_cascade = _item_rows.delete_source_cascade

    # Schema and migrations: ``kiro_crew.knowledge.store_parts.schema_migrations``.
    _init_schema = _schema_migrations._init_schema
    _ensure_search_indexes_if_empty = _schema_migrations._ensure_search_indexes_if_empty
    _SEARCH_INDEXES = _schema_migrations._SEARCH_INDEXES
    has_pending_one_time_work = _schema_migrations.has_pending_one_time_work
    has_embed_state_index = _schema_migrations.has_embed_state_index
    ensure_search_indexes = _schema_migrations.ensure_search_indexes
    _ensure_entity_alias_index = _schema_migrations._ensure_entity_alias_index
    _VECTOR_ITEM_COLUMNS = _schema_migrations._VECTOR_ITEM_COLUMNS
    _ensure_vector_generation = _schema_migrations._ensure_vector_generation
    vector_generation = _schema_migrations.vector_generation
    _migrate = _schema_migrations._migrate

    # Maintenance sweeps: ``kiro_crew.knowledge.store_parts.maintenance_sweeps``.
    reclaim_orphans = _maintenance_sweeps.reclaim_orphans
    _adopt_agent_sole_copy_residue = _maintenance_sweeps._adopt_agent_sole_copy_residue
    reclaim_agent_source_residue = _maintenance_sweeps.reclaim_agent_source_residue

    # Library statistics: ``kiro_crew.knowledge.store_parts.content_stats``.
    source_count = _content_stats.source_count
    aggregate_stats = _content_stats.aggregate_stats
    get_stats = _content_stats.get_stats

    # Bundle export and import: ``kiro_crew.knowledge.store_parts.bundle_transfer``.
    export_item = _bundle_transfer.export_item
    export_all = _bundle_transfer.export_all
    import_bundle = _bundle_transfer.import_bundle
    _bundle_group_bounds = _bundle_transfer._bundle_group_bounds
    _bundle_membership_ids = _bundle_transfer._bundle_membership_ids

    # Bundle ownership rows: ``kiro_crew.knowledge.store_parts.bundle_ownership``.
    _bundle_blocked_items = _bundle_ownership._bundle_blocked_items
    _contested_claims = _bundle_ownership._contested_claims
    _items_exist = _bundle_ownership._items_exist
    _import_bundle_state = _bundle_ownership._import_bundle_state
    _claimed_item_ids = _bundle_ownership._claimed_item_ids
    _state_row_owns_items = _bundle_ownership._state_row_owns_items
