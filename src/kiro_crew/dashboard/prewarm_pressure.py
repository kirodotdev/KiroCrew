"""Pre-warmed chat sessions under low memory: end the idle ones on the pressure sample.

A pre-warm is a chat's agent runtime started before its first message
(``chat_turn.eager_spawn``). The host allowance (``resource_status.prewarm_allowance``)
is read when a chat signals a start, so without this module an idle pre-warm
outlives a host that fell into the tight or critical band until the next chat
signal. Here the resource-pressure notifier's own sample, every 5 s while memory
is tight or critical, ends unclaimed pre-warms beyond the allowance, oldest first.
A claimed session, a running turn and a session with children are never ended:
``SessionManager.remove_if_unclaimed`` refuses each of them.

Once a sample, or the eager spawn's re-probe after a start, has ended one, no
more pre-warms start than that allowance until memory has read ``ample`` for
:data:`PREWARM_REARM_HOLD_SECS`, so a reading that bounces back over the line
once does not start a runtime the next sample ends again.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any, Callable

from kiro_crew import resource_status

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState
    from kiro_crew.resource_status import ResourceStatus

logger = logging.getLogger(__name__)

#: How long memory must read ``ample`` without a break, after a pre-warm was ended
#: for memory, before the full allowance applies again. At the notifier's 30 s
#: cadence while ample that is five readings: one reading that crosses back over
#: the line (a build ending, page cache dropped) is not enough, and a person who
#: freed memory gets pre-warmed chats back within about two minutes.
PREWARM_REARM_HOLD_SECS = 120.0


class PrewarmHold:
    """How many pre-warms may start after one was ended for memory, or ``None``.

    Loop-owned: written by the notifier's sample and by the eager spawn, read by
    the eager spawn's admission, all on the gateway's event loop. Only a sample
    releases it, so a notifier that stopped sampling never releases it on the
    clock alone.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._cap: int | None = None
        self._ample_since: float | None = None

    def note_trim(self, allowance: int) -> None:
        """A pre-warm was ended at *allowance*: start no more than that until ample."""
        allowance = max(0, allowance)
        self._cap = allowance if self._cap is None else min(self._cap, allowance)
        self._ample_since = None

    def note_posture(self, posture: str) -> None:
        """Record one sample's posture; only an unbroken ample run releases the hold.

        ``unknown`` neither breaks nor extends the run: an unreadable probe is not
        evidence either way.
        """
        if self._cap is None or posture == resource_status.POSTURE_UNKNOWN:
            return
        if posture != resource_status.POSTURE_AMPLE:
            self._ample_since = None
            return
        now = self._clock()
        if self._ample_since is None:
            self._ample_since = now
        elif now - self._ample_since >= PREWARM_REARM_HOLD_SECS:
            self._cap = None
            self._ample_since = None

    def cap(self) -> int | None:
        """The most pre-warms that may be live after a new start, or ``None`` when not held."""
        return self._cap


def wire_prewarm_pressure(state: "DashboardState") -> None:
    """Give *state* its hold and hand each resource-pressure sample to the trim."""
    hold = PrewarmHold()
    state.prewarm_hold = hold
    notifier = getattr(state, "resource_pressure_notifier", None)
    sessions = getattr(state, "sessions", None)
    if notifier is None or sessions is None:
        return
    running: set[asyncio.Task[Any]] = set()

    def _on_sample(status: "ResourceStatus") -> "asyncio.Task[None] | None":
        """Start a trim when more pre-warms are live than the posture admits; return it."""
        hold.note_posture(status.decision_posture)
        from kiro_crew.dashboard.chat_runner import prewarms_beyond, shutdown_event

        if running or shutdown_event.is_set():
            return None  # one trim at a time; none while the gateway stops
        allowance = resource_status.prewarm_allowance_for_posture(status.decision_posture)
        if not prewarms_beyond(allowance):
            return None
        task = asyncio.get_running_loop().create_task(_trim(sessions, allowance, hold))
        running.add(task)
        task.add_done_callback(running.discard)
        return task

    notifier.prewarm_pressure = _on_sample


async def _trim(sessions: Any, allowance: int, hold: PrewarmHold) -> None:
    from kiro_crew.dashboard.chat_runner import trim_prefetches_for_pressure

    try:
        ended = await trim_prefetches_for_pressure(sessions, allowance)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.warning("Pre-warm trim under memory pressure failed", exc_info=True)
        return
    if ended:
        hold.note_trim(allowance)
        logger.info(
            "Pressure sample: ended %d idle pre-warmed session(s) (allowance %d)",
            ended,
            allowance,
        )
