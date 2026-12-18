"""The runtime fabric's half of :mod:`kiro_crew.mcp_shared_calls`: loaded only with the
switch on.

``OnStepPool`` runs a whole tool call on the step pool, ``RankedStepPool`` is main's
``_StepPool`` with a ranked queue (a person's step first), and the bounds the stdio loop
takes with the fabric on. Main's module keeps main's pool and main's bounds; the loop
reaches this module through ``mcp_shared_dispatch_fabric`` only when the switch is on.
"""

from __future__ import annotations

import concurrent.futures
import functools
import itertools
import queue
import threading
import time
from contextvars import ContextVar
from typing import Any, Callable

from kiro_crew import session_directive
from kiro_crew.mcp_shared_calls import DeferredTool, _StepPool

#: The pending-call bound with the runtime fabric on, past any fleet one gateway runs, so
#: a call waits instead of being refused. A request carries its args, up to a 64 MiB
#: frame: ``mcp_shared_dispatch_fabric.FABRIC_HELD_ARGS_BYTES_MAX`` bounds their bytes.
FABRIC_PENDING_CALLS_MAX = 65536

#: The parked-call bound with the runtime fabric on. A parked entry is a dict slot; its
#: steps run on the bounded step pool. Refusing a parked call may repeat work it already
#: did (a spawn POSTed its children), so the bound sits past any fleet one gateway runs,
#: as the pending queue's does. Main's ``DEFERRED_PARKED_MAX`` (64) holds with it off.
FABRIC_DEFERRED_PARKED_MAX = 16384

#: Threads a server that runs every call off its tool thread
#: (``run_mcp_stdio_loop(offload_calls=True)``) runs them on. Each Crew call mostly
#: waits on a loopback round trip to the gateway, so this is how many callers one
#: shared backend serves at once.
OFFLOAD_STEP_WORKERS = 32

#: What a whole call the loop must stop answering is answered with once it has
#: started: it may have done some or all of its work, so "retry" could repeat it.
ABANDONED_WHILE_RUNNING = (
    "This call was still running when the server had to stop answering it, so its "
    "outcome is unknown: some or all of it may have taken effect. Do not repeat it "
    "as it was; first check what it would have changed, then redo only what is missing."
)

#: The key a frame's wire bytes ride under on its request and arguments. The reader sets it
#: after the parse, so a client that sends it is overwritten; ``LoopFabric.wrap_call``
#: takes it off before the tool runs.
WIRE_BYTES = "\x00kirocrew-wire-bytes"

#: :meth:`RankedStepPool.submit`'s rank for a step whose caller names no origin.
STEP_RANK_DEFAULT = 2


_CALL_VOUCH: ContextVar["list[str] | None"] = ContextVar("kirocrew_call_vouch", default=None)


class _CallVouch(list):  # type: ignore[type-arg]
    """``session_directive._VOUCHED`` per call: the slot of the call stepping on this thread."""

    def _on(self, op: str, *args: Any) -> Any:
        return getattr(list, op)(self if (own := _CALL_VOUCH.get()) is None else own, *args)

    __setitem__ = functools.partialmethod(_on, "__setitem__")  # type: ignore[assignment]
    __getitem__ = functools.partialmethod(_on, "__getitem__")  # type: ignore[assignment]
    __len__ = functools.partialmethod(_on, "__len__")  # type: ignore[assignment]
    clear = functools.partialmethod(_on, "clear")  # type: ignore[assignment]


class OnStepPool(DeferredTool):
    """A tool call that runs, whole, as its first step on the step pool.

    One shared Crew backend serves every session of the gateway through one tool
    thread, and a call that held it for its whole length held every other session's
    call behind it (the 1000-worker run: reports waited 1680 s behind a board read).
    The loop wraps each call in one of these when the server asks
    (``offload_calls``): the tool thread frees at once, and a call that is itself
    deferred carries on as its own steps.
    """

    def __init__(self, run: Callable[[], "str | DeferredTool"], held_bytes: int = 0) -> None:
        self._run: "Callable[[], str | DeferredTool] | None" = run
        self.held_bytes = held_bytes  # its args', while parked (``LoopFabric.parked_max``)
        self._inner: DeferredTool | None = None
        self._queued_at = time.monotonic()
        self.phase = "queued"
        self._vouch: list[str] = []  # this call's, across its steps
        if not isinstance(session_directive._VOUCHED, _CallVouch):
            session_directive._VOUCHED = _CallVouch(session_directive._VOUCHED)

    @property
    def whole_call(self) -> bool:
        """Still queued or running as one whole call (not yet its own steps)."""
        return self._inner is None

    def due_at(self) -> float:
        return self._inner.due_at() if self._inner is not None else self._queued_at

    def step(self) -> str | None:
        token = _CALL_VOUCH.set(self._vouch)
        try:
            if self._inner is not None:
                return self._inner.step()
            run, self._run = self._run, None
            if run is None:  # pragma: no cover - the driver never steps a settled call
                return None
            self.phase = "running"
            result = run()
            if isinstance(result, DeferredTool):
                self._inner = result
                return None
            return result
        finally:
            _CALL_VOUCH.reset(token)

    def cancel(self) -> None:
        self._run = None
        if self._inner is not None:
            self._inner.cancel()

    def progress_phase(self) -> str:
        return self._inner.progress_phase() if self._inner is not None else self.phase

    def abandon(self) -> str | None:
        if self._inner is not None:
            return self._inner.abandon()
        if self.phase == "running":
            # Started: some or all of its work may be done, so a retry may repeat it.
            return ABANDONED_WHILE_RUNNING
        # Not run yet: nothing was done, so the caller may retry.
        return None

    def on_settled(self, text: str) -> None:
        if self._inner is not None:
            self._inner.on_settled(text)

    def on_answered(self, written: bool) -> None:
        if self._inner is not None:
            self._inner.on_answered(written)

    def on_relayed(self, text: str) -> None:
        if self._inner is not None:
            self._inner.on_relayed(text)

    def watch(self) -> Any:
        return self._inner.watch() if self._inner is not None else None


class _RankedQueue:
    """The queue main's pool code reads (``put``/``get``), ordered by rank: a lower rank
    first, each rank in arrival order, the shutdown sentinel (``None``) after them all."""

    #: Below every step, so a worker exits only once the queue ahead of it drains.
    _SHUTDOWN_RANK = 1 << 30

    def __init__(self) -> None:
        self._queue: "queue.PriorityQueue[tuple[int, int, Any]]" = queue.PriorityQueue()
        self._seq = itertools.count()
        #: The rank the next ``put`` takes, set by :meth:`RankedStepPool.submit`.
        self.next_rank = STEP_RANK_DEFAULT

    def put(self, item: Any) -> None:
        rank = self._SHUTDOWN_RANK if item is None else self.next_rank
        self._queue.put((rank, next(self._seq), item))

    def get(self) -> Any:
        return self._queue.get()[2]


class RankedStepPool(_StepPool):
    """Main's step pool with a ranked queue: a lower rank first (a person's call, then a
    conductor's: the dispatch loop's ``step_rank``), each rank in arrival order.

    Main's ``submit``, ``_run`` and ``shutdown`` run unchanged on :class:`_RankedQueue`.
    Its own ``__init__``: main's starts its threads on a ``SimpleQueue``, and a thread
    already waiting on that queue would never see this one.
    """

    def __init__(self, workers: int, name: str) -> None:
        self._queue = _RankedQueue()  # type: ignore[assignment]
        self._rank_lock = threading.Lock()
        self._threads: list[threading.Thread] = []
        for i in range(workers):
            thread = threading.Thread(target=self._run, name=f"{name}-{i}", daemon=True)
            try:
                thread.start()
            except RuntimeError:
                self.shutdown()
                raise
            self._threads.append(thread)

    def submit(  # type: ignore[override]
        self, fn: Callable[..., Any], *args: Any, rank: int = STEP_RANK_DEFAULT
    ) -> "concurrent.futures.Future[Any]":
        """Queue ``fn(*args)`` at *rank* through main's ``submit``; never raises."""
        with self._rank_lock:
            self._queue.next_rank = rank  # type: ignore[attr-defined]
            try:
                return super().submit(fn, *args)
            finally:
                self._queue.next_rank = STEP_RANK_DEFAULT  # type: ignore[attr-defined]
