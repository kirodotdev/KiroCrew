"""Wait briefly at gateway boot for a saved workspace root that is not there yet.

The gateway fixes its task runner's folder (``runs.json`` and the run folders) under
the workspace root once, before the dashboard socket binds. A saved root on a volume
that unlocks a few seconds after login is not there yet when a login-started gateway
reaches that point, so it would fall back to the default root for the life of the
process, or stop at boot when the default cannot be used either.

:func:`wait_for_saved_workspace` runs once per gateway process, started at the top of
``GatewayOrchestrator.run()`` and awaited just before the task runner is built. While
:func:`~kiro_crew.config.loader_locations.pending_saved_workspace_root` says the saved
root is not there yet it checks again about once a second, one check at a time and
each off the event loop, for at most :data:`SAVED_WORKSPACE_WAIT_SECS`. Then
``workspace_root()`` resolves exactly as it does without the wait. A check that hangs
on an unresponsive mount is not cut short; the resolve after it would hang the same
way. No other caller of ``workspace_root()`` waits.
"""

from __future__ import annotations

import asyncio
import logging

from kiro_crew.config import loader_locations
from kiro_crew.config.workspace_root_lock import lock_relocated_workspace_root

logger = logging.getLogger(__name__)

#: The longest the gateway boot waits for a saved workspace root that is not there yet.
SAVED_WORKSPACE_WAIT_SECS = 15.0
_RECHECK_SECS = 1.0


async def wait_for_saved_workspace() -> None:
    """Return once the saved workspace root is there, or is not worth waiting for.

    Then lock the root owner-only on Windows, before the task runner uses it.
    """
    await _wait_for_pending_root()
    await lock_workspace_root_off_loop()


def _resolve_and_lock() -> None:
    lock_relocated_workspace_root(loader_locations.workspace_root())


async def lock_workspace_root_off_loop() -> None:
    """Resolve the workspace root and lock it (:mod:`.config.workspace_root_lock`).

    In a worker thread: the owner check can block on a domain SID lookup, and the
    first lock of a populated root propagates over every file under it. A root
    that cannot be resolved is left to the task runner's resolve after this,
    which reports it.
    """
    try:
        await asyncio.to_thread(_resolve_and_lock)
    except (OSError, RuntimeError):
        logger.debug("workspace root lock skipped", exc_info=True)


async def _wait_for_pending_root() -> None:
    try:
        pending = await asyncio.to_thread(loader_locations.pending_saved_workspace_root)
        if pending is None:
            return
        logger.warning(
            "the saved workspace root %s is not there yet; waiting up to %.0fs for it "
            "before using the default. If it is gone for good, re-run `kirocrew setup` "
            "or set KIROCREW_WORKSPACE",
            pending,
            SAVED_WORKSPACE_WAIT_SECS,
        )
        loop = asyncio.get_running_loop()
        started = loop.time()
        deadline = started + SAVED_WORKSPACE_WAIT_SECS
        while (remaining := deadline - loop.time()) > 0:
            await asyncio.sleep(min(_RECHECK_SECS, remaining))
            if await asyncio.to_thread(loader_locations.pending_saved_workspace_root) is None:
                logger.debug("saved workspace root ready after %.1fs", loop.time() - started)
                return
        logger.debug("saved workspace root still not there after %.0fs", SAVED_WORKSPACE_WAIT_SECS)
    except (OSError, RuntimeError):
        # No worker thread (executor shutdown) or an unexpected filesystem error:
        # resolve as if there were no wait, which reports the root's own error.
        logger.debug("saved workspace wait skipped", exc_info=True)
