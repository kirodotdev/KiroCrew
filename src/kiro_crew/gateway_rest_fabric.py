"""When a gateway with nothing to do lets its pollers stand still (``runtime_fabric`` on).

A started gateway has work while an agent turn runs (it holds a claim, or a channel's member
is working), while a page or another client is connected, and while somebody reads the
interpreter-lock probe. The rest of the time that probe (``diag/threads.py``) looks twice a
second instead of fifty times. Two loop pollers stand still until there is something to
watch: the developer-mode watch (``apps/dev_mode.py``) until a page is connected, the
terminal titles (``dashboard/handlers/terminal.py``) until a terminal is open.

A poller reads each of these facts where it lives. A call made here ends a wait, and only a
reader's (:func:`asked`) also says how long it counts as work. :func:`watch` hands the
gateway over at the end of its start: until then, and in a process that runs no gateway,
nothing rests.
"""

from __future__ import annotations

import asyncio
import threading
from typing import TYPE_CHECKING, Callable

from kiro_crew import platform_compat

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState

#: The resting probe's pause before a look. The look itself sleeps 20 ms, so the probe
#: looks twice a second.
PROBE_REST_SECS = 0.48
#: The looks a working probe takes before it asks again whether it may rest: half a second
#: of them. A question costs a fifth of a look.
LOOKS_AT_WORK = 25


class _Gateway:
    """One started gateway: what its work is read from, and the events that end a wait."""

    def __init__(self, state: DashboardState) -> None:
        # Not at the top: a turn's claim wakes the probe, so that module imports this one.
        from kiro_crew.agent_budget import AGENT_BUDGET

        self.state = state
        self.budget = AGENT_BUDGET
        self.asked_until = 0.0
        self.asking = threading.Lock()
        self.work = threading.Event()  # set from any thread
        self.arrival = asyncio.Event()  # set on the gateway's loop

    def has_work(self) -> bool:
        return (
            self.budget.busy
            or bool(self.state._ws_clients or self.state._sse_queues)
            or platform_compat.awake_now() < self.asked_until
            or self._member_works()
        )

    def _member_works(self) -> bool:
        """Whether a channel's member takes a turn: it listens for life, so it holds no claim."""
        manager = self.state.channel_manager
        channels = list(manager._channels.values()) if manager is not None else []
        return any(m.state == "working" for c in channels for m in list(c.members.values()))


#: The started gateway; ``None`` until :func:`watch`, and nothing rests without one.
_gateway: _Gateway | None = None


def watch(state: DashboardState) -> None:
    """A gateway has started: from here on its pollers may rest."""
    global _gateway
    _gateway = _Gateway(state)


def rest_probe(at_most: float) -> int:
    """Hold the probe's thread while the gateway has no work: for :data:`PROBE_REST_SECS`,
    for *at_most* seconds if that is less, and only until work begins. Returns how many
    looks to take before the next call: one after a rest, else :data:`LOOKS_AT_WORK`."""
    gateway = _gateway
    if gateway is None or at_most <= 0:
        return LOOKS_AT_WORK
    gateway.work.clear()  # before the question: work that begins after it sets this again
    if gateway.has_work():
        return LOOKS_AT_WORK
    gateway.work.wait(min(PROBE_REST_SECS, at_most))
    return 1


def wake_probe() -> None:
    """End the probe's rest, from any thread: a turn took its claim, or the probe is stopped."""
    if _gateway is not None:
        _gateway.work.set()


def asked(secs: float) -> None:
    """Somebody reads the probe: it keeps its full rate for the next *secs* seconds."""
    gateway = _gateway
    if gateway is not None:
        with gateway.asking:
            gateway.asked_until = max(gateway.asked_until, platform_compat.awake_now() + secs)
        gateway.work.set()


def client_arrived() -> None:
    """A page, another client or a terminal is there now. Called on the gateway's loop."""
    wake_probe()
    if _gateway is not None:
        _gateway.arrival.set()


async def until(wanted: Callable[[DashboardState], object]) -> None:
    """Return once the gateway's state answers *wanted*, asked now and at each arrival."""
    while (gateway := _gateway) is not None and not wanted(gateway.state):
        gateway.arrival.clear()
        await gateway.arrival.wait()
