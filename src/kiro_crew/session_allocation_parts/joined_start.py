"""Joined start: a claim waiting on an eager start of its key that is still in flight.

A real claim that finds an eager start's announcement (``speculative_starts``) waits for
that start and then claims what it registered (``_get_or_create_impl``). The wait is
unbounded in every case but one: a person's FOREGROUND claim joined to a BACKGROUND
resume prefetch past its spawn door. That prefetch waits in the provider's spawn and
``session/new`` queues at BACKGROUND priority, and those waits are not part of its start
budget, so a prefetch that never finishes would hold the person's message until the turn
time limit, and a Stop ends only the waiting turn, so the next message joins the same
start again. That wait is bounded by ``agent.session_start_timeout_secs``. When it
passes, the claim marks the prefetch superseded, so no later claim joins it, cancels the
task that runs it (its start guard ends whatever it started and its ``finally`` clears
the announcement), and then cold-starts the session at its own priority.

The ``self``-first function here is a ``SessionAllocationService`` member, bound by name
on the class. This module never imports :mod:`kiro_crew.session_allocation` at run time.

Instance fields read: ``_deps``, ``_owner``, ``state``.

Through ``state`` it adds to ``superseded_speculative_starts``. On the announcement's event
(``start_tries.StartEnd``) it counts the claims that wait.
"""

from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING

from kiro_crew.agent_sdk.start_tries import note_engines_spent
from kiro_crew.session_allocation_parts.errors import SpeculativeResumeRefused
from kiro_crew.start_priority import StartPriority

if TYPE_CHECKING:
    from kiro_crew.session_allocation import SessionAllocationService, SpeculativeStart

#: How long a claim waits for a prefetch it cancelled to unwind before starting its
#: own session. The unwind hands the prefetch's provider to the kill path (an unshared
#: one is only dispatched to the hard kill) and clears the announcement; the process
#: holding the saved session's per-session lock can still be dying when it returns.
#: shortcut: a fixed grace that does not wait for the process to exit, so the claim's
#: load may find the lock still held and fall back to a fresh session plus history
#: replay. Wait on the kill's completion if that shows up.
PREFETCH_UNWIND_WAIT_SECS = 10.0


async def _wait_for_joined_start(
    self: SessionAllocationService,
    key: str,
    entry: SpeculativeStart,
    start_priority: StartPriority,
) -> None:
    """Wait for the eager start *entry* announces, bounded when a person waits on a prefetch.

    Returns once the start ended, or once a bounded wait gave up on it and cancelled it;
    the caller then claims through the front door either way. A cancellation of the
    caller (a Stop of the waiting turn) propagates and leaves the start running.
    """
    started, priority, _resume, token, task = entry
    started.claims_waiting += 1
    try:
        if (start_priority, priority) != (StartPriority.FOREGROUND, StartPriority.BACKGROUND):
            await started.wait()
            return
        from kiro_crew.edition_locks import runtime_fabric_on

        if runtime_fabric_on():
            from kiro_crew.cpu_lane import person_waits_on  # noqa: PLC0415 -- on only

            person_waits_on(task)
        budget = float(self._owner._cfg.agent.session_start_timeout_secs)
        waited_from = time.monotonic()
        try:
            await asyncio.wait_for(started.wait(), timeout=budget)
            return
        except TimeoutError:
            # The start can end between the timeout and this line; its cleanup has run, so
            # a token added now would never be removed.
            if started.is_set():
                return
        self._deps.logger.warning(
            "session %s: a person's claim waited %.1fs for a background resume prefetch that "
            "did not finish; ending the prefetch and starting the session at FOREGROUND",
            key,
            time.monotonic() - waited_from,
        )
        self.state.superseded_speculative_starts.add(token)
        if task is not None and task is not asyncio.current_task() and not task.done():
            task.cancel()
            try:
                await asyncio.wait_for(started.wait(), timeout=PREFETCH_UNWIND_WAIT_SECS)
            except TimeoutError:
                self._deps.logger.warning(
                    "session %s: the cancelled resume prefetch has not unwound after %.0fs; "
                    "starting the session anyway",
                    key,
                    PREFETCH_UNWIND_WAIT_SECS,
                )
    finally:
        started.claims_waiting -= 1
        note_engines_spent(started.engines_spent)


def _start_failed(exc: BaseException, speculative: bool) -> bool:
    """Whether *exc* says that the agent could not start.

    A start ahead of a message that found nothing to load, or that the next click or
    message cancelled, did not fail: the chat starts with its message.
    """
    if isinstance(exc, SpeculativeResumeRefused):
        return False
    return not (speculative and isinstance(exc, asyncio.CancelledError))


def _start_is_ending(entry: SpeculativeStart) -> bool:
    """Whether the eager start *entry* announces has been cancelled or has finished.

    Read off the task that runs it. A newer slot signal cancels the start it
    replaces, which then spends its unwind killing what it spawned, so a claim
    waiting on it would wait out that unwind and then find no session.
    """
    task = entry[4]
    return task is not None and (task.done() or task.cancelling() > 0)
