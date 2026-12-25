"""A turn waits while the gateway has no file descriptor to spare.

A turn opens a dozen files before its prompt goes out (its session record, the config,
the scratch owners). With no descriptor left the first of them failed, and the person was
told to send again: 7 to 20 turns in a minute-long shortage with 64 chats, 0 to 10 with the
wait. One shared engine that dies of the shortage sends all its chats back at once. The
shortage passes as other work closes its files, so the turn waits for it, a minute at most,
and then goes on as it would have.

Fabric-only: imported only from the switch-on branch of ``turn_admission``.
"""

from __future__ import annotations

import asyncio
import errno
import logging
import os
import time

logger = logging.getLogger(__name__)

#: Descriptors that must be free at once for a turn to go on: about what one step holds.
ROOM = 4
#: The longest a turn waits, and how often it looks.
MAX_WAIT_SECS = 60.0
_POLL_SECS = 0.25


def has_room() -> bool:
    """Whether this process can open :data:`ROOM` more files. Opens and closes them."""
    held: list[int] = []
    try:
        for _ in range(ROOM):
            held.append(os.open(os.devnull, os.O_RDONLY))
    except OSError as exc:
        return exc.errno not in (errno.EMFILE, errno.ENFILE)
    finally:
        for fd in held:
            os.close(fd)
    return True


async def wait_for_room(session_key: str) -> None:
    """Return once :func:`has_room`, or after :data:`MAX_WAIT_SECS`."""
    if has_room():
        return
    began = time.monotonic()
    while time.monotonic() - began < MAX_WAIT_SECS:
        await asyncio.sleep(_POLL_SECS)
        if has_room():
            break
    logger.warning(
        "session %s: its turn waited %.1fs for a free file descriptor",
        session_key,
        time.monotonic() - began,
    )
