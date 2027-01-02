"""One task, shared by every caller that starts it."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable


def once(run: Callable[[], Awaitable[None]]) -> Callable[[], asyncio.Future[None]]:
    """A starter that runs *run* as one task, however many times it is called.

    The gateway's stop starts the apps' shutdown before it closes the listener, and the
    runner's cleanup hook starts it again; both get the same task.
    """
    box: list[asyncio.Future[None]] = []

    def start() -> asyncio.Future[None]:
        if not box:
            box.append(asyncio.ensure_future(run()))
        return box[0]

    return start
