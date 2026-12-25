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
        """Create or reopen this account's inbox *key*: ``{address, key}``."""

    def send(self, *, address: str, event: dict) -> dict:
        """``{delivery_id}`` once the event is stored; a repeat answers the same id."""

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

    def backlog(self) -> dict:
        """What waits in this account's inboxes, and why."""
