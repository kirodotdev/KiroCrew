"""Tell a writer that the file it is about to replace already holds the same bytes.

A temp-and-rename write puts a NEW inode under the name even when the content is
the same. The Linux sandbox pins some of those names for each sandboxed spawn (a
hook, a session) and refuses to start when the object under a pinned name changed
between the pass that saw it and the pin, so a rewrite that changes nothing still
fails every spawn that starts in that second. A writer that asks this first, and
writes only on ``False``, leaves the inode alone when nothing would change.

Stdlib only at import time, so near-leaf modules (``agent_state``) can import it;
the owner check reaches ``platform_compat`` lazily, at call time.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Callable
from pathlib import Path


def already_holds(path: Path | str, payload: bytes, *, mode: int | None = None) -> bool:
    """Whether *path* is this user's regular, owner-only file holding *payload*.

    ``True`` only when skipping the write leaves the file exactly as the write
    would: one link, owned by this process's effective user, the permissions the
    writer sets (*mode* when given, else any mode with no group or other bits,
    which a writer that keeps the owner bits reproduces), and the same bytes.
    Anything else, a read error included, is ``False`` so the caller writes as it
    always did.

    Always ``False`` on Windows: there the writers also lock the file's ACL down,
    which a mode check cannot confirm, there is no uid to compare, and the pin
    this avoids is a Linux mount.
    """
    if os.name == "nt":
        return False
    return _holds(path, payload, lambda info: _same_shape(info, len(payload), mode))


def already_written(path: Path | str, text: str | bytes) -> bool:
    """Whether ``atomic_write(path, text)``, with no option, would leave *path* as it is.

    For a pass that derives many files again and changes few of them. That writer sets
    the default mode, owner-only inside the data home, and no access list on Windows. So
    a regular, single-link file of this user with the same bytes and no permission bit
    beyond that mode is what the write would leave; on Windows, where neither a mode nor
    a uid says anything, the shape and the bytes decide.
    """
    from kiro_crew.atomic_write import _get_default_mode, text_bytes  # noqa: PLC0415  near-leaf
    from kiro_crew.owner_only_files import (  # noqa: PLC0415  near-leaf import
        OWNER_ONLY_FILE_MODE,
        is_owner_only_target,
    )

    payload = text if isinstance(text, bytes) else text_bytes(text)
    given = OWNER_ONLY_FILE_MODE if is_owner_only_target(path) else _get_default_mode()

    def unchanged(info: os.stat_result) -> bool:
        if os.name == "nt":
            plain = stat.S_ISREG(info.st_mode) and not getattr(info, "st_reparse_tag", 0)
            return plain and info.st_nlink == 1 and info.st_size == len(payload)
        return _same_shape(info, len(payload), None, beyond=~given)

    return _holds(path, payload, unchanged)


def _holds(path: Path | str, payload: bytes, unchanged: Callable[[os.stat_result], bool]) -> bool:
    """Whether *path* passes *unchanged*, before and after it is opened, and holds *payload*."""
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        info = os.lstat(path)
        if not unchanged(info):
            return False
        fd = os.open(path, flags)
        try:
            opened = os.fstat(fd)
            if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
                return False
            if not unchanged(opened):
                return False
            data = b""
            while len(data) <= len(payload):
                chunk = os.read(fd, len(payload) + 1 - len(data))
                if not chunk:
                    break
                data += chunk
        finally:
            os.close(fd)
    except OSError:
        return False
    return data == payload


def _same_shape(info: os.stat_result, size: int, mode: int | None, *, beyond: int = 0o077) -> bool:
    """Regular, single-link, *size* bytes, ours, and the permissions the writer would set.

    With no *mode*, none of the bits *beyond* what the writer gives.
    """
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size != size:
        return False
    # The write would leave a file this process owns, so another owner's is replaced.
    # No uid (Windows) is never a match.
    from kiro_crew.platform_compat import effective_uid  # noqa: PLC0415  near-leaf import

    uid = effective_uid()
    if uid is None or info.st_uid != uid:
        return False
    perms = stat.S_IMODE(info.st_mode)
    if mode is not None:
        return perms == mode
    return perms & beyond == 0
