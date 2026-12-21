"""Select one complete set of memory paths. Never change the service or credential home."""

from __future__ import annotations

import os
import stat
from pathlib import Path

PARENT = "memory-generation"


def _euid() -> int:
    # getattr: os.geteuid is absent on Windows; -1 owns no file, so the check refuses there.
    return getattr(os, "geteuid", lambda: -1)()


def memory_home(home: Path) -> Path:
    """Only an absent generation means legacy. A malformed pointer must fail closed."""
    parent = home / PARENT
    active = parent / "active"
    for path in (parent, active):
        try:
            info = path.lstat()
        except FileNotFoundError:
            return home
        if (
            not stat.S_ISDIR(info.st_mode)
            or bool(getattr(info, "st_reparse_tag", 0))
            or (os.name == "posix" and (info.st_uid != _euid() or info.st_mode & 0o022))
        ):
            raise ValueError("Unsafe memory generation directory")
    return active
