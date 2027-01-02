"""The Crew API's chat events at a fleet's size: Runtime Fabric behaviour.

Loaded only with the Runtime Fabric switch on, by the chat list's events
(``crew_api_chat_list_events``).

The lines of every chat's turns wait on one chain, and main lets 64 wait together. A busy
loop comes to them late, so a burst of turns in some dozens of chats loses starts and ends.
:class:`ChatLines` has more places the more chats are open.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Final

from kiro_crew.dashboard import crew_api_chat_list_events as list_events

#: So many open chats share ``QUEUE_MAX`` places, which makes eight for each. A turn has
#: three lines, so these are two turns of every chat and some more. A line that waits holds
#: its chat's sidebar row, about 14 KB in all.
SHARED_BY: Final = 8


@dataclass
class ChatLines(list_events.Lines):
    """Lines with main's ``QUEUE_MAX`` places for every :data:`SHARED_BY` open chats, so what
    fills them is a writer that stands still and not the number of chats. A chat that closes
    takes no place away: its own last lines may still wait."""

    #: The most chats open at once since none of these lines waited.
    chats: int = 0

    def full(self, state: Any) -> bool:
        self.chats = max(len(state._slots), self.chats if self.queued else 0)
        if not self.dropped and self.queued * SHARED_BY < list_events.QUEUE_MAX * self.chats:
            return False
        return super().full(state)  # a few chats have ``QUEUE_MAX`` all the same


__all__ = ["SHARED_BY", "ChatLines"]
