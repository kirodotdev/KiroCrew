"""Hand an inbox's first row to a receiver, and settle it by the answer."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from .api import Port

logger = logging.getLogger(__name__)

#: Failed tries before a row is parked.
MAX_TRIES = 5


@dataclass(frozen=True)
class Message:
    delivery_id: str
    sender: str
    event: dict = field(repr=False)
    #: The time it was sent for, or None for one that did not wait.
    due: float | None = None


@dataclass(frozen=True)
class NotNow:
    """The receiver cannot take any row now. The row waits, first in line, for as long
    as it takes: this never counts towards parking. With *later* it is this row alone that
    must wait: it comes again after so many seconds, and the next one moves."""

    reason: str
    later: float = 0


#: None: taken, and saved. An exception: this row went wrong.
Receiver = Callable[[Message], Awaitable[NotNow | None]]


async def dispatch_one(port: Port, address: str, receive: Receiver) -> bool | None:
    """True when a row left the queue, False when it waits, None when none is ready.

    A lost ack, a cancel or a crash leaves the lease to run out, and the row comes
    again with the same ``delivery_id``: the receiver answers None for one it has.
    """
    row = await asyncio.to_thread(port.claim, address=address)
    if row is None:
        return None
    delivery_id, lease = row["delivery_id"], row["lease"]
    try:
        answer = await receive(Message(delivery_id, row["sender"], row["event"], row.get("due")))
    except Exception as exc:  # noqa: BLE001 - one bad row must not hold the rest for ever
        reason = f"failed: {type(exc).__name__}"
        if row["attempt"] < MAX_TRIES:
            logger.warning("inbox: delivery %r %s", delivery_id, reason, exc_info=True)
            await asyncio.to_thread(
                port.release, delivery_id=delivery_id, lease=lease, reason=reason, failed=True
            )
            return False
        logger.error("inbox: parked delivery %r: %s", delivery_id, reason, exc_info=True)
        await asyncio.to_thread(port.park, delivery_id=delivery_id, lease=lease, reason=reason)
        return True
    if answer is not None:
        await asyncio.to_thread(
            port.release,
            delivery_id=delivery_id,
            lease=lease,
            reason=answer.reason,
            later=answer.later,
        )
        return bool(answer.later)
    await asyncio.to_thread(port.ack, delivery_id=delivery_id, lease=lease)
    return True
