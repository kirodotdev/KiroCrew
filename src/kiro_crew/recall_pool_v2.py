"""A V2 member store's ``memory_recall`` and turn-context reads, answered by
recall-pool children.

Why
---
One V2 recall holds the interpreter lock for about 0.4 s of scoring. Every call in
the gateway shares that lock, so twenty parallel calls take twenty times one and
the tail runs into the route's deadline. A child is its own interpreter, so
children add cores.

The process model is :mod:`kiro_crew.recall_pool`'s: a ``python -P -m
kiro_crew.recall_pool`` child, JSON lines on its pipes, the query embedding
answered by the gateway's embedder over the pipe (:func:`recall_pool.exchange`),
stopped by stdin EOF or a parent that went away. Only the sizing and what a job
asks differ, and they live here.

A V2 store's three turn-context reads use this same per-store pool when
``memory.recall_pool_processes`` is on (:func:`offload`): the child runs the same
context method and returns its rendered text. Unlike the explicit recall API, a
context read starts a child even when the store is cold, because the setting is
the opt-in for turn-context offload.

Elastic, per store
------------------
Each store gets its own pool, and each child of it opens exactly that store's file
(``store_for`` on the job's ``db_path``) and refuses a job naming any other one, so a
child never answers from another bot's store.

A pool holds no process until its store is wanted: the second recall of the store
within :data:`REPEAT_WINDOW_SECS` starts :data:`START_CHILDREN` children in the
background, so a store recalled now and then costs nothing. A caller that finds
every warm child busy waits for one (at most :data:`WAIT_FOR_CHILD_SECS`) and asks
for one more child per waiting caller, up to :data:`CEILING`. A child above
:data:`START_CHILDREN` idle for :data:`SHRINK_IDLE_SECS` is stopped, and the last
ones after :data:`IDLE_STOP_SECS`, so a quiet store goes back to no process. A pool
whose store the gateway released is stopped whole.

The whole machine holds at most :data:`MAX_CHILDREN` recall children. When it is
full, a store that wants one more takes a child idle for :data:`SHED_IDLE_SECS`
from a store recalled less than half as often in the last
:data:`DEMAND_WINDOW_SECS`; with none to take, its calls run in the gateway.

No call fails because of the pool
---------------------------------
A child counts only once it has opened the store and built its index (17-23 s on a
large store). While none is warm, during a rebuild after a crash, while spawning is
backing off, or when the wait for a busy child runs out, the call runs in the
gateway exactly as it would without the pool. A call whose child died, hung or
answered an error is run once more in the gateway.

The same answer
---------------
The child runs the same ``VectorMemoryStore.recall`` with the same filters. What a
recall touches outside the store comes back to the gateway:

* the ``memory.recall`` decision hook (``keep``) runs in the gateway: the child
  sends the episodes its budget chose and gets back which of them to keep;
* the uses ``memory_usage`` notes are noted on the gateway's store, inside the
  handler's own collection, so the session's memory mode still decides;
* the injection receipts and context omissions are replayed into the gateway's
  collectors (:func:`recall_pool._replay_records`).

A child's index follows the store read-only (``memory_index.store_index``,
"Follower"): it catches up from the change log before every search, so a write
committed before the call started is in the answer, as in the gateway.
"""

from __future__ import annotations

import asyncio
import atexit
import contextvars
import dataclasses
import functools
import logging
import subprocess
import threading
import time
import weakref
from collections import Counter, deque
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path
from typing import Any, Awaitable, Callable

from kiro_crew import platform_compat, recall_pool
from kiro_crew.consolidation_write_child import ChildUnavailable, _Conn
from kiro_crew.embeddings_child import _CHILD_STOP_WAIT_SECS
from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor

logger = logging.getLogger("kiro_crew.vector_memory")

#: Children a store's pool starts with once it is wanted.
START_CHILDREN = 2
#: Most children one store's pool grows to.
CEILING = recall_pool.MAX_POOL_PROCESSES
#: Most recall children on the whole machine, across every store: the cores this
#: process may use (affinity, capped by a cgroup ``cpu.max`` quota), at most 8. ``None`` sizes it from the host
#: on each spawn (:func:`_max_children`), so a recall child that imports this module
#: reads no cgroup. Each spawn also needs :data:`CHILD_MAX_RSS_MB` free.
MAX_CHILDREN: int | None = None
#: A second recall of one store within this long (or one that has to wait) makes the
#: store want children. A store recalled less often costs nothing.
REPEAT_WINDOW_SECS = 30.0
#: How far back a store's recalls count when stores compete for children.
DEMAND_WINDOW_SECS = 60.0
#: A child is given up to a busier store only after this long with no job.
SHED_IDLE_SECS = 10.0
#: A child above :data:`START_CHILDREN` with no job for this long is stopped.
SHRINK_IDLE_SECS = 60.0
#: The last children of a store with no job for this long are stopped too, so a
#: quiet store holds no process.
IDLE_STOP_SECS = 600.0
#: Longest a caller waits for a busy child before it runs in the gateway.
WAIT_FOR_CHILD_SECS = 10.0
#: Time a caller keeps before its route's deadline for the gateway's own recall:
#: the wait for a child ends this long before the deadline.
LOCAL_RESERVE_SECS = 3.0
#: Least time a child job is started with; with less left the gateway answers.
MIN_JOB_SECS = 1.0
#: Longest a new child may take to open its store and build its index.
WARM_TIMEOUT_SECS = 300.0
#: Longest one recall may take in a child, the decision hook's round trip included.
JOB_TIMEOUT_SECS = recall_pool.JOB_TIMEOUT_SECS
#: Free host memory a new child needs, and the size past which a child exits after
#: its job. A warm child on a 436 MB store measured about 320 MB.
CHILD_MAX_RSS_MB = 2048
#: How often a pool with children checks for idle children, dead children and a
#: released store.
_REAP_EVERY_SECS = 5.0
#: How often an idle child catches its index up with the change log.
_FOLLOW_EVERY_SECS = 5.0
#: The terminal status checked after a marked child ends: ``-SIGKILL``, or 1 on Windows,
#: where ``Popen.kill()`` ends the process with exit code 1.
_KILLED = 1 if platform_compat.IS_WINDOWS else -platform_compat.SIGKILL

#: Off in the test suite (``test/conftest_resets_recall_pool.py``), where a recall
#: must not start real children; tests of this module turn it back on.
ENABLED = True

_now = time.monotonic


def _max_children() -> int:
    """:data:`MAX_CHILDREN`, or the cores this process may use, at most 8, when unset.

    The cores are the affinity count (``taskset``, a cpuset) capped by a cgroup
    quota. One child per core: a warm child's job is about 110 ms of one core, and
    on four cores four children cut the p95 at 20 callers by a third against two,
    while eight gain little more. A warm child holds about 160 MB. An unknown core
    count answers 1.
    """
    if MAX_CHILDREN is not None:
        return MAX_CHILDREN
    from kiro_crew.cpu_affinity import affinity_cpu_count
    from kiro_crew.session_start_sizing import quota_capped_cpus

    cores = quota_capped_cpus(affinity_cpu_count())
    if not cores:
        return 1
    return max(1, min(recall_pool.MAX_POOL_PROCESSES, cores))


class _Budget:
    """The machine-wide count of recall children, live or starting, across stores."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.used = 0

    def take(self, n: int) -> int:
        with self.lock:
            got = max(0, min(n, _max_children() - self.used))
            self.used += got
            return got

    def give(self, n: int = 1) -> None:
        with self.lock:
            self.used = max(0, self.used - n)


_budget = _Budget()


class _Child:
    def __init__(self, conn: _Conn) -> None:
        self.conn = conn
        self.last_job_end = _now()
        self._closed = threading.Event()
        self._close_lock = threading.Lock()

    @property
    def alive(self) -> bool:
        return self.conn.proc.poll() is None

    def killed(self) -> bool:
        """Whether the process ended with the kill's status; waits, bounded, for it to end."""
        try:
            return self.conn.proc.wait(_CHILD_STOP_WAIT_SECS) == _KILLED
        except subprocess.TimeoutExpired:
            return False

    def close(self) -> None:
        """Stop the process and hand its slot back, once, whichever thread asks."""
        with self._close_lock:
            if self._closed.is_set():
                return
            self._closed.set()
        self.conn.close()
        _budget.give()


class StorePool:
    """The children that answer one store's recalls: none until the store is wanted."""

    def __init__(
        self,
        tier: Any,
        store_name: str,
        *,
        ceiling: int = CEILING,
        argv: list[str] | None = None,
        env: dict[str, str] | None = None,
        free_memory_mb: Callable[[], float] | None = None,
    ) -> None:
        self.db_path = str(tier._db_path)
        self.store_name = store_name
        self.embedding_dim = getattr(tier, "_embedding_dim", None)
        self.ceiling = max(1, min(ceiling, recall_pool.MAX_POOL_PROCESSES))
        self._tier = weakref.ref(tier)
        self._argv = argv
        self._env = env
        self._free_memory_mb = free_memory_mb
        self._cond = threading.Condition()
        self._idle: list[_Child] = []  # most recently used last
        self._busy: set[_Child] = set()
        self._starting = 0
        self._waiting = 0
        # A pool closed while it backs off is rebuilt with the same backoff.
        self._failures, self._down_until = _backoffs.get((self.db_path, store_name), (0, 0.0))
        self._next_id = 0
        self._closed = False
        self._recalls: deque[float] = deque(maxlen=256)
        self._reaper: threading.Thread | None = None
        #: Children still warming up, so close() can stop them too.
        self._warming: set[_Conn] = set()
        #: The busy and warming children this pool's close began to stop while alive.
        self._stopped_busy: set[_Child] = set()
        self._stopped_warming: set[_Conn] = set()
        self.spawns = 0

    # sizing

    def counts(self) -> dict[str, int]:
        with self._cond:
            return {
                "idle": len(self._idle),
                "busy": len(self._busy),
                "starting": self._starting,
                "waiting": self._waiting,
            }

    def pids(self) -> list[int]:
        with self._cond:
            return [c.conn.proc.pid for c in (*self._idle, *self._busy)]

    def _live(self) -> int:
        return len(self._idle) + len(self._busy)

    def demand(self) -> int:
        """Recalls of this store in the last :data:`DEMAND_WINDOW_SECS`."""
        cutoff = _now() - DEMAND_WINDOW_SECS
        with self._cond:
            return sum(1 for t in self._recalls if t >= cutoff)

    def grow(self, wanted: int) -> None:
        """Start children until *wanted* are live or starting, within this store's
        ceiling and the machine's :data:`MAX_CHILDREN`. A busier store takes an idle
        child from a quieter one when the machine is full."""
        with self._cond:
            if self._closed or _now() < self._down_until:
                return
            missing = min(wanted, self.ceiling) - self._live() - self._starting
            if missing <= 0:
                return
            # Counted as starting before the lock is dropped: a caller that grows this
            # store meanwhile sees them, so it asks the machine and the quieter stores
            # only for what these do not cover.
            self._starting += missing
        try:
            granted = _budget.take(missing)
            if granted < missing:
                granted += _reclaim_for(self, missing - granted)
        except BaseException:
            with self._cond:
                self._starting -= missing
            raise
        with self._cond:
            # What the machine did not grant stops counting, and so does everything
            # once the pool has closed.
            start = 0 if self._closed else granted
            self._starting -= missing - start
            if granted and (self._reaper is None or not self._reaper.is_alive()):
                self._reaper = threading.Thread(
                    target=self._reap_loop, name="kc-recall2-reap", daemon=True
                )
                self._reaper.start()
        if granted > start:
            _budget.give(granted - start)
        for _ in range(start):
            threading.Thread(target=self._bring_up, name="kc-recall2-spawn", daemon=True).start()

    def shed_idle(self) -> bool:
        """Stop this store's longest-idle child for a busier store; ``False`` if none."""
        with self._cond:
            # Only one idle for a while: a child between two calls of a burst stays.
            if not self._idle or _now() - self._idle[0].last_job_end < SHED_IDLE_SECS:
                return False
            child = self._idle.pop(0)
        child.close()
        return True

    def _warm_job(self) -> dict[str, Any]:
        return {
            "kind": "warm_v2",
            "db_path": self.db_path,
            "store": self.store_name,
            "embedding_dim": self.embedding_dim,
        }

    def _bring_up(self) -> None:
        conn: _Conn | None = None
        closed = False
        refused = False
        try:
            conn = recall_pool.spawn_child(
                CHILD_MAX_RSS_MB,
                argv=self._argv,
                env=self._env,
                free_memory_mb=self._free_memory_mb,
            )
            with self._cond:
                closed = self._closed
                if not closed:
                    self._warming.add(conn)
            if closed:
                raise ChildUnavailable("the pool closed while the child started")
            frame = recall_pool.exchange(
                conn, self._warm_job(), 0, timeout=WARM_TIMEOUT_SECS, serve={}
            )
            if not frame.get("ok"):
                refused = True
                raise ChildUnavailable(str(frame.get("message") or "warm-up failed"))
        except Exception as exc:  # noqa: BLE001 - any failure hands the slot back
            own_stop = False
            if conn is not None:
                with self._cond:
                    marked = conn in self._stopped_warming
                    self._warming.discard(conn)
                conn.close()
                # No backoff: the pool was closed before warm-up, or the connection was marked
                # and its terminal status is ``_KILLED``. A warm-up the child itself refused
                # always backs off, whatever stopped it later.
                own_stop = not refused and (closed or (marked and conn.proc.returncode == _KILLED))
            _budget.give()
            with self._cond:
                self._starting -= 1
                if not own_stop:
                    self._backoff_locked(f"could not start: {exc}")
                self._cond.notify_all()
            return
        child = _Child(conn)
        with self._cond:
            self._warming.discard(conn)
            self._starting -= 1
            if not self._closed:
                self.spawns += 1
                self._idle.append(child)
                self._cond.notify()
                return
        child.close()

    def _backoff_locked(self, why: str) -> None:
        self._failures += 1
        delay = min(
            recall_pool._BACKOFF_CAP_SECS,
            recall_pool._BACKOFF_BASE_SECS * 2 ** min(self._failures - 1, 16),
        )
        self._down_until = _now() + delay
        _backoffs[(self.db_path, self.store_name)] = (self._failures, self._down_until)
        logger.warning(
            "Recall child for store %s failed (%s); recalls run in the gateway, and no "
            "child is started for %.0f s",
            self.store_name,
            why,
            delay,
        )

    # jobs

    def acquire(self, wait: float = WAIT_FOR_CHILD_SECS) -> _Child | None:
        """A warm free child, or ``None`` when the caller must run in the gateway.

        Every call counts as a recall of this store. The first child is asked for by
        the second recall within :data:`REPEAT_WINDOW_SECS`; until one is warm, every
        call runs in the gateway.
        """
        with self._cond:
            if self._closed:
                return None
            now = _now()
            repeat = bool(self._recalls) and now - self._recalls[-1] <= REPEAT_WINDOW_SECS
            self._recalls.append(now)
            if self._idle:
                return self._take_locked()
            if not self._live():
                wanted = START_CHILDREN if repeat or self._starting else 0
                waiting = False
            else:
                self._waiting += 1
                wanted = len(self._busy) + self._waiting
                waiting = True
        self.grow(wanted)
        if not waiting:
            return None
        with self._cond:
            try:
                deadline = _now() + wait
                while not self._idle and not self._closed and self._live():
                    remaining = deadline - _now()
                    if remaining <= 0:
                        return None
                    self._cond.wait(remaining)
            finally:
                self._waiting -= 1
            if not self._idle or self._closed:
                return None
            return self._take_locked()

    def acquire_ready(
        self,
        wait: float,
        *,
        start_children: int = 1,
        ceiling: int | None = None,
    ) -> _Child | None:
        """A warm child for a turn-context read, starting one even when cold.

        The V1 context pool waits for a child on its first read; the explicit V2
        recall API deliberately does not (:meth:`acquire`). A context read follows
        the V1 contract: start up to *start_children*, wait at most *wait* for one,
        and return ``None`` so the caller reads in the gateway when none comes up.

        *ceiling* bounds how many children this call may use without changing the
        pool's own ceiling (the explicit recall API shares the pool). Every caller
        that has to wait is counted before the pool grows, so a cold burst asks
        for the configured capacity instead of leaving waiters stuck behind the
        first children. The target is busy children plus waiting callers:
        :meth:`grow` already counts the children still starting against it.
        """
        limit = self.ceiling if ceiling is None else max(1, min(ceiling, self.ceiling))
        deadline = _now() + max(0.0, wait)
        with self._cond:
            if self._closed:
                return None
            self._recalls.append(_now())
            if self._idle:
                return self._take_locked()
            self._waiting += 1
            wanted = min(limit, max(start_children, len(self._busy) + self._waiting))
        try:
            self.grow(wanted)
            with self._cond:
                while not self._idle and not self._closed:
                    if not self._live() and not self._starting:
                        return None
                    remaining = deadline - _now()
                    if remaining <= 0:
                        return None
                    self._cond.wait(remaining)
                if self._closed or not self._idle:
                    return None
                return self._take_locked()
        finally:
            with self._cond:
                self._waiting -= 1
                self._cond.notify_all()

    def _take_locked(self) -> _Child:
        child = self._idle.pop()
        self._busy.add(child)
        return child

    def release(self, child: _Child, outcome: str, *, own: bool = False) -> None:
        """Return *child* after a job: ``ok``, ``recycled`` (it is exiting past its
        memory limit) or ``lost`` (it died or hung; starts the backoff). A lost recall
        avoids a backoff only when its child was marked by close and its terminal status
        is ``_KILLED``. *own* is true for a job that failed before the mark."""
        with self._cond:
            self._busy.discard(child)
            if outcome == "ok" and child.alive and not self._closed:
                child.last_job_end = _now()
                self._idle.append(child)
                self._failures = 0
                self._down_until = 0.0
                _backoffs.pop((self.db_path, self.store_name), None)
                self._cond.notify()
                return
        child.close()
        killed = outcome == "lost" and not own and child.killed()
        with self._cond:
            if outcome == "lost" and not (killed and child in self._stopped_busy):
                self._backoff_locked("a recall was lost")
            # Waiters re-check: with no live child left they go to the gateway.
            self._cond.notify_all()

    def run(
        self,
        child: _Child,
        job: dict[str, Any],
        serve: dict[str, Callable],
        timeout: float = JOB_TIMEOUT_SECS,
    ) -> dict[str, Any]:
        """Run *job* on *child* within *timeout*, a limit on the child's health and
        never the caller's time; raises :class:`ChildUnavailable` when it did not
        finish (a child past it is stopped)."""
        with self._cond:
            self._next_id += 1
            job_id = self._next_id
        try:
            frame = recall_pool.exchange(child.conn, job, job_id, timeout=timeout, serve=serve)
        except BaseException:
            with self._cond:
                own = child not in self._stopped_busy
            self.release(child, "lost", own=own)
            raise
        self.release(child, "recycled" if frame.get("recycle") else "ok")
        return frame

    # upkeep

    def _reap_loop(self) -> None:
        while True:
            time.sleep(_REAP_EVERY_SECS)  # flake-ok: a background upkeep cadence
            if not self.reap():
                return

    def reap(self) -> bool:
        """Stop dead children and idle ones; ``False`` once the pool holds none."""
        if self._tier() is None:
            self.close()
        stop: list[_Child] = []
        with self._cond:
            if self._closed:
                return False
            now = _now()
            keep = [c for c in self._idle if c.alive]
            stop = [c for c in self._idle if not c.alive]
            # Oldest idle first: the list is most recently used last.
            for child in list(keep):
                live = len(keep) + len(self._busy)
                idle_for = now - child.last_job_end
                if (live > START_CHILDREN and idle_for >= SHRINK_IDLE_SECS) or (
                    idle_for >= IDLE_STOP_SECS
                ):
                    keep.remove(child)
                    stop.append(child)
            self._idle = keep
            # An empty pool closes, so a later recall builds a fresh one; one that
            # is backing off stays, so its backoff still holds.
            empty = not self._live() and not self._starting and now >= self._down_until
            if empty:
                self._closed = True
        for child in stop:
            child.close()
        if empty:
            _forget(self)
            return False
        return True

    def close(self) -> None:
        with self._cond:
            self._closed = True
            children = [*self._idle, *self._busy]
            warming = list(self._warming)
            busy = set(self._busy)
            self._idle = []
            self._busy = set()
            self._cond.notify_all()
        # Each live busy or warming child is marked just before close asks it to stop. A
        # failure that surfaced earlier, or a child that ends by itself with a status other
        # than ``_KILLED``, still backs off.
        for child in children:
            if child in busy and child.alive:
                with self._cond:
                    self._stopped_busy.add(child)
            child.close()
        # A warming child's own thread hands its slot back when its warm-up fails.
        for conn in warming:
            if conn.proc.poll() is None:
                with self._cond:
                    self._stopped_warming.add(conn)
            conn.close()
        _forget(self)


_pools: dict[tuple[str, str], StorePool] = {}
#: ``(failures, down_until)`` per store, kept when its pool closes empty so the
#: next pool for the store keeps backing off instead of starting over at 1 s.
_backoffs: dict[tuple[str, str], tuple[int, float]] = {}
_pools_lock = threading.Lock()
_atexit_registered = False


def _forget(pool: StorePool) -> None:
    with _pools_lock:
        if _pools.get((pool.db_path, pool.store_name)) is pool:
            del _pools[(pool.db_path, pool.store_name)]


def _reclaim_for(pool: StorePool, n: int) -> int:
    """Slots freed for *pool* by stopping idle children of quieter stores."""
    mine = pool.demand()
    with _pools_lock:
        others = [p for p in _pools.values() if p is not pool]
    others.sort(key=lambda p: p.demand())
    got = 0
    for other in others:
        # At most half as busy: two stores about as busy keep what they hold, so
        # neither stops a warm child the other then has to start again.
        while got < n and other.demand() * 2 < mine and other.shed_idle():
            got += _budget.take(1)
        if got >= n:
            break
    return got


def _eligible(tier: Any, store_name: str | None) -> bool:
    from kiro_crew.memory_stores import named_store_of_db
    from kiro_crew.vector_memory import VectorMemoryStore

    if not ENABLED or recall_pool.in_child() or not store_name:
        return False
    if type(tier) is not VectorMemoryStore or tier.algorithm_version != "v2":
        return False
    db_path = getattr(tier, "_db_path", None)
    if not isinstance(db_path, Path) or not db_path.exists():
        return False
    # The pool's key is the file AND the name it is declared under, checked here so a
    # tier and a name that disagree never share children.
    return named_store_of_db(db_path) == store_name


def pool_for(tier: Any, store_name: str | None) -> StorePool | None:
    """The pool for *tier*'s store (no children until wanted); ``None`` when not eligible."""
    global _atexit_registered
    if not _eligible(tier, store_name):
        return None
    assert store_name
    key = (str(tier._db_path), store_name)
    with _pools_lock:
        pool = _pools.get(key)
        stale = pool is not None and (
            pool._closed
            or pool._tier() is not tier
            or pool.embedding_dim != getattr(tier, "_embedding_dim", None)
        )
    if pool is not None and stale:
        pool.close()
        pool = None
    if pool is None:
        with _pools_lock:
            pool = _pools.get(key)
            if pool is None:
                pool = _pools[key] = StorePool(tier, store_name)
            if not _atexit_registered:
                atexit.register(shutdown)
                _atexit_registered = True
    return pool


def shutdown() -> None:
    """Stop every store's children."""
    with _pools_lock:
        pools = list(_pools.values())
    for pool in pools:
        pool.close()


def encode_filters(filters: Any) -> dict[str, Any] | None:
    if filters is None:
        return None
    return {
        "kind": filters.kind,
        **{
            name: (None if getattr(filters, name) is None else getattr(filters, name).isoformat())
            for name in ("since", "until", "as_of")
        },
    }


def decode_filters(raw: Any) -> Any:
    from kiro_crew.memory_recall_filters import RecallFilters

    if not isinstance(raw, dict):
        return None
    points = {
        name: datetime.fromisoformat(raw[name])
        for name in ("since", "until", "as_of")
        if isinstance(raw.get(name), str)
    }
    return RecallFilters(kind=str(raw.get("kind") or ""), **points)


def _serve_keep(keep: Callable[[list[dict]], list[dict] | None]) -> Callable:
    """Answer the child's ``keep`` question with the gateway's own hook.

    The reply names the rows to keep by position. Every answer the store would treat
    as unusable (``None``, a raise, a non-list, a row it did not offer) is sent as
    ``None``, which the child reads as "keep every row", as the store does.
    """

    def serve(frame: dict[str, Any]) -> dict[str, Any]:
        rows = frame.get("rows")
        if not isinstance(rows, list):
            return {"kept": None}
        narrowed = keep(rows)
        if not isinstance(narrowed, list):
            return {"kept": None}
        position = {id(row): i for i, row in enumerate(rows)}
        if any(id(row) not in position for row in narrowed):
            return {"kept": None}
        return {"kept": [position[id(row)] for row in narrowed]}

    return serve


def _space_stale(tier: Any) -> bool:
    """The gateway-side half of ``check_recall_query``: its managed embedder moved to
    another model than the one the store's vectors came from. A child has no
    embedder of its own, so it cannot see this."""
    from kiro_crew import embeddings

    try:
        with tier._db_lock:
            return tier.embed_fn is embeddings.make_sync_embed_fn() and bool(
                embeddings.store_embedding_space_is_stale(tier)
            )
    except Exception:  # noqa: BLE001 - unknown reads as stale: the gateway answers
        logger.debug("Could not read the store's embedding space", exc_info=True)
        return True


def _managed(tier: Any) -> bool:
    """The store embeds with the gateway's managed embedder, whose cache keeps a vector."""
    from kiro_crew import embeddings

    return tier.embed_fn is not None and tier.embed_fn is embeddings.make_sync_embed_fn()


def _restate_operating_point(tier: Any, result: dict) -> None:
    """Describe the gateway's embedder in ``retrieval.operating_point``.

    The child's describes its own stand-in embedder. The floors it reports say
    whether the query vector was instructed, which is the one fact taken from it.
    """
    from kiro_crew import memory_v2
    from kiro_crew.memory_recall import v2_operating_point

    evidence = result.get("retrieval")
    if not isinstance(evidence, dict):
        return
    point = evidence.get("operating_point")
    if not isinstance(point, dict):
        return
    instructed = point.get("short_cosine_floor") == memory_v2.INSTRUCTED_SHORT_COSINE_FLOOR
    evidence["operating_point"] = v2_operating_point(
        tier.recorded_embedding_space(), embed_fn=tier.embed_fn, instructed=instructed
    )


@dataclasses.dataclass
class Candidate:
    """A child's answer before the gateway takes it: nothing is recorded yet."""

    result: dict
    frame: dict[str, Any]


def in_child(
    tier: Any,
    store_name: str | None,
    query: str,
    *,
    cap: int,
    project_dir: str | None,
    keep: Callable[[list[dict]], list[dict] | None] | None,
    conversation_id: str,
    filters: Any = None,
) -> Candidate | None:
    """``tier.recall(...)`` answered by a warm child of the store's pool, or ``None``
    when the caller must run the recall in the gateway.

    ``None`` covers every case the pool does not answer: not eligible, no warm child
    in time, too little time left to start a job, a child lost or reporting an error
    (the gateway's run is the one retry), and an embedding model that moved. Records
    nothing: :func:`accept` does, for the answer the caller takes.

    The time it may spend is the deadline of the ``embedding_work`` in this thread's
    context, which :func:`answer` sets to the attempt's (it computes no deadline of
    its own). A job, once sent, runs to its end however late: the caller stops
    waiting at that deadline, and this thread still reads the child's last frame,
    so no healthy child is stopped for the caller's lack of time. The query embed,
    made before the wait for a child, spends the same deadline.
    """
    from kiro_crew.embeddings import PRIORITY_INTERACTIVE, embedding_work

    attempt = embedding_work.get()

    def left() -> float:
        return WAIT_FOR_CHILD_SECS if attempt is None else attempt.deadline - time.monotonic()

    # First, so an attempt that started late takes no lock for a caller already gone.
    if left() < MIN_JOB_SECS or (attempt is not None and attempt.expired()):
        return None
    pool = pool_for(tier, store_name)
    if pool is None or _space_stale(tier):
        return None
    live = pool.counts()
    if query.strip() and cap > 0 and _managed(tier) and live["idle"] + live["busy"]:
        # Embed before taking a seat, so a child is held for its search only. The
        # vector stays in the managed embedder's cache, which answers the child's
        # request for the same query. A pool with no child sends the call to the
        # gateway, which embeds it there, so none is made here.
        tier._try_embed(query, PRIORITY_INTERACTIVE, query=True)
        if left() < MIN_JOB_SECS or (attempt is not None and attempt.expired()):
            return None  # the embed took the time: no seat is taken

    child = pool.acquire(max(0.0, min(WAIT_FOR_CHILD_SECS, left() - MIN_JOB_SECS)))
    if child is None:
        return None
    if left() < MIN_JOB_SECS or (attempt is not None and attempt.cancelled.is_set()):
        pool.release(child, "ok")  # too little time to use it: give it back unused
        return None
    job = {
        "kind": "recall_v2",
        "db_path": pool.db_path,
        "store": pool.store_name,
        "embedding_dim": pool.embedding_dim,
        "embed_available": tier.embed_fn is not None,
        "space_generation": tier.space_generation,
        "args": {
            "query": query,
            "cap": cap,
            "project_dir": project_dir,
            "conversation_id": conversation_id,
            "filters": encode_filters(filters),
            "keep": keep is not None,
        },
    }
    serve: dict[str, Callable] = {"embed": recall_pool._serve_embed(tier)}
    if keep is not None:
        serve["keep"] = _serve_keep(keep)
    try:
        frame = pool.run(child, job, serve)
    except ChildUnavailable as exc:
        logger.warning("A recall child was lost (%s); answering in the gateway", exc)
        return None
    result = frame.get("result")
    if not frame.get("ok") or not isinstance(result, dict):
        logger.warning(
            "A recall child reported an error (%s); answering in the gateway",
            frame.get("message"),
        )
        return None
    if _space_stale(tier):
        # The embedding model moved while the child read: the gateway's own recall
        # discards such an answer and ranks by keyword, so it answers this one.
        return None
    _restate_operating_point(tier, result)
    return Candidate(result, frame)


def accept(tier: Any, candidate: Candidate) -> dict:
    """Take *candidate* as the call's answer: record its receipts and uses here."""
    from kiro_crew import memory_usage

    recall_pool._replay_records(candidate.frame)
    uses = candidate.frame.get("uses")
    if isinstance(uses, dict):
        memory_usage.note(
            tier,
            Counter({str(k): int(n) for k, n in uses.items() if isinstance(n, int)}).elements(),
        )
    return candidate.result


def offload(tier: Any, kind: str, args: dict[str, Any]) -> str | None:
    """One V2 turn-context read from a recall child, or ``None`` to read here.

    ``memory.recall_pool_processes`` is the switch: off keeps the read in the
    gateway. On, a child of the store's own pool runs the same store method as the
    gateway would and returns its text. A cold pool starts a child and waits, as the
    V1 context pool does; a child that cannot start, dies, or reports an error
    leaves the read to the gateway.
    """
    from kiro_crew import memory_usage

    if (
        not ENABLED
        or recall_pool.in_child()
        or recall_pool.v2_context_offload_suppressed()
        or kind not in recall_pool.KINDS
    ):
        return None
    processes, _max_mb = recall_pool.settings()
    if processes < 1:
        return None
    store_name = str(getattr(tier, "_memory_store_name", "") or "")
    try:
        pool = pool_for(tier, store_name)
        if pool is None:
            return None
        child = pool.acquire_ready(
            recall_pool.QUEUE_WAIT_SECS,
            start_children=min(processes, START_CHILDREN),
            ceiling=max(1, min(processes, CEILING)),
        )
    except Exception:  # noqa: BLE001 - a pool problem leaves the read in the gateway
        logger.warning("Could not start a V2 context recall child; reading here", exc_info=True)
        return None
    if child is None:
        return None
    job = {
        "kind": "context_v2",
        "read": kind,
        "db_path": pool.db_path,
        "store": pool.store_name,
        "embedding_dim": pool.embedding_dim,
        "embed_available": tier.embed_fn is not None,
        "space_generation": tier.space_generation,
        "untracked": memory_usage.is_untracked(),
        "args": args,
    }
    try:
        frame = pool.run(child, job, {"embed": recall_pool._serve_embed(tier)})
    except Exception:  # noqa: BLE001 - a child that did not answer means reading here
        logger.warning("A context recall child was lost; reading here", exc_info=True)
        return None
    text = frame.get("text")
    if not frame.get("ok") or not isinstance(text, str):
        logger.warning(
            "A context recall child reported an error (%s); reading here",
            frame.get("message"),
        )
        return None
    if tier.space_generation != job["space_generation"] or _space_stale(tier):
        # The embedding model moved while the child read, which a child cannot see,
        # so the gateway reads this one again itself. A swap that finished meanwhile
        # leaves the store current: only the job's generation shows the old space.
        return None
    recall_pool._replay_records(frame)
    uses = frame.get("uses")
    if isinstance(uses, dict):
        counts = Counter({str(k): int(n) for k, n in uses.items() if isinstance(n, int)})
        if counts:
            memory_usage.note(tier, counts.elements())
    return text


#: Threads that wait on children. A child's caller only waits on a pipe, so these
#: are not the gateway's eight recall threads: those stay for recalls run here.
_WAITERS = 32
_executor: EnqueueOnlyThreadPoolExecutor | None = None
_executor_lock = threading.Lock()


def _waiters() -> EnqueueOnlyThreadPoolExecutor:
    """The waiter threads. Enqueue-only, so a submit never starts a thread on the
    event loop; built on a worker thread the first time (it starts one there)."""
    global _executor
    with _executor_lock:
        if _executor is None:
            _executor = EnqueueOnlyThreadPoolExecutor(_WAITERS, thread_name_prefix="kc-recall2")
        return _executor


def _drop_late(future: "asyncio.Future[Candidate | None]") -> None:
    """Read and drop an answer that came after the caller moved on."""
    if not future.cancelled():
        future.exception()


async def answer(
    tier: Any,
    store_name: str | None,
    query: str,
    *,
    run_here: Callable[[], Awaitable[dict]],
    on_accept: Callable[[], None] | None = None,
    **kwargs: Any,
) -> dict:
    """The recall answer: from a child when one is warm, else ``await run_here()``.

    **The time budget.** The route owns one deadline (``embedding_work``). This is the
    only place it is split: the child attempt gets it minus :data:`LOCAL_RESERVE_SECS`,
    as a copy of the same work (same cancellation) that everything in the attempt
    reads (the wait for a child, and the embed and decision-hook callbacks the
    gateway answers). At the attempt's deadline the caller stops waiting and runs
    ``run_here`` with the reserve left; the attempt's thread finishes the job and the
    late answer is dropped. With under :data:`MIN_JOB_SECS` left, the gateway answers.

    *kwargs* are :func:`in_child`'s. *on_accept* runs only when a child's answer is
    the one returned (the caller moves the attempt's held decision onto its own).
    """
    from kiro_crew.embeddings import embedding_work

    if not ENABLED or recall_pool.in_child():
        return await run_here()
    work = embedding_work.get()
    attempt = (
        None
        if work is None
        else dataclasses.replace(work, deadline=work.deadline - LOCAL_RESERVE_SECS)
    )
    if attempt is not None and attempt.deadline - time.monotonic() < MIN_JOB_SECS:
        return await run_here()
    context = contextvars.copy_context()
    if attempt is not None:
        context.run(embedding_work.set, attempt)

    async def attempt_in_child() -> Candidate | None:
        # Setting up the waiter threads is part of the attempt, so its time counts.
        waiters = _executor if _executor is not None else await asyncio.to_thread(_waiters)
        return await asyncio.get_running_loop().run_in_executor(
            waiters,
            functools.partial(context.run, in_child, tier, store_name, query, **kwargs),
        )

    task = asyncio.ensure_future(attempt_in_child())
    # Registered first: whoever stops waiting, a late outcome is read and dropped.
    task.add_done_callback(_drop_late)
    if attempt is None:
        candidate = await task
    else:
        done, _ = await asyncio.wait({task}, timeout=max(0.0, attempt.deadline - time.monotonic()))
        if not done:
            return await run_here()
        candidate = task.result()
    if candidate is None:
        return await run_here()
    if on_accept is not None:
        on_accept()
    return accept(tier, candidate)


# ── child side ──

_bound: dict[str, str] = {}


def _bound_store(state: Any, job: dict[str, Any]) -> Any:
    """The one store this child serves; raises for a job naming any other."""
    from kiro_crew.memory_stores import named_store_of_db

    db_path, name = job.get("db_path"), job.get("store")
    if not isinstance(db_path, str) or not isinstance(name, str) or not name:
        raise ValueError("a V2 recall job names no store")
    if _bound and (_bound["db_path"], _bound["store"]) != (db_path, name):
        raise PermissionError("this recall child serves another store")
    if named_store_of_db(Path(db_path)) != name:
        raise PermissionError("the job's file is not the store it names")
    store = state.store_for(db_path, job.get("embedding_dim"), follower=True)
    _bound.update(db_path=db_path, store=name)
    return store


def _remote_keep(rpc: Any) -> Callable[[list[dict]], list[dict] | None]:
    def keep(rows: list[dict]) -> list[dict] | None:
        rpc.send({"op": "keep", "rows": rows})
        reply = rpc.next()
        if reply is None:
            raise SystemExit(0)  # the gateway is gone
        kept = reply.get("kept")
        if kept is None:
            return None
        if not isinstance(kept, list) or not all(
            isinstance(i, int) and 0 <= i < len(rows) for i in kept
        ):
            raise ValueError("the gateway's keep answer is not a list of row positions")
        return [rows[i] for i in kept]

    return keep


def child_warm(state: Any, job: dict[str, Any]) -> dict[str, Any]:
    """Open the store and build its index before the child takes recalls."""
    from kiro_crew.memory_index import store_index

    store = _bound_store(state, job)
    state.bind(store, {**job, "embed_available": False})
    # The warm-up recall reads every row, as the gateway's first recall does, so the
    # per-row term caches are full before the first job; the index opens after it.
    settings = getattr(store, "_index_settings", None)
    if settings is not None:
        store._index_settings = dataclasses.replace(settings, mode="off")
    try:
        store.recall("warm up", cap=3000, conversation_id="")
    finally:
        if settings is not None:
            store._index_settings = settings
    index = store_index.index_for(store)
    deadline = time.monotonic() + WARM_TIMEOUT_SECS
    state_name = "scan"
    while index is not None and time.monotonic() < deadline:
        state_name = index.warm_state()
        if state_name != "building":
            break
        time.sleep(0.25)  # flake-ok: polls a background build in a child process
    threading.Thread(target=_follow, args=(store,), name="kc-recall2-follow", daemon=True).start()
    return {"ok": True, "index": state_name if index is not None else "off"}


def _follow(store: Any) -> None:
    """Catch the index up while the child is idle, so a log the owner trimmed past
    an idle child's position does not cost that child a rebuild."""
    from kiro_crew.memory_index import store_index

    while True:
        time.sleep(_FOLLOW_EVERY_SECS)  # flake-ok: a background upkeep cadence
        try:
            index = store_index.index_for(store)
            if index is not None:
                index.warm_state()
        except Exception:  # noqa: BLE001 - the next search catches up anyway
            logger.debug("index follow-up failed", exc_info=True)


def child_context(state: Any, job: dict[str, Any]) -> dict[str, Any]:
    """One turn-context read, as the gateway would run it, and the uses it noted."""
    from kiro_crew import memory_usage

    store = _bound_store(state, job)
    state.bind(store, job)
    with memory_usage.collect() as uses:
        with memory_usage.untracked() if job.get("untracked") else nullcontext():
            text = recall_pool._context_text(
                store, str(job.get("read") or ""), job.get("args") or {}
            )
    counts: Counter[str] = Counter()
    for _store, noted in uses.values():
        counts.update(noted)
    return {"ok": True, "text": text, "uses": dict(counts)}


def child_recall(state: Any, job: dict[str, Any]) -> dict[str, Any]:
    """One V2 recall, as the gateway would run it, and the uses it noted."""
    from kiro_crew import memory_usage

    store = _bound_store(state, job)
    state.bind(store, job)
    args = job.get("args") or {}
    filters = decode_filters(args.get("filters"))
    kwargs: dict[str, Any] = {} if filters is None else {"filters": filters}
    with memory_usage.collect() as uses:
        result = store.recall(
            str(args.get("query", "")),
            cap=int(args.get("cap", 3000)),
            project_dir=args.get("project_dir"),
            keep=_remote_keep(state.rpc) if args.get("keep") else None,
            conversation_id=str(args.get("conversation_id", "")),
            **kwargs,
        )
    counts: Counter[str] = Counter()
    for _store, noted in uses.values():
        counts.update(noted)
    return {"ok": True, "result": result, "uses": dict(counts)}
