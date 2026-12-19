"""The Runtime Fabric's restore budget (``chat_persistence_parts.restore_drivers``).

Loads only on.

A crew worker tab bound to an open work item does not use ``RESTORE_SLOT_BUDGET``: it
is built whatever the count, so counting it would let a fleet push the person's own
tabs into History at every restart. Each driver run holds one :class:`WorkKept`.
"""

from __future__ import annotations

import asyncio
from typing import Any

from kiro_crew.dashboard import chat_persistence as _drivers  # the parts' facade


class WorkKept:
    """The keys asked whether they hold open work (``classified``), and those that do."""

    def __init__(self) -> None:
        self.classified: set[str] = set()
        self.kept: set[str] = set()

    def _over(self, state: Any, key: str, looped: "set[str] | None") -> bool:
        if looped is None or key in looped:
            return False
        held = len(self.kept.intersection(state._slots))
        return bool(state.live_slot_count() - held >= _drivers.RESTORE_SLOT_BUDGET)

    def _fresh(self, state: Any, key: str) -> list[str]:
        # Only once the count reaches the budget, and each key once: the live slots and
        # this key not yet asked whether they hold open work.
        fresh = [n for n in dict.fromkeys((*state._slots, key)) if n not in self.classified]
        self.classified.update(fresh)
        return fresh

    def over(self, state: Any, key: str, looped: "set[str] | None") -> bool:
        """Whether *key* is past the budget, the open-work tabs not counted. BLOCKING."""
        if self._over(state, key, looped):
            self.kept.update(filter(_drivers.crew_bound_on_disk, self._fresh(state, key)))
        return key not in self.kept and self._over(state, key, looped)

    async def over_async(self, state: Any, key: str, looped: "set[str] | None") -> bool:
        """:meth:`over`, with the ledger reads off the loop."""
        if self._over(state, key, looped):
            fresh = self._fresh(state, key)
            self.kept |= await asyncio.to_thread(set, filter(_drivers.crew_bound_on_disk, fresh))
        return key not in self.kept and self._over(state, key, looped)
