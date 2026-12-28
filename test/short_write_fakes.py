"""A fake ``os.write`` for a disk that fills while a file in one folder is written.

Each kind is one way ``write(2)`` answers on a nearly full disk, and so one case a
writer must handle:

* ``partial``: every call stores part of the buffer and returns that count, as a
  write that crosses the space left, or that a signal cuts, does;
* ``then_enospc``: the first call stores part and the next raises ``ENOSPC``, the
  trace of a disk that fills during the write;
* ``zero``: every call reports 0 bytes and stores nothing;
* ``enospc``: the first call raises ``ENOSPC`` with nothing stored.

Only a write to a file directly inside the given folder is faked, so every other
writer in the worker keeps the real ``os.write``. The other fakes hold to the same rule:

* :func:`install_open` cuts a write made through ``open``, which does not call ``os.write``;
* :func:`install_late` takes the whole write and fails the sync or the close after it;
* :func:`install_swap` adds a second writer: it takes the name of the file being written
  before the disk fills, so a cleanup that removes the name rather than its own file is seen.
"""

from __future__ import annotations

import builtins
import errno
import io
import os
from pathlib import Path

import pytest

KINDS = ("partial", "then_enospc", "zero", "enospc")


def _entry_for(fd: int, folder: Path) -> Path | None:
    """The entry directly inside *folder* that *fd* is open on, if there is one."""
    try:
        opened = os.fstat(fd)
        with os.scandir(folder) as entries:
            for entry in entries:
                if os.path.samestat(opened, os.stat(entry.path, follow_symlinks=False)):
                    return Path(entry.path)
    except OSError:
        return None
    return None


def _in_folder(fd: int, folder: Path) -> bool:
    return _entry_for(fd, folder) is not None


def install(monkeypatch: pytest.MonkeyPatch, folder: Path, kind: str) -> None:
    """Fake ``os.write`` as *kind* says for the files directly inside *folder*."""
    if kind not in KINDS:
        raise ValueError(f"unknown short-write kind {kind!r}")
    real_write = os.write
    calls = 0

    def fake_write(fd: int, data: bytes | memoryview) -> int:
        nonlocal calls
        if not _in_folder(fd, folder):
            return real_write(fd, data)
        calls += 1
        if kind == "zero":
            return 0
        if kind == "enospc" or (kind == "then_enospc" and calls > 1):
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        return real_write(fd, bytes(data[: max(1, len(data) // 2)]))

    monkeypatch.setattr(os, "write", fake_write)


def install_open(monkeypatch: pytest.MonkeyPatch, folder: Path, kept: float) -> None:
    """Fake a disk that fills while a file made with ``open`` is written.

    Such a file is written in C, past ``os.write``. A write to one directly inside *folder*
    stores the first *kept* part of its data and raises ``ENOSPC``.
    """
    real_open = io.open

    def fake_open(file, mode="r", *args, **kwargs):
        handle = real_open(file, mode, *args, **kwargs)
        if ("w" in mode or "x" in mode) and _in_folder(handle.fileno(), folder):
            real_write = handle.write

            def fake_write(data) -> None:
                real_write(data[: int(len(data) * kept)])
                handle.flush()
                raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

            handle.write = fake_write
        return handle

    monkeypatch.setattr(builtins, "open", fake_open)
    monkeypatch.setattr(io, "open", fake_open)  # the name ``pathlib`` opens through


def install_late(
    monkeypatch: pytest.MonkeyPatch, folder: Path, call: str = "fsync", kept: float = 0.5
) -> None:
    """Fake a disk that takes every byte and reports that it is full at ``os.<call>``.

    *call* is ``fsync`` or ``close``. A file directly inside *folder* is cut to its first
    *kept* part there, as when the delayed write of the rest fails, and ``ENOSPC`` is raised.
    """
    real_call = getattr(os, call)

    def fake_call(fd: int) -> None:
        ours = _in_folder(fd, folder)
        if ours:
            os.ftruncate(fd, int(os.fstat(fd).st_size * kept))
        real_call(fd)
        if ours:
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    monkeypatch.setattr(os, call, fake_call)


def install_swap(
    monkeypatch: pytest.MonkeyPatch, folder: Path, replacement: bytes | None
) -> list[Path]:
    """Fake a disk that fills while another writer takes the name of the file being written.

    The first write to a file directly inside *folder* stores part of the buffer; the file
    then moves aside to ``<name>.moved``, a file holding *replacement* takes its name
    (``None``: nothing does), and the next write raises ``ENOSPC``. The names taken are
    listed in the list returned.
    """
    real_write = os.write
    taken: list[Path] = []

    def fake_write(fd: int, data: bytes | memoryview) -> int:
        entry = _entry_for(fd, folder)
        if entry is None:
            return real_write(fd, data)
        if taken:
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        stored = real_write(fd, bytes(data[: max(1, len(data) // 2)]))
        os.replace(entry, entry.with_name(entry.name + ".moved"))  # rename-ok: the test swap
        if replacement is not None:
            entry.write_bytes(replacement)
        taken.append(entry)
        return stored

    monkeypatch.setattr(os, "write", fake_write)
    return taken
