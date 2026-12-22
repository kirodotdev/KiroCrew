"""Busy policies: what a scheduled wake does when its target is busy (strategies).

Two product promises, one interface (``ports.BusyPolicy``): a Bot Heartbeat
SKIPS a busy occurrence and comes back at the next one; an Auto Nudge DEFERS,
keeping its deadline and trying again shortly after the target frees up.
"""

from __future__ import annotations

import math
from dataclasses import dataclass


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
