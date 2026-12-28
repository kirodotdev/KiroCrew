"""Platform flags, signal numbers and the Windows records the other helpers share.

Ported from Kiro Crew's ``kiro_crew.platform_compat_native``. Standard library only.
"""

from __future__ import annotations

import ctypes
import os
import signal
import subprocess
import sys
from ctypes import wintypes

IS_WINDOWS: bool = sys.platform == "win32"
IS_POSIX: bool = not IS_WINDOWS
IS_LINUX: bool = sys.platform == "linux"
IS_MACOS: bool = sys.platform == "darwin"

#: Win32 process identifiers cross the API boundary as a fixed-width DWORD; ctypes
#: would otherwise truncate a larger Python integer before ``OpenProcess`` sees it.
WINDOWS_PID_MAX = (1 << 32) - 1

#: ``signal.SIGKILL`` is undefined on Windows.
SIGKILL: int = getattr(signal, "SIGKILL", 9)
SIGTERM: int = getattr(signal, "SIGTERM", 15)


def own_pgid() -> int:
    """This process's own group, read at each call (0 on Windows, which has none).

    The broadcast guard of :func:`~kirocrew_client.host_local.kill_process_tree`
    refuses to signal it. Read live, not at import, because an app may start a new
    session (``setsid``, a daemonizing fork) after it imports these helpers, and a
    child it spawns then shares the new group, not the one the import saw.
    """
    getpgrp = getattr(os, "getpgrp", None)
    return int(getpgrp()) if getpgrp is not None else 0


#: ``CREATE_NO_WINDOW``, so a Windows helper child opens no console window.
SUBPROCESS_NO_WINDOW: int = getattr(subprocess, "CREATE_NO_WINDOW", 0)

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


class ProcessEntry32(ctypes.Structure):
    """Toolhelp ``PROCESSENTRY32``: one row of a process snapshot."""

    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", ctypes.c_char * 260),
    ]


def windows_last_error() -> int:
    """ctypes' thread-local Win32 error, 0 where ctypes has no such getter."""
    getter = getattr(ctypes, "get_last_error", None)
    return int(getter()) if callable(getter) else 0
