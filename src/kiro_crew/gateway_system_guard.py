"""Keep a Windows gateway and a WSL gateway off one data home.

A file lock does not cross between Windows and WSL: on a Windows drive seen from WSL
(``/mnt/c``), ``msvcrt.locking`` and ``flock`` each let the other system in. So do
SQLite's own locks, and two gateways on one home then damage ``tasks.db`` whatever its
journal mode. What does cross is Windows' share mode: WSL cannot open for writing a file
Windows opened sharing reads only, and Windows cannot open that way a file WSL has open for
writing.

:meth:`kiro_crew.gateway_lock.GatewayLock.acquire` therefore also holds
``<home>/gateway-system.lock`` open: Windows for reading, sharing reads only, and WSL for
writing. Either system lets go when the process ends, however it ends. Processes of ONE
system do not stop each other here; ``gateway.lock`` does that.

WSL takes it unless the home is positively on the distro's own Linux disk. Other Linux
hosts and macOS never do. A gateway from before this file existed does not hold it.
"""

from __future__ import annotations

import errno
import os
import sys
import time
from pathlib import Path

from kiro_crew import platform_compat

GUARD_FILENAME = "gateway-system.lock"

#: How long a start waits for the file: another program can have it open for a moment.
_WAIT_SECS = 3.0
_WAIT_STEP_SECS = 0.1


class HeldByOtherSystemError(Exception):
    """The guard file stayed open elsewhere; the message is the refusal to show."""


def other_system(home: Path) -> str | None:
    """The system whose gateway could also reach *home*, or ``None`` when none can."""
    if sys.platform == "win32":
        return "WSL"
    if sys.platform != "linux":
        return None
    from kiro_crew.sandbox_probe import is_wsl

    if not is_wsl():
        return None
    from kiro_crew.taskq.store import detect_network_filesystem

    return None if detect_network_filesystem(home) is False else "Windows"


def _open(path: Path) -> int:
    if sys.platform == "win32":
        return platform_compat.win_open_no_reparse(
            path, directory=False, links_only=True, deny_write=True
        )
    return platform_compat.open_create_or_existing(path, os.O_RDWR | os.O_NOFOLLOW, 0o600)


def _is_open_elsewhere(exc: OSError, path: Path) -> bool:
    """Whether *exc* is the refusal a file open on the other system gives.

    WSL answers ``EACCES`` for a file its permissions deny too. The file's mode tells them
    apart except for a Windows ACL the mount does not show, so a refusal names both.
    """
    if sys.platform == "win32":
        return getattr(exc, "winerror", None) in platform_compat._SHARING_VIOLATION_WINERRORS
    return exc.errno == errno.EACCES and os.access(path, os.W_OK)


def take(home: Path) -> int | None:
    """Hold *home*'s guard file open and return its descriptor; ``None`` where none is needed.

    For a gateway, and for a command that opens the home's databases without its lock.

    Raises :class:`HeldByOtherSystemError` when it stays open elsewhere, and ``OSError`` when it
    cannot be opened for another reason.
    """
    other = other_system(home)
    if other is None:
        return None
    path = home / GUARD_FILENAME
    deadline = time.monotonic() + _WAIT_SECS
    while True:
        try:
            return _open(path)
        except OSError as exc:
            if not _is_open_elsewhere(exc, path):
                raise
            if time.monotonic() >= deadline:
                raise HeldByOtherSystemError(_refusal(home, path, other, exc)) from exc
        time.sleep(_WAIT_STEP_SECS)


def _refusal(home: Path, path: Path, other: str, exc: OSError) -> str:
    return (
        f"a Kiro Crew gateway on {other} seems to be using the data home {home}. A Windows gateway "
        "and a WSL gateway cannot use one data home at the same time, because their "
        f"changes would be lost. Stop the gateway on {other} first, or set KIROCREW_HOME to "
        f"another folder for one of them. If no gateway runs on {other}, then {path} is open "
        "in another program, such as a virus scanner or a backup, or its permissions deny "
        f"access ({exc.strerror or exc}): try again in a moment, then check its permissions"
    )
