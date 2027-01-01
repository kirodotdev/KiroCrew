"""The Event service's contract: its rows, its ports and the event it sends.

A row is one subscription: who made it (``made_by``), the address it sends to (``to``,
opaque), what it listens for (``source``) and how far it read. Every event it sends is
the inbox event of :mod:`kiro_crew.portable_events`, ``{"id","type","data"}``, whose body
is a pure function of the row and the occurrence, so a resend after a crash is the same
delivery.
"""

from __future__ import annotations

from typing import Any, Protocol

from kiro_crew.portable_events.api import Fault

#: The type of every event a match sends.
TYPE_MATCH = "kiro.event.match"
#: The ``data`` version of the events this build sends.
DATA_VERSION = 1

#: Row health. A slow, broken or gone server marks only its own rows.
HEALTH_OK = "ok"
#: The source or the address cannot take events now; the row keeps what it owes.
HEALTH_RETRYING = "retrying"
#: The row's daily wakes are spent; it resumes at the next UTC day.
HEALTH_PAUSED = "paused"
#: The server ended the subscription; the row reads nothing more.
HEALTH_GONE = "gone"
#: The policy does not let the maker use that server now; the row reads nothing more.
HEALTH_DENIED = "denied"
#: Rows that read nothing more: kept for their maker to see, counted toward no limit.
HEALTHS_ENDED = (HEALTH_GONE, HEALTH_DENIED)
HEALTHS = (HEALTH_OK, HEALTH_RETRYING, HEALTH_PAUSED, *HEALTHS_ENDED)

#: Source kinds this build reads.
SOURCE_RESOURCE = "resource"
#: The events of a local MCP server (SEP-3415, ``rfc-mcp-events.md``).
SOURCE_MCP = "mcp"
#: A pull request watch on ``kirocrew-watch``'s events (``events.pr_watch``). Its own
#: kind, so a build that reads only ``mcp`` rows never loads one and never wakes on its
#: raw events.
SOURCE_WATCH = "watch"
SOURCE_KINDS = (SOURCE_RESOURCE, SOURCE_MCP, SOURCE_WATCH)

#: Rows one maker may hold per source kind (``rfc-mcp-events.md`` §4.7): event rows are
#: counted apart from resource rows. One live watch per session, as one monitor.
ROWS_PER_MAKER = {SOURCE_RESOURCE: 20, SOURCE_MCP: 20, SOURCE_WATCH: 1}
#: Rows in one page of ``LocalEvents.page``.
PAGE_ROWS = 50
#: The longest text kept for one row's note and health reason.
NOTE_MAX = 500
#: The version of :class:`EventPort`. Raised only when a call changes shape.
PORT_VERSION = 1


class Refused(Exception):
    """A row that cannot be put. *code* is stable; *reason* names no secret."""

    def __init__(self, code: str, reason: str = ""):
        super().__init__(code)
        self.code = code
        self.reason = reason


class KeyUnreadable(Fault):
    """``Fault("unavailable")`` from a signer that will not build an event unsigned: this
    process cannot read the signing key. The send stays owed; the sender can tell it from
    an inbox that is away."""

    def __init__(self) -> None:
        super().__init__("unavailable")


class Sender(Protocol):
    """Where events go: ``portable_events.api.Port.send``, nothing more."""

    def send(self, *, address: str, event: dict) -> dict: ...


class EventPort(Protocol):
    """One implementation now: :class:`kiro_crew.events.local.LocalEvents`."""

    def put(self, *, subscription: dict[str, Any]) -> dict[str, Any]:
        """Store one row; the same id replaces it. ``Refused`` past a limit."""

    def delete(self, *, id: str, to: str) -> bool:
        """Whether row *id* sent to *to* was there and is gone now, with every send its
        outbox still held. A row of another address is left alone."""

    def get(self, id: str) -> dict[str, Any] | None:
        """Row *id*, or None."""

    def page(
        self,
        *,
        owner: str,
        after: str | None = None,
        to: str | None = None,
        kind: str | None = None,
    ) -> dict[str, Any]:
        """``{rows, next}``: *owner*'s rows by id, :data:`PAGE_ROWS` a page, only those sending
        to *to* and of source *kind* when given; pass ``next`` as *after*."""

    def set_health(self, id: str, health: str, reason: str = "") -> bool:
        """Set row *id*'s health (one of :data:`HEALTHS`); False when the row is gone."""

    def version(self) -> int:
        """:data:`PORT_VERSION`."""
