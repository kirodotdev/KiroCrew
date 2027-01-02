"""Which sessions a member's activity log already holds, without reading the log each time.

``members.record_activity(dedupe_session=True)`` asks, for every new session, whether
the member's log already holds a participation entry for that session and member. A
scan of the member's whole log answers it, and every new session adds an entry, so a
scan per start costs O(N) for a member with N sessions, under the per-slug lock its own
``ensure`` and ``append`` wait on.

:class:`ActivityIndex` holds the ``(session, member)`` pair of every ``activity/record``
entry carrying a ``session`` up to a sequence number, and is brought up to date from
the events the :class:`~kiro_crew.eventlog.log.MemberLog` holds past that number. It is
only a faster way to the scan's answer:

* It is filled from the log's events only, never from a caller, so a pair enters it
  only once its append is in the file.
* Entries the index did not see written reach it through the log: the legacy fold
  appends through the log, and another process's or another service instance's
  appends reach it when :meth:`MemberLog.refresh_if_changed` reloads the file. A
  reload is a new :attr:`MemberLog.load_generation`, and the index is then rebuilt
  from the whole log, so a rewritten or repaired file is never answered from pairs
  read off the old one.
* Every entry's ``data`` is an object: the store skips a line whose ``data`` is not
  one on read and refuses it on write (``crew_log.schema``).
"""

from __future__ import annotations

import sys
from collections.abc import Iterable
from typing import Any

from kiro_crew.eventlog.types import ACTIVITY_RECORD, Event


class ActivityIndex:
    """The participation pairs of one member log, as of one load of it."""

    __slots__ = ("log", "generation", "floor", "pairs")

    def __init__(self, log: Any, generation: int) -> None:
        self.log = log
        self.generation = generation
        self.floor = 0
        self.pairs: set[tuple[str, str]] = set()

    def holds_for(self, log: Any) -> bool:
        """Whether this index was built from *log* as it is loaded now."""
        if self.log is not log:
            return False
        # ``last_seq`` loads an unloaded log, which moves its generation, so it is
        # read before the generation is compared.
        last = log.last_seq()
        return self.generation == log.load_generation and self.floor <= last

    def add(self, events: Iterable[Event]) -> None:
        for event in events:
            seq = event.get("seq")
            if isinstance(seq, int) and seq > self.floor:
                self.floor = seq
            if event.get("type") != ACTIVITY_RECORD:
                continue
            data = event.get("data") or {}
            session, member = data.get("session"), data.get("member")
            # An entry this process appended is held with the caller's own values,
            # and a caller can pass a str subclass (the chat site's ``slot.agent``
            # is a ``_CommitToken`` after an agent switch). The pair is kept as the
            # plain text the file holds for it; a value that is not a string is
            # never matched, as the scan never matched it.
            if isinstance(session, str) and isinstance(member, str):
                self.pairs.add((str.__str__(session), sys.intern(str.__str__(member))))


def session_recorded(index: ActivityIndex, session: str, member: str) -> bool:
    """Whether *index* holds *session* for *member*."""
    return (session, member) in index.pairs


def recorded_in(svc: Any, slug: str, session: str, member: str) -> bool:
    """Whether *slug*'s log in service *svc* holds a participation entry for *session*
    by *member*.

    The answer a scan of the whole log for an ``activity/record`` entry whose
    ``session`` and ``member`` both match would give, from the slug's
    :class:`ActivityIndex` (kept in ``svc._activity``): brought up to date from the
    events past its floor, or rebuilt from the whole log when the log was reloaded
    since it was built. Holds the slug's lock for the events read, which after the
    first call is the entries appended since the last one.
    """
    with svc._slug_lock(slug):
        log = svc._get_log(slug)
        if log is None:
            return False
        index = svc._activity.get(slug)
        if index is None or not index.holds_for(log):
            # The read the whole-log scan made. It can load the log, so the
            # generation is read after it: the one the events came from.
            events = log.history(None, None)
            index = ActivityIndex(log, log.load_generation)
            index.add(events)
            svc._activity[slug] = index
        else:
            index.add(log.iter_held_events_after(index.floor))
        return session_recorded(index, session, member)
