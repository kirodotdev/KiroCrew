"""The one contract of every provider: a local SQLite file or a remote HTTP service.

The authenticated connection selects the account; no argument ever does. An inbox
address is opaque. An event is ``{"id": str, "type": str, "data": dict}``, and its
sender may send it again: the same id with the same content is the same delivery.
"""

from __future__ import annotations

from typing import Protocol

#: The largest event, as JSON bytes.
EVENT_MAX_BYTES = 32 * 1024


class Fault(Exception):
    """A stable error code that holds no payload and no credential."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class Port(Protocol):
    def ensure(self, *, key: str) -> dict:
        """Create or reopen this account's inbox *key*: ``{address, key}``.

        ``full`` when the account has all the inboxes it may."""

    def send(self, *, address: str, event: dict, at: float | None = None) -> dict:
        """``{delivery_id}`` once the event is stored; a repeat answers the same id.

        With *at*, seconds since 1970, no reader gets it before that time. The time is part
        of the event: the same id with another time is ``conflict``.

        A repeat is caught until 14 days after the first one was read, or until 50,000 more
        of the account's events were. After that the same id is a new event.

        ``full`` while the account's unread events take all the room it has: nothing of
        this one is stored, so send it again later. A repeat of a stored one still works."""

    def timers(self, *, address: str, after: str | None = None) -> dict:
        """The events of *address* that wait for their time: ``{timers, next}``, a page."""

    def cancel(self, *, delivery_id: str) -> None:
        """Take back an event that waits for its time. ``already_delivered`` once it came."""

    def claim(self, *, address: str, lease_seconds: int = 60) -> dict | None:
        """Lease the first waiting row. None while it is leased: order is kept.

        Events whose time has come join the queue here, so time counts only when somebody
        reads. ``due`` is the time the event was sent for, or None.

        ``attempt`` counts the failed tries and this one, never a lost lease."""

    def ack(self, *, delivery_id: str, lease: str) -> None:
        """Done. The lease counts until another claim replaces it, even past its time."""

    def release(
        self, *, delivery_id: str, lease: str, reason: str, failed: bool = False, later: float = 0
    ) -> None:
        """Give the row back, still first. Only a *failed* try counts. With *later* seconds it
        waits for that time instead, as one sent ``at`` it, and the next row moves."""

    def park(self, *, delivery_id: str, lease: str, reason: str) -> None:
        """Set the row aside with its body, so the next one moves."""

    def requeue(self, *, delivery_id: str) -> None:
        """Put a parked row back in its old place."""

    def backlog(self, *, address: str | None = None, after: str | None = None) -> dict:
        """What waits in this account's inboxes (or in *address*), why, and the room used.

        One page. Pass its ``next`` as *after* for the following one, until it is None. An
        inbox with many parked rows is in several pages, each with other ``parked_rows``."""
