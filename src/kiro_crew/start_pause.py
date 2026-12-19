"""New session starts wait while the host is paging the gateway.

On a 32 GB Windows host at about 1349 chats, and on a 247 GB Linux host at 2000,
every new start added memory and work until the event loop went silent for 20 s
and more and the loop-stall watchdog ended the gateway, losing every session. When
the watchdog sees the silent loop paging (``loop_watchdog``: the loop thread's
major faults on Linux, page-ins under memory pressure on macOS, page faults under
memory load on Windows) it defers its exit and calls :func:`note_paging`: new
starts then wait (:func:`wait_clear`) until :data:`PAUSE_SECS` pass with no
paging seen, so the gateway slows down and queues instead of being killed. A turn
on a session whose process still runs is not held. Any start that needs a new
session waits, a resume of a saved chat and a session whose process died included.

A person's start waiting here goes first when the pause ends (``cpu_lane``'s
order). No start waits more than :data:`MAX_WAIT_SECS`: past that it goes ahead,
so a host that keeps paging still serves, as slowly as it can.
With the runtime fabric off the pause is lifted (``limits_off.START_PAUSE``), as on main.

The watchdog's thread writes the deadline and the event loop reads it: one float,
replaced whole.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Final

from kiro_crew.start_priority import StartPriority

logger = logging.getLogger("kiro_crew.start_pause")

#: How long starts stay paused after the last sign of paging.
PAUSE_SECS: Final = 30.0
#: The longest one start waits for the pause to end.
MAX_WAIT_SECS: Final = 600.0
#: How often a waiting start looks again; a person's start looks more often.
_POLL_SECS = 1.0
_FOREGROUND_POLL_SECS = 0.25

#: Starts are paused until this monotonic time.
_state: dict[str, float] = {"until": 0.0}


def _now() -> float:
    return time.monotonic()


def note_paging(*, now: float | None = None) -> None:
    """The gateway is paging: pause new starts for :data:`PAUSE_SECS` from now.

    Safe from any thread. Logged once per pause. Nothing while the pause is lifted
    (the runtime fabric off: ``limits_off``), as main has no pause.
    """
    from kiro_crew import limits_off

    if limits_off.lifted(limits_off.START_PAUSE):
        return
    at = _now() if now is None else now
    was_paused = at < _state["until"]
    _state["until"] = max(_state["until"], at + PAUSE_SECS)
    if not was_paused:
        logger.warning(
            "start_pause outcome=paused secs=%.0f: the gateway is paging, so new "
            "sessions wait until it stops rather than add memory",
            PAUSE_SECS,
        )


def paused(*, now: float | None = None) -> bool:
    """Whether new starts are paused now."""
    from kiro_crew import limits_off

    if limits_off.lifted(limits_off.START_PAUSE):
        return False
    return (_now() if now is None else now) < _state["until"]


async def wait_clear(priority: StartPriority = StartPriority.BACKGROUND) -> float:
    """Wait until starts are not paused, or :data:`MAX_WAIT_SECS`; return the seconds waited."""
    if not paused():
        return 0.0
    started = _now()
    poll = _FOREGROUND_POLL_SECS if priority is StartPriority.FOREGROUND else _POLL_SECS
    while paused() and _now() - started < MAX_WAIT_SECS:
        await asyncio.sleep(poll)
    waited = _now() - started
    logger.info(
        "start_pause outcome=%s waited_s=%.1f priority=%s",
        "released" if not paused() else "waited_out",
        waited,
        priority.name.lower(),
    )
    return waited


def reset_for_tests() -> None:
    _state["until"] = 0.0
