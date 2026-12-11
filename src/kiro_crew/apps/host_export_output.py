"""Where a host-run export lands: a new file in ``<the app's data dir>/exports/``, never elsewhere.

A host-run export (``apps/host_exports_sdk.py``) is built in the gateway's own masked
staging root and only its redacted result is handed to the app. This module writes that
result, and nothing here takes a path from the app: the app's data directory is the one
the gateway gave its context, the file name is the gateway's own, and the bytes come from
a descriptor the gateway opened.

The data directory is pinned by its resolved path, ``exports`` is created and then opened
through that pin (``PinnedDirectory.child``, which refuses a link or junction at the name
in the open), and the file is created exclusive and no-follow through the ``exports`` pin
(``O_CREAT | O_EXCL | O_NOFOLLOW`` relative to it on POSIX; on Windows an exclusive create
fails on any name already present, a reparse point included, while the pin holds the
directory). So no export is written through a link, over an existing file, or outside
that folder. A failed copy removes the partial file. Owner-only (``0700`` / ``0600``) where
the platform has modes. Nothing here names an app id.
"""

from __future__ import annotations

import errno
import hashlib
import os
import re
import secrets
import stat
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

#: The folder under an app's data directory every export is written into.
EXPORTS_DIR = "exports"

_CHUNK = 1 << 20
_NAME_RE = re.compile(r"^[a-z]+-\d{8}T\d{6}Z-[0-9a-f]{8}\.[a-z0-9.]+\Z")


def export_name(kind: str, suffix: str) -> str:
    """A fresh file name for one export: ``<kind>-<UTC stamp>-<random>.<suffix>``."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    name = f"{kind}-{stamp}-{secrets.token_hex(4)}.{suffix}"
    if not _NAME_RE.match(name):
        raise ValueError(f"not an export name: {name!r}")
    return name


def open_built_file(path: Path) -> int:
    """A read descriptor on a file a host build wrote, refused unless it is still that file.

    Opened through core's no-follow open (``platform_compat.open_file_no_reparse``: a link
    at the name refused on POSIX, a reparse point on Windows), and the descriptor must be a
    regular file with a single name: the build ran in the gateway's own masked staging
    directory, and this is the check that what is copied out is the file it wrote.
    """
    from kiro_crew import platform_compat  # noqa: PLC0415

    fd = platform_compat.open_file_no_reparse(path)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise OSError(errno.EINVAL, "not the file the build wrote", str(path))
    except BaseException:
        os.close(fd)
        raise
    return fd


def _make_dir_in(parent: Any, name: str) -> None:
    from kiro_crew import platform_compat  # noqa: PLC0415

    try:
        if platform_compat.IS_POSIX:
            os.mkdir(name, 0o700, dir_fd=parent.fileno())
        else:
            os.mkdir(os.path.join(parent.path, name))
    except FileExistsError:
        pass


def _create(exports: Any, name: str) -> int:
    from kiro_crew import platform_compat  # noqa: PLC0415

    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    if platform_compat.IS_POSIX:
        flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
        return os.open(name, flags, 0o600, dir_fd=exports.fileno())
    return os.open(os.path.join(exports.path, name), flags, 0o600)


def write_export(data_dir: Path, name: str, source_fd: int) -> dict[str, Any]:
    """Copy *source_fd*'s bytes into ``<data_dir>/exports/<name>``; ``{name, path, size, sha256}``.

    *name* is one :func:`export_name` made. Raises ``OSError`` when the folder or the file
    cannot be created as described above; the partial file is removed.
    """
    from kiro_crew import platform_compat  # noqa: PLC0415
    from kiro_crew.owner_only_files import mkdirs_owner_only  # noqa: PLC0415

    if not _NAME_RE.match(name):
        raise ValueError(f"not an export name: {name!r}")
    spelling = os.fspath(data_dir)
    mkdirs_owner_only(Path(spelling))
    home = platform_compat.PinnedDirectory(
        platform_compat.pin_directory(os.path.realpath(spelling)), spelling
    )
    with home:
        _make_dir_in(home, EXPORTS_DIR)
        with home.child(EXPORTS_DIR) as exports:
            out = _create(exports, name)
            digest = hashlib.sha256()
            size = 0
            try:
                os.lseek(source_fd, 0, os.SEEK_SET)
                while block := os.read(source_fd, _CHUNK):
                    view = memoryview(block)
                    while view:
                        written = os.write(out, view)
                        view = view[written:]
                    digest.update(block)
                    size += len(block)
                os.fsync(out)
            except BaseException:
                os.close(out)
                try:
                    exports.unlink(name)
                except OSError:
                    pass
                raise
            os.close(out)
            return {
                "name": name,
                "path": os.path.join(exports.path, name),
                "size": size,
                "sha256": digest.hexdigest(),
            }


__all__ = ["EXPORTS_DIR", "export_name", "open_built_file", "write_export"]
