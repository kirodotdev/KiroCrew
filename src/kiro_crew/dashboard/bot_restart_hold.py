"""The chats a Bot restart is giving another engine process: no queued turn starts there.

Memory only, keyed by the slot object, so a chat removed and built again under the same
name is not held, and a gateway that stops leaves nothing held. Only the queue drain
reads it (``chat_turn.queue_drain._start_next_queued_turn``): a message sent meanwhile
queues as it would behind a running turn, and every other path runs as it always does.
"""

from __future__ import annotations

import weakref
from typing import Any

_HELD: weakref.WeakSet[Any] = weakref.WeakSet()


def holds(slot: Any) -> bool:
    """Whether a restart of *slot* runs now."""
    return slot in _HELD


def holds_queue(slot: Any) -> bool:
    """Whether *slot*'s queue starts nothing now: a restart runs, or a pause holds it."""
    from kiro_crew import crew_pause

    return holds(slot) or crew_pause.holds_queue(slot)


def take(slot: Any) -> bool:
    """Hold *slot* for one restart; False when one already runs."""
    if slot in _HELD:
        return False
    _HELD.add(slot)
    return True


def release(slot: Any) -> None:
    _HELD.discard(slot)
