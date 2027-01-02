"""The Scheduling service's contract: the calls the gateway makes, their errors and rows.

A row is one schedule of one address (``to``, opaque: the chat's inbox). One implementation
now: :class:`kiro_crew.scheduling.local_port.LocalScheduling`.
"""

from __future__ import annotations

from typing import Any, Protocol

#: Rows in one page of :meth:`SchedulingPort.list_page`.
PAGE_ROWS = 50

#: The stable codes a :class:`Refused` carries.
TOO_MANY = "too_many"
#: Policy or a profile does not let the chat's session set it.
REFUSED = "refused"
#: The chat was deleted.
GONE = "gone"
UNAVAILABLE = "unavailable"
NOT_FOUND = "not_found"
CODES = (TOO_MANY, REFUSED, GONE, UNAVAILABLE, NOT_FOUND)


class Refused(ValueError):
    """A call that did nothing. *code* is one of :data:`CODES`; the text is *reason*, words
    for the model that name no secret."""

    def __init__(self, code: str, reason: str = ""):
        super().__init__(reason or code)
        self.code = code
        self.reason = reason


class SchedulingPort(Protocol):
    """What a caller may ask of Scheduling."""

    async def delete(
        self, *, to: str, id: str, actor: str | None = None, source: str | None = None
    ) -> bool:
        """Whether *id* was a schedule of *to*, and is gone now. Another address's schedule
        is left alone. *actor* and *source* name who removed it in the store's audit; unnamed,
        the audit names the agent and the schedule tool."""

    async def list_page(self, *, to: str, after: str | None = None) -> dict[str, Any]:
        """``{rows, next}``: the schedules of *to*, each ``{id, next, when, text}``, the next
        one first; pass ``next`` as *after*. A caller that reads more than one page sorts them
        again with :func:`in_next_order`, as :func:`listed` does."""


async def listed(port: SchedulingPort, *, to: str) -> list[dict[str, Any]]:
    """Every schedule of *to*, page after page, the next one first, as people see them."""
    rows: list[dict[str, Any]] = []
    after = None
    while True:
        page = await port.list_page(to=to, after=after)
        rows.extend(page["rows"])
        after = page["next"]
        if after is None:
            return in_next_order(rows)


def in_next_order(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """*rows* of :meth:`SchedulingPort.list_page`, the next one first, as people see them. A stable
    sort: rows due at the same time keep the page's order."""
    return sorted(rows, key=lambda row: row["next"] or float("inf"))
