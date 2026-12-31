"""The record a bounded ``try_acquire_lock`` poll writes when it reaches its deadline.

``try_acquire_lock`` reads every failure as not taken, so a poll over it reads a
filesystem that cannot lock as another holder and raises its "held" error with the
errno gone. Before such a loop raises, :func:`try_lock_at_deadline` makes one raising
try and logs which of the two it was.
"""

from __future__ import annotations

import errno
import logging
import os

from kiro_crew import platform_compat


def try_lock_at_deadline(fd: int, lock_name: str, waited: float, log: logging.Logger) -> bool:
    """One last exclusive try for a poll loop at its deadline, logged to *log*.

    A refusal is a WARNING with the errno's name (``kind=cannot_lock``), a real holder
    a DEBUG line (``kind=held``). Only the lock file's name is logged, never its folder.
    True means the lock was taken after all, and the caller holds it.
    """
    name = os.path.basename(str(lock_name))
    try:
        taken = platform_compat.try_acquire_lock_or_raise(fd, exclusive=True)
    except OSError as exc:
        code = errno.errorcode.get(exc.errno, str(exc.errno)) if exc.errno else "unknown"
        log.warning(
            "lock not taken: file=%s waited=%.1fs errno=%s kind=cannot_lock", name, waited, code
        )
        return False
    if not taken:
        log.debug("lock busy at deadline: file=%s waited=%.1fs kind=held", name, waited)
    return taken
