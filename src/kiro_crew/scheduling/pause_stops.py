"""Which kept pauses of a chat a person's Stop called off, over a restart.

A kept pause (``dashboard.kept_pause``) lives in two stores in turn: as a one-shot schedule,
and from its time on as an event in the chat's inbox. A Stop that took them out one by one
would miss the one in between, one from before a restart, and one whose store is busy. So a
Stop writes down one time per chat, and a pause that began before it never runs, wherever it
waits: the schedule's fire and the inbox's reader both ask.

The times are kept in :data:`FILE_NAME` beside the schedules' store, as ``{inbox: time}``. A chat
that never had a kept pause has no row, and a Stop of it writes nothing.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from pathlib import Path
from typing import Iterable

logger = logging.getLogger(__name__)

FILE_NAME = "pause-stops.json"
#: How a kept pause's event id begins: ``schp_<job>_<due>``.
ID_PREFIX = "schp_"


def due_of(event_id: object) -> int | None:
    """When the kept pause that *event_id* names was due, or None for any other id."""
    if not isinstance(event_id, str) or not event_id.startswith(ID_PREFIX):
        return None
    due = event_id.rpartition("_")[2]
    return int(due) if due.isascii() and due.isdigit() else None


class PauseStops:
    def __init__(self) -> None:
        #: When a Stop last took in the chat of each inbox; 0.0 while none did.
        self._at: dict[str, float] = {}
        #: The Stops still under way, one entry each.
        self._held: list[str] = []
        self._writing = asyncio.Lock()
        self._last = 0.0

    def load(self, directory: Path) -> None:
        """Blocking."""
        try:
            data = json.loads((directory / FILE_NAME).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            logger.warning("kept pauses: %s is unreadable; no Stop is known", FILE_NAME)
            return
        for inbox, at in data.items() if isinstance(data, dict) else ():
            if isinstance(at, (int, float)):
                self._at[inbox] = max(float(at), self._at.get(inbox, 0.0))
                self._last = max(self._last, self._at[inbox])

    def now(self) -> float:
        """The time, and later than any time given before: a pause and a Stop within one tick
        of the clock keep their order."""
        self._last = max(time.time(), math.nextafter(self._last, math.inf))
        return self._last

    async def save(self, directory: Path) -> None:
        """Raises ``OSError`` when the disk does not take it."""
        from kiro_crew.atomic_write import atomic_write

        async with self._writing:
            text = json.dumps(self._at, sort_keys=True)
            await asyncio.to_thread(
                atomic_write, directory / FILE_NAME, text, restrict_to_owner=True
            )

    def expect(self, inbox: str) -> None:
        """*inbox* gets a kept pause, so a Stop of its chat counts from here on."""
        self._at.setdefault(inbox, 0.0)

    def hold(self, inbox: str) -> None:
        """A Stop begins: until :meth:`release` no kept pause of *inbox* runs."""
        self._held.append(inbox)

    def release(self, inbox: str, *, took: bool) -> bool:
        """The Stop ended, and it *took* or not. Whether there is something new
        to save: not for a chat that never had a kept pause."""
        self._held.remove(inbox)
        if not took or inbox not in self._at:
            return False
        self._at[inbox] = self.now()
        return True

    def cover(self, inbox: str, began: float) -> bool:
        """Whether a Stop called off the kept pause of *inbox* that began at *began*."""
        return inbox in self._held or began <= self._at.get(inbox, 0.0)

    def keep_only(self, inboxes: Iterable[str]) -> bool:
        """Forget the chats of which nothing can run any more: whether any went."""
        kept = {*inboxes, *self._held}
        gone = [inbox for inbox in self._at if inbox not in kept]
        for inbox in gone:
            del self._at[inbox]
        return bool(gone)

    def __bool__(self) -> bool:
        return bool(self._at)
