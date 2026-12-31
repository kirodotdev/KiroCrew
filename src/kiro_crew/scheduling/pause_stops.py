"""Which kept pauses of a chat a person's Stop called off, over a restart.

A kept pause (``dashboard.kept_pause``) lives in two stores in turn: as a one-shot schedule,
and from its time on as an event in the chat's inbox. A Stop that took them out one by one
would miss the one in between, one from before a restart, and one whose store is busy. So a
Stop writes down one time per chat, and a pause that began before it never runs, wherever it
waits: the schedule's fire and the inbox's reader both ask.

The times are kept in :data:`FILE_NAME` beside the schedules' store, as ``{inbox: time}``. A chat
that never had a kept pause has no row, and a Stop of it writes nothing. Its row
:data:`REPLACED` names the pauses a later one took in, ``{job: inbox}``: they never run either.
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
REPLACED = "replaced"
#: The digits of a due time, in seconds or milliseconds. An outside sender writes what it likes.
_DUE_DIGITS = 15


def named_by(event_id: object) -> tuple[str, int] | None:
    """The kept pause that *event_id* names, its job and when it was due; None for any other id."""
    if not isinstance(event_id, str) or not event_id.startswith(ID_PREFIX):
        return None
    job_id, _, due = event_id[len(ID_PREFIX) :].rpartition("_")
    if not (due.isascii() and due.isdigit() and len(due) <= _DUE_DIGITS):
        return None
    return job_id, int(due)


class PauseStops:
    def __init__(self) -> None:
        #: When a Stop last took in the chat of each inbox; 0.0 while none did.
        self._at: dict[str, float] = {}
        #: The Stops still under way, one entry each.
        self._held: list[str] = []
        #: The jobs a later pause took in, and the inbox of each: they never run, though the
        #: store may still have them.
        self._replaced: dict[str, str] = {}
        #: The inboxes and jobs that nothing touched since they were read from the disk.
        self._old: set[str] = set()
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
        if not isinstance(data, dict):
            return
        replaced = data.pop(REPLACED, None)
        for job_id, inbox in replaced.items() if isinstance(replaced, dict) else ():
            if isinstance(inbox, str) and job_id not in self._replaced:
                self._replaced[job_id] = inbox
                self._old.add(job_id)
        for inbox, at in data.items():
            if isinstance(at, (int, float)):
                if inbox not in self._at:
                    self._old.add(inbox)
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
            rows = {**self._at, REPLACED: self._replaced} if self._replaced else self._at
            text = json.dumps(rows, sort_keys=True)
            await asyncio.to_thread(
                atomic_write, directory / FILE_NAME, text, restrict_to_owner=True
            )

    def expect(self, inbox: str) -> None:
        """*inbox* gets a kept pause, so a Stop of its chat counts from here on."""
        self._at.setdefault(inbox, 0.0)
        self._old.discard(inbox)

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
        self._old.discard(inbox)
        return True

    def supersede(self, inbox: str, job_ids: Iterable[str]) -> None:
        for job_id in job_ids:
            self._replaced[job_id] = inbox
            self._old.discard(job_id)

    def state(self, inbox: str, began: float, job_id: str) -> str | None:
        """Of the kept pause *job_id* of *inbox* that began at *began*: ``off`` when it never
        runs, ``held`` while a Stop that may still be declined is under way, else None."""
        if job_id in self._replaced or began <= self._at.get(inbox, 0.0):
            return "off"
        return "held" if inbox in self._held else None

    def keep_only(self, waiting: set[str], jobs: dict[str, str]) -> bool:
        """Forget the chats and the replaced pauses of which nothing can run any more, by the
        inboxes that hold an event and the inbox of each job: whether any went. Not one that
        a pause or a Stop touched since the start: its job may be on its way to the store."""
        kept = {job_id for job_id, inbox in self._replaced.items() if inbox in waiting}
        gone = self._old - {*waiting, *jobs, *jobs.values(), *self._held, *kept}
        self._old -= gone
        for name in gone:
            self._at.pop(name, None)
            self._replaced.pop(name, None)
        return bool(gone)

    def __bool__(self) -> bool:
        return bool(self._at or self._replaced)
