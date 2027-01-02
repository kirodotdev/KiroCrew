"""Per-phase timing of one script-hook fire, logged only when the fire is slow.

When one hook's fire, matcher to verdict, takes ``SLOW_FIRE_WARN_MS`` or more,
:meth:`HookFireTiming.warn_if_slow` logs one warning naming every phase. Each
thread hop reads ``wait`` (until a pool worker started it), ``run`` (in the worker)
and ``resume`` (until the event loop resumed the fire), so a saturated pool or a
stalled event loop shows apart from slow work. A hop that runs several checks in one
worker call names, after it, each check it started before the hop ended, with its time
in the worker up to that end (``run``). ``other`` is the fire's time outside every
phase; ``gc runs`` counts collections per generation (0/1/2) during the fire.

:class:`EventFireTiming` times one whole ``ScriptHookStore.fire`` call, so an event
whose hooks are each under the threshold still logs when together they are not.

A hop runs on :func:`hook_hop_executor`, not on the loop's default executor. A
fire makes several hops per hook, one hook after another, before a tool call is
approved, so on the shared default pool every burst of unrelated work (dashboard
reads, tree walks) was paid once per hop per hook. On its own pool a hop waits
only behind other hook hops, each a few milliseconds of work. A script hook's
sandbox prepare runs on :func:`hook_prepare_executor`, a second small pool, so the
tens of milliseconds it takes never delay those hops either.
"""

from __future__ import annotations

import asyncio
import atexit
import functools
import gc
import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar, copy_context
from typing import Any, TypeVar

from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor

_T = TypeVar("_T")

#: A hook fire at or above this many milliseconds, matcher to verdict, logs one
#: warning with its phases; an event's whole fire at or above it logs one more,
#: unless its only hook logged its own and the time outside that hook was under it.
SLOW_FIRE_WARN_MS = 1000.0

#: A healthy hop (a fire's gate checks, a matcher) takes milliseconds, so this
#: bounds how many can be wedged at once, not throughput: a started call cannot be
#: cancelled and keeps its worker.
_MAX_HOOK_HOP_WORKERS = 8

#: A sandbox prepare is tens of milliseconds of pure-Python path planning, and
#: seconds while CPU-bound threads hold the GIL; eight workers keep that many
#: sessions' prepares from queueing behind each other.
_MAX_HOOK_PREPARE_WORKERS = 8

#: The bundled audit hook's in-gateway append is one append write, so two
#: workers keep healthy appends from queueing. Its own pool because a write stalled
#: on the data home's filesystem cannot be cancelled and keeps its worker: stalled
#: appends then hold only these workers, never the hop pool every hook's governance
#: checks run on.
_MAX_AUDIT_APPEND_WORKERS = 2

#: The most appends queued behind those workers. A healthy append takes milliseconds,
#: so the queue fills only while both workers are stuck. A queued call holds its
#: record, its environment and a copy of the caller's context until a worker takes
#: it, even after its hook timed out, so past this many an append is skipped.
_MAX_AUDIT_APPENDS_WAITING = 16

#: The Hooks page's status save writes ``hooks.json`` under its store's lock, so one
#: worker is enough. Its own pool for the audit pool's reason: a save stalled on the
#: data home's filesystem then holds this worker, never the hop pool.
_MAX_HOOK_PERSIST_WORKERS = 1

_pool: ThreadPoolExecutor | None = None  # process-cache-ok: worker threads, no per-test data
_prepare_pool: ThreadPoolExecutor | None = None  # process-cache-ok: worker threads only
_audit_pool: ThreadPoolExecutor | None = None  # process-cache-ok: worker threads only
_persist_pool: ThreadPoolExecutor | None = None  # process-cache-ok: worker threads only
_pool_lock = threading.Lock()


def _lazy_pool(
    name: str, workers: int, prefix: str, *, join_at_exit: bool = True
) -> ThreadPoolExecutor:
    """Return the module global *name*, creating its pool on first use.

    *join_at_exit* is :class:`EnqueueOnlyThreadPoolExecutor`'s: ``False`` for a pool
    whose work may never return, so a stuck worker cannot hold up interpreter exit.
    """
    pool: ThreadPoolExecutor | None = globals()[name]
    if pool is None:
        with _pool_lock:
            pool = globals()[name]
            if pool is None:
                pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=workers, thread_name_prefix=prefix, join_at_exit=join_at_exit
                )
                atexit.register(pool.shutdown, wait=False, cancel_futures=True)
                globals()[name] = pool
    return pool


def hook_hop_executor() -> ThreadPoolExecutor:
    """Return the process-wide hook hop pool, creating it on first use.

    Threads are named ``mc-hookhop``. Kept off the loop's default executor so a
    busy default pool cannot delay each step of every hook before approval.
    """
    return _lazy_pool("_pool", _MAX_HOOK_HOP_WORKERS, "mc-hookhop")


def hook_prepare_executor() -> ThreadPoolExecutor:
    """Return the process-wide pool for script-hook sandbox prepares.

    Threads are named ``mc-hookprep``. Kept off the default executor for the same
    reason as :func:`hook_hop_executor`, and off that pool so a slow prepare never
    delays a hop.
    """
    return _lazy_pool("_prepare_pool", _MAX_HOOK_PREPARE_WORKERS, "mc-hookprep")


def hook_audit_executor() -> ThreadPoolExecutor:
    """Return the process-wide pool for the bundled audit hook's in-gateway append.

    Threads are named ``mc-hookaudit``. Kept off :func:`hook_hop_executor` so an
    append stalled on a stuck filesystem never takes a worker the governance and
    deny-list hops of other hooks need. Left out of the exit join, so a stuck
    append cannot hold up the gateway's shutdown; an append still in flight then is
    one audit line lost.
    """
    return _lazy_pool("_audit_pool", _MAX_AUDIT_APPEND_WORKERS, "mc-hookaudit", join_at_exit=False)


def audit_append_queue_full() -> bool:
    """Whether :func:`hook_audit_executor` already queues the most appends it may.

    Read from the pool's own queue, so a call counts until a worker takes it, a
    timed-out call whose await was cancelled included.
    """
    return hook_audit_executor()._work_queue.qsize() >= _MAX_AUDIT_APPENDS_WAITING


def hook_persist_executor() -> ThreadPoolExecutor:
    """Return the process-wide pool for the Hooks page's ``hooks.json`` status save.

    Threads are named ``mc-hookpersist``. Kept off :func:`hook_hop_executor` so a
    save stalled on a stuck filesystem never takes a worker the governance and
    deny-list hops of other hooks need.
    """
    return _lazy_pool("_persist_pool", _MAX_HOOK_PERSIST_WORKERS, "mc-hookpersist")


def _gc_collections() -> list[int]:
    return [int(gen.get("collections", 0)) for gen in gc.get_stats()]


class FirePhase:
    """One named step of a hook fire: its wall time and, for a hop, its worker span.

    A hop that runs several checks in one worker call holds each check as one of its
    *steps*. They are made on the loop before the hop, so the worker only stamps their
    times while the loop may read them (:meth:`HookFireTiming.warn_if_slow` on a cancel).
    """

    __slots__ = ("name", "started", "ended", "worker_started", "worker_ended", "steps")

    def __init__(self, name: str, steps: tuple[FirePhase, ...] = ()) -> None:
        self.name = name
        self.started = time.perf_counter()
        self.ended: float | None = None
        self.worker_started: float | None = None
        self.worker_ended: float | None = None
        self.steps = steps

    def worker(self, fn: Callable[..., _T]) -> Callable[..., _T]:
        """Wrap *fn* so the thread that runs it records when it started and returned."""

        def run(*args: Any, **kwargs: Any) -> _T:
            self.worker_started = time.perf_counter()
            try:
                return fn(*args, **kwargs)
            finally:
                self.worker_ended = time.perf_counter()

        return run

    def describe(self, now: float) -> str:
        """The phase as the line names it, counted up to its end (*now* while it is open).

        A cancelled hop's worker runs on past that end, so its worker time, and each check
        it ran, is counted only up to the end, and a check it started after is left out:
        the line names what the fire waited for.
        """
        end = self.ended if self.ended is not None else now
        text = f"{self.name}={_ms(end - self.started)}ms"
        if self.worker_started is None or self.worker_started > end:
            return text
        worker_end = min(self.worker_ended if self.worker_ended is not None else now, end)
        wait = _ms(self.worker_started - self.started)
        run = _ms(worker_end - self.worker_started)
        resume = _ms(end - worker_end)
        ran = [
            step.describe_step(end)
            for step in self.steps
            if step.worker_started is not None and step.worker_started <= end
        ]
        return ", ".join([f"{text} (wait {wait}, run {run}, resume {resume})", *ran])

    def describe_step(self, end: float) -> str:
        """This phase as a check inside a hop: it has only worker time, written as ``run``
        so it does not read as time on the loop. Counted up to *end*, the hop's end."""
        started = self.worker_started if self.worker_started is not None else end
        finished = self.worker_ended if self.worker_ended is not None else end
        run = _ms(min(finished, end) - started)
        return f"{self.name}={run}ms (run {run})"


class HookFireTiming:
    def __init__(self, subject: str, event: str) -> None:
        self.subject = subject
        self.event = event
        self._started = time.perf_counter()
        self._gc_at_start = _gc_collections()
        self._phases: list[FirePhase] = []
        #: Set once :meth:`warn_if_slow` has logged this fire's line.
        self.warned = False

    def elapsed(self) -> float:
        """Seconds since this hook's fire started."""
        return time.perf_counter() - self._started

    def begin(self, name: str, steps: tuple[FirePhase, ...] = ()) -> FirePhase:
        phase = FirePhase(name, steps)
        self._phases.append(phase)
        return phase

    @staticmethod
    def end(phase: FirePhase) -> None:
        phase.ended = time.perf_counter()

    async def hop(
        self,
        name: str,
        fn: Callable[..., _T],
        /,
        *args: Any,
        executor: ThreadPoolExecutor | None = None,
        steps: tuple[FirePhase, ...] = (),
    ) -> _T:
        """Run ``fn(*args)`` on *executor* (:func:`hook_hop_executor` when omitted),
        timed as the phase *name*, with *steps* the checks *fn* stamps as it runs them.

        Like ``asyncio.to_thread``, the call runs in a copy of the caller's context.
        """
        phase = self.begin(name, steps)
        try:
            bound = functools.partial(copy_context().run, phase.worker(fn), *args)
            pool = executor if executor is not None else hook_hop_executor()
            return await asyncio.get_running_loop().run_in_executor(pool, bound)
        finally:
            self.end(phase)

    def warn_if_slow(self, log: logging.Logger) -> None:
        """Log one warning naming every phase when the fire took the threshold or longer.

        A phase still open (a step that raised or timed out) counts until now.
        """
        now = time.perf_counter()
        total = now - self._started
        if total * 1000 < SLOW_FIRE_WARN_MS:
            return
        in_phases = sum((p.ended if p.ended is not None else now) - p.started for p in self._phases)
        parts = ", ".join(p.describe(now) for p in self._phases) or "no phases"
        gc_runs = "/".join(
            str(after - before) for before, after in zip(self._gc_at_start, _gc_collections())
        )
        log.warning(
            "Slow hook fire: %s (%s) took %dms: %s; other=%dms; gc runs=%s",
            self.subject,
            self.event,
            _ms(total),
            parts,
            _ms(max(total - in_phases, 0.0)),
            gc_runs,
        )
        self.warned = True


class EventFireTiming:
    """One event's whole fire: every hook that ran, then the ``hooks.json`` status write."""

    def __init__(self, event: str) -> None:
        self.event = event
        self._started = time.perf_counter()
        self._hooks: list[tuple[str, float]] = []
        self._only_hook_warned = False

    def add(self, hook: HookFireTiming) -> None:
        """Record *hook* as one that ran, with its total up to now."""
        self._hooks.append((hook.subject, hook.elapsed()))
        self._only_hook_warned = len(self._hooks) == 1 and hook.warned

    def warn_if_slow(self, log: logging.Logger) -> None:
        """Log one warning when hooks ran and the whole fire took the threshold or longer.

        ``other`` is the fire's time in no hook that ran: matchers that did not
        match, the bookkeeping between hooks, and the status write. When one hook
        ran and already logged its own line, this line adds only ``other``, so it
        is not logged while ``other`` is under the threshold.
        """
        if not self._hooks:
            return
        total = time.perf_counter() - self._started
        if total * 1000 < SLOW_FIRE_WARN_MS:
            return
        other = max(total - sum(secs for _, secs in self._hooks), 0.0)
        if self._only_hook_warned and other * 1000 < SLOW_FIRE_WARN_MS:
            return
        log.warning(
            "Slow hook event: %s took %dms; hooks=%d: %s; other=%dms",
            self.event,
            _ms(total),
            len(self._hooks),
            ", ".join(f"{name}={_ms(secs)}ms" for name, secs in self._hooks),
            _ms(other),
        )


def _ms(seconds: float) -> int:
    return int(round(seconds * 1000))


#: Set by ``ScriptHookStore.fire`` around one hook's run, so ``run_script_hook`` adds
#: its phases to the fire's line; a direct call is not a fire and logs nothing.
CURRENT_FIRE_TIMING: ContextVar[HookFireTiming | None] = ContextVar(
    "kiro_crew_hook_fire_timing", default=None
)
