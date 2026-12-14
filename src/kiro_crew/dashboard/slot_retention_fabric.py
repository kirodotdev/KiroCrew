"""The Runtime Fabric's half of ``slot_retention.sweep_idle_slots``. Loads only on.

A crew worker tab bound to an open work item is never archived, so it does not count
toward the high-water mark either: a fleet must not archive the person's own idle tabs.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from kiro_crew.dashboard import slot_retention as sr

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState


def _unheld_reach(names: list[str], mark: int) -> bool:
    """Whether at least *mark* of *names* hold no open work. BLOCKING; stops at *mark*."""
    unheld = 0
    for name in names:
        if unheld >= mark:
            break
        if not sr.crew_bound_on_disk(name):
            unheld += 1
    return unheld >= mark


async def high_water_held(state: "DashboardState") -> bool:
    """Whether the high-water rule still holds once tabs bound to open work are left out
    of the count. Only the high-water rule is dropped; a folder's own expiry still
    applies."""
    names = list(state._slots)
    mark = sr.SWEEP_HIGH_WATER - (state.live_slot_count() - len(names))
    return await asyncio.to_thread(_unheld_reach, names, mark)
