"""The leaf steps that go with the pinned walk: a no-reparse open and a no-replace rename.

Both are ``kiro_crew.platform_compat`` names, looked up at call time (seam level 21).
:func:`open_file_no_reparse` settles a file's final name in the same operation that
opens it, so no link planted after a check is followed, and :func:`rename_noreplace`
publishes a name relative to pinned directory descriptors (``pin_parent`` answers)
and never replaces what is already there. Neither holds policy: ask
``is_sensitive_path`` first.
"""

from __future__ import annotations

import os

from kiro_crew import platform_compat

__all__ = ["RENAME_NOREPLACE_AVAILABLE", "open_file_no_reparse", "rename_noreplace"]

#: Whether this host has the atomic no-replace rename :func:`rename_noreplace` needs
#: (``renameat2`` on Linux, ``renameatx_np`` on macOS; never on Windows). Bound from
#: the gateway's own ``platform_compat.RENAME_NOREPLACE_AVAILABLE`` when this
#: submodule is imported (seam level 21). ``False`` means the call raises
#: ``NotImplementedError``, so refuse the publish rather than check and rename.
RENAME_NOREPLACE_AVAILABLE: bool = bool(platform_compat.RENAME_NOREPLACE_AVAILABLE)


def open_file_no_reparse(path: str | os.PathLike[str], *, nonblocking: bool = False) -> int:
    """Open a regular file for reading, refusing a link at its final name (level 21).

    ``kiro_crew.platform_compat.open_file_no_reparse``, looked up at call time. The
    refusal happens in the open itself, so no link planted after a check is followed:
    ``O_NOFOLLOW`` on POSIX, and on Windows ``CreateFileW`` on the reparse point itself,
    refused with ``ELOOP`` like POSIX. A directory raises ``IsADirectoryError``.
    *nonblocking* adds ``O_NONBLOCK`` on POSIX, so the caller can refuse a FIFO with
    ``fstat`` before an open waits for a writer. It settles the final name only: pin
    the ancestors with :func:`pin_parent` when they matter, and ask
    ``is_sensitive_path`` first, since this open holds no policy. Close the returned
    descriptor with ``os.close``.
    """
    fd: int = platform_compat.open_file_no_reparse(path, nonblocking=nonblocking)
    return fd


def rename_noreplace(
    src: str | os.PathLike[str],
    dst: str | os.PathLike[str],
    *,
    src_dir_fd: int,
    dst_dir_fd: int,
) -> None:
    """Atomically rename *src* to an absent *dst*, never replacing it (level 21).

    ``kiro_crew.platform_compat.rename_noreplace``, looked up at call time. Both names
    are relative to the caller's pinned directory descriptors (such as two
    :func:`pin_parent` answers). An existing destination raises ``FileExistsError``,
    and a host or filesystem that cannot keep the no-replace contract raises
    ``NotImplementedError`` (:data:`RENAME_NOREPLACE_AVAILABLE` is ``False`` on such a
    host). Never fall back to a check followed by a plain rename: another writer can
    create the destination between the two.
    """
    platform_compat.rename_noreplace(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)
