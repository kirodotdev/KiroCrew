"""Shared /proc walks for the runtime fabric's liveness oracle.

Loaded only with the runtime fabric on (:mod:`kiro_crew.acp.fabric_liveness`). Main's
oracle walks every subtree for itself (:mod:`kiro_crew.acp.liveness_proc`); here the
oracles that ask for the same runtime's subtree at once share one walk: the movement
counters (:func:`shared_tree_sample`) and the shell-child scan
(:func:`shared_shell_scan`), plus the one-stat-per-generation ancestry read
(:func:`descends_from`).
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable

from kiro_crew.acp.liveness import _DISPATCH_START_TOLERANCE_SECS, _read_text


def read_ppid(proc_root: str, pid: int) -> int | None:
    """Return the parent pid (stat field 4) of *pid*, or None when unreadable."""
    raw = _read_text(f"{proc_root}/{pid}/stat")
    if not raw:
        return None
    rparen = raw.rfind(")")
    fields = raw[rparen + 1 :].split() if rparen >= 0 else []
    try:
        return int(fields[1])
    except (IndexError, ValueError):
        return None


def descends_from(proc_root: str, pid: int, root: int) -> bool:
    """Whether *root* is *pid* or one of its ancestors, by following parent pids.

    The same answer as ``pid in iter_descendants(proc_root, root)``: a task's
    ``children`` file and its child's stat parent field are one kernel link. It
    reads one stat per generation instead of every task of the whole subtree,
    which is what a check on one tracked child of a shared runtime needs.
    """
    seen: set[int] = set()
    current: int | None = pid
    while current is not None and current > 0 and current not in seen:
        if current == root:
            return True
        seen.add(current)
        current = read_ppid(proc_root, current)
    return False


#: How long one walk of a runtime's subtree answers every oracle that asks for it,
#: counted from when the walk STARTED reading the tree to when the oracle asks. A
#: shared runtime hosts many sessions, so one tool check per session in a tool call
#: walked the same subtree once each, and at 4 conductors x 1000 workers those walks
#: held every subprocess-pool worker. A shared sample started at most this much
#: before the asking oracle's own reading would have, so a stuck tool is seen at
#: most one check cycle later; the oracle's own two-sample window
#: (``sample_min_secs``) is unchanged and is measured between walk starts.
TREE_SAMPLE_SHARE_SECS = 1.0
#: Entries older than this are dropped when a new one is stored, by a pass over the
#: table run at most once per :data:`TREE_SAMPLE_SHARE_SECS`, so no entry outlives
#: ``_TREE_SAMPLE_KEEP_SECS + TREE_SAMPLE_SHARE_SECS`` while walks run.
_TREE_SAMPLE_KEEP_SECS = 60.0

#: key -> (when its walk started reading, sample).
_tree_samples: dict[tuple[str, int], tuple[float, tuple[int, bool, int]]] = {}
_tree_walk_locks: dict[tuple[str, int], threading.Lock] = {}
_tree_samples_lock = threading.Lock()
#: ``"at"`` -> when the last pass over the table ran, on the walks' clock.
_tree_pruned: dict[str, float] = {}


class WalkDone:
    """One running shared walk: when it started reading, and its sample once it ends.

    Set once when the walk ends; callbacks added later run at once. ``sample`` stays
    None for a walk that raised. ``kind`` names what the walk reads (``"tree"``: the
    counters of :func:`shared_tree_sample`; ``"scan"``: the rows of
    :func:`shared_shell_scan`), so a rerun is never answered with the other kind.
    ``ended_at`` is set by a scan, on the clock its start was read from.
    """

    def __init__(self, key: tuple[str, int], started: float, kind: str = "tree") -> None:
        self.key = key
        self.started = started
        self.kind = kind
        self.ended_at: float | None = None
        self.read_at: float | None = None  # a scan's start on its caller's clock
        self.owners: dict[int, str | None] = {}  # pid -> its shell owner, in this reading
        self.sample: Any = None
        self._lock = threading.Lock()
        self._ended = False
        self._callbacks: list[Callable[[], None]] = []
        self._event = threading.Event()

    def add_callback(self, callback: Callable[[], None]) -> None:
        with self._lock:
            if not self._ended:
                self._callbacks.append(callback)
                return
        callback()

    def set(self, sample: Any = None) -> None:
        with self._lock:
            self.sample = sample
            self._ended = True
            callbacks, self._callbacks = self._callbacks, []
        self._event.set()
        for callback in callbacks:
            callback()

    def wait(self) -> None:
        """Block this thread until the walk ends: for a caller that may not defer."""
        self._event.wait()

    @staticmethod
    def take_answer() -> Any:
        """The answer this thread's last shell scan call handed out, taken once."""
        answer, _waited.answer = getattr(_waited, "answer", None), None
        return answer

    @staticmethod
    def owner(pid: int, read: Callable[[], str | None]) -> str | None:
        """*pid*'s owner, read once per shell scan reading this thread was last handed."""
        owners = getattr(_waited, "owners", None)
        if owners is None:
            return read()
        if pid not in owners:
            owners[pid] = read()
        return owners[pid]


class WalkInFlight(BaseException):
    """Raised, instead of waiting, by a consult on the liveness pool.

    A ``BaseException``, so the oracle's ``except Exception`` guards let it through
    to ``consult_offloaded``, which waits for the walk on the event loop and runs the
    consult again. Carries the running walk's :class:`WalkDone`, and whether its
    sample can answer this consult (``joinable``: it started after the consult's
    ``newer_than``). The rerun takes a joinable walk's sample whatever its age; a walk
    that started too early is only waited for.
    """

    def __init__(self, done: WalkDone, *, joinable: bool) -> None:
        super().__init__("shared walk in flight")
        self.done = done
        self.joinable = joinable


_running_walks: dict[tuple[str, int], WalkDone] = {}
#: The walk a rerun waited for, set only while that rerun runs (:func:`after_walk`):
#: ``walk`` when it was joinable, ``too_early`` when it started before the consult ran.
_waited = threading.local()


def _hands_back_its_thread() -> bool:
    """Whether this thread is a liveness-pool worker, whose consult can run again."""
    from kiro_crew.executors import LIVENESS_THREAD_PREFIX

    return threading.current_thread().name.startswith(LIVENESS_THREAD_PREFIX)


def after_walk(
    done: WalkDone | None, call: Callable[..., tuple[str, str]], *args: Any
) -> tuple[str, str]:
    """Run a deferred consult's *call* again, answered by *done*'s sample if it fits.

    *done* is the joinable walk the consult waited for, or None for one that started
    too early. Its sample answers the rerun with no age test: the walk was already
    reading when the consult first ran, so the reading is no older than one the
    consult would have joined then.
    """
    return after_walk_since(done, None, call, *args)


def after_walk_since(
    done: WalkDone | None,
    too_early: WalkDone | None,
    call: Callable[..., tuple[str, str]],
    *args: Any,
) -> tuple[str, str]:
    """:func:`after_walk`, also told the walk that started too early, if that was it.

    *too_early* was still claimed in the table when the consult first looked. A new
    walk can only be claimed after *too_early* is popped from it, and that pop comes
    after the consult looked (its ``ended_at`` is written just before the pop), so any
    walk claimed later started after the consult first arrived and no earlier than
    *too_early*'s ``ended_at`` (:func:`shared_shell_scan`).
    """
    _waited.walk = done
    _waited.too_early = too_early
    try:
        return call(*args)
    finally:
        _waited.walk = None
        _waited.too_early = None


def shared_tree_sample(
    proc_root: str,
    root_pid: int,
    walk: Callable[[], tuple[int, bool, int]],
    *,
    newer_than: float | None = None,
    now: Callable[[], float] = time.monotonic,
    may_defer: bool = True,
) -> tuple[float, tuple[int, bool, int]]:
    """``(started_at, (io_total, io_seen, cpu_total))`` for *root_pid*'s subtree, shared.

    Every time here is when a walk STARTED reading the tree. A sample answers again
    if its walk started under :data:`TREE_SAMPLE_SHARE_SECS` before this call, and
    only one that started AFTER *newer_than* (the oracle passes its stored baseline's
    start plus its sample interval): a caller is never answered with the sample it
    already holds, nor with one whose start is too close to its baseline's to show
    movement. Otherwise it walks, and its walk answers the others.

    Callers asking for the same subtree at once wait for one walk. A liveness-pool
    consult (with *may_defer*) that finds the walk running raises
    :class:`WalkInFlight` instead of holding its thread while it waits; its rerun
    (:func:`after_walk`) takes that walk's sample if the walk started after
    *newer_than*, and otherwise starts or joins a newer one. The counters, not a
    verdict: every caller judges movement against its own baseline.
    """
    key = (proc_root, root_pid)

    def _fits(started: float) -> bool:
        return newer_than is None or started > newer_than

    def _reusable(held: tuple[float, tuple[int, bool, int]] | None, at: float) -> bool:
        # A walk that started after this call is as fresh as one of its own.
        return held is not None and held[0] > at - TREE_SAMPLE_SHARE_SECS and _fits(held[0])

    waited: WalkDone | None = getattr(_waited, "walk", None)
    if (
        waited is not None
        and waited.kind == "tree"
        and waited.key == key
        and waited.sample is not None
        and _fits(waited.started)
    ):
        return waited.started, waited.sample
    called_at = now()
    while True:
        # The claim IS the registration: in one critical section a caller either
        # finds a sample, finds the running walk, or becomes the walker and is
        # registered, so no thread ever waits on a walk nobody can see.
        with _tree_samples_lock:
            held = _tree_samples.get(key)
            if _reusable(held, called_at):
                assert held is not None
                return held
            running = _running_walks.get(key)
            if running is None:
                walk_lock = _tree_walk_locks.setdefault(key, threading.Lock())
                done = WalkDone(key, now())
                _running_walks[key] = done
                break
        if may_defer and _hands_back_its_thread():
            raise WalkInFlight(running, joinable=_fits(running.started))
        # One walk at a time per key: a caller that may not defer waits for the
        # running one, then looks again.
        running.wait()
    started = done.started
    try:
        # Taken only by the registered walker, so it is never waited on.
        with walk_lock:
            sample = walk()
    except BaseException:
        # Nothing was stored for this key, so no ageing would ever drop its lock.
        with _tree_samples_lock:
            _running_walks.pop(key, None)
            if key not in _tree_samples:
                _tree_walk_locks.pop(key, None)
        done.set()
        raise
    try:
        ended = now()
        with _tree_samples_lock:
            # A clock that went back counts as due, so an injected one never stalls it.
            last = _tree_pruned.get("at")
            due = last is None or not ended - TREE_SAMPLE_SHARE_SECS < last <= ended
            if due:
                _tree_pruned["at"] = ended
            stored = _tree_samples.items() if due else ()
            for old in [k for k, (t, _) in stored if ended - t > _TREE_SAMPLE_KEEP_SECS]:
                _tree_samples.pop(old, None)
                if old != key:
                    _tree_walk_locks.pop(old, None)
            _tree_samples[key] = (started, sample)
            _running_walks.pop(key, None)
    finally:
        # Whatever raised above, the claim is dropped and the waiters are woken,
        # outside any lock: a waiter finds the stored sample, or nothing and walks;
        # a deferred rerun takes this walk's sample from ``done`` even if it was
        # never stored (:func:`after_walk`), stamped by the same start.
        with _tree_samples_lock:
            if _running_walks.get(key) is done:
                _running_walks.pop(key)
        done.set(sample)
    return started, sample


#: Shell scans: (proc root, runtime pid) -> the scan of that runtime's subtree now
#: reading. Nothing is kept once a scan ends.
_running_scans: dict[tuple[str, int], WalkDone] = {}
_scans_lock = threading.Lock()
#: How long a finished scan answers a check dispatched before it: the blind window it adds.
SHELL_SCAN_SHARE_SECS = 10.0
_last_scans: dict[tuple[str, int], WalkDone] = {}
#: The runtimes whose last scan is kept, and the most characters one holds: a larger one
#: answers the checks that waited for it and is not kept.
_LAST_SCANS_MAX = 16
_LAST_SCAN_MAX_CHARS = 262_144


def shared_shell_scan(
    proc_root: str,
    runtime_pid: int,
    scan: Callable[[], list[Any]],
    *,
    now: Callable[[], float] = time.monotonic,
    may_defer: bool = True,
    since: float | None = None,
    clock: Callable[[], float] | None = None,
    trusted: Callable[[list[Any]], Any] = lambda _rows: None,
) -> list[Any]:
    """The rows of one scan of *runtime_pid*'s subtree that started after this call.

    The unmatched shell check reads every process under the runtime (its children,
    then each one's ``stat`` and ``cmdline``), and each session on a shared runtime
    read the same tree for itself. Here the checks that ask for the same subtree at
    once take one scan's rows: a scan answers a caller only if it STARTED READING
    after that caller arrived, so a caller is never answered with a reading older
    than its own would have been. A scan already reading when a caller arrives is
    waited for, and the next one answers it. No rows are kept once a scan ends: the
    callers that were waiting for it take them from its :class:`WalkDone`.

    A liveness-pool consult (with *may_defer*) that must wait raises
    :class:`WalkInFlight` instead of holding its thread, as
    :func:`shared_tree_sample` does; its rerun (:func:`after_walk_since`) takes a
    joinable scan's rows, or counts a too-early scan's end as its arrival.

    With *since* and *clock*, a finished scan read after *since* and under the window
    ago answers too, if *trusted* gives its rows an answer (left in ``_waited.answer``).
    """
    key = (proc_root, runtime_pid)
    _waited.answer = _waited.owners = None
    waited: WalkDone | None = getattr(_waited, "walk", None)
    if (
        waited is not None
        and waited.kind == "scan"
        and waited.key == key
        and waited.sample is not None
    ):
        return list(waited.sample)
    if since is not None and clock is not None:
        held = _last_scans.get(key)
        read_at = held.read_at if held is not None else None
        since += _DISPATCH_START_TOLERANCE_SECS  # one read just after the dispatch may predate it
        if read_at is not None and since < read_at <= clock() <= read_at + SHELL_SCAN_SHARE_SECS:
            _waited.owners = held.owners  # type: ignore[union-attr]
            if answer := trusted(rows := list(held.sample)):  # type: ignore[union-attr]
                _waited.answer = answer
                return rows
            _waited.owners = None
    too_early: WalkDone | None = getattr(_waited, "too_early", None)
    arrived = now()
    if (
        too_early is not None
        and too_early.kind == "scan"
        and too_early.key == key
        and too_early.ended_at is not None
    ):
        # The scan this consult waited for was still claimed when the consult first
        # looked. A new scan is claimed only after that one is popped, which is after
        # the consult looked and after its ``ended_at`` was written, so any scan
        # claimed since started after the consult's first arrival.
        arrived = min(arrived, too_early.ended_at)
    while True:
        with _scans_lock:
            running = _running_scans.get(key)
            if running is None:
                done = WalkDone(key, now(), kind="scan")
                done.read_at = clock() if clock is not None else None
                _running_scans[key] = done
                break
        joinable = running.started >= arrived
        if may_defer and _hands_back_its_thread():
            raise WalkInFlight(running, joinable=joinable)
        running.wait()
        if joinable and running.sample is not None:
            return list(running.sample)
    try:
        rows = scan()
    except BaseException:
        # A scan that raised gives its waiters no rows; they share the next scan.
        _end_scan(key, done, None, now)
        raise
    _end_scan(key, done, rows, now)
    _waited.owners = done.owners  # this caller's own reads fill the reading's answers
    return list(rows)


def _end_scan(
    key: tuple[str, int], done: WalkDone, rows: list[Any] | None, now: Callable[[], float]
) -> None:
    """Drop *done*'s claim and wake its waiters, outside any lock."""
    done.ended_at = now()
    with _scans_lock:
        if _running_scans.get(key) is done:
            _running_scans.pop(key)
    done.set(rows)
    with _scans_lock:  # only once its rows are set: a reader of _last_scans takes them
        if rows is not None and done.read_at is not None:
            keep = done.read_at - _TREE_SAMPLE_KEEP_SECS
            for old in [k for k, d in _last_scans.items() if (d.read_at or 0) < keep]:
                _last_scans.pop(old)
            # A finished scan's command lines outlive their processes until the next one.
            size = sum(len(str(row)) for row in rows)
            _last_scans.pop(key, None)
            if size <= _LAST_SCAN_MAX_CHARS:
                _last_scans[key] = done
            while len(_last_scans) > _LAST_SCANS_MAX:
                del _last_scans[next(iter(_last_scans))]
