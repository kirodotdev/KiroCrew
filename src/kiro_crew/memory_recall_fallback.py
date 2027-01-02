"""A member recall that runs out of time answers words-only instead of failing.

The member recall route (``dashboard/handlers/memory_member.py``) runs its full
recall through :func:`answer`. When only :data:`RESERVE_SECS` of the recall's
deadline are left and the full recall has not answered, :func:`answer` gives it up
and runs the same ``tier.recall`` ranked by keyword alone (``words_only=True``).
That run asks no model for a vector, takes no gateway recall seat and no recall
child: it runs on a lane of its own, so it never queues behind the work that made
the full recall late. Its answer carries the words-only notice a recall whose embed
failed carries today. If it is late too, the route's deadline fails the call as
before.

Only the answer returned leaves a trace. Each run gathers its memory uses, its
injection receipts and its ``memory.recall`` decisions apart, and only the
returned run's are handed to the route's own collections. A given-up full recall
is told to stop (its work's ``cancelled``): a wait for a seat or a child ends, and
a row scan in a seat stops at its next check, which frees the seat.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from typing import Awaitable, Callable

logger = logging.getLogger(__name__)

#: Time left on the recall's deadline when the full recall is given up for a
#: words-only one. Words-only under twenty cold callers at once took at most
#: this much with room to spare (the measurement is in the PR).
RESERVE_SECS = 3.0
#: Threads of the words-only lane: a handful, because each run is short and
#: reads the store without the model.
_WORKERS = 4

_lane: ThreadPoolExecutor | None = None
_lane_lock = threading.Lock()
_PROBE_IN_FLIGHT = [0]


def _words_lane() -> ThreadPoolExecutor:
    global _lane
    if _lane is None:
        with _lane_lock:
            if _lane is None:
                _lane = ThreadPoolExecutor(
                    max_workers=_WORKERS, thread_name_prefix="mc-recall-words"
                )
    return _lane


@dataclasses.dataclass
class _Notes:
    """What one run noted; handed on only when its answer is the one returned."""

    decisions: list = dataclasses.field(default_factory=list)
    uses: dict = dataclasses.field(default_factory=dict)
    receipts: dict | None = None

    @contextlib.contextmanager
    def collecting(self, receipts: bool):
        from kiro_crew import injection_receipts, memory_usage

        with (
            memory_usage.collect() as uses,
            (injection_receipts.collect() if receipts else contextlib.nullcontext(None)) as sink,
        ):
            yield
        self.uses = uses
        self.receipts = sink

    def hand_on(self, decisions: list) -> None:
        from kiro_crew import injection_receipts, memory_usage

        decisions.extend(self.decisions)
        memory_usage.replay(self.uses)
        if self.receipts:
            injection_receipts.replay(self.receipts)


async def answer(
    full: Callable[[list], Awaitable[dict]],
    words: Callable[[list], Callable[[], dict]],
    decisions: list,
    *,
    receipts: bool,
) -> dict:
    """The full recall's answer, or a words-only one when it runs out of time.

    *full* takes the list its decisions go to and returns the full recall.
    *words* takes its own list and returns, built on the event loop, the call that
    runs the words-only recall on a thread. *decisions* gets the decisions of the
    run whose answer is returned. *receipts* says whether the route collects
    injection receipts for this recall.
    """
    from kiro_crew.embeddings import embedding_work, enter_work_phase

    work = embedding_work.get()
    if work is None or not work.phases:
        # No recall deadline of the route's own: nothing to fall back from.
        return await full(decisions)
    full_work = dataclasses.replace(work, cancelled=threading.Event())
    full_notes = _Notes()

    async def run_full() -> dict:
        embedding_work.set(full_work)
        with full_notes.collecting(receipts):
            return await full(full_notes.decisions)

    task = asyncio.ensure_future(run_full())
    if await _answered_in_time(task, work.deadline - RESERVE_SECS - time.monotonic()):
        result = task.result()
        full_notes.hand_on(decisions)
        return result
    full_work.cancelled.set()
    task.cancel()
    task.add_done_callback(_drop_outcome)
    logger.warning("Memory recall answered words-only after %s", work.phase_report())
    words_work = dataclasses.replace(
        work, cancelled=threading.Event(), phases=[("lane_wait", time.monotonic())]
    )
    words_notes = _Notes()
    call = words(words_notes.decisions)

    def run_words() -> dict:
        embedding_work.set(words_work)
        enter_work_phase("words_only")
        with words_notes.collecting(receipts):
            return call()

    context = copy_context()
    begun = time.monotonic()
    _PROBE_IN_FLIGHT[0] += 1
    in_flight = _PROBE_IN_FLIGHT[0]
    answered = False
    try:
        result = await asyncio.get_running_loop().run_in_executor(
            _words_lane(), context.run, run_words
        )
        answered = True
    finally:
        _PROBE_IN_FLIGHT[0] -= 1
        # The route's deadline cancels this await; the thread's scans stop with it.
        words_work.cancelled.set()
        # Throwaway probe: how long words-only took, to size RESERVE_SECS.
        logger.warning(
            "probe: words-only recall took %.2fs answered=%s in_flight=%d load=%.1f %s",
            time.monotonic() - begun,
            answered,
            in_flight,
            os.getloadavg()[0],
            words_work.phase_report(),
        )
    words_notes.hand_on(decisions)
    return result


async def _answered_in_time(task: asyncio.Future, timeout: float) -> bool:
    """Whether *task* finished within *timeout* seconds."""
    done, _ = await asyncio.wait({task}, timeout=max(0.0, timeout))
    return bool(done)


def _drop_outcome(task: asyncio.Future) -> None:
    """Read a given-up run's outcome so its error is not logged as unretrieved."""
    if not task.cancelled():
        task.exception()


def shutdown() -> None:
    """Stop the words-only lane if it was created. Idempotent."""
    global _lane
    with _lane_lock:
        lane, _lane = _lane, None
    if lane is not None:
        lane.shutdown(wait=False, cancel_futures=True)


__all__ = ["RESERVE_SECS", "answer", "shutdown"]
