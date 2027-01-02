"""Eager folding: an EAGER fold is advanced when its entry lands, not when it is read.

TWO FAMILIES, ONE WORKER. A SLOT-keyed fold joins every unit a slot ran under; a
SESSION-keyed fold reads one unit's own file. Each has its own warm memo in
:mod:`~kiro_crew.crew_log.projection` and this worker drives both from the same wake:
the wake names the unit, a slot fold is advanced for the slot that unit's entry belongs
to, and the unit's session folds are advanced for the unit itself
(:func:`~kiro_crew.crew_log.projection.fold_session_warm`).

WHY THIS EXISTS. A slot-keyed fold is answered by walking every line of every unit the
slot ran under, because the fold interprets one entry type and the file is mostly
message bodies (:func:`~kiro_crew.crew_log.projection.fold_slot_warm` says this at
length). The warm memo removed the repeat of that walk, but never the first one, and a
dashboard reading the work board on a timer pays it on every cold cell. The value it
wants is a function of entries this process has just written, so it can be folded then
-- and the read becomes a memo lookup.

WHAT IS ON THE APPEND PATH. One :meth:`queue.Queue.put_nowait`, and one
:func:`~kiro_crew.config.paths.data_home` call to stamp the wake with the committing
thread's home (a memo hit after the append that resolved it). Not the slot lookup,
not the fold, not the frame: those are the worker's, because each of them reads a file
or builds a value and the thread that just committed an entry is either the event loop
or the one writer thread every session's appends are serialized through. A wake whose key
is already queued is merged into that entry (the newest seq wins) and takes no slot. A
full queue of DISTINCT keys DROPS and counts (:func:`dropped_wakes`) rather than waiting, for the reason the
emitter gives about its own buffer: a slow consumer must cost currency, never turn
latency. Dropping is safe because the fold is not the record -- the log is -- so a
dropped wake leaves the memo behind the file and the next READ carries it forward,
which is exactly the lazy behaviour that was there before.

WHAT THE WORKER RUNS. :func:`~kiro_crew.crew_log.projection.read_slot_projection` for a
slot fold and :func:`~kiro_crew.crew_log.projection.fold_session_warm` for a session's,
the same calls the dashboard routes make. Not a second folding path: the rules a slot fold
has to enforce about continuing a cell -- a changed unit list, a recreated unit, an
earlier unit that grew, a rewritten prefix -- are stated once over there, and a rule
missing from a copy here would be a wrong record rather than a slow one. It also
resolves the unit list through the fold's OWNER, which is what makes the value the
eager path stores equal to the one a reader would have folded.

WHAT IT PUBLISHES, AND WHAT MADE THAT POSSIBLE. An advanced fold is published on
:mod:`kiro_crew.crew_log.bus` as a ``FoldAdvanced(scope, key, fold, revision, value,
seq)``, one per coalesced batch per fold it moved (a ``work`` event carries a delta
and no value; see :func:`_delta_event`). Through a bus and not to a named consumer, because this value has
several consumers coming and this module must know about none of them; the dashboard's WS
exporter subscribes where the dashboard state exists, and the conductor pull-forward
(:mod:`kiro_crew.conductor_wake`) subscribes where the loops it fires exist. The ``work``
fold's event is how a conductor learns its worker wrote: the event's key is the
conductor's own board, so that subscriber reads no binding and this module names no
conductor.

The first version of this module deliberately published NOTHING, and the obstacle was real:
a slot fold's ``last_seq`` is the NEWEST unit's own seq by contract, and conductor units are
folded before worker units -- so a conductor-side change on a board with any worker bound
leaves that number unmoved, and any client rule that ordered frames by it would discard the
changed value. What was missing was a monotonic per-(slot, fold) revision that the read path
and the event share. :func:`~kiro_crew.crew_log.projection.fold_slot_warm_revised` is that
contract: the process that folds mints the number, it is never read off a file, and a cell
carried forward unchanged keeps it -- so the consumer rule is "keep the highest revision per
(slot, fold), discard anything lower" and an idle board produces no event at all.

A DROPPED PUBLISH IS STILL SAFE, which is the property the dropped WAKE already had and the
one this must not spend. A subscriber that raises, a full socket, a client that reconnects:
each leaves the memo ahead of the consumer, and the next lazy read serves the current value.
The publish is currency, never the record.

WHAT IT IS NOT. A second place a slot fold's durability lives. A session fold has its
savepoint beside the unit's file; a slot fold has its own savepoint beside the slot's
NEWEST unit (``kiro_crew.crew_log.checkpoint.SLOT_CHECKPOINT_DIR``), admitted on the
same conditions the warm memo already checks before trusting a continuation
(``_continuable`` and ``_folded_prefix_holds`` in
:mod:`~kiro_crew.crew_log.projection_slot_memo`). Either way, a restart finds this
process's in-memory memo empty and resumes from THAT savepoint rather than folding the
whole unit vector cold -- this module owns neither file, it only drives the read path
that reads them, and :func:`~kiro_crew.session_ledger._fold_checkpoint` already says so
about the same cell.
"""

from __future__ import annotations

import asyncio
import importlib
import logging
import queue
import sys
import threading
import time
import traceback
from collections import OrderedDict
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Final, NamedTuple

from kiro_crew.config import paths as _paths
from kiro_crew.crew_log.errors import CrewLogError
from kiro_crew.edition_locks import runtime_fabric_on

logger = logging.getLogger(__name__)

#: DISTINCT wakes held between the append path and the worker: one per (home, unit, board,
#: type), because a wake for a key that is already queued is merged into it at enqueue time
#: (:func:`_enqueue`) and takes no slot. So a burst of appends to one unit costs one slot
#: however long the worker stands still; what fills the queue is the number of different
#: keys, and the busiest 30 minutes measured on a real gateway held under 1,000 of them.
#: Still a bound and not a promise: a worker that has STOPPED must not grow memory with the
#: number of units, so a new key past this drops and counts (:func:`dropped_wakes`).
QUEUE_LIMIT: Final[int] = 4096


#: Entry type that ends a unit, and with it the reason to hold its slot warm.
_CLOSED_TYPE: Final[str] = "session/closed"

#: The entry types a SLOT fold answers to, plus the closer. Not a filter on the append
#: path -- every committed entry wakes, see :func:`note_commit` -- but the set a test
#: derives from ``EAGER_SLOT_FOLD_NAMES``, so a slot fold whose type is named nowhere a
#: reader can find it fails CI rather than looking lazy.
_WAKE_TYPES: Final[frozenset[str]] = frozenset(
    {
        _CLOSED_TYPE,
        "work/recorded",
        # The project report reads the charges the gateway relays into a board's log.
        "work/charged",
        "panel/published",
        "ledger/recorded",
        "dashboard/agentic_value",
        "dashboard/agentic_refused",
        "dashboard/goal_recorded",
        "dashboard/waiting_changed",
        "dashboard/custom_value",
        "dashboard/custom_failed",
        # The ``objects`` fold: what gateway code last read about an outside object.
        "object/observed",
        # The ``workers`` fold: a crewmate's creates, and each worker's own turns,
        # replies and end, which it reads from the worker's log and routes to the
        # crewmate's cell (:func:`_creator_slot`).
        "session/spawned",
        "session/released",
        "session/adopted",
        "turn/started",
        "message/received",
        "message/sent",
        # The project report's fold costs each task by its worker's spend, so it reads
        # the opener that names a unit's session and the three closers that carry a
        # charge. The widest set here, and the reason is that the spend is in the
        # worker's own entries and nowhere else.
        "session/opened",
        "turn/completed",
        "subagent/completed",
        "subagent/failed",
        "background/completed",
    }
)

#: The slot fold whose cell lives under the creating session's slot, not the entry's.
_WORKERS_FOLD: Final[str] = "workers"


#: How long the worker waits for a wake before looping, so a stop is noticed.
_POLL_SECONDS: Final[float] = 0.5

#: Set between a test caller's teardown and the next one's setup, where a wake can only be
#: a leak. See :func:`retire_for_tests`.
_retired = threading.Event()


class _Wake(NamedTuple):
    """One committed entry, as the append path describes it in one tuple.

    ``board`` is the slot whose fold this entry belongs to, and it has to be carried
    rather than derived. A unit's HEADER names the slot that unit ran under, which for a
    conductor's own entry is the board -- but a worker's ``work/recorded`` names the
    CONDUCTOR's board in its own ``slot`` field, and the gateway writes the board's own
    copy of it into the conductor's unit. Resolving the header for the worker's copy
    would advance the worker's own board rather than the one a dashboard reads. The
    emitter holds the entry, so it is the one place the board is free to read; empty means
    "the unit's header names it", which is true of every type that carries no board of its
    own.

    ``seq`` is carried so a wake is self-describing in a log line and so the worker can
    tell a wake it has already folded past from one it has not, without opening the file.

    ``home`` is the data home the committing thread resolved. The worker folds the wake
    with that home pinned (:func:`~kiro_crew.config.paths.run_with_data_home`), so nothing
    the fold calls reads ``KIROCREW_HOME`` on the worker's thread. It travels with each
    wake rather than once per thread because the worker outlives any one caller.
    """

    unit_id: str
    entry_type: str
    seq: int
    board: str = ""
    home: "Path | None" = None


#: A coalesced wake's key, ``(home, unit, board, type)``, and a closer's, ``(home, unit)``.
_WakeKey = tuple["Path | None", str, str, str]
_CloserKey = tuple["Path | None", str]


#: Put on the queue by :func:`stop_for_tests` to wake a worker parked in ``get``. A
#: ``threading.Event`` cannot interrupt a blocking ``Queue.get``, so setting the stop flag
#: alone leaves the worker waiting out its poll interval and the join waiting with it. This
#: is not a wake and carries no entry: :func:`_await_wake` answers ``None`` for it, which
#: sends the loop back to its stop check.
#:
#: A ``_Wake`` rather than a bare ``object()`` so the queue stays typed, and recognised by
#: IDENTITY rather than by value -- and even read by value it names no unit, which the
#: folder already skips.
_STOP_SENTINEL: Final[_Wake] = _Wake("", "", 0, "")

_lock = threading.Lock()
_queue: "queue.Queue[_Wake] | None" = None
_worker: "threading.Thread | None" = None
_stopping = threading.Event()
_dropped = 0
#: Wakes ENQUEUED, and wakes whose batch has finished folding. :func:`drain` waits for
#: the two to meet.
#:
#: Counted on the PUT side rather than when the worker takes one, and that is the whole
#: correctness of the wait. A take and the counter that records it cannot be made atomic
#: with respect to a reader without holding a lock across a blocking ``get``, so a
#: waiter comparing "queue empty" against a taken-count can land in the window where the
#: wake has left the queue and nothing has recorded it -- and report a fold as finished
#: before it started. A wake counted at ``put_nowait`` is already counted before any
#: caller can call :func:`drain`, so that window does not exist.
_queued = 0
_settled = 0
_progress = threading.Condition()
#: The newest wake per key that is on the queue right now, and how many later wakes merged
#: into it. Written under ``_progress``; the worker pops a key as it takes that key's queue
#: entry, so the table never holds a key the queue does not.
_pending: "dict[_WakeKey, list[Any]]" = {}
#: When the worker took the batch it is folding, or ``None`` between batches. Read by the
#: drop warning, so the next stall says how long the worker has stood in one batch.
_batch_since: "float | None" = None
#: The ``_batch_since`` a stall was last reported for, so one stuck batch logs once.
_stall_reported: "float | None" = None
#: How long one batch may run before the next append logs the worker's stack. A batch over a
#: real board takes milliseconds; one that has run this long is stuck in a call worth naming.
_STALL_SECONDS: Final[float] = 60.0

#: Held by the worker across each batch, and by a removal across its unlinks.
#:
#: A fold READS unit files, and on Windows a file that any handle has open cannot be
#: unlinked: a removal that ran mid-fold left the segment it was reading behind, a partial
#: delete. The savepoint WRITE is already safe -- it is taken under the unit's lease, which a
#: removal holds ``sole`` -- but a read takes no lease, so this is the one handle the
#: removal could not see. See :func:`paused`.
_fold_gate = threading.Lock()

#: The longest a removal off the event loop waits for a batch in flight to finish.
#: Generous next to a batch over a real board, short enough that a wedged worker
#: cannot hold a delete. On the loop the wait is one attempt, since a sleep there stalls
#: every session.
_PAUSE_SECONDS: Final[float] = 5.0


def _log_exc(level: int, message: str, *args: Any) -> None:
    """Log *message* with the exception RENDERED TO TEXT, never as a traceback object.

    The package's rule, and it binds here harder than it looks. A record carrying the
    traceback carries its frames, those frames reach their callers through ``f_back``,
    and every call this module makes into the fold surface runs through frames that bind
    an open ``CrewLog`` -- whose write lease is released by a finalizer when the handle
    is dropped. A record-keeping handler holding one such record would hold that handle,
    and its lease, for as long as it kept the record.
    ``store.log_exception_text`` renders the traceback and retains no frame.

    The import is function-local for the same reason :func:`_projection` is: this module
    must not pull the storage package onto the gateway's boot path.
    """
    try:
        # boot-path import gate, not style: see this module's docstring and ``_projection``.
        from kiro_crew.crew_log.store import log_exception_text

        log_exception_text(logger, level, message, *args)
    except Exception:  # pragma: no cover - logging must never be the failure
        logger.log(level, message, *args)


def _projection() -> Any:
    """The projection module, imported on first use.

    Function-local for the reason ``emit`` gives about the whole storage package: this
    module is reachable from the gateway's boot path and the fold surface is not, so the
    import is paid by the first process that actually commits an eager entry.
    """
    # boot-path import gate. ``import kiro_crew.crew_log.eager`` loads NEITHER
    # ``projection`` NOR ``store``, which is the property this buys and the one a test
    # can check; a module-level import here would put the whole fold surface on the
    # gateway's boot path, which AUTOSDE's no-new-work-on-gateway-boot-path rule forbids
    # and which ``emit._crew_log`` exists to prevent for the same package.
    from kiro_crew.crew_log import projection

    return projection


# --------------------------------------------------------------------------- #
# The append path's whole share
# --------------------------------------------------------------------------- #


def note_commit(unit_id: str, entry_type: str, seq: int, board: str = "") -> None:
    """Tell the worker *unit_id* committed an entry of *entry_type* at *seq*.

    *board* is the slot whose fold the entry belongs to, when the entry names one of its
    own (see :class:`_Wake`). Left empty, the unit's header decides -- which is right for
    every type that has no board field and wrong for a worker's report, so the emitter
    passes it wherever the entry carries it.

    The ONE call the append path makes, and it is one ``put_nowait`` and one
    ``data_home()`` call for the wake's home. That call is a memo hit after the append
    that just resolved the home; on a miss it resolves the home as the append did, and
    if it raises the wake carries no home and the worker folds it under the home its
    own thread resolves. It never blocks and never raises: a caller that has just
    committed an entry has already done the thing that mattered, and a failure to tell
    a cache about it must not reach that caller.

    EVERY TYPE WAKES. Two session folds consume the whole vocabulary -- ``status`` counts
    every entry and keeps the newest time, ``class`` records each seq so a gap reads as
    damage -- so a type filter here would pass everything and cost a lookup to say so.
    The worker sorts a wake into the folds it moves, and coalescing makes a turn's burst
    of entries one fold per (unit, fold) rather than one per entry.
    """
    if not unit_id or not entry_type:
        return
    try:
        if _retired.is_set():
            # Retired means a caller has torn its crew log down and the home it folded
            # against is going away; a wake arriving now is a leak, not a request
            # (:func:`retire_for_tests`).
            return
        home: "Path | None"
        try:
            home = _paths.data_home()
        except Exception:  # an unresolvable home must not lose the wake
            home = None
        try:
            _enqueue(_Wake(unit_id, entry_type, int(seq), board, home))
        except queue.Full:
            _count_drop(unit_id, entry_type)
        # On the drop path too: a worker stuck long enough to fill the queue is the case
        # whose stack matters most.
        _report_stalled_batch()
    except Exception:  # pragma: no cover - the append path must not see this
        _log_exc(logging.DEBUG, "crew log eager wake for %s/%s was lost", unit_id, entry_type)


def _enqueue(wake: _Wake) -> None:
    """Put *wake* on the queue and count it, in that order, under the progress lock.

    The count has to be taken while the put is still uncontested: a waiter that saw the
    queue grow without the count moving would read the wake as already folded.

    The fence is re-checked HERE, inside ``_progress``, not only at ``note_commit``'s
    entry. A wake that passed that entry check in the few bytecodes before
    ``retire_for_tests`` set the latch is still on its way in, and the reset that zeroes
    ``_queued`` also takes ``_progress`` -- so without this re-check the stale
    ``_queued += 1`` could land AFTER the reset and leave a count no worker will ever
    settle (``_ensure_worker`` refuses to restart under the fence), which a later
    ``drain`` reads as never reaching parity. Taking the decision under the same lock the
    reset holds makes "count this wake" and "zero the counters" mutually exclusive: the
    late wake is either counted before the reset (and then zeroed with everything else)
    or dropped after it. No new state, and no lock held across the worker join.

    The fence flag is not enough on its own. ``_retired.is_set()`` asks whether teardown
    has happened; it does not ask whether the ``pending`` queue this call is holding is
    still the live one. A wake that captured ``pending`` from ``_ensure_worker`` and then
    paused can resume after a WHOLE test cycle has turned over -- teardown reset
    ``_queue`` and the next setup CLEARED ``_retired`` again -- so the flag reads False
    at the moment the resumed wake re-checks it, and it lands its ``put`` + ``_queued +=
    1`` on the orphaned old queue while incrementing the NEW test's counter. That count
    settles against a queue no worker drains, so a later ``drain`` never reaches parity.
    The identity check closes exactly that window: it compares the queue we hold against
    the live one rather than re-asking a flag that has since been cleared, which the flag
    can never do however the set/clear is ordered.
    """
    global _queued
    pending = _ensure_worker()
    key = (wake.home, wake.unit_id, wake.board, wake.entry_type)
    with _progress:
        if _retired.is_set() or pending is not _queue:
            return
        held = _pending.get(key)
        if held is not None:
            # This key is already queued: keep the newest seq and take no slot. Counted as a
            # wake all the same, so :func:`drain` settles the merged ones too.
            if wake.seq >= held[0].seq:
                held[0] = wake
            held[1] += 1
            _queued += 1
            return
        # Recorded BEFORE the put: the worker takes entries without this lock, and an
        # entry it took before its key was recorded would leave a merge target no queue
        # entry points at.
        _pending[key] = [wake, 0]
        try:
            pending.put_nowait(wake)
        except queue.Full:
            del _pending[key]
            raise
        _queued += 1


def _report_stalled_batch() -> None:
    """Log the worker thread's stack once per batch that has run past :data:`_STALL_SECONDS`.

    Called from the append path, so it is two reads and a comparison until a batch is stuck.
    It runs here and not on a timer because a stuck worker is only a problem while appends
    keep arriving, and each one is a free chance to look. The stack is rendered to text and
    the frame dropped, for the reason :func:`_log_exc` gives.
    """
    global _stall_reported
    since, worker = _batch_since, _worker
    if since is None or since == _stall_reported or worker is None:
        return
    age = time.monotonic() - since
    if age < _STALL_SECONDS:
        return
    _stall_reported = since
    frame = sys._current_frames().get(worker.ident or 0)
    try:
        stack = "".join(traceback.format_stack(frame)) if frame is not None else "(no frame)"
    finally:
        del frame
    logger.warning(
        "crew log eager fold worker has been in one batch for %.0fs; it is in:\n%s", age, stack
    )


def dropped_wakes() -> int:
    """How many wakes the full queue could not hold since the last reset.

    NOT a hole in any log: a dropped wake leaves one memo behind the file and the
    next READ carries it forward, so the folds stay correct and a dashboard sees
    the value later than the entry landed. Read by the telemetry callback that
    reports ``kirocrew.crew_log.write.lost{cause=wake_dropped}``, which exists so
    that lateness is visible without this path gaining any work: the count is
    already kept here, and the callback runs on the metrics reader's own thread.
    O(1), and the append path is not involved in the read.
    """
    with _lock:
        return _dropped


def _count_drop(unit_id: str, entry_type: str) -> None:
    """Record one dropped wake. Logged at DEBUG: the COUNT is the signal, not the line.

    NO METRIC IS RECORDED HERE, deliberately. This runs on the APPEND thread --
    :func:`note_commit`'s ``queue.Full`` branch is its only caller -- and that
    path is the one a turn waits on, so it keeps doing what it already did:
    increment a counter the telemetry side READS later from another thread (see
    :func:`dropped_wakes`). ``test_crew_log_health_threads.py`` pins it.
    """
    global _dropped
    with _lock:
        _dropped += 1
        total = _dropped
    if total == 1 or total % 256 == 0:
        since = _batch_since
        logger.warning(
            "crew log eager fold queue is full; %d wake(s) dropped so far (latest %s/%s); "
            "the fold worker has been in its current batch for %s. The folds stay correct -- "
            "the next read carries them forward -- but a dashboard sees its value later than "
            "the entry landed",
            total,
            unit_id,
            entry_type,
            "no batch (idle)" if since is None else f"{time.monotonic() - since:.0f}s",
        )


def queue_depth() -> "int | None":
    """How many DISTINCT wakes (keys) are waiting to be folded right now, or ``None``.

    ``None`` when no queue exists in this process -- nothing has committed an eager
    entry, so there is no fold thread and no queue -- which is a DIFFERENT fact from an
    empty queue and must not be reported as a zero.

    Reads the module global directly and never calls :func:`_ensure_worker`: a caller
    asking how deep the queue is must not be the thing that creates it and starts the
    fold thread. Takes no lock either, so it cannot contend with the append path: the
    rebind of ``_queue`` is atomic, and ``qsize`` is already only a snapshot of a
    number that moves while it is read.

    The one reader is the crew log health gauge
    (:mod:`kiro_crew.metrics.crew_log_health`), which observes it on a metrics reader
    thread.
    """
    pending = _queue
    if pending is None:
        return None
    try:
        return pending.qsize()
    except Exception:  # pragma: no cover - qsize is unimplemented on no platform we ship
        return None


# --------------------------------------------------------------------------- #
# The worker
# --------------------------------------------------------------------------- #


def _ensure_worker() -> "queue.Queue[_Wake]":
    """The queue, with the one daemon thread draining it running.

    Started on first use rather than at import, so a process that never commits an eager
    entry never holds a thread. Restarted when the thread is gone, which covers the
    interpreter's own teardown of a daemon and a crash inside the loop -- and does not
    cover the queue, which survives both, so a wake queued while the thread was dead is
    folded by its replacement.
    """
    global _queue, _worker
    with _lock:
        if _queue is None:
            _queue = queue.Queue(maxsize=QUEUE_LIMIT)
        # Do not (re)start under the retirement fence. ``note_commit`` already drops a
        # wake once ``_retired`` is set, but a wake that passed that check in the few
        # bytecodes before the latch went up is now here -- and starting a worker for it
        # would clear ``_stopping`` and hand ``retire_for_tests``'s reset a daemon to
        # orphan, the exact restart race the fence exists to close. Return the queue so
        # the caller's ``put_nowait`` still lands (it is reaped with the queue on the
        # next stop), but leave the worker stopped. Production never sets the fence.
        if _worker is None or not _worker.is_alive():
            if not _retired.is_set():
                _stopping.clear()
                _worker = threading.Thread(target=_run, name="crew-log-eager-fold", daemon=True)
                _worker.start()
        return _queue


def _claim_thread_for_metrics() -> None:
    """Let this thread record the crew log's fold metrics, and only this one.

    ``fold.apply`` and ``fold.start`` count EAGER folding. The same fold code is
    reached from a dashboard read, a CLI and a test, so the record sites ask
    whether they are on this thread rather than recording whatever called them --
    and this is where that answer is installed, once per worker.

    Function-local import and swallowed failure, for the two reasons the rest of
    this module gives: the import is the boot-path gate (the metrics package
    reaches the OTEL SDK), and a telemetry package that will not load must cost
    the fold worker nothing but its metrics.
    """
    try:
        # boot-path import gate: see this module's docstring and ``_projection``.
        from kiro_crew.metrics.crew_log_health import claim_fold_worker_thread

        claim_fold_worker_thread()
    except Exception:  # pragma: no cover - a broken install loses the metric only
        # Through :func:`_log_exc`, never ``exc_info``: this module's rule, and it
        # binds here for the reason that function gives -- a retained traceback
        # reaches this frame's CALLERS through ``f_back``, and the fold worker's
        # stack binds open ``CrewLog`` handles whose leases a finalizer releases.
        _log_exc(logging.DEBUG, "crew log fold metrics unavailable")


def _health() -> Any:
    """The crew log health metrics module, imported on first use.

    Function-local for the reason :func:`_projection` is: this module is reachable
    from the gateway's boot path and the metrics package is not.
    """
    # boot-path import gate: see this module's docstring and ``_projection``.
    from kiro_crew.metrics import crew_log_health

    return crew_log_health


def _begin_pass() -> "float | None":
    """Open a fold pass for the metrics side. ``None`` when metrics will not load.

    One ``monotonic()`` on the worker thread, plus clearing the thread's stamps so
    a pass can only report its own start branch. ``None`` only when the metrics
    package will not import, and then :func:`_close_pass` records nothing.
    """
    try:
        return _health().begin_fold_pass()
    except Exception:  # pragma: no cover - a broken install loses the metric only
        return None


def _close_pass(*, slot: bool, folds: "Iterable[str]", started: "float | None") -> None:
    """Record what the pass that began at *started* started from and applied.

    *slot* picks the scope: ``True`` for a slot fold, ``False`` for a session
    fold. The scope strings themselves are read from the metrics module, which
    owns them, so there is one spelling of each.

    Called OUTSIDE the fold's own locks, which is why the fold branches only leave
    a thread-local mark: a first ``get_recorder()`` builds the telemetry provider
    synchronously, and doing that under a per-cell fold lock would hold up a
    dashboard read waiting on the same cell.

    Never raises: a fold must not fail because a counter did.
    """
    if started is None:
        # :func:`_begin_pass` could not load the metrics module, so there is no
        # pass to close.
        return
    try:
        health = _health()
        scope = health.SCOPE_SLOT if slot else health.SCOPE_SESSION
        health.note_fold_pass(scope, folds, started)
    except Exception:  # pragma: no cover - telemetry must never cost a fold
        # :func:`_log_exc` rather than ``exc_info``, and here it is load-bearing
        # rather than stylistic: this runs in ``_advance``'s ``finally``, whose
        # own frame and whose callees bind open ``CrewLog`` handles, so a record
        # carrying the traceback would pin those handles -- and their write
        # leases -- for as long as a record-keeping handler held it.
        _log_exc(logging.DEBUG, "crew log fold pass metric failed")


def _settle(count: int) -> None:
    """Record that *count* more wakes have been folded."""
    global _settled
    with _progress:
        _settled += count
        _progress.notify_all()


def _run() -> None:
    """Drain wakes until stopped. One fold per (slot, fold), per batch.

    Everything available is taken before anything is folded, and that is the point
    rather than a nicety: a turn writes several entries, and folding once per wake would
    pay the warm continuation once per entry to reach the same value the last one
    reaches. So a batch is COALESCED -- the newest seq per (unit, board, type) wins -- and
    each affected (slot, fold) is folded once.
    """
    global _batch_since
    _claim_thread_for_metrics()
    while not _stopping.is_set():
        first = _await_wake()
        if first is None:
            continue
        # Before the coalesce: taking a full queue's wakes is part of the batch's age.
        _batch_since = time.monotonic()
        batch, closers, taken = _coalesce(first)
        try:
            # Under the gate: resolving a writer's slot reads its unit header, so a
            # removal held by :func:`paused` must wait for the wake lookups as well as the
            # fold. Everything downstream of the fold -- the dashboard's frame, the
            # conductor's pull-forward -- is a bus subscriber and runs inside
            # :func:`_publish_fold`'s fan-out, so this loop names none of them.
            with _fold_gate:
                try:
                    if runtime_fabric_on():
                        from kiro_crew.projection import (  # noqa: PLC0415 -- on only
                            checked_view_fabric,
                        )

                        with checked_view_fabric.one_render():
                            _fold_coalesced(batch, closers)
                    else:
                        _fold_coalesced(batch, closers)
                except Exception:  # pragma: no cover - the loop outlives one bad batch
                    _log_exc(logging.WARNING, "crew log eager fold batch failed")
        finally:
            _batch_since = None
            _settle(taken)


def _fold_coalesced(batch: "dict[_WakeKey, _Wake]", closers: "dict[_CloserKey, int]") -> None:
    """Fold what :func:`_coalesce` returned: one :func:`_fold_batch` per home, pinned to it.

    The home is stripped from every key, so :func:`_fold_batch` sees the batch keyed by
    (unit, board, type) and the closers by unit. Each home's share runs inside
    :func:`~kiro_crew.config.paths.run_with_data_home`, so the fold never reads
    ``KIROCREW_HOME`` on this thread. A real gateway has one home, so this is one call.
    A share that raises is logged and the next home's share still folds.
    """
    for home in dict.fromkeys(key[0] for key in batch):
        share = {key[1:]: wake for key, wake in batch.items() if key[0] == home}
        shut = {key[1]: seq for key, seq in closers.items() if key[0] == home}
        try:
            if home is None:  # the committing thread could not resolve one
                _fold_batch(share, shut)
            else:
                _paths.run_with_data_home(home, _fold_batch, share, shut)
        except Exception:  # pragma: no cover - one home's failure must not skip the next
            _log_exc(logging.WARNING, "crew log eager fold batch failed")


@contextmanager
def paused() -> Iterator[bool]:
    """Hold the worker BETWEEN batches for the body; yields whether it is held.

    For a caller about to unlink unit files: inside the body no fold has a unit file open,
    so the unlink cannot be refused for a handle this process holds. A wake that lands
    meanwhile waits in the queue and folds after, and a fold of a unit that is gone by
    then reads it as absent.

    Bounded, never a requirement: when a batch does not finish within
    :data:`_PAUSE_SECONDS` (or at once, on the event loop) the body runs anyway with
    ``False``, which is the behaviour before this existed -- the removal reports what it
    could not unlink and a later pass collects it.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        timeout = _PAUSE_SECONDS
    else:
        timeout = 0.0
    held = _fold_gate.acquire(timeout=timeout) if timeout > 0 else _fold_gate.acquire(False)
    # A background prime (``slot_prime``) reads unit files off this worker, under its own
    # gate so it never holds up a wake: the caller waits for it the same bounded way.
    primes = sys.modules.get("kiro_crew.crew_log.slot_prime")
    prime_gate = getattr(primes, "_fold_gate", None)
    prime_held = False
    if held and prime_gate is not None:
        prime_held = (
            prime_gate.acquire(timeout=timeout) if timeout > 0 else prime_gate.acquire(False)
        )
    try:
        yield held and (prime_gate is None or prime_held)
    finally:
        if prime_held and prime_gate is not None:
            prime_gate.release()
        if held:
            _fold_gate.release()


def _await_wake() -> "_Wake | None":
    """The next wake, or ``None`` when the wait timed out so the loop can re-check stop."""
    pending = _queue
    if pending is None:  # pragma: no cover - the queue is created before the thread
        _stopping.wait(_POLL_SECONDS)
        return None
    try:
        # With the fabric on nothing is polled for: an append and a stop both put something
        # on the queue.
        taken = pending.get(timeout=None if runtime_fabric_on() else _POLL_SECONDS)
    except queue.Empty:
        return None
    if taken is _STOP_SENTINEL:
        # Not a wake: the stop woke this ``get`` so the loop re-reads its flag now rather
        # than when the poll would have lapsed.
        return None
    return taken


def _coalesce(
    first: _Wake,
) -> "tuple[dict[_WakeKey, _Wake], dict[_CloserKey, int], int]":
    """*first* plus everything queued: the newest wake per (home, unit, board, type), the closers, the count.

    Every key leads with the wake's HOME, so wakes committed under two homes never merge;
    :func:`_fold_coalesced` strips it and folds each home's share pinned to it.

    Keyed by TYPE too, because the type is what decides which slot folds a wake moves
    (``touched_by_type``). One wake per (unit, board) would let a ``panel/published``
    after a ``ledger/recorded`` hide the ledger's advance, and an eager fold left stale
    by the coalescer is a lazy one. The key stays bounded: a unit writes a fixed
    vocabulary of types, so a batch holds at most that many wakes per (unit, board).

    The CLOSERS ride separately because a closer and a later entry mean opposite things
    about one memo, and an append after a closer is accepted, so the batch has to carry
    both and let :func:`_fold_batch` apply them in commit order. They are keyed by
    (home, unit), never by board: closing is a fact about a unit, and the closer's own wake carries no board
    because its entry type has no board field -- so a closer keyed like the other wakes
    would never be found for the entries it outranks.

    The COUNT is returned beside the batch because coalescing collapses several wakes
    into one entry: settling by the batch's length would leave :func:`drain` waiting
    forever for the ones it merged away.
    """
    # Keyed by (home, unit, board, type) rather than by unit: one unit can append to more
    # than one board -- a worker bound to two conductors reports to both -- and collapsing
    # those onto the unit would fold one board and silently drop the other.
    batch: dict[_WakeKey, _Wake] = {}
    closers: dict[_CloserKey, int] = {}
    taken = 1
    pending = _queue
    taken_wake: "_Wake | None" = first
    while taken_wake is not None:
        slot_key = (taken_wake.home, taken_wake.unit_id, taken_wake.board, taken_wake.entry_type)
        wake = taken_wake
        with _progress:
            merged = _pending.pop(slot_key, None)
        if merged is not None:
            # The queue holds the FIRST wake of a key; later ones merged into the table.
            wake = merged[0]
            taken += merged[1]
        held = batch.get(slot_key)
        if held is None or wake.seq >= held.seq:
            batch[slot_key] = wake
        # A closer is kept BESIDE the newest wake rather than instead of it. The two mean
        # opposite things about one memo -- drop it, advance it -- and an append after a
        # closer is accepted, so which applies is decided by commit order in
        # :func:`_fold_batch` and not by which wake won the key here.
        if wake.entry_type == _CLOSED_TYPE:
            unit_key = (wake.home, wake.unit_id)
            closers[unit_key] = max(closers.get(unit_key, 0), wake.seq)
        if pending is None:
            break
        try:
            taken_wake = pending.get_nowait()
        except queue.Empty:
            taken_wake = None
        else:
            taken += 1
    return batch, closers, taken


def _fold_batch(
    batch: "dict[tuple[str, str, str], _Wake]", closers: "dict[str, int] | None" = None
) -> None:
    """Apply one batch: slot folds first, then each woken unit's session folds.

    SLOT FOLDS: DROP FIRST, ADVANCE AFTER, which is commit order and not an arbitrary
    choice of one over the other. A closer says the unit is finished and its memo holds
    nothing; an entry committed after it says that memo has a newer value. Both are true
    of the same slot, and the file's order settles which wins: the drop applies to what the
    closer saw, the advance to what came after. Advancing first would leave the drop
    erasing a fold nothing then refolds, which costs the next dashboard read the whole
    history.

    SESSION FOLDS: ADVANCE FIRST, DROP AFTER, the reverse and for the reverse reason. A
    session fold READS the closer -- ``status`` reports the session closed, ``timeline``
    shows it -- so the closing value is one a dashboard must be handed. The cell is
    dropped only once that value is published, and only when no entry of that unit in
    this batch came after the closer.
    """
    projection = _projection()
    closed = closers or {}
    # A closer names its slot through the unit HEADER, the only place its entry type carries
    # one -- and that slot is the only one closing this unit says anything about.
    own_slots = {unit_id: _slot_of(unit_id) for unit_id in closed}
    closed_slots = {slot for slot in own_slots.values() if slot}
    work: dict[tuple[str, str], int] = {}
    # The newest seq woken per UNIT, across every board it wrote to: what decides whether
    # a closer is the last word on that unit's session cell.
    newest: dict[str, int] = {}
    for wake in batch.values():
        newest[wake.unit_id] = max(newest.get(wake.unit_id, 0), wake.seq)
        if wake.entry_type == _CLOSED_TYPE:
            continue
        touches_slot = [
            name
            for name in projection.EAGER_SLOT_FOLD_NAMES
            if projection._FOLDS[name].touched_by_type(wake.entry_type)
        ]
        if not touches_slot:
            continue
        # The entry's own board wins over the unit's header. A worker's report names the
        # conductor's board and belongs to that fold; the header would name the worker's.
        slot = wake.board or _slot_of(wake.unit_id)
        if not slot:
            # A unit whose header does not name a slot cannot be joined into a
            # slot-keyed fold at all, so there is no cell to advance. The read path
            # answers the same way for it.
            continue
        if _outranked_by_a_closer(wake, slot, closed, own_slots):
            continue
        for name in touches_slot:
            if name == _WORKERS_FOLD and wake.entry_type != "session/spawned":
                # Only a create moves the crewmate's own cell. Every other type it reads
                # is a WORKER's entry, routed to the creator below; advancing every
                # session's own cell on every turn would fold for nobody.
                continue
            key = (slot, name)
            work[key] = max(work.get(key, 0), wake.seq)
        if _WORKERS_FOLD in touches_slot and wake.entry_type != "session/spawned":
            # A worker's entry is in the WORKER's log, whose header names the worker's
            # slot -- but the cell a page reads is its creator's. The worker is the
            # HEADER's slot, never the board: a worker's report names its conductor's
            # board, and that board's creator is not the worker's.
            creator = _creator_slot(_slot_of(wake.unit_id))
            if creator:
                key = (creator, _WORKERS_FOLD)
                work[key] = max(work.get(key, 0), wake.seq)
    for unit_id, seq in closed.items():
        # A worker closing is a row its creator's page draws (``closed``), and the
        # closer's own wake skips the routing above. Its creator's cell is not one the
        # drops below touch, so advancing it after them folds the closer in.
        creator = _creator_slot(own_slots.get(unit_id, ""))
        if creator:
            key = (creator, _WORKERS_FOLD)
            work[key] = max(work.get(key, 0), seq)
    for slot in closed_slots:
        # The memo holds nothing for a session that will never append again, so it is
        # dropped -- after its savepoint is brought up to the closer, so the next read
        # resumes from disk instead of folding every unit cold.
        #
        # NAMED, one fold at a time. A bare ``slot=`` matches every ``(home, slot, *)``
        # memo, and a ``session/closed`` is not always the end of a board: a slot reset,
        # or one worker unit of a LIVE crew, would take that crew's other cells with it.
        for eager_name in projection.EAGER_SLOT_FOLD_NAMES:
            # Sealed first: the savepoint written here is what the next read resumes
            # from, so the drop costs a tail read rather than a cold fold.
            projection.seal_slot_fold(slot, eager_name)
            projection.forget_slot_folds(slot=slot, name=eager_name)
        # The memo cell is gone, so the next value is a rebuild: publish it as
        # ``snapshot_needed`` rather than a delta against a board nobody will extend.
        _forget_published(slot)
    for slot, name in work:
        if projection.slot_fold_over_ceiling(slot, name):
            # The last pass could not keep this cell -- its charge is above the whole
            # ceiling (a ``work`` board holding its full parked set is) -- so advancing it
            # now would fold every unit the slot ran under and throw the result away. Left
            # to the read path, which folds it when a reader asks.
            continue
        if not _slot_fold_wanted(slot, name):
            # Nobody subscribes to this cell (the dashboard exporter holds keyed
            # subscriptions for the boards its tabs watch, and neither
            # ``conductor_wake`` nor a live page asks for it), so the read and the
            # render would be for no one. The read path folds it when someone reads.
            continue
        _advance(slot, name)
    if runtime_fabric_on():
        from kiro_crew.crew_log import unwatched_folds_fabric  # noqa: PLC0415 -- on only

        # While no open tab watches a board, some of the cells skipped above are folded all
        # the same, so that no reader finds one more than a read's budget behind.
        for slot, name in unwatched_folds_fabric.owed(work, newest, closed):
            _advance(slot, name)
    # Every woken unit, once: its session folds share one pass over its one file, and
    # ``status`` and ``class`` read every type, so any wake moves at least one of them.
    for unit_id, seq in newest.items():
        _advance_session(unit_id)
        if runtime_fabric_on():
            from kiro_crew.crew_log import tree_checkpoint_fabric  # noqa: PLC0415 -- on only

            tree_checkpoint_fabric.follow(unit_id, seq, closed.get(unit_id, 0) >= seq > 0)
        if closed.get(unit_id, 0) >= seq > 0:
            # Sealed first, as the slot cells above are: the unit will not append
            # again, so its savepoint is brought to the closer before the cell goes.
            projection.seal_session_folds(unit_id)
            projection.forget_session_folds(unit_id)
            _session_published.pop((str(_paths.data_home()), unit_id), None)


def _slot_fold_wanted(slot: str, name: str) -> bool:
    """Whether a bus subscriber wants *slot*'s *name*; ``True`` unless on-demand mode.

    See :func:`kiro_crew.crew_log.bus.slot_fold_wanted`. Never raises: a failure to
    ask folds the cell, which is what this path did before it asked.
    """
    # boot-path import gate: see this module's docstring and ``_projection``.
    from kiro_crew.crew_log import bus

    try:
        return bus.slot_fold_wanted(slot, name)
    except Exception:  # pragma: no cover - defensive; the bus lookup does not raise
        return True


def _creator_slot(slot: str) -> str:
    """The slot that created *slot* with ``session_create``, or ``""``. No I/O.

    From the tree's creation records, so a worker its creator let go still moves the
    creator's ``workers`` cell, which shows it ``released``.
    """
    if not slot:
        return ""
    from kiro_crew.crew_log import session_tree_projection

    return session_tree_projection.creator_of(slot)


def _advance_session(unit_id: str) -> None:
    """Continue *unit_id*'s session folds, then publish each one that moved.

    "Moved" means its revision is above the last one this worker published for the unit,
    whoever minted it. A reader (``read_projection``, a bus baseline, the panel route)
    continues the same cell and mints too, and a fold it moved first is not in this
    pass's ``changed``; publishing only ``changed`` would never send that value.

    The pass is TIMED and each fold in its own ``changed`` is counted
    (``kirocrew.crew_log.fold.apply``). One pass covers every session fold of the
    unit in one walk of its file, so the duration is the pass's and is attributed
    to each fold it changed -- there is no per-fold duration to attribute,
    because there is no per-fold pass. A pass that changed nothing counts nothing:
    it applied nothing.
    """
    projection = _projection()
    started = _begin_pass()
    warm = None
    try:
        warm = projection.fold_session_warm(unit_id)
    except CrewLogError as exc:
        logger.debug("crew log eager session fold skipped for %s: %s", unit_id, exc)
        return
    except Exception:
        _log_exc(logging.WARNING, "crew log eager session fold failed for %s", unit_id)
        return
    finally:
        # In a ``finally`` so a pass that refused or raised still reports the start
        # it chose, with no apply. That difference IS the failing-fold signal, and
        # it would be invisible if the start were recorded only on success.
        _close_pass(slot=False, folds=getattr(warm, "changed", ()) or (), started=started)
    key = (str(_paths.data_home()), unit_id)
    sent = _session_published.pop(key, {})
    # Re-inserted at the end, so the table drops the unit advanced longest ago first.
    _session_published[key] = sent
    while len(_session_published) > _SESSION_PUBLISHED_CAP:
        _session_published.popitem(last=False)
    due = [name for name, revision in warm.revisions.items() if revision > sent.get(name, 0)]
    if not due:
        return
    # boot-path import gate: see this module's docstring and ``_projection``.
    from kiro_crew.crew_log import bus

    for name in due:
        rendered = warm.projection(name)
        sent[name] = rendered.revision
        bus.publish(
            bus.FOLD_ADVANCED,
            bus.FoldAdvanced(
                scope=bus.SCOPE_SESSION,
                key=unit_id,
                fold=name,
                revision=rendered.revision,
                value=rendered.value,
                seq=rendered.seq,
            ),
        )


def _outranked_by_a_closer(
    wake: _Wake, slot: str, closed: "dict[str, int]", own_slots: "dict[str, str]"
) -> bool:
    """Whether the drop is the whole answer for *wake*, so advancing *slot* would undo it.

    TWO conditions, and each is load-bearing -- which is why this is a named predicate and
    not an inline comparison.

    The closer has to be this wake's OWN unit's, because a seq numbers one unit's file:
    another unit's closer seq is not a number this wake's seq can be compared to, even when
    both units write to the same board.

    And *slot* has to be that unit's own board. A worker's ``work/recorded`` names the
    CONDUCTOR's board, so a worker's last report and its own closer land in one batch about
    two different cells: the closer is about the worker's slot, the report about the
    conductor's. Closing a unit says nothing about a board it only writes to, and
    suppressing the report there loses a value the conductor's dashboard was handed.
    """
    return wake.seq <= closed.get(wake.unit_id, 0) and slot == own_slots.get(wake.unit_id)


def _advance(slot: str, name: str) -> None:
    """Fold *slot*'s *name* through the read path, then publish what it folded.

    The read path is what folds: it owns the rules about continuing a cell, and a copy of
    them here would be a wrong record rather than a slow one. The folded value is then
    PUBLISHED on :mod:`kiro_crew.crew_log.bus`, which is how a dashboard learns a board
    moved without re-reading it -- and how the next consumer will, without this module
    gaining a second name to call.

    Still on THIS thread and not on the append path. The bus contract says a subscriber
    hands real work to its own loop, exactly as the emitter's growth listener does.

    The pass is TIMED and counted (``kirocrew.crew_log.fold.apply``) once it has
    folded. A refusal and a failure count nothing: neither applied the fold, and
    ``fold.start`` above ``fold.apply`` is how that shows up.
    """
    projection = _projection()
    started = _begin_pass()
    folded = None
    try:
        # Never COLD here: a cell with no warm state and no usable savepoint would fold
        # every unit the slot ran under on this one worker, stalling every wake behind
        # it. That fold goes to one background prime per cell, which publishes itself.
        folded = projection.read_slot_projection(slot, name, cold=False)
    except projection.SlotFoldNotReady:
        from kiro_crew.crew_log import slot_prime

        slot_prime.schedule(slot, name)
        return
    except CrewLogError:
        # A refusal is about the record, not about this path: the read route raises the
        # same thing for the same slot, and inventing a value here would serve one the
        # reader is deliberately not given.
        _log_exc(logging.DEBUG, "crew log eager fold refused for %s/%s", slot, name)
        return
    except Exception:
        _log_exc(logging.WARNING, "crew log eager fold failed for %s/%s", slot, name)
        return
    finally:
        # In a ``finally`` for the reason ``_advance_session`` gives: a refused or
        # raised pass still reports the start it chose, and no apply.
        _close_pass(slot=True, folds=(name,) if folded is not None else (), started=started)
    _publish_fold(slot, name, folded)


def _publish_fold(slot: str, name: str, folded: Any) -> None:
    """Publish one :class:`~kiro_crew.crew_log.bus.FoldAdvanced` for *slot*'s *name*.

    Through the BUS rather than to a listener this module holds, and that is the whole
    reason the bus exists: this value has more than one consumer coming (a socket exporter
    now, a summary fold and a card trigger later) and this module must know about none of
    them. The bus fans out synchronously on THIS thread -- the fold worker's, never the
    append path's -- and swallows a subscriber's exception, so a consumer's bug costs a
    frame and never a fold.

    A revision of 0 is NOT published. It means the read path vouched for no revision, so a
    consumer has nothing to order the event by -- and an event it cannot order is one it
    must either trust blindly or drop, neither of which is worth sending.

    The import is function-local for the same reason :func:`_projection` is: this module is
    reachable from the gateway's boot path and must not pull the fold surface onto it.
    """
    revision = int(getattr(folded, "revision", 0) or 0)
    if revision <= 0:
        return
    value = getattr(folded, "value", None)
    if not isinstance(value, dict):  # pragma: no cover - the read path always renders one
        return
    # boot-path import gate: see this module's docstring and ``_projection``.
    from kiro_crew.crew_log import bus, fold_delta

    seq = int(getattr(folded, "seq", 0) or 0)
    if name not in fold_delta.DELTA_FOLDS:
        bus.publish(
            bus.FOLD_ADVANCED,
            bus.FoldAdvanced(
                scope=bus.SCOPE_SLOT, key=slot, fold=name, revision=revision, value=value, seq=seq
            ),
        )
        return
    # Under the lock from the diff to the publish, so the fold worker and a background
    # prime publishing the same cell cannot hand a subscriber two deltas off one base.
    with _published_lock:
        if not bus.delta_wanted(slot):
            # No open tab that applies deltas watches this board, so nothing reads a
            # delta the carried value does not already replace. Hold no base (a whole
            # board render) and publish the plain value.
            # When a watcher arrives, the first publish has no base and is
            # ``snapshot_needed``, which is what that tab starts from anyway.
            _published.pop((slot, name), None)
            event = bus.FoldAdvanced(
                scope=bus.SCOPE_SLOT, key=slot, fold=name, revision=revision, value=value, seq=seq
            )
        else:
            event = _delta_event(slot, name, revision, value, seq)
        bus.publish(bus.FOLD_ADVANCED, event)


#: The last render published per (slot, delta fold), as ``(revision, value)``: the base
#: the next delta is computed against. Bounded LRU, because each entry holds a whole
#: board render (up to a few MB on the largest board measured). A board pushed out, or
#: dropped on its ``session/closed``, gets ``snapshot_needed`` on its next publish, which
#: is the same answer a fresh process gives -- correct, and one snapshot pull dearer.
_PUBLISHED_CAP = 64
_published: "OrderedDict[tuple[str, str], tuple[int, dict[str, Any]]]" = OrderedDict()
# Re-entrant: a subscriber that publishes the same cell on this thread must not deadlock.
_published_lock = threading.RLock()

#: The last revision :func:`_advance_session` published per session fold, keyed by
#: ``(data home, unit)``. Fold worker thread only. Bounded LRU, dropped when the unit closes.
_SESSION_PUBLISHED_CAP = 1024
_session_published: "OrderedDict[tuple[str, str], dict[str, int]]" = OrderedDict()


def _delta_event(slot: str, name: str, revision: int, value: dict[str, Any], seq: int) -> Any:
    """The event for one publish of a delta fold, recording *value* as the next base.

    Caller holds ``_published_lock``. A diff that raises falls back to
    ``snapshot_needed``: a receiver that pulls once is always right, and a wrong delta
    would draw a wrong board until the next reload.
    """
    from kiro_crew.crew_log import bus, fold_delta

    base = _published.get((slot, name))
    kind = fold_delta.KIND_SNAPSHOT_NEEDED
    base_revision = 0
    ops: "dict[str, Any]"
    if base is None:
        ops = {"reason": fold_delta.REASON_NO_BASE}
    elif revision <= base[0]:
        # An older or repeated revision: a receiver holding the base drops it as a
        # duplicate. The recorded base stays the newer one.
        ops = {"reason": fold_delta.REASON_REVISION}
    else:
        reason = fold_delta.snapshot_reason(base[1], value)
        if reason:
            ops = {"reason": reason}
        else:
            try:
                ops = fold_delta.diff_work(base[1], value)
                kind = fold_delta.KIND_DELTA
                base_revision = base[0]
            except Exception:
                _log_exc(logging.WARNING, "crew log delta failed for %s/%s", slot, name)
                ops = {"reason": fold_delta.REASON_SHAPE}
    if base is None or revision > base[0]:
        _published[(slot, name)] = (revision, value)
        _published.move_to_end((slot, name))
        while len(_published) > _PUBLISHED_CAP:
            _published.popitem(last=False)
    # NO WHOLE VALUE on the event: every receiver applies the delta on what it holds or
    # reads a snapshot. The render stays recorded above as the next base, and a reader
    # that needs it whole for this exact publish asks :func:`published_value`.
    return bus.FoldAdvanced(
        scope=bus.SCOPE_SLOT,
        key=slot,
        fold=name,
        revision=revision,
        value=None,
        seq=seq,
        kind=kind,
        base_revision=base_revision,
        delta=ops,
    )


def published_value(slot: str, name: str, revision: int) -> "dict[str, Any] | None":
    """The render last published for *slot*'s delta fold *name*, if it is *revision*'s.

    For the one reader that still needs a ``work`` value whole: the WS exporter, for a
    tab that cannot apply deltas. It asks from inside the publish of *revision* (the
    bus calls it synchronously, on this thread, under ``_published_lock``), so the
    recorded base is exactly that publish's render and no render or read is added.
    ``None`` when the base recorded is another revision (an older or repeated publish,
    or one already overtaken). The value is the publisher's own object: read it, never
    mutate it. No I/O.
    """
    with _published_lock:
        return _published_value_locked(slot, name, revision)


def try_published_value(slot: str, name: str, revision: int) -> "dict[str, Any] | None":
    """:func:`published_value`, but ``None`` at once when another thread holds the lock.

    For a bus subscriber that may be called while it holds its own delivery guard
    (a held event replayed after a baseline). A publish holds ``_published_lock`` while
    it waits on that guard, so a blocking acquire here would take the two locks in the
    opposite order and deadlock. The publishing thread itself always gets in: the lock
    is re-entrant. A miss means "read a snapshot instead". No I/O.
    """
    if not _published_lock.acquire(blocking=False):
        return None
    try:
        return _published_value_locked(slot, name, revision)
    finally:
        _published_lock.release()


def _published_value_locked(slot: str, name: str, revision: int) -> "dict[str, Any] | None":
    base = _published.get((slot, name))
    if base is None or base[0] != int(revision):
        return None
    return base[1]


def published_revision(slot: str, name: str) -> int:
    """The revision of the last publish of *slot*'s delta fold *name*, 0 when none.

    The base the next delta applies on. A snapshot labels itself through
    :func:`read_labelled`, which reads the value and this number under one lock. No I/O.
    """
    with _published_lock:
        base = _published.get((slot, name))
        return base[0] if base is not None else 0


def read_labelled(slot: str, name: str, read: "Callable[[], Any]") -> "tuple[Any, int]":
    """``(folded, label)``: a snapshot of *slot*'s *name* and the base its next delta uses.

    *read* folds the cell (the caller's own read path, possibly cold) and runs OUTSIDE
    ``_published_lock``, so a slow fold never stalls a publish of any board. The lock is
    then taken only to compare the value's revision with the recorded base:

    - equal: the value is the last publish; label it with that revision;
    - newer: the read folded past the last publish, so that render is PUBLISHED here as
      a delta on the recorded base (a diff, no read) before the lock is released, and
      labelled with its own revision. A publish the fold worker read earlier and sends
      later is then older than the recorded base and goes out as ``snapshot_needed``
      (reason ``revision_not_rising``), which a receiver holding this snapshot drops as
      stale -- never a delta applied on a newer value;
    - older: a publish landed while *read* ran. Read once more (the cell is warm now);
      if it is still older, label the value with its own revision, so the next delta,
      whose base is not that revision, reaches the receiver as a gap.

    So the label is always the revision of the value returned (0 when it has none).
    """
    from kiro_crew.crew_log import bus, fold_delta

    folded: Any = None
    revision = 0
    for _attempt in range(2):
        folded = read()
        revision = max(int(getattr(folded, "revision", 0) or 0), 0)
        value = getattr(folded, "value", None)
        if name not in fold_delta.DELTA_FOLDS or revision <= 0:
            return folded, revision
        with _published_lock:
            base = _published.get((slot, name))
            if base is None or revision == base[0]:
                return folded, revision
            if revision > base[0]:
                if isinstance(value, dict) and bus.delta_wanted(slot):
                    seq = int(getattr(folded, "seq", 0) or 0)
                    bus.publish(bus.FOLD_ADVANCED, _delta_event(slot, name, revision, value, seq))
                return folded, revision
    return folded, revision


def _forget_published(slot: str) -> None:
    """Drop *slot*'s recorded bases; its next publish is ``snapshot_needed``."""
    with _published_lock:
        for key in [key for key in _published if key[0] == slot]:
            del _published[key]


def reset_published_for_tests() -> None:
    """Forget every recorded base and every published session revision."""
    with _published_lock:
        _published.clear()
    _session_published.clear()


def _slot_of(unit_id: str) -> str:
    """*unit_id*'s slot, or ``""`` when its header does not prove one."""
    try:
        if runtime_fabric_on():
            from kiro_crew.crew_log import fabric_store_units  # noqa: PLC0415 -- on only

            listed = fabric_store_units.listed_unit(unit_id)
            if listed is not None:
                return listed[0]
        return str(_projection().slot_of_session(unit_id) or "")
    except Exception:  # pragma: no cover - an unreadable header
        _log_exc(logging.DEBUG, "crew log eager wake could not resolve %s's slot", unit_id)
        return ""


# --------------------------------------------------------------------------- #
# Lifecycle
# --------------------------------------------------------------------------- #


def drain(timeout: float = 5.0) -> bool:
    """Wait until every wake queued so far has been FOLDED. ``True`` when it has.

    Three callers. A test that has just committed an entry and needs the fold to have
    happened before it reads. The shutdown barrier (``emit.drain_for_shutdown``), which
    waits here so nothing is still folding into the data home once it returns. And the
    history-delete funnel, which waits here so the seal a ``session/closed`` woke has let
    go of the unit's lease before the removal claims it sole. No READ waits for this --
    an eager fold is currency, and a reader that arrives first is served by the lazy
    path. The wait is on the counters rather than on the queue being empty: an empty
    queue means the worker has TAKEN the last wake, which is not the same as having
    folded it, and a waiter that stopped there would read a value the fold had not
    reached yet.
    """
    deadline = time.monotonic() + max(timeout, 0.0)
    if _queue is not None:
        with _progress:
            while _settled < _queued:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                _progress.wait(min(remaining, _POLL_SECONDS))
    # A wake whose cell was cold handed its fold to a background prime, which also writes
    # into the data home: the barrier covers it too. Looked up rather than imported, so a
    # process that never primed loads nothing here. Through ``import_module`` once it is
    # listed: the worker that loads it may still be running its body, and only the import
    # machinery waits for that.
    name = "kiro_crew.crew_log.slot_prime"
    primes = importlib.import_module(name) if name in sys.modules else None
    if primes is not None:
        return bool(primes.drain(max(deadline - time.monotonic(), 0.0)))
    return True


#: How long :func:`stop_for_tests` waits for the worker to leave its batch. Generous
#: enough that a fold over a test's log is never mistaken for a wedge, so an expiry means
#: the thread is stuck rather than slow.
_STOP_JOIN_SECONDS: Final[float] = 30.0


def retire_for_tests() -> "BaseException | None":
    """Drain what the writer owes, stop this worker, and FENCE the gap after it.

    Three steps, and the third is the one that makes the other two enough.

    Draining first means the appends already owed are folded while the caller's data home
    is still pinned. Best-effort by design: a test whose SUBJECT is a writer that cannot
    write leaves entries owed forever, so a required drain would fail exactly those tests
    for doing their job.

    Stopping second leaves no daemon running.

    And the fence closes what draining cannot. A late append lands on the writer thread
    after this returns, calls :func:`note_commit`, and :func:`_ensure_worker` would answer
    it by clearing the stop flag and starting a replacement daemon -- which resolves the
    data home when it folds, by then whatever the environment names. So this sets a latch
    and :func:`note_commit` drops wakes while it holds: between one caller's teardown and
    the next one's setup, a wake is a leak rather than a request.
    :func:`resume_for_tests` lifts it, which is what a test framework calls before handing
    control to a test, so every test still runs against a live worker.

    RETURNED rather than raised: the caller is a teardown floor that must finish its own
    work before reporting. :func:`stop_for_tests` raises for a test that calls it directly.

    ``emit`` is imported inside the call, not at module scope, because the append path
    imports THIS module and this one is the boot-path gate's own example.
    """
    # boot-path import gate, and a cycle: ``emit`` imports THIS module to reach
    # ``note_commit``, so a module-scope import here would both close that loop and put
    # the append path's dependencies on the gateway's boot path.
    from kiro_crew.crew_log import emit

    emit.flush()
    # Fence BEFORE the stop, not after it. The drain above enqueues the wakes already
    # owed while the home is still pinned; once it returns, every FURTHER wake is a leak.
    # Setting the latch here -- rather than in a ``finally`` after ``stop_for_tests``
    # returns -- closes the window the stop itself opens: ``flush``'s 5s wait is bounded
    # and its result discarded, so the emit writer can still be live, and a wake it lands
    # during the join-then-reset would otherwise pass ``note_commit`` and reach
    # ``_ensure_worker``, which would clear ``_stopping`` and start a replacement daemon
    # that the reset then orphans -- and that orphan resolves the data home once the pin
    # lifts. With the latch already set, ``note_commit`` drops it and ``_ensure_worker``
    # refuses to (re)start, so nothing survives the stop.
    _retired.set()
    try:
        stop_for_tests()
    except TimeoutError as exc:
        return exc
    # A wake or a baseline may have handed a cold fold to a background prime, which
    # resolves the data home when it folds: wait it out while the pin still holds, and
    # forget its state so the next test starts with none. Looked up, not imported.
    primes = sys.modules.get("kiro_crew.crew_log.slot_prime")
    if primes is not None:
        primes.reset_for_tests()
    return None


def resume_for_tests() -> None:
    """Lift the fence :func:`retire_for_tests` left, so wakes are requests again.

    Called before a test runs. The fence exists for the GAP between tests, not for a test:
    a suite that appends through the real path is meant to reach the fold worker, and that
    is what this hands back.
    """
    _retired.clear()


def stop_for_tests() -> None:
    """Stop the worker and forget every queued wake and counter.

    A test seam, named as one. The worker is a process-wide daemon holding a queue, so a
    test that leaves it running lets one case's wake land inside the next case's data
    home -- and a counter carried between cases makes a drop count meaningless.

    A join that expires RAISES, because the worker resolves the data home when it folds
    and a case's home is an env pin its teardown lifts: a batch outliving this call writes
    into whatever home the environment names once that pin is gone, and this call is the
    last moment at which such a write is attributable to the case that queued it.
    ``drain_breadcrumb_writes`` in ``test/conftest.py`` raises for the same reason.

    THE ORDER IS THE CONTRACT, and it is three steps that each own one thing: ask the
    worker to stop and wait for it; give up loudly while CHANGING NOTHING if it will not;
    reset only once it is confirmed dead. A live worker is still reading ``_queue`` and
    still counting, and it is still the only thing a later stop could join -- so the
    expiry path keeps the handle, the queue and the counters exactly as the worker left
    them, and the caller either retries or reports. Resetting under a live worker, or
    dropping its handle, is how a stop becomes the thing that strands a thread.
    """
    global _queue, _worker, _dropped, _queued, _settled, _stall_reported, _batch_since
    _stopping.set()
    with _lock:
        worker = _worker
        pending = _queue
    if pending is not None:
        try:
            pending.put_nowait(_STOP_SENTINEL)
        except queue.Full:
            # A full queue is a worker with plenty still to take, so its next ``get``
            # returns immediately and the stop flag is read then.
            pass
    if worker is not None and worker.is_alive():
        worker.join(timeout=_STOP_JOIN_SECONDS)
    if worker is not None and worker.is_alive():
        raise TimeoutError(
            f"{worker.name} did not stop within {_STOP_JOIN_SECONDS}s; a fold batch is "
            "still running and will resolve the data home after this test's pins lift"
        )
    with _lock:
        _worker = None
        _queue = None
        _dropped = 0
    with _progress:
        _queued = 0
        _settled = 0
        _pending.clear()
        _progress.notify_all()
    _stall_reported = None
    _batch_since = None
    reset_published_for_tests()
