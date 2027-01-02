"""Read an artifact's body off the dispatch worker.

The stdio loop runs one tool call's compute at a time on its only worker. A read of
a body of many megabytes can wait minutes while the gateway masks it, and the agent's
own masking pass over the answer takes seconds more. Held on the worker, that read
made every other tool of the same server wait behind it. Here the read runs on a
small pool of its own, and the call parks as a :class:`DeferredTool` whose steps
only look whether the read is done, so the worker is free at once.

A cancel drops a read that has not started and stops the call from ever being
stepped again, so what comes after the read (the revert's write) does not run. A
read that already started runs to its end and its answer is dropped. A call built
with ``commits=True`` says, once the step that sees the read done has begun its
``finish``, that the call has committed: a cancel that lands during that step is
too late, and the loop answers and audits the call as it ran. That holds for a
``finish`` that refuses without writing too: the call did run, so its answer and
its log row say so.
"""

from __future__ import annotations

import contextvars
import threading
from collections.abc import Callable
from concurrent.futures import Future
from typing import Generic, TypeVar

from kiro_crew import mcp_core
from kiro_crew.mcp_shared import DeferredTool
from kiro_crew.mcp_shared_calls import _StepPool

_T = TypeVar("_T")

#: How often a parked read looks whether its answer is in.
POLL_SECS = 0.2

#: Body reads that run at once; later ones queue. Each thread mostly waits on the
#: gateway, which masks one large body at a time anyway.
READ_WORKERS = 4
_POOL: _StepPool | None = None  # process-cache-ok: a thread pool, it holds no per-test data
_POOL_LOCK = threading.Lock()


def _pool() -> _StepPool:
    # Started on the first read, not at import: every process that imports the
    # tools would otherwise hold these threads. Daemon threads, as the step pool's
    # are, so a server that exits does not wait for a read nobody will answer.
    global _POOL
    with _POOL_LOCK:
        if _POOL is None:
            _POOL = _StepPool(READ_WORKERS, "artifact-read")
        return _POOL


class BodyRead(DeferredTool, Generic[_T]):
    """``read`` on the pool, then ``finish`` of its answer in the step that sees it done."""

    phase = "reading_artifact"

    def __init__(
        self, read: Callable[[], _T], finish: Callable[[_T], str], *, commits: bool = False
    ) -> None:
        # The context copy carries the caller identity the dispatcher installed
        # on the worker, so the read is sent as that caller. The read starts in
        # the first step, once the loop has admitted the call: a call it refuses
        # never holds a reader.
        self._context = contextvars.copy_context()
        self._read = read
        self._future: Future[_T] | None = None
        self._finish = finish
        self._commits = commits
        self._finishing = False
        self._next_due = mcp_core.time.monotonic()

    def due_at(self) -> float:
        return self._next_due

    def step(self) -> str | None:
        if self._future is None:
            self._future = _pool().submit(self._context.run, self._read)
        if not self._future.done():
            self._next_due = mcp_core.time.monotonic() + POLL_SECS
            return None
        future, self._future = self._future, None
        result = future.result()
        self._finishing = True
        return self._finish(result)

    def committed(self) -> bool:
        return self._commits and self._finishing

    def cancel(self) -> None:
        if self._future is not None:
            self._future.cancel()
