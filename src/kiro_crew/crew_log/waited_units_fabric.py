"""Units somebody waits on, written before the rest of a writer pass.

A pass of the crew-log writer walks every unit that owes entries, one batch each. With
256 chats busy one walk outlasts the five seconds a work-ledger write waits for its
entry (``emit_surfaces.on_work_recorded``), so the write was refused and undone, and a
conductor's first step failed again and again for minutes. A unit with such a waiter is
taken between any two units of a walk already under way. The order of one unit's own
entries, and what a unit may be written beside, are the writer's and do not change.

Fabric-only: imported only from the switch-on branches of the writer and the emitter.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Container, Iterable, Iterator

_lock = threading.Lock()
#: Each waited unit and when its last waiter gives up.
_waited: dict[str, float] = {}


def note_waited(unit: str, timeout: float) -> None:
    """Somebody waits up to *timeout* seconds from now for an entry of *unit* to land."""
    until = time.monotonic() + timeout
    with _lock:
        _waited[unit] = max(until, _waited.get(unit, 0.0))


def _still_waited() -> list[str]:
    now = time.monotonic()
    with _lock:
        for unit in [unit for unit, until in _waited.items() if until <= now]:
            del _waited[unit]
        return list(_waited)


def waited_first(units: Iterable[str], owed: Container[str]) -> Iterator[str]:
    """*units* in order, each preceded by the waited units that are in *owed* then."""
    for unit in units:
        if _waited:
            yield from (waited for waited in _still_waited() if waited in owed)
        yield unit
