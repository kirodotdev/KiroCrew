"""Policies (strategies) the core is configured with.

Busy policies (``ports.BusyPolicy``): what a scheduled wake does when its target
is busy. Two product promises, one interface: a Bot Heartbeat SKIPS a busy
occurrence and comes back at the next one; an Auto Nudge DEFERS, keeping its
deadline and trying again shortly after the target frees up.

Dispatch policies (``ports.DispatchPolicy``): which matching bindings the router
runs for one event. :class:`FirstMatch` is the default and the only one today.
"""

from __future__ import annotations

import math
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING

from kiro_crew.event_core.outcome import Outcome

if TYPE_CHECKING:
    from kiro_crew.event_core.registry import Binding


@dataclass(frozen=True)
class SkipWhenBusy:
    """The next occurrence strictly after *now* on the *due* + k * *interval* grid."""

    name: str = "skip"

    def next_due(self, due: float, now: float, interval: float) -> float:
        if interval <= 0:
            return now
        steps = max(1, math.floor((now - due) / interval) + 1)
        return due + steps * interval


@dataclass(frozen=True)
class DeferWhenBusy:
    """Keep the deadline; try again *retry_secs* after *now*."""

    retry_secs: float = 10.0
    name: str = "defer"

    def next_due(self, due: float, now: float, interval: float) -> float:
        return max(due, now + self.retry_secs)


@dataclass(frozen=True)
class FirstMatch:
    """Run the first matching binding only; its outcome is the dispatch's.

    A refusal ends the attempt: no later binding is tried, because a later one
    could run the work under another account. The current default policy, not a
    system constraint: a fan-out policy can be added later with no interface change.
    """

    name: str = "first_match"

    async def dispatch(
        self,
        matches: Iterator[Binding],
        run: Callable[[Binding], Awaitable[Outcome]],
    ) -> Outcome:
        return await run(next(matches))
