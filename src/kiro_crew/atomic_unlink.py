"""Deleting a file another handle holds on Windows (``unlink_with_retry``).

Split out of ``atomic_write`` for its line cap; ``atomic_write.unlink_with_retry`` stays the
import path callers use, and the retry budget and sleep are read from that module.
"""

from __future__ import annotations

import contextlib
import errno
import logging
import os
from pathlib import Path

from kiro_crew import platform_compat

logger = logging.getLogger(__name__)


def unlink_with_retry(path: Path | str) -> None:
    """``os.unlink(path)``, retrying while another handle holds the file open.

    Windows refuses the delete while a handle without ``FILE_SHARE_DELETE`` is open
    (Python's ``open`` never grants it): ``winerror`` 32, or 33 for a byte-range lock.
    Only those are retried, within the count arm's budget; ``WinError 5`` (read-only,
    an ACL) and every POSIX error raise at once, and on the event loop it never sleeps.
    The first try is a plain unlink. A retry deletes through ``unlink_path_if_identity``,
    so only the file whose full file id the call read first goes: one published at the name
    since stays, raising ``FileNotFoundError``. A file made read-only during the wait stays
    too (its attribute is never cleared), and the sharing refusal is raised. Where the volume
    reports no full id (FAT) it tries once. A directory at the name stays
    (``remove_with_retry`` deletes trees).
    """
    from kiro_crew import atomic_write as aw  # its retry budget; it imports this module

    first: tuple[int, bytes] | None = None
    if platform_compat.IS_WINDOWS:
        with contextlib.suppress(OSError):  # gone or unreadable: the one try tells which
            first = aw._full_file_id(path)
    try:
        os.unlink(path)
    except PermissionError as exc:
        if first is None or (
            getattr(exc, "winerror", None) not in platform_compat._SHARING_VIOLATION_WINERRORS
        ):
            raise
        if aw.on_event_loop():
            logger.debug("delete contended at %s on the event loop; re-raising", path)
            raise
        for attempt in range(1, aw._REPLACE_MAX_ATTEMPTS):
            logger.debug(
                "delete contended at %s; retrying (attempt %d/%d)",
                path,
                attempt,
                aw._REPLACE_MAX_ATTEMPTS,
            )
            aw.time.sleep(aw._REPLACE_BACKOFF_SECONDS)
            if platform_compat.unlink_path_if_identity(
                path, first, directory=False, keep_read_only=True
            ):
                return
            if aw._full_file_id(path) != first:
                raise FileNotFoundError(errno.ENOENT, "replaced during the wait", str(path))
        raise
