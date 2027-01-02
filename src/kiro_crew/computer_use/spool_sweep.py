"""The age limit on the computer-use screenshots kept in the spool.

Each capture trims the spool to the newest ``SCREENSHOT_KEEP`` frames, so the last
frames stay for as long as nothing new is captured. The gateway's session cleanup
loop (:mod:`kiro_crew.session_cleanup`) therefore calls :func:`sweep` at its start and
on every tick, and a frame older than :data:`SCREENSHOT_MAX_AGE_SECS` goes.

Only a frame is removed: a regular file, in a real folder this account owns, whose name
is exactly the one every writer gives it. The folder is pinned, so a link is never
followed and nothing outside it is reached. Windows reports no owner; there the
owner-only access list the writer puts on the folder keeps other accounts out. A frame
does not record its chat, so nothing here can remove the frames of one chat.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import stat
import tempfile
import time
from collections.abc import Iterable
from typing import TYPE_CHECKING

from kiro_crew import platform_compat
from kiro_crew.computer_use import spool
from kiro_crew.computer_use.types import (
    SCREENSHOT_DIR_NAME,
    SCREENSHOT_FILE_PREFIX,
    SCREENSHOT_FILE_SUFFIX,
)

if TYPE_CHECKING:
    from kiro_crew.session_cleanup import SessionCleanup

logger = logging.getLogger(__name__)

#: How long a frame stays readable after its capture.
SCREENSHOT_MAX_AGE_SECS = 24 * 60 * 60

#: ``shot-<epoch ms>-<the eight characters mkstemp picks>.jpeg``.
_FRAME_NAME_RE = re.compile(
    rf"{re.escape(SCREENSHOT_FILE_PREFIX)}[0-9]+-[a-z0-9_]{{8}}{re.escape(SCREENSHOT_FILE_SUFFIX)}"
)


def spool_dirs(temp_root: str, runtime: str) -> list[str]:
    """Every folder a capture of this process may have written to.

    *temp_root* is its temp folder and *runtime* its ``XDG_RUNTIME_DIR``, or ``""``. The
    fallbacks are always in the list: what made a writer use one may be gone by now.

    shortcut: every agent capture runs in the gateway, so these are its folders. The
    ``kirocrew computer call`` debug command captures in its own process, and under
    another ``TMPDIR`` its frames are not seen here. Record the folder if that matters.
    """
    parents = (temp_root, runtime, spool.darwin_user_temp())
    return list(dict.fromkeys(os.path.join(p, SCREENSHOT_DIR_NAME) for p in parents if p))


def remove_expired_frames(directories: Iterable[str]) -> int:
    """Remove the expired frames in *directories*; returns how many went.

    A folder that is missing, a link or another account's is left alone, and so is a
    frame the system refuses to remove, as Windows does for one that is open.
    """
    cutoff = time.time() - SCREENSHOT_MAX_AGE_SECS
    return sum(_remove_expired_in(directory, cutoff) for directory in directories)


def _remove_expired_in(directory: str, cutoff: float) -> int:
    try:
        pinned = platform_compat.pinned_directory(directory, links_only=True)
    except OSError:
        return 0
    removed = 0
    with pinned:
        try:
            if not spool.owned_real_dir(os.fstat(pinned.fileno())):
                return 0
            names = pinned.names()
        except OSError:
            return 0
        for name in names:
            if not _FRAME_NAME_RE.fullmatch(name):
                continue
            info = pinned._lstat(name)
            if info is None or not stat.S_ISREG(info.st_mode) or info.st_mtime >= cutoff:
                continue
            try:
                pinned.unlink(name)
                removed += 1
            except OSError:
                logger.debug("could not remove expired screenshot %s", name, exc_info=True)
    return removed


def _sweep_once(temp_root: str | None, runtime: str) -> int:
    """One pass. *temp_root* is ``tempfile``'s cached folder, looked up here when unset."""
    if temp_root is None:
        try:
            temp_root = tempfile.gettempdir()
        except FileNotFoundError:
            logger.warning("no usable temp folder; its screenshots are checked on a later pass")
            temp_root = ""
    return remove_expired_frames(spool_dirs(temp_root, runtime))


async def sweep(cleanup: SessionCleanup) -> None:
    """One pass off the event loop, for the session cleanup loop. Never raises."""
    try:
        # The two roots are read here, not on the pool thread, which may run later. The
        # lookup behind ``gettempdir`` writes a probe file, so only its cache is read here.
        removed = await asyncio.get_running_loop().run_in_executor(
            cleanup._deps.get_maintenance_executor(),
            _sweep_once,
            tempfile.tempdir,
            os.environ.get("XDG_RUNTIME_DIR", ""),
        )
        if removed:
            logger.info("removed %d expired computer-use screenshot(s)", removed)
    except Exception:
        logger.debug("computer-use screenshot sweep failed", exc_info=True)
