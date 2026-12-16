"""Live tabs on one transcript share one snooze.

Two live tabs can hold the same transcript (a result tab minted next to an origin
tab that is still open). The snooze is stored once, on the transcript's metadata
line, so a change made through one tab has to reach the other live tabs, or a
tab still holding the old due time acts on it. The snooze route and the wake both
call :func:`sync_snooze_siblings` once their write has committed.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from kiro_crew.dashboard.chat_utils import slot_history_key

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState, _ChatSlot

#: The slot-patch fields that carry the snooze pair.
PAIR_FIELDS = ("snoozed_until", "snooze_woke_at")


def sync_snooze_siblings(state: DashboardState, slot: _ChatSlot) -> list[str]:
    """Copy *slot*'s snooze pair onto every other live slot on its transcript.

    Returns the keys of the slots that changed, so the caller publishes a slot
    patch for each. Only live memory changes: the line already holds the pair,
    and a sibling gets no notification. Call it on the event loop, after the
    save that committed the pair.
    """
    history_key = slot_history_key(slot)
    pair = (slot.snoozed_until, slot.snooze_woke_at)
    moved: list[str] = []
    for other in list(state._slots.values()):
        if other is slot or slot_history_key(other) != history_key:
            continue
        if (other.snoozed_until, other.snooze_woke_at) == pair:
            continue
        other.snoozed_until, other.snooze_woke_at = pair
        moved.append(other.key)
    return moved
