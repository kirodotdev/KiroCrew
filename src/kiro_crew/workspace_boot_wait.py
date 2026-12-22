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
import sys

from kiro_crew.config import loader_locations
from kiro_crew.config.workspace_root_lock import lock_relocated_workspace_root

logger = logging.getLogger(__name__)

#: The longest the gateway boot waits for a saved workspace root that is not there yet.
SAVED_WORKSPACE_WAIT_SECS = 15.0
_RECHECK_SECS = 1.0


async def wait_for_saved_workspace() -> None:
    """Return once the saved workspace root is there, or is not worth waiting for.

    Then lock the root owner-only on Windows (:func:`lock_workspace_root_off_loop`).
    """
    await _wait_for_pending_root()
    await lock_workspace_root_off_loop()


def _resolve_and_lock() -> None:
    lock_relocated_workspace_root(loader_locations.workspace_root())


async def lock_workspace_root_off_loop() -> None:
    """Resolve the workspace root and lock it (:mod:`.config.workspace_root_lock`).

    In a worker thread: the owner check can block on a domain SID lookup, and the
    first lock of a root propagates over every file under it. The boot waits for it
    on purpose: until the lock ends, a file already under the root keeps its old
    grants, and the task runner and the dashboard's outbox read those files. The
    worst case is that first lock of a root that already holds files, at 0.238 ms
    per object (about 60 s for 250,000), paid once per root; a later boot pays one
    DACL read. A root that cannot be resolved is left to the task runner's resolve
    after this, which reports it. POSIX returns at once.
    """
    if sys.platform != "win32":
        return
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
            pending = await asyncio.to_thread(loader_locations.pending_saved_workspace_root)
            if pending is None:
                logger.debug("saved workspace root ready after %.1fs", loop.time() - started)
                return
        logger.warning(
            "the saved workspace root %s is still not there after %.0fs; stopped waiting for it",
            pending,
            SAVED_WORKSPACE_WAIT_SECS,
        )
    except (OSError, RuntimeError):
        # No worker thread (executor shutdown) or an unexpected filesystem error:
        # resolve as if there were no wait, which reports the root's own error.
        logger.debug("saved workspace wait skipped", exc_info=True)
