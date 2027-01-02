"""Run each ``kirocrew-work`` call off the stdio loop's one worker, one lane per session.

The stdio loop (:func:`kiro_crew.mcp_shared.run_mcp_stdio_loop`) computes one
``tools/call`` at a time on one worker thread. ``kirocrew-work`` is pooled: one
backend process answers every session on the host, and each of its calls is a
loopback round trip to the gateway that takes seconds. With one worker those
round trips ran end to end, so on a host with about a hundred sessions, which
sent the server 7 to 19 calls a minute, the worker never idled. Calls then
waited for it about 95 s in the median and up to 30 min before they started,
and a full queue refused new calls as busy.

Each call is now a :class:`LaneCall`, a :class:`~kiro_crew.mcp_shared.DeferredTool`
whose one step runs the handler on the loop's step pool. The worker frees as
soon as the call is validated, so calls from different sessions run side by
side on the pool's threads. Calls from ONE session still run one at a time and
in the order the loop received them, which is the order the one worker ran them
in, so a session sees the same order of effects as before. A call whose caller
the gateway does not name joins the shared unnamed lane, so such callers stay
serial too, as they were.

``accept_eval`` can hold its round trip while the gateway runs the evaluator, up
to an hour, so at most :data:`LONG_CALLS_MAX` of them run at once and the quick
writes always keep the rest of the pool.

A lane holds weak references. The loop releases a call's place when the call
settles, is cancelled or is abandoned, and a call the loop drops in any other way
leaves its lane once nothing refers to it, so it cannot hold its session's later
calls back.
"""

from __future__ import annotations

import functools
import threading
import time
import weakref
from collections import deque
from collections.abc import Callable

from kiro_crew.mcp_shared import DEFERRED_STEP_WORKERS, DeferredTool

#: How soon a call that waits for its lane, or for a long-call place, looks again.
#: A finished step wakes the loop at once, so this only bounds a wait whose
#: release no step announces, such as a queued call cancelled ahead of it.
RECHECK_SECS = 0.25

#: Tools whose round trip can last for minutes.
LONG_TOOLS = frozenset({"accept_eval"})

#: How many :data:`LONG_TOOLS` calls may hold a pool thread at once.
LONG_CALLS_MAX = max(1, DEFERRED_STEP_WORKERS // 2)

#: Reentrant because a call can be freed while the lock is held, and its weakref
#: callback (:func:`_drop_dead`) then takes the lock on the same thread.
_lock = threading.RLock()
#: Each session's calls that have not finished, oldest first.
_lanes: dict[str, deque[weakref.ref[LaneCall]]] = {}
#: :data:`LONG_TOOLS` calls running now.
_long_running = 0


class LaneCall(DeferredTool):
    """One ``kirocrew-work`` call, run in its turn on the step pool.

    *lane* is the caller's session key, empty when the gateway names none. *tool*
    picks the long-call cap. *run* is the handler bound to its arguments and
    returns the call's text.
    """

    def __init__(self, lane: str, tool: str, run: Callable[[], str]) -> None:
        self._lane = lane
        self._tool = tool
        self._long = tool in LONG_TOOLS
        self._run = run
        self._started = False
        self._left = False
        self._ref = weakref.ref(self, functools.partial(_drop_dead, lane))
        with _lock:
            _lanes.setdefault(lane, deque()).append(self._ref)

    def _may_start_locked(self) -> bool:
        if self._started or self._left:
            return False
        if _head_locked(self._lane) is not self:
            return False
        return not self._long or _long_running < LONG_CALLS_MAX

    def _leave_locked(self) -> None:
        if self._left:
            return
        self._left = True
        queue = _lanes.get(self._lane)
        if queue is None:
            return
        try:
            queue.remove(self._ref)
        except ValueError:
            pass
        if not queue:
            del _lanes[self._lane]

    def due_at(self) -> float:
        with _lock:
            if self._may_start_locked():
                return 0.0
        return time.monotonic() + RECHECK_SECS

    def step(self) -> str | None:
        global _long_running
        with _lock:
            # Looked at again here: the loop read ``due_at`` before it handed the
            # step to a thread, and another long call may have started since.
            if not self._may_start_locked():
                return None
            self._started = True
            if self._long:
                _long_running += 1
        try:
            return self._run()
        finally:
            with _lock:
                if self._long:
                    _long_running -= 1
                self._leave_locked()

    def cancel(self) -> None:
        with _lock:
            if not self._started:
                self._leave_locked()

    def abandon(self) -> str | None:
        with _lock:
            started = self._started
            if not started:
                self._leave_locked()
        if not started:
            # Nothing ran, so the caller may send the call again.
            return None
        return (
            f"Error: the work server stopped while this {self._tool} call ran, so its "
            "answer was lost. Read work_ledger_read before you send it again."
        )


def _head_locked(lane: str) -> LaneCall | None:
    """The oldest live call of *lane*, dropping dead references in front of it."""
    queue = _lanes.get(lane)
    while queue:
        call = queue[0]()
        if call is not None:
            return call
        queue.popleft()
    if queue is not None:
        del _lanes[lane]
    return None


def _drop_dead(lane: str, ref: weakref.ref[LaneCall]) -> None:
    """Weakref callback: a call of *lane* that nothing refers to any more leaves it."""
    with _lock:
        queue = _lanes.get(lane)
        if queue is None:
            return
        try:
            queue.remove(ref)
        except ValueError:
            return
        if not queue:
            del _lanes[lane]
