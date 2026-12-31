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

    def send(self, *, address: str, event: dict) -> dict:
        """``{delivery_id}`` once the event is stored; a repeat answers the same id.

        A repeat is caught until 14 days after the first one was read, or until 50,000 more
        of the account's events were. After that the same id is a new event.

        ``full`` while the account's unread events take all the room it has: nothing of
        this one is stored, so send it again later. A repeat of a stored one still works."""

    def claim(self, *, address: str, lease_seconds: int = 60) -> dict | None:
        """Lease the first waiting row. None while it is leased: order is kept.

        ``attempt`` counts the failed tries and this one, never a lost lease."""

    def ack(self, *, delivery_id: str, lease: str) -> None:
        """Done. The lease counts until another claim replaces it, even past its time."""

    def release(self, *, delivery_id: str, lease: str, reason: str, failed: bool = False) -> None:
        """Give the row back, still first. Only a *failed* try counts."""

    def park(self, *, delivery_id: str, lease: str, reason: str) -> None:
        """Set the row aside with its body, so the next one moves."""

    def requeue(self, *, delivery_id: str) -> None:
        """Put a parked row back in its old place."""

    def forget(self, *, address: str) -> None:
        """Remove the empty inbox *address*, so it stops counting toward the inboxes the
        account may have. ``busy`` while a row waits, is leased or is parked in it."""

    def backlog(self, *, address: str | None = None, after: str | None = None) -> dict:
        """What waits in this account's inboxes (or in *address*), why, and the room used.

        One page. Pass its ``next`` as *after* for the following one, until it is None. An
        inbox with many parked rows is in several pages, each with other ``parked_rows``."""
