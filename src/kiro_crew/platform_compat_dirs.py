"""The entries of one large directory, read without waiting for the interpreter lock per name.

``os.scandir`` and ``os.listdir`` give the interpreter lock away at every entry. While
other threads compute, each entry then waits its turn to get the lock back: 14,160 names
took 3.5 ms on an idle process and 4.9 s beside three computing threads, at the
gateway's 0.5 ms switch interval. :func:`read_directory` asks the Linux kernel for a
buffer full of entries per call, so the lock is given away once per buffer: 7 ms and
55 ms for the same names. On another platform, and where the C library has no such call,
it is ``os.scandir``.

For a directory that can hold many thousand entries. A small one is as quick with
``os.scandir``. Imported from its own path, not served by the ``platform_compat`` facade.
"""

from __future__ import annotations

import ctypes
import os
import struct
import sys
from collections.abc import Callable
from itertools import islice
from stat import S_ISLNK
from typing import Protocol

#: Bytes of entries asked for per call: about 17,000 names of 40 characters.
_BUFFER_BYTES = 1 << 20

#: The fixed head of a ``linux_dirent64``, the same on every architecture: inode and
#: offset (skipped), the record's length, the entry's type. The name follows, ended by NUL.
_HEAD = struct.Struct("=16xHB")

#: ``d_type`` of an entry whose filesystem does not say what it is, and of a symlink.
_DT_UNKNOWN = 0
_DT_LNK = 10


class DirectoryEntry(Protocol):
    """What :func:`read_directory` gives for one name: the part of ``os.DirEntry`` in use."""

    @property
    def name(self) -> str: ...

    @property
    def path(self) -> str: ...

    def is_symlink(self) -> bool: ...

    def stat(self) -> os.stat_result: ...


class _KernelEntry:
    """One entry of a ``getdents64`` buffer, answering as ``os.DirEntry`` does.

    :meth:`stat` follows a link and is asked once, like ``os.DirEntry.stat``.
    """

    __slots__ = ("name", "path", "_kind", "_stat")

    def __init__(self, name: str, path: str, kind: int) -> None:
        self.name = name
        self.path = path
        self._kind = kind
        self._stat: os.stat_result | None = None

    def is_symlink(self) -> bool:
        if self._kind == _DT_UNKNOWN:
            try:
                return S_ISLNK(os.lstat(self.path).st_mode)
            except FileNotFoundError:
                return False
        return self._kind == _DT_LNK

    def stat(self) -> os.stat_result:
        if self._stat is None:
            self._stat = os.stat(self.path)
        return self._stat


def _kernel_call() -> Callable[[int, object, int], int] | None:
    """``getdents64`` of the C library, or None where there is none."""
    if sys.platform != "linux":
        return None
    try:
        call = ctypes.CDLL(None).getdents64
    except (OSError, AttributeError):
        return None
    call.argtypes = (ctypes.c_int, ctypes.c_void_p, ctypes.c_size_t)
    call.restype = ctypes.c_ssize_t
    return call


_getdents64 = _kernel_call()


def read_directory(path: str, suffix: str, limit: int | None = None) -> list[DirectoryEntry]:
    """The entries of *path* whose name ends with *suffix*, in directory order.

    *suffix* is ASCII and lower case; where the platform's names ignore case, so does
    the comparison. The order and the errors are those of ``os.scandir``. The read ends
    at *limit* entries.
    """
    if _getdents64 is not None:
        found = _kernel_entries(_getdents64, path, suffix.encode("ascii"), limit)
        if found is not None:
            return found
    with os.scandir(path) as entries:
        named = (entry for entry in entries if os.path.normcase(entry.name).endswith(suffix))
        return list(islice(named, limit))


def _kernel_entries(
    call: Callable[[int, object, int], int], path: str, suffix: bytes, limit: int | None
) -> list[DirectoryEntry] | None:
    """:func:`read_directory` through *call*; None when a call failed.

    The caller then asks ``os.scandir``, which answers or raises the error itself.
    """
    found: list[DirectoryEntry] = []
    prefix = os.path.join(path, "")
    buffer = ctypes.create_string_buffer(_BUFFER_BYTES)
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        while (size := call(descriptor, buffer, _BUFFER_BYTES)) > 0:
            records = ctypes.string_at(buffer, size)
            at = 0
            while at < size:
                length, kind = _HEAD.unpack_from(records, at)
                start = at + _HEAD.size
                end = records.index(0, start)
                if records.endswith(suffix, start, end):
                    name = os.fsdecode(records[start:end])
                    if name not in (".", ".."):
                        found.append(_KernelEntry(name, prefix + name, kind))
                        if len(found) == limit:
                            return found
                at += length
    finally:
        os.close(descriptor)
    return found if size == 0 else None
