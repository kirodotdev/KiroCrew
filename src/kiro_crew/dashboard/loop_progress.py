"""Tells a slow event loop that still works from one that is stuck.

A loop on a host with too little CPU can miss its heartbeat for a minute while
it finishes callback after callback. :class:`LoopProgress` looks at the loop
thread on every watchdog poll of one silence and answers how many seconds the
loop still has:

* another callback than at the last look, or none (the loop is waiting in its
  selector, where the heartbeat may wait for a starved helper thread), is
  progress: the whole exit budget starts again;
* the same callback spends the budget. It spends the CPU time it used when it
  used at least :data:`CPU_FLOOR` of a core since the last look, and the time on
  the clock when it did not. A callback blocked in a syscall or on a lock uses
  no CPU, so it ends on the budget as before. The budget counts from the last
  beat when the first look of a silence sees the callback, else from the look
  that first sees it: from the second look, a 25 s budget ends up to about 35 s
  after the last beat;
* no silence outlasts the budget by more than :data:`PROGRESS_GRACE_MAX_SECS`,
  because an endless loop on a starved host looks like one long callback.
"""

from __future__ import annotations

import logging
import sys
import weakref
from collections.abc import Callable

from kiro_crew.dashboard.stall_enrichment import _HANDLE_RUN_CODE
from kiro_crew.platform_compat_metrics import thread_cpu_seconds

logger = logging.getLogger("kiro_crew.dashboard.loop_progress")

#: Longest a silence may outlast the exit budget, whatever progress it shows.
PROGRESS_GRACE_MAX_SECS: float = 120.0

#: Share of one core above which the running callback counts as computing. A
#: callback blocked in 10 ms sleeps measured 0.002, a working loop that shares
#: its core with 40 busy processes 0.014.
CPU_FLOOR: float = 0.005


def running_handle(thread_id: int) -> object | None:
    """The asyncio ``Handle`` whose callback thread *thread_id* is inside, or None.

    The object and not its name: many chats run the same coroutine.
    """
    frame = sys._current_frames().get(thread_id)
    while frame is not None:
        if frame.f_code is _HANDLE_RUN_CODE:
            return frame.f_locals.get("self")
        frame = frame.f_back
    return None


class LoopProgress:
    """The budget of one silence at a time, read on the watchdog's daemon thread."""

    def __init__(
        self,
        exit_after: float,
        *,
        handle: Callable[[int], object | None] = running_handle,
        cpu: Callable[[int], float | None] = thread_cpu_seconds,
    ) -> None:
        self._exit_after = exit_after
        self._handle = handle
        self._cpu = cpu
        self._generation: int | None = None
        self._last: weakref.ref[object] | None = None
        self._last_at = 0.0
        self._last_cpu: float | None = None
        self._spent = 0.0
        self._no_cpu_logged = False

    def seconds_left(
        self, now: float, silence: float, generation: int, thread_id: int
    ) -> float | None:
        """Seconds until the exit is due, or None at the first look of a silence.

        *generation* counts beats, so a new one is a new silence.
        """
        running = self._handle(thread_id)
        cpu = self._cpu(thread_id)
        if cpu is None and not self._no_cpu_logged:
            self._no_cpu_logged = True
            logger.info(
                "no CPU time for the event loop's thread on this platform: a long "
                "callback on a slow host is measured on the clock"
            )
        previous = None if self._last is None else self._last()
        elapsed = now - self._last_at
        used = None if cpu is None or self._last_cpu is None else cpu - self._last_cpu
        self._last = None if running is None else weakref.ref(running)
        self._last_at, self._last_cpu = now, cpu
        if generation != self._generation:
            self._generation = generation
            self._spent = silence
            return None
        if running is None or running is not previous:
            self._spent = 0.0
        elif used is not None and used >= CPU_FLOOR * elapsed:
            self._spent += min(used, elapsed)
        else:
            self._spent += elapsed
        return min(
            self._exit_after - self._spent,
            self._exit_after + PROGRESS_GRACE_MAX_SECS - silence,
        )
