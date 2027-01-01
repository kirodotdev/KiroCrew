"""The Scheduling service's contract: its calls, its errors and its rows.

A row is one schedule of one address (``to``, opaque: the chat's inbox). The service stores
it and, at its time, sends the inbox event of :mod:`kiro_crew.portable_events` to that
address. Every write takes an id the caller chose, so a retry after a lost answer is the
same write. One implementation now: :class:`kiro_crew.scheduling.local_port.LocalScheduling`.
"""

from __future__ import annotations

import re
from typing import Any, Protocol

#: The version of this port. Raised only when a call changes shape.
PORT_VERSION = 1
#: Rows in one page of :meth:`SchedulingPort.page`.
PAGE_ROWS = 50
#: A schedule's id: the engine's own form, which its run ids, live keys and event ids read.
ID_RE = re.compile(r"[0-9a-f]{8}")

#: The stable codes a :class:`Refused` carries.
BAD_ARGUMENTS = "bad_arguments"
BAD_SCHEDULE = "bad_schedule"
TOO_MANY = "too_many"
#: The id names a schedule that is not this one: another text, time, rights, agents or chat.
CONFLICT = "conflict"
#: Policy or a profile does not let the chat's session set it.
REFUSED = "refused"
#: The chat was deleted.
GONE = "gone"
UNAVAILABLE = "unavailable"
NOT_FOUND = "not_found"
CODES = (BAD_ARGUMENTS, BAD_SCHEDULE, TOO_MANY, CONFLICT, REFUSED, GONE, UNAVAILABLE, NOT_FOUND)


class Refused(ValueError):
    """A call that did nothing. *code* is one of :data:`CODES`; the text is *reason*, words
    for the model that name no secret."""

    def __init__(self, code: str, reason: str = ""):
        super().__init__(reason or code)
        self.code = code
        self.reason = reason


async def listed(port: SchedulingPort, *, to: str) -> list[dict[str, Any]]:
    """Every schedule of *to*, page after page, the next one first, as people see them."""
    rows: list[dict[str, Any]] = []
    after = None
    while True:
        page = await port.page(to=to, after=after)
        rows.extend(page["rows"])
        after = page["next"]
        if after is None:
            return in_next_order(rows)


def in_next_order(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """*rows* of :meth:`SchedulingPort.page`, the next one first, as people see them. A stable
    sort: rows due at the same time keep the page's order."""
    return sorted(rows, key=lambda row: row["next"] or float("inf"))


class SchedulingPort(Protocol):
    """What a caller may ask of Scheduling."""

    async def put(
        self,
        *,
        id: str,
        to: str,
        when: dict[str, Any],
        text: str,
        follows: Any,
        agents: tuple[str, ...] = (),
        stop: float | None = None,
    ) -> dict[str, Any]:
        """Store schedule *id* for *to*: ``{id, next}``. *when* holds one of ``at_ts``,
        ``every_secs`` or ``cron_expr``, with ``timezone``; *follows* is the rights the
        setter's turn gives it; *stop* makes it a kept pause that began then. The same id with
        the same text, time, rights, agents and *stop* answers the first schedule and stores
        nothing. ``Refused``: ``conflict`` for any other, ``too_many``, ``bad_schedule``."""

    async def delete(
        self, *, to: str, id: str, actor: str | None = None, source: str | None = None
    ) -> bool:
        """Whether *id* was a schedule of *to*, and is gone now. Another address's schedule
        is left alone. *actor* and *source* name who removed it in the store's audit; unnamed,
        the audit names the agent and the schedule tool."""

    async def page(self, *, to: str, after: str | None = None) -> dict[str, Any]:
        """``{rows, next}``: the schedules of *to*, each ``{id, next, when, text}``, the next
        one first; pass ``next`` as *after*. A caller that reads more than one page sorts them
        again with :func:`in_next_order`, as :func:`listed` does."""

    async def ended(self, *, event_id: str, outcome: dict[str, Any]) -> None:
        """The turn a wake started ended, with *outcome*. ``Fault``: ``stale``, ``not_found``,
        ``unavailable``."""

    async def forget(self, *, to: str) -> list[str]:
        """Remove what the address *to* still has, but one-shots its own fire ends: the ids
        removed."""

    def version(self) -> int:
        """:data:`PORT_VERSION`."""
