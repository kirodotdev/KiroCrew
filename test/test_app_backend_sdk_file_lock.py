"""``win_offset`` on the backend SDK's ``file_lock`` (GH-60880).

On Windows the lock is ``msvcrt.locking`` on one byte, and that lock is mandatory: no
other handle can read or write the byte while it is held. An app that locks the data
file it guards must be able to move the byte past the data, as the gateway's own
callers do, so the wrapper takes the core's ``win_offset`` and passes it through.
The core's Windows branch runs here, on every host, over a model of the mandatory
range lock; the real ``msvcrt`` lock at an offset runs on the Windows lane in
``test_platform_log_append.py``.
"""

from __future__ import annotations

import errno
import inspect
import os
import threading

from kiro_crew import platform_compat
from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.apps.app_sdk_level import LEVEL_DIR
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_PAST_THE_DATA = 1 << 30


class _MandatoryRangeCrt:
    """``msvcrt`` for one property: the locked byte is the descriptor's own offset."""

    LK_UNLCK = 0
    LK_NBLCK = 2

    def __init__(self) -> None:
        self.held: dict[int, int] = {}
        self.taken: list[int] = []
        self._guard = threading.Lock()

    def locking(self, fd: int, mode: int, nbytes: int) -> None:
        start = os.lseek(fd, 0, os.SEEK_CUR)
        with self._guard:
            if mode == self.LK_UNLCK:
                if self.held.get(fd) != start:
                    raise OSError(errno.EACCES, "unlock of a byte this handle does not hold")
                del self.held[fd]
                return
            if start in self.held.values():
                raise OSError(errno.EACCES, os.strerror(errno.EACCES))
            self.held[fd] = start
            self.taken.append(start)

    def refuses_a_read_of(self, size: int) -> bool:
        """Whether a read of bytes ``0..size`` through another handle meets a held byte."""
        with self._guard:
            return any(start < size for start in self.held.values())


def _windows_branch(monkeypatch) -> _MandatoryRangeCrt:
    # Load process.py before the flag is patched: it copies IS_POSIX at import.
    assert callable(sdk.file_lock)
    crt = _MandatoryRangeCrt()
    monkeypatch.setattr(platform_compat, "msvcrt", crt, raising=False)
    monkeypatch.setattr(platform_compat, "IS_POSIX", False)
    return crt


def test_the_keyword_matches_the_core_and_is_published_at_its_level() -> None:
    ours = inspect.signature(sdk.file_lock).parameters.get("win_offset")
    core = inspect.signature(platform_compat.file_lock).parameters["win_offset"]
    assert ours is not None, "the SDK's file_lock drops the core's win_offset"
    assert ours.kind is inspect.Parameter.KEYWORD_ONLY
    assert (ours.default, ours.annotation) == (core.default, core.annotation)
    level = sdk._KEYWORD_LEVELS.get("win_offset")
    assert level is not None and level <= sdk.SDK_LEVEL
    assert (LEVEL_DIR / f"{level}.txt").read_text(encoding="utf-8").startswith("#60880\n")
    assert "win_offset" not in sdk.__all__


def test_the_offset_reaches_the_windows_lock(tmp_path, monkeypatch) -> None:
    data = tmp_path / "records.json"
    data.write_bytes(b'{"rows": []}\n')
    crt = _windows_branch(monkeypatch)
    fd = os.open(data, os.O_RDWR)
    try:
        with sdk.file_lock(fd, win_offset=_PAST_THE_DATA, timeout=FALLBACK_TIMEOUT_SECS):
            assert crt.taken == [_PAST_THE_DATA]
            assert not crt.refuses_a_read_of(data.stat().st_size)
    finally:
        os.close(fd)
    assert crt.held == {}


def test_the_default_still_locks_byte_zero(tmp_path, monkeypatch) -> None:
    data = tmp_path / "records.json"
    data.write_bytes(b'{"rows": []}\n')
    crt = _windows_branch(monkeypatch)
    fd = os.open(data, os.O_RDWR)
    try:
        with sdk.file_lock(fd, timeout=FALLBACK_TIMEOUT_SECS):
            assert crt.taken == [0]
            assert crt.refuses_a_read_of(data.stat().st_size)
    finally:
        os.close(fd)
    assert crt.held == {}
