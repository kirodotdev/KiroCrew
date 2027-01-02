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
import contextlib
import threading
import time
from typing import TYPE_CHECKING, Callable

from kiro_crew import platform_compat

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState
    from kiro_crew.diag.threads import _Probe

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
        self.looks = 0  # the probe takes these before it asks for work again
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


def has_work() -> bool:
    """Whether the gateway has work now. A process that runs no started gateway always has."""
    gateway = _gateway
    return gateway is None or gateway.has_work()


def rest_probe(probe: _Probe, sleep: float) -> float:
    """Hold the thread of *probe* before its next look while the gateway has no work.

    A rest lasts :data:`PROBE_REST_SECS`, and less when the loop's silence becomes a stall
    before that. Work ends it at once. A look sleeps *sleep* seconds. Returns the length of a
    rest that ran to its end, for :class:`Rested`, else 0.
    """
    gateway = _gateway
    if gateway is None:
        return 0.0
    if gateway.looks > 0:
        gateway.looks -= 1
        return 0.0
    silence = platform_compat.awake_now() - probe._beat_at
    rest = min(PROBE_REST_SECS, probe._stall_after - silence)
    gateway.work.clear()  # before the question: work that begins after it sets this again
    if rest <= 0 or gateway.has_work():
        gateway.looks = LOOKS_AT_WORK - 1
        return 0.0
    began = time.perf_counter()
    woken = gateway.work.wait(rest)
    late = time.perf_counter() - began - rest
    # One call that keeps the interpreter lock stops this thread as well as the loop, and the
    # loop beats as soon as this thread gives the lock up: ask now, not after the look.
    with contextlib.suppress(Exception):  # the watch never kills the probe
        probe._check_stall(platform_compat.awake_now())
    # At the full rate no wait for the lock that is longer than a look goes unread, so the one
    # that made this rest late is read too. A timer alone is not that late.
    if late > sleep:
        with probe._lock:
            probe._readings.append((time.time(), late * 1000.0))
    return 0.0 if woken else rest


class Rested(float):
    """The reading of a look after a rest. It stands for the looks the rest left out as well:
    for as many like it as the rest had room for. A quiet second then weighs as much as a busy
    one in the figures of a window that holds both."""

    looks: int

    def __new__(cls, read_ms: float, rest: float, sleep: float) -> Rested:
        look = super().__new__(cls, read_ms)
        look.looks = 1 + round(rest / (sleep + read_ms / 1000.0))
        return look


def spread(readings: list[float]) -> list[float]:
    """*readings* with each :class:`Rested` one repeated for the looks it stands for."""
    return [float(read) for read in readings for _ in range(getattr(read, "looks", 1))]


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
