"""Keep each store's memory graph layout built and current, for the dashboard.

One :class:`StoreGraph` per store database, from :func:`graph_for`:

* :meth:`StoreGraph.refresh` is called (in a worker thread) before each graph
  read. It starts a full build in a child process when the layout file is
  missing, stale or drifted, adopts a finished build, and otherwise brings the
  file up to date with the store: rows written since the last look are placed,
  rows forgotten are removed, and a row that gained a vector (the embedding
  backfill) moves to its place. No memory write path calls into the graph, so
  a graph failure can never fail a write.
* :func:`start_due_build` is called by the gateway's paced memory loop once boot
  work has settled. It adopts the builds of these stores that have exited, then
  starts the build of the store written last that has memories and no usable
  layout, open in this process or not, so the first open after an update that
  changed the layout's version finds it built. It asks each store once per
  process, never while another build runs, and starts at most
  :data:`BACKGROUND_BUILD_CAP` builds per process, so at most one build child
  runs from it.
* A build child exits once its stdin pipe, which this process writes, closes,
  or once this process's pid, which it was given, is gone
  (:mod:`kiro_crew.memory_graph_build_child`, which states the worst case: one
  child finishing its one build, adopted by nobody, only across an in-place
  restart while a forked copy of the gateway still holds the pipe).
  :func:`stop_builds`, on the normal stop, ends the children sooner and removes
  their files; nothing depends on it.
* On Windows neither item above applies
  (:func:`~kiro_crew.memory_graph_files.child_tied_to_gateway`): the
  child is the plain one, with no tie to the gateway; the gateway builds no
  layout before its first open, which builds it; and the stop leaves a running
  child alone. If the gateway stops or dies during a build, the child finishes
  that one build and exits, nobody adopts its output, and the next build's start
  removes its work file.
* The look is cheap when nothing changed: it compares the store files' stat
  (database and WAL) with the last one it reconciled against.
* Each row's weight is recall's own weight for it
  (:func:`kiro_crew.vector_memory_runtime.episodic_search.recall_weight`),
  computed for the start of the current UTC day (:func:`_weight_day`), so it
  changes at the UTC day change (seen by the first refresh after it), when the
  tier's decay rates change, or when the row itself changes (its importance or
  tags, or a new row). Facts and lessons do not fade,
  and neither does any row of a V2 store (:func:`kiro_crew.memory_decay.applies`).
"""

from __future__ import annotations

import logging
import os
import secrets
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from kiro_crew import memory_graph_files
from kiro_crew import memory_graph_layout as gl
from kiro_crew import shutdown_event
from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.log_gate import info_past_default_gate
from kiro_crew.memory_graph_files import (
    BUILDING_SUFFIX,
    GRAPH_LAYOUT_FILE,
    STATUS_BUILDING,
    STATUS_FAILED,
    STATUS_READY,
    building_name,
)
from kiro_crew.memory_graph_progress import progress_path, read_progress, staging_path
from kiro_crew.memory_graph_sidecar import LayoutSidecar, PlaceItem
from kiro_crew.memory_stores import DEFAULT_MEMORY_STORE, MEMORY_STORES_DIR_NAME
from kiro_crew.sqlite_uri import read_only_uri

logger = logging.getLogger(__name__)

#: Seconds before a failed build is tried again.
BUILD_RETRY_SECS = 60.0


def _retry_clock() -> float:
    """The clock the retry wait is timed on (tests replace it, or the module's
    ``time``)."""
    return time.monotonic()


#: Most builds the background pass starts per gateway process; a store past it
#: is built at its first open.
BACKGROUND_BUILD_CAP = 8
#: Largest store the background pass builds, compared with the sum of the
#: database's and the WAL's sizes. The child's peak grows with the store: about
#: 660 MB for 92,060 memories of 600 characters (a 457 MB generated database,
#: 534 MB once seeded into a bot store). A larger store is built at its first open.
BACKGROUND_BUILD_MAX_BYTES = 1 << 30
#: A store whose rows without a vector fell this recently is still embedding:
#: its drift waits, so the layout is rebuilt once when embedding stops, not on
#: every fifth of it.
EMBEDDING_QUIET_SECS = 120.0
#: Fewest seconds between two reconciles a request forces (Refresh, and the
#: graph tab's periodic full re-read); one asked for sooner gets the usual check.
FORCED_RECONCILE_SECS = 5.0
#: The clock embedding progress and forced reconciles are timed on (tests
#: replace it).
_embedding_clock = time.monotonic
#: Rows read per fetch while reconciling.
_CHUNK = 1024

#: Live rows: ``(layout id, kind, vector fingerprint)``, where the fingerprint
#: is :func:`kiro_crew.memory_graph_layout.vector_fingerprint` computed in SQL.
#: Experiences are keyed by id, facts and lessons by key, as the build keys them.
_LIVE_SQL = (
    "SELECT id, 'episode', COALESCE(hex(substr(embedding, 1, 16)), '') "
    "FROM episodic_memories WHERE is_deleted = 0 UNION ALL "
    "SELECT key, CASE WHEN key LIKE 'lesson.%' THEN 'lesson' ELSE 'fact' END, "
    "COALESCE(hex(substr(embedding, 1, 16)), '') FROM semantic_memory WHERE is_deleted = 0"
)


def _weight_day(now: datetime) -> datetime:
    """The one day the graph's weights are computed for, and keyed by: the start
    of *now*'s UTC day. ``refresh`` makes *now* with ``datetime.now(tz=utc)``;
    an aware *now* in another zone is read in UTC, so the key and the weights
    turn over at the same instant whatever the host's zone. A weight is then the
    row's unrounded strength at that day's start: at most one day's decay away
    from its unrounded strength now with the same settings (the Memory page
    shows it rounded to four decimals)."""
    day = now.astimezone(timezone.utc).date()
    return datetime(day.year, day.month, day.day, tzinfo=timezone.utc)


#: Whether the store holds any live row the build lays out.
_ANY_ROW_SQL = (
    "SELECT EXISTS (SELECT 1 FROM episodic_memories WHERE is_deleted = 0) "
    "OR EXISTS (SELECT 1 FROM semantic_memory WHERE is_deleted = 0)"
)


def _store_name(db_path: Path) -> str:
    """The store's name for a log line, read off its path: a bot store's
    database is ``memory_stores/<name>/memory.db``, the Global one is not."""
    if db_path.parent.parent.name == MEMORY_STORES_DIR_NAME:
        return db_path.parent.name
    return DEFAULT_MEMORY_STORE


def _files_stamp(db_path: Path) -> tuple:
    out: list[tuple[int, int, int] | None] = []
    for name in (db_path, Path(f"{db_path}-wal")):
        try:
            st = os.stat(name)
            out.append((st.st_ino, st.st_mtime_ns, st.st_size))
        except OSError:
            out.append(None)
    return tuple(out)


def _revision_seq(db: sqlite3.Connection, last: int | None = None) -> int | None:
    """The store's last accepted record change: ``memory_revisions``'s
    AUTOINCREMENT counter, which every memory write that changes a record's
    content (an add, an edit of any kind, a forget) advances in the write's own
    transaction (``memory_record_metadata.sync_record``). An access stamp or a
    vector never does: both are outside the record's content hash. A change of
    confidence or source alone, and a new conflict proposal, also advance it,
    with no label changed. A few small reads, never a scan.

    None when the store has no such table; 0 before its first row (SQLite makes
    ``sqlite_sequence`` with the table, and its row with the first insert);
    *last* when the read fails (a busy store), so a failed read never looks like
    a change."""
    try:
        if not db.execute("SELECT 1 FROM sqlite_schema WHERE name = 'memory_revisions'").fetchone():
            return None
        row = db.execute(
            "SELECT seq FROM sqlite_sequence WHERE name = 'memory_revisions'"
        ).fetchone()
    except sqlite3.OperationalError:
        return last
    return int(row[0]) if row else 0


def _drop_unadopted_builds(store_dir: Path) -> None:
    """Remove every unadopted build file (with its SQLite journals and its status
    file, :func:`~kiro_crew.memory_graph_progress.progress_path`) in *store_dir*.

    Called only as a new build starts, while this process holds the store's
    lock, so no build of ours still needs one. A file an old build child still
    holds open is left for the next start (Windows refuses the unlink)."""
    for p in store_dir.glob(f".{GRAPH_LAYOUT_FILE}.*{BUILDING_SUFFIX}*"):
        try:
            p.unlink()
        except OSError:
            logger.debug("memory graph: could not remove the old build file %s", p.name)


def _remove_output(out: Path) -> None:
    """Remove a build's output and the side files beside it: the journal of the
    child's connections (SQLite's default ``delete`` journal, ``<out>-journal``)
    and the attempt's status file with its stage (:mod:`kiro_crew.memory_graph_progress`).

    On Windows only the output is removed, and only a missing file is tolerated;
    the next build's start drops a journal left beside it. The plain child there
    writes no status file."""
    if not memory_graph_files.child_tied_to_gateway():
        try:
            out.unlink()
        except FileNotFoundError:
            pass
        return
    for p in (out, Path(f"{out}-journal"), progress_path(out), staging_path(progress_path(out))):
        try:
            p.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            # A file left here is dropped by the next build's start
            # (_drop_unadopted_builds).
            logger.debug("memory graph: could not remove the build file %s", p.name)


def _close_pipe(proc: Any) -> None:
    """Close this process's end of a build child's stdin pipe (it holds the child)."""
    pipe = getattr(proc, "stdin", None)
    if pipe is not None:
        try:
            pipe.close()
        except OSError:
            pass


def _connect_ro(db_path: Path) -> sqlite3.Connection:
    return sqlite3.connect(read_only_uri(db_path.resolve()), uri=True)


@dataclass
class _Build:
    proc: Any
    out: Path


class StoreGraph:
    """The layout of one store database and the work that keeps it current."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.name = _store_name(self.db_path)
        self.sidecar = LayoutSidecar(gl.sidecar_path(self.db_path))
        self._lock = threading.Lock()
        self._build: _Build | None = None
        self._failed_at = 0.0
        self._stamp: tuple | None = None
        self._weights_key: tuple | None = None
        self._width: tuple[tuple, int | None] | None = None
        #: Rows with no vector at the last reconcile, and when that count last fell.
        self._unembedded: int | None = None
        self._embedded_at = 0.0
        #: The store's revision counter at the last reconcile (None: unknown).
        self._seq: int | None = None
        #: When a request last forced a reconcile (None: never).
        self._forced_at: float | None = None
        #: Whether :meth:`start_if_due` has looked at this store yet.
        self._start_asked = False

    # --- the one entry point ---------------------------------------------

    def refresh(self, tier: Any, now: datetime | None = None, force: bool = False) -> str:
        """Bring the layout up to date; return :data:`STATUS_READY`,
        :data:`STATUS_BUILDING`, or :data:`STATUS_FAILED` when there is no
        layout and the last build failed. Blocking: call it from a worker thread.

        *force* reconciles whatever the store's stamps say, at most once every
        :data:`FORCED_RECONCILE_SECS`; a request inside that window gets the
        usual check."""
        with self._lock:
            # Read inside the lock, so requests apply their clocks in the order
            # they read them: a request that read the old day cannot run after
            # one that read the new day and put the old weights back.
            now = now or datetime.now(tz=timezone.utc)
            # While a build runs, a usable older file keeps serving and
            # reconciling; the finished build is reconciled again on adoption.
            building = self._build is not None and not self._finish_build(tier, now)
            stamp = _files_stamp(self.db_path)
            if not building and self._needs_rebuild(stamp):
                if not (self._failed_at and _retry_clock() - self._failed_at < BUILD_RETRY_SECS):
                    self._start_build()
            if self.sidecar.meta() is None:
                # A failed build waits out BUILD_RETRY_SECS with nothing running:
                # say so, rather than "building" for a build that is not there.
                if self._build is None and self._failed_at:
                    return STATUS_FAILED
                return STATUS_BUILDING
            # The usual check: the store's file stamp, then its revision counter
            # (the stamp can hold still across a commit in the same mtime tick
            # with a WAL of the same size). A write that moves neither, made
            # around this build's memory writers, is seen only by a forced
            # reconcile: Refresh and the tab's periodic full re-read ask for one.
            clock = _embedding_clock()
            forced = force and (
                self._forced_at is None or clock - self._forced_at >= FORCED_RECONCILE_SECS
            )
            if forced:
                self._forced_at = clock
            if forced or stamp != self._stamp or self._revisions_moved():
                self._reconcile(tier, now)
                self._stamp = stamp
            elif self._weights_key != self._weight_key(tier, now):
                self._refresh_weights(tier, now)
            return STATUS_READY

    def due_to_ask(self) -> bool:
        """Whether :meth:`start_if_due` would look at this store at all: not yet
        asked, no build of its own, and no failed build on record."""
        return not self._start_asked and self._build is None and not self._failed_at

    def start_if_due(
        self,
        name: str,
        allowed: Callable[[str], bool],
        opened: bool,
        stamp: tuple,
    ) -> bool:
        """Start a full build when the store has memories and no usable layout,
        once per process; True when one started. *allowed(name)* is asked last,
        only for a store that would be built. Blocking: call it from a worker
        thread.

        *opened* False: the store is not open in this process. Its vector width
        is not read (that query scans the store), so a layout of another width
        is rebuilt at its first open. *stamp*: the store files' stamp
        (:func:`_files_stamp`) the caller has just read, so a pass stats each
        file once. The caller skips a store whose database is missing, so it
        is asked again once the database exists.

        A store with a failed build on record is left alone: the retry stays on
        the graph read's clock (:data:`BUILD_RETRY_SECS`). A store whose
        database and WAL together are over :data:`BACKGROUND_BUILD_MAX_BYTES`
        is left to its first open.
        """
        with self._lock:
            if not self.due_to_ask():
                return False
            self._start_asked = True
            if not self._needs_rebuild(stamp, width=opened):
                return False
            # The sum of the database's and the WAL's sizes: the child reads both.
            if _stamp_bytes(stamp) > BACKGROUND_BUILD_MAX_BYTES:
                return False
            if not self._has_rows() or not allowed(name):
                return False
            return self._start_build()

    def exited(self) -> bool:
        """Whether this store has a build whose child has exited."""
        build = self._build
        return build is not None and build.proc.poll() is not None

    def finish_if_exited(self, tier: Any, now: datetime) -> bool:
        """Adopt or drop this store's build once its child has exited, as a graph
        read does; True when one was finished. *tier* is the open store, the
        object a graph read passes, for the reconcile after adoption; None for a
        store not open in this process, whose first graph read reconciles it.

        With no *tier*, a build that would be adopted is left to the next graph
        read once a read has reconciled this store in this process: that read's
        answer may still be in flight, outside this lock, and must not be handed
        a file nobody reconciled. :meth:`_finish_build` decides that from the one
        exit status it reads. The next read adopts and reconciles it, with its
        tier. A failed exit is finished here at once."""
        with self._lock:
            return self._build is not None and self._finish_build(tier, now)

    def left_for_read(self, opened: bool) -> bool:
        """Whether a pass holding this store only by path (*opened* False) would
        leave its exited build to the next graph read: the build exited 0 with
        its file, and a read has already reconciled this store in this process.
        Read outside the store's lock, it decides nothing: the pass uses it only
        to skip the admission check for such a build; :meth:`_finish_build`
        decides, under the lock, from the exit status it reads itself."""
        build = self._build
        return (
            not opened
            and self._stamp is not None
            and build is not None
            and build.proc.poll() == 0
            and build.out.exists()
        )

    def building(self) -> bool:
        """Whether a build child of this store is still running."""
        build = self._build
        return build is not None and build.proc.poll() is None

    def build_progress(self) -> dict:
        """What the running build's status file says (``phase``, ``rows``, and
        ``done``/``total`` in a counted phase); empty with no build or no file."""
        build = self._build
        if build is None:
            return {}
        # A poll that finds no usable file answers none; the tab keeps the
        # largest share it was given.
        return read_progress(progress_path(build.out))

    # --- full builds -------------------------------------------------------

    def _needs_rebuild(self, stamp: tuple, width: bool = True) -> bool:
        embedding = _embedding_clock() - self._embedded_at < EMBEDDING_QUIET_SECS
        dim = self._width_at(stamp) if width else None
        return self.sidecar.needs_rebuild(dim, hold_drift=embedding)

    def _has_rows(self) -> bool:
        try:
            db = _connect_ro(self.db_path)
        except sqlite3.Error:
            return False
        try:
            return bool(db.execute(_ANY_ROW_SQL).fetchone()[0])
        except sqlite3.Error:
            return False
        finally:
            db.close()

    def _start_build(self) -> bool:
        """Spawn the build child, unless the stop signal is set; True when one
        started. Called with this store's lock held: the one place a child is
        spawned, so this rule covers the background pass and a graph read alike.

        The rule is that no new child is admitted after the process-wide stop
        signal (``shutdown_event``), which a worker thread can read. Not every
        stop sets it (the ``finally`` of ``process_entry.run_gateway`` stops
        memory without it), and a committed in-place restart does not set it: a
        child admitted then ends when the gateway exits or execs, or, in the
        worst case :mod:`kiro_crew.memory_graph_build_child` states, after its
        one build, adopted by nobody.

        Each attempt writes its own work file (the pid and 64 random bits), so a
        child left from before an in-place restart, which keeps the pid, writes a
        file this gateway never adopts.

        On Windows neither rule applies: a child is spawned
        whatever the stop signal says, and its work file is named by the pid.
        """
        tied = memory_graph_files.child_tied_to_gateway()
        if tied and shutdown_event.is_set():
            return False
        attempt = f"{os.getpid()}.{secrets.token_hex(8)}" if tied else os.getpid()
        out = self.sidecar.path.with_name(building_name(attempt))
        # A build an earlier attempt started and never adopted (a restart or a
        # crash mid-build) left its work file: drop every such file, whatever
        # attempt named it, before writing a new one.
        _drop_unadopted_builds(self.sidecar.path.parent)
        self._build = _Build(gl.spawn_rebuild(self.db_path, out), out)
        return True

    def _finish_build(self, tier: Any, now: datetime) -> bool:
        """True once no build is running (adopting a finished one first)."""
        assert self._build is not None
        # The one read of the child's state in this lock hold: every decision
        # below uses this value.
        rc = self._build.proc.poll()
        if rc is None:
            return False
        if tier is None and self._stamp is not None and rc == 0 and self._build.out.exists():
            # Held for the next read, which adopts and reconciles it with its tier.
            return False
        build, self._build = self._build, None
        _close_pipe(build.proc)
        # Only exit 0 on this gateway's own process handle is adopted: a watcher
        # that sees the gateway gone exits OWNER_GONE_EXIT, so a half-written file
        # is never served.
        if rc == 0 and build.out.exists():
            # The child tied to the gateway files its own time in the built
            # file's meta (kiro_crew.memory_graph_build_child). The plain child
            # on Windows files none: its file is adopted unopened, with no line.
            tied = memory_graph_files.child_tied_to_gateway()
            built = (LayoutSidecar(build.out).meta() or {}) if tied else {}
            timed = gl.BUILD_SECONDS in built
            # The built file's size, read before the adoption renames it.
            size = build.out.stat().st_size if timed else 0
            self.sidecar.adopt(build.out)
            if timed:
                # After the adoption, so the line never names a file that was not
                # adopted. Written at the default log level too: a build's time is
                # for the person who runs with ``agent.log_level`` left at WARNING.
                info_past_default_gate(
                    logger,
                    "memory graph layout of store %s built: %s rows in %s s, %s bytes",
                    self.name,
                    built.get("n"),
                    built[gl.BUILD_SECONDS],
                    size,
                )
            if tied:
                # The work file is renamed in; this drops the status file left
                # beside it. The plain child on Windows writes none.
                _remove_output(build.out)
            self._failed_at = 0.0
            if tier is None:
                # No open store to reconcile with (its decay settings make the
                # weights): no stamp, so the first graph read reconciles.
                self._stamp = None
                return True
            # Stamp first: a write that lands during the reconcile changes the
            # files after this stamp, so the next read reconciles it.
            stamp = _files_stamp(self.db_path)
            self._reconcile(tier, now)
            self._stamp = stamp
        else:
            logger.warning("memory graph build for store %s exited %s", self.name, rc)
            self._failed_at = _retry_clock()
            _remove_output(build.out)
        return True

    def wait_for_build(self, timeout: float) -> None:
        """Block until a running build exits (tests and the CLI)."""
        build = self._build
        if build is not None:
            build.proc.wait(timeout=timeout)

    def stop(self) -> None:
        """End a running build and remove its half-written file, with its journal
        off Windows (:func:`_remove_output`)."""
        with self._lock:
            build, self._build = self._build, None
        if build is None:
            return
        if not memory_graph_files.child_tied_to_gateway():
            # Windows: a wait that times out raises before the file is removed.
            if build.proc.poll() is None:
                build.proc.kill()
                build.proc.wait(timeout=10)
            _remove_output(build.out)
            return
        if build.proc.poll() is None:
            # The child is a plain Python process with no children of its own
            # and no group of its own: Popen.kill() ends it on every platform
            # (TerminateProcess on Windows), and wait() collects it.
            build.proc.kill()
            try:
                build.proc.wait(timeout=10)
            finally:
                _close_pipe(build.proc)
                _remove_output(build.out)
            return
        _close_pipe(build.proc)
        _remove_output(build.out)

    def _width_at(self, stamp: tuple) -> int | None:
        """The store's vector width, read again only when its files changed: the
        query scans the store, and every graph request asks."""
        if self._width is None or self._width[0] != stamp:
            self._width = (stamp, self._store_width())
        return self._width[1]

    def _store_width(self) -> int | None:
        try:
            db = _connect_ro(self.db_path)
        except sqlite3.Error:
            return None
        try:
            return gl._store_width(db) or None
        finally:
            db.close()

    # --- incremental upkeep ------------------------------------------------

    def _reconcile(self, tier: Any, now: datetime) -> None:
        """Place rows the file lacks or that gained a vector; drop forgotten rows."""
        if self.sidecar.meta() is None:
            return
        db = _connect_ro(self.db_path)
        try:
            # One read transaction, so the counter and the rows are one snapshot:
            # a commit after it moves the counter past what is recorded here.
            db.execute("BEGIN")
            seq = _revision_seq(db, self._seq)
            live = {str(rid): (kind, fp) for rid, kind, fp in db.execute(_LIVE_SQL)}
        finally:
            db.close()
        unembedded = sum(1 for _kind, fp in live.values() if not fp)
        if self._unembedded is not None and unembedded < self._unembedded:
            self._embedded_at = _embedding_clock()
        self._unembedded = unembedded
        filed = self.sidecar.fingerprints()
        gone = [rid for rid in filed if rid not in live]
        # New rows, and rows whose vector appeared or changed. A row whose vector
        # went away keeps its place: where it sat is still its best place.
        todo = [
            (rid, kind)
            for rid, (kind, fp) in live.items()
            if rid not in filed or (fp and fp != filed[rid])
        ]
        if gone:
            self.sidecar.remove(gone)
        if todo:
            self.sidecar.place(self._items(todo))
        # shortcut: a write that bypasses this build's memory writers (no revision
        # row) is not seen here; the tab reads its memories again at least every
        # 10 minutes (MemoryGraphTab's REREAD_AFTER_MS), or at once on Refresh.
        # "No re-read while nothing a person can see changed" holds for a store
        # whose revision counter can be read. A store without one (its
        # memory_revisions table could not be made) has every reconcile counted
        # as a change, so the tab reads it again after each reconcile. A
        # reconcile runs when the store's files changed, on a forced one
        # (Refresh, the tab's periodic full re-read) or when a finished build
        # is adopted, never on a timer.
        self.sidecar.note_content(None if seq is None else str(seq))
        self._seq = seq
        self._refresh_weights(tier, now)

    def _revisions_moved(self) -> bool:
        """True when the store's revision counter differs from the last
        reconcile's: one row read (about 0.1 ms with the connection)."""
        if self._seq is None:
            return False
        db = _connect_ro(self.db_path)
        try:
            return _revision_seq(db, self._seq) != self._seq
        finally:
            db.close()

    def _items(self, rows: list[tuple[str, str]]) -> list[PlaceItem]:
        """The vector and tags of each ``(id, kind)``, read from the store."""
        epi = [rid for rid, kind in rows if kind == "episode"]
        sem = [rid for rid, kind in rows if kind != "episode"]
        found: dict[str, tuple[bytes | None, object]] = {}
        db = _connect_ro(self.db_path)
        try:
            for ids, sql in (
                (
                    epi,
                    "SELECT id, embedding, tags FROM episodic_memories WHERE is_deleted = 0 AND id IN",
                ),
                (
                    sem,
                    "SELECT key, embedding, NULL FROM semantic_memory WHERE is_deleted = 0 AND key IN",
                ),
            ):
                for s in range(0, len(ids), 500):
                    part = ids[s : s + 500]
                    for rid, blob, tags in db.execute(f"{sql} ({','.join('?' * len(part))})", part):
                        found[str(rid)] = (blob, tags)
        finally:
            db.close()
        return [
            PlaceItem(rid, kind, found[rid][0], found[rid][1]) for rid, kind in rows if rid in found
        ]

    @staticmethod
    def _weight_key(tier: Any, now: datetime) -> tuple:
        return (
            _weight_day(now).date().isoformat(),
            getattr(tier, "_decay_default", None),
            tuple(sorted(getattr(tier, "_decay_by_tag", {}).items())),
        )

    def _refresh_weights(self, tier: Any, now: datetime) -> None:
        from kiro_crew import memory_decay
        from kiro_crew.vector_memory_runtime.episodic_search import recall_weight

        # A V2 store does not fade experiences, so none of them fades here either.
        fades = memory_decay.applies(tier)
        # Ages counted from the day's start, not this instant: every row's age
        # moves together at the UTC day change, so a reconcile inside one day
        # (a recall's access stamp moves the store's files) changes no weight.
        day = _weight_day(now)
        weights: dict[str, float] = {}
        db = _connect_ro(self.db_path)
        db.row_factory = sqlite3.Row
        try:
            cur = db.execute(
                "SELECT id, importance, tags, created_at FROM episodic_memories WHERE is_deleted = 0"
            )
            while rows := cur.fetchmany(_CHUNK):
                for row in rows:
                    weights[str(row["id"])] = recall_weight(tier, row, day) if fades else 1.0
        finally:
            db.close()
        self.sidecar.set_weights(weights)
        self._weights_key = self._weight_key(tier, now)


def node_labels(
    db_path: Path, nodes: list[dict], on_read: Callable[[int], None] = lambda _n: None
) -> dict[str, str]:
    """The full label text per node, read from the store: an experience's text,
    a lesson's rule, a fact's ``key = value``. Unredacted and uncut: the route
    redacts the whole text first and then cuts it to :data:`~kiro_crew.memory_graph_files.LABEL_CHARS`, so a
    secret that straddles the cut is never left half-redacted. *on_read* hears
    how many nodes were looked up after each batch."""
    import json

    from kiro_crew.vector_memory_runtime.lessons import _lesson_display_text

    epi = [n["id"] for n in nodes if n["kind"] == "episode"]
    sem = [n["id"] for n in nodes if n["kind"] != "episode"]
    out: dict[str, str] = {}
    db = _connect_ro(Path(db_path))
    try:
        for s in range(0, len(epi), 500):
            part = epi[s : s + 500]
            q = f"SELECT id, text FROM episodic_memories WHERE id IN ({','.join('?' * len(part))})"
            for rid, text in db.execute(q, part):
                out[str(rid)] = str(text or "")
            on_read(s + len(part))
        for s in range(0, len(sem), 500):
            part = sem[s : s + 500]
            q = f"SELECT key, value_json FROM semantic_memory WHERE key IN ({','.join('?' * len(part))})"
            for key, raw in db.execute(q, part):
                try:
                    value = json.loads(raw) if isinstance(raw, str) else raw
                except ValueError:
                    value = raw
                if str(key).startswith("lesson."):
                    text = _lesson_display_text(value) or str(value)
                else:
                    text = f"{key} = {value if isinstance(value, str) else json.dumps(value)}"
                out[str(key)] = text
            on_read(len(epi) + s + len(part))
    finally:
        db.close()
    return out


_GRAPHS: dict[str, StoreGraph] = {}
_GRAPHS_LOCK = threading.Lock()
#: Builds :func:`start_due_build` started in this process (under ``_GRAPHS_LOCK``).
_background_starts = 0


def graph_for(db_path: Path) -> StoreGraph:
    """The one :class:`StoreGraph` for the store database at *db_path*."""
    return _graph_at(os.path.realpath(db_path), db_path)


def _graph_at(key: str, db_path: Path) -> StoreGraph:
    """The one :class:`StoreGraph` registered under *key*, the real path of
    *db_path*, made from *db_path* when there is none."""
    with _GRAPHS_LOCK:
        graph = _GRAPHS.get(key)
        if graph is None:
            graph = _GRAPHS[key] = StoreGraph(Path(db_path))
        return graph


def start_due_build(
    stores: Sequence[tuple[str, Any]],
    allowed: Callable[[str], bool] = lambda _name: True,
    admitted: Callable[[str], bool] = lambda _name: True,
) -> bool:
    """One background pass over *stores*: ``(name, open store)`` pairs, or
    ``(name, database path)`` for a store not open in this process, which the pass
    builds without opening it. True when a build started. Blocking: call it from
    a worker thread.

    The pass asks the stores newest last write first (the later modification time
    of the database and its WAL, read when the pass looks), as the nearest fact
    this process has about which store was used last; ties keep the given order.
    It starts at most :data:`BACKGROUND_BUILD_CAP` builds per process.

    *admitted(name)* is the caller's store resolver check. It is asked only when
    the pass is about to act on a store: before a finished build is adopted and
    before a store is first probed (the probe and the start run together under
    the store's lock). A store already asked with no build to finish costs no
    check, and no stat. A store it refuses is not touched this pass and gets no
    :class:`StoreGraph`: the pass registers a store only once it is admitted.

    First every build of these stores whose child has exited is finished as a
    graph read finishes it (:meth:`StoreGraph.finish_if_exited`), so a build this
    pass started is adopted, logged and released with no graph read. Then, unless
    a build of any store is running, the first store that has memories and no
    usable layout starts its build; *allowed* takes the store's name. Each store is
    asked once per process, so a caller on a timer starts each store's build at
    most once.

    The one-at-a-time limit covers only the builds this pass starts. A graph read
    of a store whose layout is missing starts its build at once, beside a
    background build of another store: a person is waiting for it, and queueing
    it would put another store's whole build (67-83 s of one core, measured on a
    synthetic 92,060-memory store of 600 characters) in front of them. The overlap costs one more core and up to
    about 660 MB (that store's peak) for the length of one build.
    """
    global _background_starts
    now = datetime.now(tz=timezone.utc)
    # Each entry's registry key is resolved once per pass.
    entries = []
    for name, store in stores:
        tier = None if isinstance(store, Path) else store
        db_path = Path(store) if tier is None else Path(store._db_path)
        entries.append((name, tier, db_path, os.path.realpath(db_path)))
    for name, tier, db_path, key in entries:
        graph = _registered(key)
        # A build left for the next read costs no admission call per pass.
        if (
            graph is not None
            and graph.exited()
            and not graph.left_for_read(opened=tier is not None)
            and admitted(name)
        ):
            graph.finish_if_exited(tier, now)
    with _GRAPHS_LOCK:
        graphs = list(_GRAPHS.values())
        if _background_starts >= BACKGROUND_BUILD_CAP:
            return False
    if any(graph.building() for graph in graphs):
        return False
    # Only the stores still to ask are stat'ed and sorted: a store already asked
    # costs no stat. A store refused below, and one with no database yet, stay
    # to ask, so they are stat'ed again on the next pass.
    # SQLite opens the resolved database, so count the WAL beside its target.
    due = [(*entry, _files_stamp(Path(entry[3]))) for entry in entries if _due(entry[3])]
    due.sort(key=lambda entry: _last_write(entry[4]), reverse=True)
    for name, tier, db_path, key, stamp in due:
        # No database yet: not asked, so a database made later is built.
        if stamp[0] is None or not admitted(name):
            continue
        graph = _graph_at(key, db_path)
        if graph.start_if_due(name, allowed, opened=tier is not None, stamp=stamp):
            with _GRAPHS_LOCK:
                _background_starts += 1
            return True
    return False


def _registered(key: str) -> StoreGraph | None:
    """The :class:`StoreGraph` registered under *key* (a database's real path),
    if one exists; never makes one."""
    with _GRAPHS_LOCK:
        return _GRAPHS.get(key)


def _due(key: str) -> bool:
    """Whether the pass would still ask the store registered under *key* (not
    registered yet, or registered and not yet asked)."""
    graph = _registered(key)
    return graph is None or graph.due_to_ask()


def _stamp_bytes(stamp: tuple) -> int:
    """The summed sizes of the files in a :func:`_files_stamp` stamp."""
    return sum(st[2] for st in stamp if st is not None)


def _last_write(stamp: tuple) -> int:
    """The later modification time (ns) in a :func:`_files_stamp` stamp of a
    database and its WAL; -1 for neither."""
    return max((st[1] for st in stamp if st is not None), default=-1)


def stop_builds() -> None:
    """End every running build child and remove its output, each on its own, so
    one that fails to end does not keep the others running. Safe to repeat.

    The normal stop calls it so the children end now and leave no file. Nothing
    depends on it running or finishing: a child it misses exits when its pipe
    closes, its result is never adopted, and the next build's start removes its
    file. Not called on Windows: the plain child there finishes its one
    build and exits.
    """
    with _GRAPHS_LOCK:
        graphs = list(_GRAPHS.values())
    for graph in graphs:
        try:
            graph.stop()
        except Exception:  # noqa: BLE001 -- the next child is still ended
            logger.warning("memory graph build of store %s not ended", graph.name, exc_info=True)


def forget_graphs() -> None:
    """Drop every cached :class:`StoreGraph`, ending its running build (tests; a
    store's removal), and the count of background builds started (tests)."""
    global _background_starts
    with _GRAPHS_LOCK:
        graphs = list(_GRAPHS.values())
        _GRAPHS.clear()
        _background_starts = 0
    for graph in graphs:
        graph.stop()
