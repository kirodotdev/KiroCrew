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

import json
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
from kiro_crew import memory_graph_forgotten as forgotten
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
from kiro_crew.memory_graph_sidecar import PLACE_BATCH, LayoutReplaced, LayoutSidecar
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
#: Fewest seconds between two reconciles a request forces (the graph tab's
#: Refresh); one asked for sooner gets the usual check.
FORCED_RECONCILE_SECS = 5.0
#: Longest wait of :meth:`StoreGraph.stop` for a pass to end at its next batch.
STOP_JOIN_SECS = 60.0
#: Seconds between the end of a pass and the start of the next one nobody
#: forced: a store written all the time asks for a pass with every request, and
#: two seconds keeps those passes from running back to back while a change still
#: lands within moments.
PASS_GAP_SECS = 2.0
#: Seconds after a pass that placed and removed nothing during which a request
#: whose store moved WITHOUT a new revision (a recall's access stamp, a vector
#: being written) asks for no pass. A busy store's recalls move its files every
#: few seconds; twenty seconds caps those empty passes at three a minute. A real
#: add, edit or forget moves the revision counter and is asked for at once.
IDLE_PASS_SECS = 20.0
#: The clock embedding progress and forced reconciles are timed on (tests
#: replace it).
_embedding_clock = time.monotonic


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


class LayoutUnsupported(RuntimeError):
    """This process's SQLite lacks what the graph's layout file needs
    (:func:`kiro_crew.memory_graph_sidecar.json_supported`)."""


#: Whether the missing-SQLite error was logged (once per process).
_unsupported_logged = False  # process-cache-ok: a one-time log line per process


def _require_sqlite() -> None:
    global _unsupported_logged
    from kiro_crew.memory_graph_sidecar import json_supported

    if json_supported():
        return
    if not _unsupported_logged:
        _unsupported_logged = True
        logger.error(
            "memory graph needs SQLite %s or newer with its JSON functions; this process has %s "
            "without them, so the graph is not served",
            ".".join(map(str, (3, 24, 0))),
            sqlite3.sqlite_version,
        )
    raise LayoutUnsupported("this SQLite cannot hold the memory graph's layout")


class _Stopped(Exception):
    """A background pass ends here: the store's graph or the gateway stopped."""


@dataclass
class _Build:
    proc: Any
    out: Path
    #: Set while a pass reconciles this build with ``_lock`` let go: nobody
    #: else finishes it meanwhile.
    finishing: bool = False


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
        #: Held for a whole upkeep pass (:meth:`_pass`) and for an adoption, so a
        #: catch-up and an adopted build never write the layout file together.
        #: Taken before ``_lock``, never after it.
        self._upkeep = threading.Lock()
        #: The background catch-up (:meth:`serve`): its thread, whether another
        #: pass is asked for (and forced), the open store it runs with, and its
        #: counts (rows placed, rows to place; None before they are known).
        self._worker: threading.Thread | None = None
        self._want = False
        self._want_force = False
        self._tier: Any = None
        self._catchup: tuple[int, int | None] | None = None
        #: When the last background pass failed (0: it did not).
        self._catchup_failed_at = 0.0
        #: Set by :meth:`stop`: no background pass starts or goes on after it.
        self._closed = False
        #: Rows the last pass placed or removed.
        self._last_changed = 0
        #: Wakes a worker waiting out PASS_GAP_SECS (a forced ask, a stop).
        self._wake = threading.Condition(self._lock)
        #: When the last pass ended (monotonic), and whether it placed or removed
        #: nothing (IDLE_PASS_SECS).
        self._last_end = -1e9
        self._last_idle = False
        #: Passes started and finished, numbered per store: a forced ask is told
        #: the number of the pass that covers it (:meth:`serve`), and the overview
        #: carries the last finished one, so Refresh waits for ITS pass.
        self._pass_started = 0
        self._pass_finished = 0

    # --- the entry points ------------------------------------------------

    def serve(
        self, tier: Any, force: bool = False, ask: bool = True, asked: list[int] | None = None
    ) -> str:
        """What a graph request does before it answers: return
        :data:`STATUS_READY` when a usable layout file exists, else
        :data:`STATUS_BUILDING` (starting the build when none runs), or
        :data:`STATUS_FAILED` while a failed build waits out its retry. Never waits
        for upkeep: when the store's files moved since the last pass, a build
        exited, the weights' day changed, or *force* (Refresh), it asks for a
        background pass (:meth:`_kick`) and answers from the file as it is.

        *ask* False (the page's progress poll) reads the state and asks for no
        pass, so a store written all the time is not caught up again for every
        poll. After a pass that placed and removed nothing, a store that moved
        with no new revision asks for no pass for :data:`IDLE_PASS_SECS`.

        Its work does not grow with the store: two stats, the layout's meta (one
        row), and the store's revision counter (one row). On a SQLite without the
        JSON functions it raises :class:`LayoutUnsupported` (logged once) instead
        of starting a build that could never be served.

        *asked*, given with *force*, gets the number of the pass that covers this
        request (:attr:`_pass_finished` reaches it once that pass ended)."""
        _require_sqlite()
        with self._lock:
            self._tier = tier
            build = self._build
            running = build is not None and build.proc.poll() is None
            exited = build is not None and not running
            if self.sidecar.meta() is None:
                if exited:
                    # Nothing is served yet, so no request answers from a file while
                    # this runs: the build is reconciled with the store and adopted
                    # here. A reconcile that fails raises, and the build stays for
                    # the next request.
                    self._finish_build(tier, datetime.now(tz=timezone.utc))
                elif build is None and not self._retry_wait():
                    self._start_build()
                if self.sidecar.meta() is None:
                    # A failed build waits out BUILD_RETRY_SECS with nothing running:
                    # say so, rather than "building" for a build that is not there.
                    if self._build is None and self._failed_at:
                        return STATUS_FAILED
                    return STATUS_BUILDING
            # A rebuild the file's own meta asks for (drift, an old version
            # mark) starts here; one for another vector width needs a scan of the
            # store, so the pass checks that.
            if build is None and not self._retry_wait() and self._needs_rebuild((), width=False):
                self._start_build()
            if not ask:
                return STATUS_READY
            now = datetime.now(tz=timezone.utc)
            moved = self._revisions_moved()
            stamp_moved = _files_stamp(self.db_path) != self._stamp
            quiet = self._last_idle and time.monotonic() - self._last_end < IDLE_PASS_SECS
            due = (
                force
                or exited
                or moved
                or self._stamp is None
                or (stamp_moved and not quiet)
                or self._weights_key != self._weight_key(tier, now)
            )
            # A pass that failed is asked again after BUILD_RETRY_SECS, or at
            # once on a forced request (Refresh, Retry).
            if due and (
                force
                or not self._catchup_failed_at
                or time.monotonic() - self._catchup_failed_at >= BUILD_RETRY_SECS
            ):
                self._kick(force)
                if asked is not None:
                    # The next pass to start covers this ask: one that runs now
                    # read its plan before it.
                    asked.append(self._pass_started + 1)
            return STATUS_READY

    def catch_up_state(self) -> dict:
        """The background pass as the overview reports it: ``{"done", "total"}``
        while one runs (``total`` None until the rows to place are counted),
        ``{"failed": True}`` when the last one failed, else empty. A pass that
        waits out :data:`PASS_GAP_SECS` is reported as running, with no count."""
        with self._lock:
            if self._catchup is not None:
                done, total = self._catchup
                return {"done": done, "total": total}
            return {"failed": True} if self._catchup_failed_at else {}

    def passes_finished(self) -> int:
        """The number of the last finished pass of this store (0: none yet)."""
        return self._pass_finished

    def wait_for_due_pass(self, timeout: float) -> None:
        """Wait, at most *timeout* seconds, for the pass running or asked for now
        to end. A box count read after it names the layout that pass leaves, so the
        box's hand-off (which needs that exact layout) is not refused as stale."""
        end = time.monotonic() + timeout
        with self._lock:
            due = self._pass_started + (1 if self._want else 0)
            while self._pass_finished < due and self._worker is not None:
                left = end - time.monotonic()
                if left <= 0:
                    return
                self._wake.wait(left)

    def refresh(self, tier: Any, now: datetime | None = None, force: bool = False) -> str:
        """Run one upkeep pass now and return its status (:data:`STATUS_FAILED`
        when there is no layout and the last build failed): the background pass's
        own work, inline. Blocking (it can take seconds on a large store): for
        the background thread, tests and the command line, never a request."""
        with self._upkeep:
            return self._pass(tier, now, force)

    def _retry_wait(self) -> bool:
        return bool(self._failed_at) and _retry_clock() - self._failed_at < BUILD_RETRY_SECS

    def _kick(self, force: bool) -> None:
        """Ask for a background pass; start its thread when none runs. Called
        with ``_lock`` held. A pass asked for while one runs is run once after
        it, so a change that landed during a pass is not lost."""
        self._want = True
        self._want_force = self._want_force or force
        if self._worker is not None:
            # A worker waiting out the gap takes a forced ask at once.
            self._wake.notify_all()
            return
        if self._closed or shutdown_event.is_set():
            return
        # Reported from this answer on, so a Refresh's first poll already sees it.
        self._catchup = (0, None)
        worker = threading.Thread(
            target=self._upkeep_loop, name=f"memory-graph-upkeep-{self.name}", daemon=True
        )
        self._worker = worker
        worker.start()

    def _take_work(self, me: threading.Thread) -> tuple[bool, Any] | None:
        """The next pass's ``(force, tier)``, or None when there is none, in which
        case this worker stops being the store's: both in ONE hold of ``_lock``,
        so an ask that comes as the worker ends finds no worker and starts one.
        A pass nobody forced waits out :data:`PASS_GAP_SECS` from the last one."""
        with self._lock:
            while True:
                if not self._want or self._closed or shutdown_event.is_set():
                    if self._worker is me:
                        self._worker = None
                        self._catchup = None
                    return None
                wait = PASS_GAP_SECS - (time.monotonic() - self._last_end)
                if self._want_force or wait <= 0:
                    break
                # The asked pass is due: it is reported, so a page polls for its end.
                self._catchup = (0, None)
                self._wake.wait(wait)
            self._want = False
            force, self._want_force = self._want_force, False
            self._catchup = (0, None)
            self._pass_started += 1
            return force, self._tier

    def _upkeep_loop(self) -> None:
        me = threading.current_thread()
        while (work := self._take_work(me)) is not None:
            force, tier = work
            failed = False
            try:
                with self._upkeep:
                    self._pass(tier, None, force)
            except _Stopped:
                failed = True
            except LayoutReplaced:
                # Another graph or build replaced the file under this pass: its
                # batch wrote nothing; the next pass plans against the new file.
                failed = True
                logger.info(
                    "memory graph upkeep of store %s: layout replaced, batch dropped", self.name
                )
                with self._lock:
                    self._stamp = None
            except LayoutUnsupported:
                failed = True
            except Exception:  # noqa: BLE001 -- reported on the overview, retried later
                failed = True
                logger.warning("memory graph upkeep of store %s failed", self.name, exc_info=True)
                with self._lock:
                    self._catchup_failed_at = time.monotonic()
                    # No stamp: the next pass reconciles again, whatever its
                    # stamps and forced window say, so a failure is never
                    # marked recovered without the work being redone.
                    self._stamp = None
            else:
                with self._lock:
                    self._catchup_failed_at = 0.0
            finally:
                with self._lock:
                    self._last_end = time.monotonic()
                    self._last_idle = not failed and self._last_changed == 0
                    self._pass_finished = self._pass_started
                    self._wake.notify_all()

    def _check_stop(self) -> None:
        """Raise :class:`_Stopped` once :meth:`stop` or the gateway's stop was
        asked for: a pass checks between its batches."""
        if self._worker is threading.current_thread() and (self._closed or shutdown_event.is_set()):
            raise _Stopped

    def _counted(self, done: int, total: int | None) -> None:
        # One attribute write, with no lock: a request that adopts the first
        # build reconciles it with ``_lock`` already held, and this runs inside it.
        if self._worker is threading.current_thread():
            self._catchup = (done, total)

    def _pass(self, tier: Any, now: datetime | None, force: bool) -> str:
        """One upkeep pass, with ``_upkeep`` held: adopt a finished build, start
        a full build when one is due, then bring the file up to date with the
        store (place, remove, weights). ``_lock`` is held only for moments."""
        _require_sqlite()
        self._last_changed = 0
        with self._lock:
            # The clock is read with the store lock held, so a pass that read an
            # older day cannot write its weights after one that read a newer day.
            now = now or datetime.now(tz=timezone.utc)
            # While a build runs, a usable older file keeps serving and
            # reconciling; the finished build is reconciled before it is adopted.
            building = self._build is not None and not self._finish_build(tier, now, unlocked=True)
        stamp = _files_stamp(self.db_path)
        # The width check scans the store (two grouped counts): here, never in a request.
        if not building and not self._retry_wait() and self._needs_rebuild(stamp):
            with self._lock:
                if self._build is None:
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
        # reconcile: the graph tab's Refresh asks for one.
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
        object a graph read passes, for the reconcile before adoption; None for a
        store not open in this process, whose first graph read reconciles it.

        With no *tier*, a build that would be adopted is left to the next graph
        read once a read has reconciled this store in this process: that read's
        answer may still be in flight, outside this lock, and must not be handed
        a file nobody reconciled. :meth:`_finish_build` decides that from the one
        exit status it reads. The next read adopts and reconciles it, with its
        tier. A failed exit is finished here at once.

        While a catch-up pass runs (it holds ``_upkeep``), nothing is finished
        here: that pass, or the next one, adopts the build. An adopted build is
        reconciled by a background pass asked for here when *tier* is given."""
        if not self._upkeep.acquire(blocking=False):
            return False
        try:
            with self._lock:
                finished = self._build is not None and self._finish_build(tier, now, unlocked=True)
                if finished and tier is not None and self.sidecar.meta() is not None:
                    self._tier = tier
                    self._kick(False)
                return finished
        finally:
            self._upkeep.release()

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
        # The same guard as a request's: a build this SQLite could never serve
        # is not started (logged once).
        try:
            _require_sqlite()
        except LayoutUnsupported:
            return False
        attempt = f"{os.getpid()}.{secrets.token_hex(8)}" if tied else os.getpid()
        out = self.sidecar.path.with_name(building_name(attempt))
        # A build an earlier attempt started and never adopted (a restart or a
        # crash mid-build) left its work file: drop every such file, whatever
        # attempt named it, before writing a new one.
        _drop_unadopted_builds(self.sidecar.path.parent)
        self._build = _Build(gl.spawn_rebuild(self.db_path, out), out)
        return True

    def _finish_build(self, tier: Any, now: datetime, unlocked: bool = False) -> bool:
        """True once no build is running (adopting a finished one first).

        *unlocked*, from a caller that holds ``_upkeep``: ``_lock`` is let go
        while the build is reconciled, so requests answer from the served file
        meanwhile, and taken again to adopt it, only if it is still this build."""
        assert self._build is not None
        build = self._build
        # The one read of the child's state in this lock hold: every decision
        # below uses this value.
        rc = build.proc.poll()
        if rc is None or build.finishing:
            return False
        if tier is None and self._stamp is not None and rc == 0 and build.out.exists():
            # Held for the next read, which reconciles and adopts it with its tier.
            return False
        _close_pipe(build.proc)
        # Only exit 0 on this gateway's own process handle is adopted: a watcher
        # that sees the gateway gone exits OWNER_GONE_EXIT, so a half-written file
        # is never served.
        if rc == 0 and build.out.exists():
            # The child tied to the gateway files its own time in the built
            # file's meta (kiro_crew.memory_graph_build_child). The plain child
            # on Windows files none: its file is not read for it, and logs no line.
            tied = memory_graph_files.child_tied_to_gateway()
            built_file = LayoutSidecar(build.out)
            built = (built_file.meta() or {}) if tied else {}
            timed = gl.BUILD_SECONDS in built
            # The built file's size, read before the reconcile writes to it.
            size = build.out.stat().st_size if timed else 0
            # No open store to reconcile with (its decay settings make the
            # weights): no stamp, so the first graph read reconciles.
            stamp = None
            if tier is not None:
                # Before it is served: reads run outside this lock. Kept until then,
                # so a failure is retried on this file. Stamp first, so a write
                # during the reconcile is reconciled by the next read.
                stamp = _files_stamp(self.db_path)
                if not unlocked:
                    self._reconcile(tier, now, built_file)
                else:
                    build.finishing = True
                    self._lock.release()
                    try:
                        self._reconcile(tier, now, built_file)
                    finally:
                        self._lock.acquire()
                        build.finishing = False
                    if self._build is not build:
                        # Stopped meanwhile (:meth:`stop`): nothing is adopted.
                        return True
            self.sidecar.adopt(build.out)
            self._build = None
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
            self._stamp = stamp
        else:
            self._build = None
            logger.warning("memory graph build for store %s exited %s", self.name, rc)
            self._failed_at = _retry_clock()
            _remove_output(build.out)
        return True

    def wait_for_build(self, timeout: float) -> None:
        """Block until a running build exits (tests and the CLI)."""
        build = self._build
        if build is not None:
            build.proc.wait(timeout=timeout)

    def wait_for_upkeep(self, timeout: float) -> None:
        """Block until no background pass runs or is asked for (tests and the CLI)."""
        deadline = time.monotonic() + timeout
        while (worker := self._worker) is not None and time.monotonic() < deadline:
            worker.join(timeout=max(0.0, deadline - time.monotonic()))

    def stop(self) -> None:
        """End a running build and remove its half-written file, with its journal
        off Windows (:func:`_remove_output`). Also ends the background upkeep
        for good: its pass stops at its next batch and is joined, and no pass
        starts after this (:meth:`refresh`, inline, still runs)."""
        with self._lock:
            self._closed = True
            self._want = False
            worker = self._worker
            # A worker waiting out the gap between passes ends now.
            self._wake.notify_all()
        if worker is not None and worker is not threading.current_thread():
            # A pass checks for the stop between batches of PLACE_BATCH rows.
            worker.join(timeout=STOP_JOIN_SECS)
            if worker.is_alive():
                logger.warning("memory graph upkeep of store %s did not stop", self.name)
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

    def _reconcile(self, tier: Any, now: datetime, layout: LayoutSidecar | None = None) -> None:
        """Place rows *layout* lacks or that gained a vector; drop forgotten rows.
        *layout* is the served file (the default), or a finished build before its
        adoption. Every write carries the build this plan was made against
        (``memory_graph_sidecar.same_build``)."""
        layout = layout or self.sidecar
        meta = layout.meta()
        if meta is None:
            return
        planned = meta["built_at"]
        # The counter first: a commit after it moves the counter past what is
        # recorded here, so the next look reconciles again.
        db = _connect_ro(self.db_path)
        try:
            seq = _revision_seq(db, self._seq)
        finally:
            db.close()
        # Read before the plan, like the counter: a forget after them is not in
        # this pass's removals, so replies keep leaving it out until the next one.
        marks = forgotten.store_marks(self.db_path)
        # The comparison runs inside SQLite (the store attached to the layout
        # file), ONCE per pass: only counts, the ids to remove and the ids of the
        # rows to place come back.
        unembedded, gone, todo = layout.catch_up_plan(self.db_path)
        if self._unembedded is not None and unembedded < self._unembedded:
            self._embedded_at = _embedding_clock()
        self._unembedded = unembedded
        total = len(todo)
        self._counted(0, total)
        if gone:
            layout.remove(gone, built_at=planned)
        # An edited row's old words name nothing any more (its sources go first,
        # before placing it again keeps it in its topic).
        layout.drop_edited_name_sources(self.db_path, built_at=planned)
        # New rows, and rows whose vector appeared or changed, PLACE_BATCH at a
        # time: each batch's vectors and tags are read from the store and placed
        # outside the layout file's lock, which only the batch's writes take, so
        # a reader waits for one batch's writes at most. A row written during the
        # pass waits for the next pass, which that write asks for.
        # A file built before slot counts were kept gets them once, so the
        # placements below take free slots on it too.
        layout.ensure_slots(built_at=planned)
        # A file built without the index a box select by disc reads gets it once.
        layout.ensure_disc_index(built_at=planned)
        for at in range(0, total, PLACE_BATCH):
            self._check_stop()
            layout.place(
                layout.items_for(self.db_path, todo[at : at + PLACE_BATCH]), built_at=planned
            )
            self._counted(min(at + PLACE_BATCH, total), total)
        self._last_changed = len(gone) + total
        self._correct_misplaced(planned, layout)
        # shortcut: a write that bypasses this build's memory writers (no revision
        # row) is not seen here; the tab shows it at the next Refresh, which
        # forces a reconcile.
        # "No re-read while nothing a person can see changed" holds for a store
        # whose revision counter can be read. A store without one (its
        # memory_revisions table could not be made) has every reconcile counted
        # as a change, so the tab reads it again after each reconcile. A
        # reconcile runs when the store's files changed, on a forced one
        # (Refresh) or before a finished build
        # is adopted, never on a timer.
        layout.note_content(None if seq is None else str(seq), built_at=planned, forget_marks=marks)
        self._seq = seq
        self._refresh_weights(tier, now, planned, layout)

    def _correct_misplaced(self, planned: object, layout: LayoutSidecar) -> None:
        """Once per build, after the placements: every dot off its topic's slots
        or on a slot another dot holds moves to a free slot of its own topic
        (:meth:`LayoutSidecar.misplaced_plan`); every other dot stays. Reported
        through the same counts as placing, PLACE_BATCH dots per write."""
        if not layout.correction_due():
            return
        # The build this pass planned on, never a mark read again here.
        mark = planned
        moves, grown = layout.misplaced_plan(built_at=planned)
        total = len(moves)
        self._counted(0, total)
        at = 0
        while True:
            self._check_stop()
            part = moves[at : at + PLACE_BATCH]
            last = at + PLACE_BATCH >= total
            # The grown discs go with the first write, the build's mark with the last.
            layout.apply_moves(
                part, grown if at == 0 else {}, mark if last else None, built_at=mark
            )
            at += PLACE_BATCH
            self._counted(min(at, total), total)
            if last:
                break
        self._last_changed += total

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

    @staticmethod
    def _weight_key(tier: Any, now: datetime) -> tuple:
        return (
            _weight_day(now).date().isoformat(),
            getattr(tier, "_decay_default", None),
            tuple(sorted(getattr(tier, "_decay_by_tag", {}).items())),
        )

    def _refresh_weights(
        self, tier: Any, now: datetime, built_at: object = None, layout: LayoutSidecar | None = None
    ) -> None:
        layout = layout or self.sidecar
        from kiro_crew import memory_decay
        from kiro_crew.vector_memory_runtime.episodic_search import recall_weight

        # A V2 store does not fade experiences, so none of them fades here either.
        fades = memory_decay.applies(tier)
        # Ages counted from the day's start, not this instant: every row's age
        # moves together at the UTC day change, so a reconcile inside one day
        # (a recall's access stamp moves the store's files) changes no weight.
        day = _weight_day(now)
        if not fades:
            # Every experience weighs 1.0: one statement, whatever the store's size.
            layout.set_uniform_weight("episode", 1.0, built_at=built_at)
            self._weights_key = self._weight_key(tier, now)
            return
        db = _connect_ro(self.db_path)
        try:
            # The rows recall weighs, as one aggregated value (one step, see
            # memory_graph_sidecar._one); the weights are recall's own formula.
            raw = db.execute(
                "SELECT json_group_array(json_object('id', CAST(id AS TEXT), 'importance', "
                "importance, 'tags', tags, 'created_at', created_at)) "
                "FROM episodic_memories WHERE is_deleted = 0"
            ).fetchone()[0]
        finally:
            db.close()
        weights = {str(row["id"]): recall_weight(tier, row, day) for row in json.loads(raw)}
        layout.set_weights(weights, built_at=built_at)
        self._weights_key = self._weight_key(tier, now)


def node_labels(
    db_path: Path, nodes: list[dict], on_read: Callable[[int], None] = lambda _n: None
) -> dict[str, str]:
    """The full label text per node, read from the store: an experience's text,
    a lesson's rule, a fact's ``key = value``. Unredacted and uncut: the route
    redacts the whole text first and then cuts it to :data:`~kiro_crew.memory_graph_files.LABEL_CHARS`, so a
    secret that straddles the cut is never left half-redacted. *on_read* hears
    how many nodes were looked up after each batch.

    Live rows only: the layout can still hold a node whose memory was forgotten
    since (the catch-up removes it in the background), and that node gets no
    text."""
    from kiro_crew.vector_memory_runtime.lessons import _lesson_display_text

    epi = [n["id"] for n in nodes if n["kind"] == "episode"]
    sem = [n["id"] for n in nodes if n["kind"] != "episode"]
    out: dict[str, str] = {}
    db = _connect_ro(Path(db_path))
    try:
        # One aggregated value per 500 ids (see memory_graph_sidecar._one).
        for s in range(0, len(epi), 500):
            part = epi[s : s + 500]
            q = (
                "SELECT json_group_array(json_array(CAST(id AS TEXT), text)) FROM episodic_memories "
                f"WHERE is_deleted = 0 AND id IN ({','.join('?' * len(part))})"
            )
            for rid, text in json.loads(db.execute(q, part).fetchone()[0]):
                out[str(rid)] = str(text or "")
            on_read(s + len(part))
        for s in range(0, len(sem), 500):
            part = sem[s : s + 500]
            q = (
                "SELECT json_group_array(json_array(CAST(key AS TEXT), value_json)) "
                f"FROM semantic_memory WHERE is_deleted = 0 AND key IN ({','.join('?' * len(part))})"
            )
            for key, raw in json.loads(db.execute(q, part).fetchone()[0]):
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
        graphs = list(_GRAPHS.items())
    # Stopped BEFORE they leave the registry: until then a lookup of the same
    # store finds this (stopped) graph, so no second graph and no second pass
    # can work on one layout file beside a pass that is still ending.
    for _key, graph in graphs:
        graph.stop()
    with _GRAPHS_LOCK:
        for key, graph in graphs:
            worker = graph._worker
            if worker is not None and worker.is_alive():
                # Its pass did not end within the stop's wait: the entry stays,
                # so no second graph is made for that file beside it.
                logger.warning("memory graph of store %s kept: its pass has not ended", graph.name)
                continue
            if _GRAPHS.get(key) is graph:
                del _GRAPHS[key]
        _background_starts = 0
