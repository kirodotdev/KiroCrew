"""One conductor patrol wake as the Event side owes it: plain data, no gateway code.

The Event side keeps these until a conductor's turn has them and hands each to the
gateway's hand-over (:mod:`kiro_crew.channel_host.patrol_wake`). ``events/`` imports nothing
from the gateway's side, so the record lives here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Fingerprint:
    """The row as it stood when the charge landed."""

    cycle_count: int
    last_fire_ts: float
    gate_fallbacks: int

    @classmethod
    def of(cls, loop: Any) -> Fingerprint:
        monitor = getattr(loop, "monitor", None)
        return cls(
            cycle_count=int(getattr(loop, "cycle_count", 0) or 0),
            last_fire_ts=float(getattr(loop, "last_fire_ts", 0.0) or 0.0),
            gate_fallbacks=int(getattr(monitor, "gate_fallbacks", 0) or 0),
        )


@dataclass(frozen=True)
class PatrolWake:
    """One patrol wake: its board, its loop, its item briefs and its charge."""

    board: str
    loop_id: str
    #: The kernel's briefs for the items that moved; ``""`` for a floor or a fallback.
    briefs: str
    #: When the charge landed (epoch seconds).
    charged_at: float
    fingerprint: Fingerprint

    @property
    def cycle(self) -> int:
        """The cycle this wake's turn is: the row's next one."""
        return self.fingerprint.cycle_count + 1
