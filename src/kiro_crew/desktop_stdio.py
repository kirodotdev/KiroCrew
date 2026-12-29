"""Point raw stdout/stderr at the desktop shell's log when the shell asks.

On Windows the desktop shell spawns the gateway with no inherited stdio, because
Node only adds ``CREATE_NO_WINDOW`` to a spawn whose stdio inherits no handle. A
gateway with a console of its own can show that console and take the focus.
Instead the shell names its launch log in :data:`DESKTOP_STDIO_LOG_ENV`, and the
entry points call :func:`redirect_desktop_stdio` early, so tracebacks and
child-process output still reach the same file the shell reads. Until then
stderr is a pipe the shell copies into that file; the re-point closes it.

Standard library only: this runs before the package's dependencies are known to
import.
"""

from __future__ import annotations

import os
import stat
import sys

DESKTOP_STDIO_LOG_ENV = "KIROCREW_DESKTOP_STDIO_LOG"

#: The Windows test ``platform_compat`` makes, which this module cannot import.
_IS_WINDOWS = sys.platform == "win32"

# CreateFileW arguments: FILE_APPEND_DATA | FILE_READ_ATTRIBUTES | SYNCHRONIZE, the
# access ``platform_compat.win_open_no_reparse(..., append=True)`` asks for;
# FILE_SHARE_READ | FILE_SHARE_WRITE, the C runtime's own share mode; OPEN_ALWAYS;
# FILE_ATTRIBUTE_NORMAL.
_WIN_APPEND_ACCESS = 0x00000004 | 0x00000080 | 0x00100000
_WIN_SHARE_READ_WRITE = 0x00000001 | 0x00000002
_WIN_OPEN_ALWAYS = 4
_WIN_ATTRIBUTE_NORMAL = 0x00000080


def _win_append_only_fd(path: str) -> int | None:  # pragma: no cover - Windows only
    """Windows: a descriptor on *path* with append-only access, or None.

    The C runtime emulates ``O_APPEND`` with a seek then a write, and the desktop
    shell appends its own lines to this file at the same time, so one writer's
    line can land on the other's. With ``FILE_APPEND_DATA`` and no
    ``FILE_WRITE_DATA`` the filesystem places every write at end-of-file. This is
    ``platform_compat.win_open_no_reparse(..., append=True)`` written with the
    standard library alone, and it follows a link at the name as ``os.open``
    does. None when any step fails or the name is not a regular file, so the
    caller opens the file as before.
    """
    try:
        import ctypes
        import msvcrt
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        kernel.CreateFileW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.LPVOID,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HANDLE,
        ]
        kernel.CreateFileW.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle.restype = wintypes.BOOL
        handle = kernel.CreateFileW(
            path,
            _WIN_APPEND_ACCESS,
            _WIN_SHARE_READ_WRITE,
            None,
            _WIN_OPEN_ALWAYS,
            _WIN_ATTRIBUTE_NORMAL,
            None,
        )
        if handle is None or handle == wintypes.HANDLE(-1).value:
            return None
        flags = os.O_WRONLY | os.O_APPEND | getattr(os, "O_BINARY", 0)
        try:
            fd = int(msvcrt.open_osfhandle(handle, flags))  # type: ignore[attr-defined]
        except Exception:
            kernel.CloseHandle(handle)
            return None
        try:
            if stat.S_ISREG(os.fstat(fd).st_mode):
                return fd
        except OSError:
            pass
        os.close(fd)
        return None
    except Exception:  # noqa: BLE001 -- every failure falls back to the caller's own open
        return None


def redirect_desktop_stdio(fds: tuple[int, ...] = (1, 2)) -> None:
    """Re-point *fds* at the file named in :data:`DESKTOP_STDIO_LOG_ENV`, if set.

    The variable is removed first, so the processes this one spawns do not
    re-point their own descriptors. Best-effort: when the file cannot be opened
    the descriptors keep the null device the shell gave them.
    """
    path = os.environ.pop(DESKTOP_STDIO_LOG_ENV, "")
    if not path:
        return
    for stream in (sys.stdout, sys.stderr):
        try:
            if stream is not None:
                stream.flush()
        except (OSError, ValueError):
            pass  # a broken stream must not stop the start
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0)
    raw_fd = None
    try:
        if _IS_WINDOWS:
            raw_fd = _win_append_only_fd(path)
        if raw_fd is None:
            raw_fd = os.open(path, flags, 0o600)
    except OSError:
        return
    try:
        for fd in fds:
            try:
                os.dup2(raw_fd, fd)
            except OSError:
                pass  # leave this descriptor on the null device
    finally:
        os.close(raw_fd)
