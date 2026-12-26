"""Links, junctions and the open that never follows a link at the final name.

Ported from Kiro Crew's ``kiro_crew.platform_compat_links``
(``is_link_or_junction``, ``open_file_no_reparse``). Standard library only.
"""

from __future__ import annotations

import ctypes
import errno
import os
import stat
from ctypes import wintypes

from ._native import IS_POSIX

if not IS_POSIX:  # pragma: no cover - Windows
    import msvcrt  # type: ignore[import-not-found]

__all__ = ["is_link_or_junction", "open_file_no_reparse"]

_ISJUNCTION = getattr(os.path, "isjunction", None)
_FILE_ATTRIBUTE_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
_IO_REPARSE_TAG_MOUNT_POINT = 0xA0000003

_WIN_GENERIC_READ = 0x80000000
_WIN_FILE_SHARE_READ_WRITE = 0x00000001 | 0x00000002
_WIN_OPEN_EXISTING = 3
_WIN_FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
_WIN_FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
_WIN_FILE_ATTRIBUTE_DIRECTORY = 0x00000010
_WIN_FILE_ATTRIBUTE_REPARSE_POINT = 0x00000400


def _is_junction_fallback(path: str | os.PathLike[str]) -> bool:
    """``os.path.isjunction`` for Python 3.10 and 3.11, which lack it.

    A junction is a reparse point (``FILE_ATTRIBUTE_REPARSE_POINT``) whose tag is
    ``IO_REPARSE_TAG_MOUNT_POINT``. Both fields exist only on Windows, so off Windows
    this is False, which is right: junctions do not exist there. ``lstat``, since the
    question is what THIS name is, not what it points at.
    """
    try:
        info = os.stat(path, follow_symlinks=False)
    except (OSError, ValueError, TypeError):
        return False
    attrs = getattr(info, "st_file_attributes", 0)
    if not attrs & _FILE_ATTRIBUTE_REPARSE_POINT:
        return False
    return getattr(info, "st_reparse_tag", 0) == _IO_REPARSE_TAG_MOUNT_POINT


def is_link_or_junction(path: str | os.PathLike[str]) -> bool:
    """True when *path* itself is a symlink or, on Windows, a directory junction.

    ``os.path.islink`` answers False for a junction, so a caller that checks only
    ``islink`` treats a junction as a real directory and walks or removes THROUGH it,
    into its target. A probe that raises reads as False.
    """
    if os.path.islink(path):
        return True
    if _ISJUNCTION is not None:
        try:
            return bool(_ISJUNCTION(path))
        except (OSError, ValueError):
            return False
    return _is_junction_fallback(path)


def open_file_no_reparse(path: str | os.PathLike[str], *, nonblocking: bool = False) -> int:
    """Open a regular FILE for reading, refusing a link at the final name in the same call.

    A link check followed by an open is a check-to-open window that whoever plants
    the link controls; this settles the last component in the open itself.

    * POSIX: ``O_RDONLY | O_NOFOLLOW``, so a symlink at the name raises ``ELOOP``.
      *nonblocking* adds ``O_NONBLOCK``, so a caller can refuse a FIFO with ``fstat``
      before an open waits for a writer; a regular file reads as before.
    * Windows: there is no ``O_NOFOLLOW`` and ``os.open`` follows a reparse point, so
      the file is opened with ``CreateFileW`` and ``FILE_FLAG_OPEN_REPARSE_POINT``
      (the reparse point itself, never its target) and the attributes of what was
      opened decide: a reparse point raises ``ELOOP`` and a directory
      ``IsADirectoryError``. The share mode omits ``FILE_SHARE_DELETE``.

    The answer is a raw descriptor; release it with ``os.close``. Check it with
    ``fstat`` when it must be a regular file.
    """
    if IS_POSIX:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        if nonblocking:
            flags |= getattr(os, "O_NONBLOCK", 0)
        return os.open(os.fspath(path), flags)
    fd = _win_open_without_following(path)  # pragma: no cover - Windows
    try:  # pragma: no cover - Windows
        attrs = getattr(os.fstat(fd), "st_file_attributes", 0) or 0
        if _win_reparse_refused(fd, attrs):
            raise OSError(errno.ELOOP, "reparse point at the final component", os.fspath(path))
        if attrs & _WIN_FILE_ATTRIBUTE_DIRECTORY:
            raise IsADirectoryError(errno.EISDIR, "is a directory", os.fspath(path))
    except BaseException:  # pragma: no cover - Windows
        os.close(fd)
        raise
    return fd  # pragma: no cover - Windows


def _win_open_without_following(path: str | os.PathLike[str]) -> int:  # pragma: no cover
    """``CreateFileW`` *path* for reading, opening a reparse point INSTEAD of following it.

    ``OPEN_REPARSE_POINT`` opens a junction or symlink at the name as itself, so the
    target is never touched (resolving one aimed at a UNC share is itself an outbound
    SMB authentication). ``BACKUP_SEMANTICS`` lets a directory open so the caller can
    refuse it. The handle becomes a CRT descriptor in BINARY mode: a text-mode
    descriptor would translate CRLF and stop at the first ``0x1A`` on a raw read.
    """
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    handle = kernel32.CreateFileW(
        os.fspath(path),
        _WIN_GENERIC_READ,
        _WIN_FILE_SHARE_READ_WRITE,
        None,
        _WIN_OPEN_EXISTING,
        _WIN_FILE_FLAG_BACKUP_SEMANTICS | _WIN_FILE_FLAG_OPEN_REPARSE_POINT,
        None,
    )
    if handle is None or handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())  # type: ignore[attr-defined]
    try:
        fd: int = msvcrt.open_osfhandle(  # type: ignore[attr-defined]
            handle, os.O_RDONLY | getattr(os, "O_BINARY", 0)
        )
        return fd
    except BaseException:
        kernel32.CloseHandle(wintypes.HANDLE(handle))
        raise


def _win_reparse_refused(fd: int, attributes: int) -> bool:  # pragma: no cover - Windows
    """Whether a Windows open that did not follow a reparse point must refuse *fd*.

    Every reparse point is refused, the narrower "links only" reading of the host's
    owner not being offered here.
    """
    return bool(attributes & _WIN_FILE_ATTRIBUTE_REPARSE_POINT)
