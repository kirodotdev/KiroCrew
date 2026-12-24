"""Holding heavy background work until the saved chats are back.

The search warm-up and the owner-only mode sweep each walk the user's whole history on a
worker thread. Run beside the startup restore they compete with it for the GIL, and the
person waits longer for their chats, so both start once the restore has ended.
"""

from __future__ import annotations

import asyncio
import logging

logger = logging.getLogger("kiro_crew.dashboard.server")

#: Longest the work waits for a restore that has not ended. The sweep repairs file
#: permissions, so a restore that hangs may delay it but never cancel it.
RESTORE_WAIT_SECS = 300.0


async def wait_for_saved_chats(rebuilt: asyncio.Event | None, work: str) -> None:
    """Return once *rebuilt* is set, or after :data:`RESTORE_WAIT_SECS` without it.

    *rebuilt* is ``DashboardState.startup_tabs_rebuilt``: set by the first complete pass
    over the channel chats, or by the restore itself when it starts no such pass, a
    restore that failed or was cancelled midway included. The bound covers the rest: a
    boot step ahead of the restore that hangs, a channel pass that never completes.
    ``None`` is an entrypoint that restores no chats: there is nothing to wait for.
    *work* names the waiting work in the log.
    """
    if rebuilt is None:
        return
    try:
        await asyncio.wait_for(rebuilt.wait(), RESTORE_WAIT_SECS)
    except asyncio.TimeoutError:
        logger.warning(
            "saved chats are still being restored after %.0fs; starting %s beside them",
            RESTORE_WAIT_SECS,
            work,
        )
