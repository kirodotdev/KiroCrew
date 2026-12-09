"""A file's change time on Windows, where ``stat`` reports none.

Windows ``st_ctime_ns`` is the file's creation time, which a write does not move, so
a stat fingerprint that leans on it to catch an in-place rewrite (one that keeps the
size and puts the modified time back) sees no change there. The NTFS change time
moves on every write and attribute change; it is read here from the handle's
``FILE_BASIC_INFO``, with no byte of the file read.
"""

from __future__ import annotations

import os
import sys

#: Seconds from the Windows ``FILETIME`` epoch (1601-01-01) to the Unix epoch.
_WIN_EPOCH_OFFSET_SECONDS = 11_644_473_600


def win_change_time_ns(path: str | os.PathLike[str], *, follow_links: bool = False) -> int | None:
    """The NTFS change time of *path* in Unix nanoseconds, or None if unreadable.

    A link is opened as itself unless *follow_links*. The handle asks only for
    ``FILE_READ_ATTRIBUTES`` and shares read, write and delete, so a writer or a
    delete in another process is never refused while it is open. Off Windows
    there is no ``kernel32`` and the answer is None.
    """
    flags = 0x02000000  # FILE_FLAG_BACKUP_SEMANTICS
    if not follow_links:
        flags |= 0x00200000  # FILE_FLAG_OPEN_REPARSE_POINT
    try:
        import ctypes
        from ctypes import wintypes

        from kiro_crew.platform_compat_native import _FileBasicInfo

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
        kernel32.GetFileInformationByHandleEx.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        kernel32.GetFileInformationByHandleEx.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel32.CreateFileW(
            os.fspath(path),
            0x0080,  # FILE_READ_ATTRIBUTES
            0x0007,  # FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE
            None,
            3,  # OPEN_EXISTING
            flags,
            None,
        )
        if handle is None or handle == wintypes.HANDLE(-1).value:
            return None
        try:
            basic = _FileBasicInfo()
            if not kernel32.GetFileInformationByHandleEx(
                handle,
                0,  # FILE_INFO_BY_HANDLE_CLASS.FileBasicInfo
                ctypes.byref(basic),
                ctypes.sizeof(basic),
            ):
                return None
        finally:
            kernel32.CloseHandle(handle)
    except (AttributeError, ImportError, OSError, OverflowError, ValueError):
        return None
    if basic.ChangeTime <= 0:
        return None
    return (basic.ChangeTime - _WIN_EPOCH_OFFSET_SECONDS * 10_000_000) * 100


def change_time_ns(info: os.stat_result, path: str | os.PathLike[str]) -> int:
    """The change time of the file *info* stats at *path*, in nanoseconds.

    ``st_ctime_ns`` everywhere but Windows, unchanged. On Windows the NTFS change
    time of *path*, links followed as ``stat`` follows them; a failed read keeps
    ``st_ctime_ns``.
    """
    if sys.platform != "win32":
        return info.st_ctime_ns
    changed = win_change_time_ns(path, follow_links=True)
    return info.st_ctime_ns if changed is None else changed
