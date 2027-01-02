"""Opens of the engine's staged and cached files that never follow a link.

The cache and the snapshot store are data-home leaves masked in every agent
sandbox (``cache.CACHE_DIR_LEAF``, ``blob_store.STORE_DIR_LEAF``). These opens are
the second fence behind that mask: a name that is a link, a FIFO or anything but a
regular file is refused in the same operation that opens it, so the unsandboxed
gateway never writes through, nor reads or serves, a file a planted link names.

- :func:`open_read` opens through ``platform_compat.open_file_no_reparse``
  (``O_NOFOLLOW`` on POSIX, ``FILE_FLAG_OPEN_REPARSE_POINT`` on Windows) and
  checks with ``fstat`` that a regular file was opened.
- :func:`open_write` removes the name, then creates it ``O_CREAT | O_EXCL |
  O_NOFOLLOW`` owner-only, so it never truncates an existing file another name
  links to (a hard link included) and never writes through a link.
"""

from __future__ import annotations

import contextlib
import errno
import io
import os
import stat
from pathlib import Path
from typing import IO, Any

from kiro_crew import platform_compat

#: The codec error handler of a text open that must keep bytes that are not
#: UTF-8. The ``text`` view and a CSV's ``cells`` read such a byte as a lone
#: surrogate, and the side's sink and the credential pass write it back as that
#: byte. The compared files then hold the source's own bytes, so two sides that
#: differ only there (a Latin-1 file) still differ; decoded with replacement
#: both would read U+FFFD and compare equal. To a credential pattern the
#: surrogate is one character that is no word character, as U+FFFD is.
KEEP_BYTES = "surrogateescape"

_WRITE_FLAGS = (
    os.O_WRONLY
    | os.O_CREAT
    | os.O_EXCL
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_NONBLOCK", 0)
    | getattr(os, "O_BINARY", 0)
    | getattr(os, "O_CLOEXEC", 0)
)


def _require_regular(fd: int, path: str | Path, *, single_link: bool) -> None:
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode) or (single_link and st.st_nlink != 1):
        raise OSError(errno.EINVAL, "not a regular single-link file", str(path))
    if getattr(os, "O_NONBLOCK", 0):
        # O_NONBLOCK kept the open from waiting on a FIFO; a regular file reads normally.
        os.set_blocking(fd, True)


def open_read(path: str | Path, mode: str = "rb", *, single_link: bool = False, **kw: Any) -> IO:
    """*path* opened for reading, refused unless it is a regular file (and, if asked, one link)."""
    fd = platform_compat.open_file_no_reparse(path, nonblocking=True)
    try:
        _require_regular(fd, path, single_link=single_link)
        return open(fd, mode, closefd=True, **kw)  # noqa: SIM115 - the caller owns the handle
    except BaseException:
        os.close(fd)
        raise


def check_regular(path: str | Path) -> bool:
    """Whether *path* opens, without following a link, as a regular single-link file."""
    try:
        with open_read(path, single_link=True):
            return True
    except OSError:
        return False


class WriteCapExceeded(Exception):
    """A write to an :func:`open_write` handle with a *limit* would have passed it."""


class _CappedRaw(io.RawIOBase):
    """A file that refuses, before writing, any write that would take it past *limit* bytes."""

    def __init__(self, raw: io.FileIO, limit: int) -> None:
        self._raw = raw
        self._left = limit

    def writable(self) -> bool:
        return True

    def fileno(self) -> int:
        return self._raw.fileno()

    def write(self, data: Any) -> int:
        view = memoryview(data).cast("B")
        size = len(view)
        if size > self._left:
            raise WriteCapExceeded()
        self._left -= size
        while view:
            view = view[self._raw.write(view) or 0 :]
        return size

    def close(self) -> None:
        try:
            super().close()
        finally:
            self._raw.close()


def open_write(path: str | Path, mode: str = "wb", *, limit: int | None = None, **kw: Any) -> IO:
    """*path* created fresh, owner-only, for writing; a link at the name is never followed.

    With *limit*, a write that would take the file past *limit* bytes (encoded,
    for a text *mode*) raises :class:`WriteCapExceeded` before any of it is
    written, so the file never holds more; the caller discards it.
    """
    with contextlib.suppress(FileNotFoundError):
        os.unlink(path)
    fd = os.open(path, _WRITE_FLAGS, 0o600)
    try:
        _require_regular(fd, path, single_link=True)
        if limit is None:
            return open(fd, mode, closefd=True, **kw)  # noqa: SIM115 - the caller owns the handle
        raw = open(fd, "wb", buffering=0, closefd=True)  # noqa: SIM115 - wrapped below
    except BaseException:
        os.close(fd)
        raise
    buffered = io.BufferedWriter(_CappedRaw(raw, max(0, limit)))
    return buffered if "b" in mode else io.TextIOWrapper(buffered, **kw)


def write_bytes(path: str | Path, data: bytes) -> None:
    with open_write(path) as fh:
        fh.write(data)


def write_text(path: str | Path, text: str) -> None:
    with open_write(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def read_text(path: str | Path) -> str:
    with open_read(path, "r", encoding="utf-8") as fh:
        return str(fh.read())
