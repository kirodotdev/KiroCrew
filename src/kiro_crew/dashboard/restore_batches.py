"""The pace at which the startup restore sends the session list as chats come back."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState

#: The gap after the first list. Each later gap is twice the one before, up to
#: ``MAX_GAP_S``: every list goes out whole to every open page, so an even pace would
#: send a long restore's chats over and over.
FIRST_GAP_S = 2.0
#: The longest gap the pace grows to, so a slow restore still shows it is moving.
MAX_GAP_S = 15.0
#: The gap is also this many times what the last list took to build, so sending the
#: growing list stays under about 5 percent of the restore, however many chats there are.
COST_FACTOR = 20


def restored_slots_publisher(state: DashboardState) -> Callable[[Any], None]:
    """Return a call to make after each restored chat: it sends the list when one is due.

    The first call sends at once, so the first chat shows as soon as it is back.
    """
    from kiro_crew.dashboard.mode_scope import note_restored

    due = float("-inf")
    gap = FIRST_GAP_S

    def publish(slot: Any) -> None:
        nonlocal due, gap
        note_restored(state, slot)
        started = time.monotonic()
        if started < due or not state.publish_restored_slots():
            return
        ended = time.monotonic()
        due = ended + max(gap, COST_FACTOR * (ended - started))
        gap = min(MAX_GAP_S, 2 * gap)

    return publish
