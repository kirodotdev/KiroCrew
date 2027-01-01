"""One clock for the gateway's short polls while nobody uses it (``runtime_fabric`` on).

Five loops look at something every 2 or 5 seconds for as long as the gateway lives: the
configuration files, the chats to save, the tool daemon and so on. Each on its own timer,
and most looks in a worker thread of their own, they wake the process several times a second
when nobody is there. While the gateway rests they look at the same instants, the multiples
of :data:`TICK_SECS` on the event loop's clock, and the default pool runs their looks one
after another on one worker (``enqueue_only_pool_fabric``).

The gateway rests while no agent turn holds a claim, no page or other client is connected,
no channel's member works, and no request came for :data:`TICK_SECS`. At work each loop
keeps its own pace. At rest only a pause shorter than :data:`TICK_SECS` gets longer, and never
longer than that: the two loops that look every 2 s, and the restart of an index writer that
crashed. Nobody is there to miss it, and the one look a person could notice, at the
configuration files, is taken at once when the rest ends.

A loop whose looks stand for a time keeps its own pace, because two ticks can lie a few
milliseconds closer than :data:`TICK_SECS` and the first pause of a rest is often cut short.
So do the loop heartbeat and the adaptive controller, which judge the host's memory, and any
loop that counts its looks, for as long as it counts.
"""

from __future__ import annotations

import asyncio
import weakref
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState

#: The pause between two ticks: the pace of three of the five loops.
TICK_SECS = 5.0
#: A timer may fire this much before its time (a Windows clock steps by 16 ms): a loop that
#: wakes just ahead of a tick has had that tick, and a wait this short is over.
_EARLY_SECS = 0.02


class _Gateway:
    """One started gateway: what its rest is read from, and who waits for the clock."""

    def __init__(self, state: DashboardState) -> None:
        # Not at the top: a turn's claim ends the rest, so that module imports this one.
        from kiro_crew.agent_budget import AGENT_BUDGET

        self.state = state
        self.budget = AGENT_BUDGET
        self.loop = asyncio.get_running_loop()
        self.busy_until = 0.0
        self.polls: weakref.WeakSet[asyncio.Task[Any]] = weakref.WeakSet()
        self.early: set[asyncio.Event] = set()

    def rests(self) -> bool:
        state = self.state
        return not (
            self.budget._held
            or state._ws_clients
            or state._sse_queues
            or self.loop.time() < self.busy_until
            or self._member_works()
        )

    def _member_works(self) -> bool:
        """Whether a channel's member takes a turn: it listens for life, so it holds no claim."""
        manager = self.state.channel_manager
        channels = list(manager._channels.values()) if manager is not None else []
        return any(m.state == "working" for c in channels for m in list(c.members.values()))


#: The started gateway; ``None`` until :func:`watch`, and every loop keeps its pace without one.
_gateway: _Gateway | None = None


def watch(state: DashboardState) -> None:
    """A gateway has started: from here on it may rest."""
    global _gateway
    _gateway = _Gateway(state)


def next_look(secs: float, wake: asyncio.Event | None = None) -> float:
    """How long the running task, a loop that looks every *secs*, waits for its next look.

    At work *secs*. At rest until a tick: the last one within *secs*, or the next one for a
    loop that looks more often than the clock ticks. *wake* is set when the rest ends.
    """
    gateway = _gateway
    task = asyncio.current_task()
    if gateway is None or task is None or secs <= _EARLY_SECS:
        return secs
    gateway.polls.add(task)
    if not gateway.rests():
        return secs
    if wake is not None:
        gateway.early.add(wake)
    now = gateway.loop.time()
    ticks = (now + _EARLY_SECS + max(secs, TICK_SECS)) // TICK_SECS
    return ticks * TICK_SECS - now


def happened() -> None:
    """Something happens: a request came, or a turn took its claim. The rest is over."""
    gateway = _gateway
    if gateway is not None:
        gateway.busy_until = gateway.loop.time() + TICK_SECS
        while gateway.early:
            gateway.early.pop().set()


def resting_poll() -> bool:
    """Whether the running task is one of the clock's loops, in a gateway that rests."""
    gateway = _gateway
    return (
        gateway is not None
        and asyncio._get_running_loop() is gateway.loop
        and asyncio.current_task() in gateway.polls
        and gateway.rests()
    )
