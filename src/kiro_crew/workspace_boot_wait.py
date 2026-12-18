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
from pathlib import Path

from kiro_crew.config import loader_locations
from kiro_crew.config.workspace_root_lock import (
    first_lock_is_long,
    lock_relocated_workspace_root,
)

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


#: Long first locks running in the background; held so the loop does not drop them.
_LONG_LOCKS: set[asyncio.Task[None]] = set()


def _resolve_and_lock_unless_long() -> Path | None:
    """Lock the root now when that is cheap; return it when the lock is long."""
    root = loader_locations.workspace_root()
    if first_lock_is_long(root):
        return root
    lock_relocated_workspace_root(root)
    return None


async def lock_workspace_root_off_loop() -> None:
    """Resolve the workspace root and lock it (:mod:`.config.workspace_root_lock`).

    In a worker thread: the owner check can block on a domain SID lookup. A new,
    empty or already locked root is locked before this returns, so the boot still
    locks it before the task runner uses it. The first lock of a root that already
    holds files propagates over every one of them (0.238 ms each, about 60 s for
    250,000), so it runs in the background and this returns at once: the root's
    own DACL is written first, so the session folders and ``outbox`` created under
    it while it runs inherit the lock. A root that cannot be resolved is left to the
    task runner's resolve after this, which reports it. POSIX returns at once.
    """
    if sys.platform != "win32":
        return
    try:
        long_root = await asyncio.to_thread(_resolve_and_lock_unless_long)
    except (OSError, RuntimeError):
        logger.debug("workspace root lock skipped", exc_info=True)
        return
    if long_root is not None:
        task = asyncio.create_task(_lock_long_root(long_root))
        _LONG_LOCKS.add(task)
        task.add_done_callback(_LONG_LOCKS.discard)


async def _lock_long_root(root: Path) -> None:
    logger.info(
        "making the workspace root %s owner-only; this covers every file already in it "
        "and runs in the background",
        root,
    )
    try:
        locked = await asyncio.to_thread(lock_relocated_workspace_root, root)
    except (OSError, RuntimeError):
        logger.debug("workspace root lock skipped", exc_info=True)
        return
    if locked:
        logger.info("the workspace root %s is now owner-only", root)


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
