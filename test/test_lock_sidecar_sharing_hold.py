"""A lock sidecar another Windows program holds for a moment is opened, not raised on.

On Windows a program that has ``<name>.lock`` open without write sharing (a scanner,
a backup client) refuses the read-write open with ``PermissionError`` although the
lock is free. The sidecar opens retry that inside the budget state-file reads use,
so the boot orphan sweep, which has no handler around it, does not end the gateway
start (GH-52487). POSIX has no such refusal, so ``os.open`` is a stand-in here that
refuses a set number of times and then opens the real file.

The tests at the end are the ones that need Windows: they hold the file with a real
``CreateFileW`` handle, so the refusal comes from the operating system.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from kiro_crew import atomic_write as aw
from kiro_crew import platform_compat, session_pid
from kiro_crew.config import paths
from kiro_crew.gateway_lock import LOCK_FILENAME, GatewayLock

_BUDGET = aw._REPLACE_MAX_ATTEMPTS


@pytest.fixture
def windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(aw, "_REPLACE_BACKOFF_SECONDS", 0)


def _hold(monkeypatch: pytest.MonkeyPatch, name: str, *, times: int) -> dict[str, int]:
    """Refuse the first *times* opens of the existing file called *name*.

    The exclusive create still answers ``FileExistsError``, as Windows does for a
    name that exists whoever holds it.
    """
    real_open = os.open
    state = {"n": 0}

    def held_open(path, flags, *args, **kwargs):  # type: ignore[no-untyped-def]
        named = not isinstance(path, int) and os.path.basename(os.fspath(path)) == name
        if named and not flags & os.O_EXCL:
            state["n"] += 1
            if state["n"] <= times:
                raise PermissionError(13, "Permission denied", os.fspath(path))
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", held_open)
    return state


@pytest.fixture
def lock(tmp_path: Path) -> Path:
    path = tmp_path / "store.lock"
    path.write_bytes(b"kept")
    return path


@pytest.mark.parametrize("create", [True, False])
def test_a_short_hold_is_waited_out(
    windows: None, lock: Path, monkeypatch: pytest.MonkeyPatch, create: bool
) -> None:
    held = _hold(monkeypatch, lock.name, times=_BUDGET - 1)
    with platform_compat.open_lock_file(lock, create=create) as fd:
        assert os.fstat(fd).st_ino == lock.stat().st_ino
    assert held["n"] == _BUDGET
    assert lock.read_bytes() == b"kept"


@pytest.mark.parametrize("create", [True, False])
def test_a_hold_past_the_budget_raises_the_same_error(
    windows: None, lock: Path, monkeypatch: pytest.MonkeyPatch, create: bool
) -> None:
    held = _hold(monkeypatch, lock.name, times=1000)
    with pytest.raises(PermissionError):
        with platform_compat.open_lock_file(lock, create=create):
            pass  # pragma: no cover - the open never succeeds
    assert held["n"] == _BUDGET


def test_posix_raises_on_the_first_refusal(lock: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    held = _hold(monkeypatch, lock.name, times=1)
    with pytest.raises(PermissionError):
        platform_compat.open_create_or_existing(lock, os.O_RDWR)
    assert held["n"] == 1


@pytest.mark.asyncio
async def test_the_event_loop_thread_never_waits(
    windows: None, lock: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = _hold(monkeypatch, lock.name, times=1)
    with pytest.raises(PermissionError):
        platform_compat.open_create_or_existing(lock, os.O_RDWR)
    assert held["n"] == 1


def test_the_no_reparse_lock_open_waits_out_a_short_hold(
    windows: None, lock: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``gateway.lock`` is opened through this one, by ``CreateFileW`` on Windows."""
    attempts: list[object] = []

    def win_open(path, *, directory, links_only):  # type: ignore[no-untyped-def]
        attempts.append(path)
        assert not directory and links_only
        if len(attempts) < _BUDGET:
            raise PermissionError(13, "being used by another process", os.fspath(path))
        return 7

    monkeypatch.setattr(platform_compat, "IS_POSIX", False)
    monkeypatch.setattr(platform_compat, "win_open_no_reparse", win_open)
    assert platform_compat.open_create_no_reparse(lock) == 7
    assert len(attempts) == _BUDGET


@pytest.mark.parametrize("which", ["lock", "txt"])
def test_the_boot_sweep_survives_a_short_hold(
    windows: None, monkeypatch: pytest.MonkeyPatch, which: str
) -> None:
    """The sweep opens the sidecar and then reads the file; either can be held."""
    home = paths.config_dir()
    home.mkdir(parents=True, exist_ok=True)
    tracking = home / "kiro_session_pids.txt"
    tracking.touch()
    tracking.with_suffix(".lock").touch()
    if which == "lock":
        held = _hold(monkeypatch, "kiro_session_pids.lock", times=2)
    else:
        held = {"n": 0}
        real_read = Path.read_text

        def held_read(self, *args, **kwargs):  # type: ignore[no-untyped-def]
            if self.name == tracking.name:
                held["n"] += 1
                if held["n"] <= 2:
                    raise PermissionError(13, "Permission denied", str(self))
            return real_read(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", held_read)
    session_pid.cleanup_orphaned_sessions(narrow_with_leaders=False)
    assert held["n"] >= 3


# ── A real holder, on Windows only ──────────────────────────────────────────

_REAL_HOLD = pytest.mark.skipif(
    sys.platform != "win32", reason="a sharing violation is a Windows refusal"
)
_FILE_SHARE_NONE = 0x0
_FILE_SHARE_READ = 0x1
#: The refusal that ends the hold. Two full backoffs pass before it, so the hold spans
#: about 0.1 s of a real wait, and seven more attempts are left after it.
_RELEASE_AT = 3


def _create_file_handle(path: Path, share_mode: int) -> Callable[[], None]:
    """Open the existing *path* for reading through ``CreateFileW``; return its close."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    generic_read, open_existing, file_attribute_normal = 0x80000000, 3, 0x80
    handle = kernel32.CreateFileW(
        str(path), generic_read, share_mode, None, open_existing, file_attribute_normal, None
    )
    if handle is None or handle == wintypes.HANDLE(-1).value:  # INVALID_HANDLE_VALUE
        raise ctypes.WinError(ctypes.get_last_error())  # type: ignore[attr-defined]

    def close() -> None:
        if not kernel32.CloseHandle(handle):
            raise ctypes.WinError(ctypes.get_last_error())  # type: ignore[attr-defined]

    return close


class _RealHold(logging.Handler):
    """A real handle on *path*, closed when the product reports refusal *release_at*.

    The retry logs each refusal before it sleeps. Closing the handle from that record
    ties the end of the hold to what the product saw, so no timer races the budget.
    """

    def __init__(self, path: Path, share_mode: int, release_at: int | None) -> None:
        super().__init__(logging.DEBUG)
        self._held_name = path.name
        self._release_at = release_at
        self.refused_on: list[int] = []
        self._close: Callable[[], None] | None = _create_file_handle(path, share_mode)

    def emit(self, record: logging.LogRecord) -> None:
        args = record.args
        if not isinstance(args, tuple) or not args or Path(str(args[0])).name != self._held_name:
            return
        self.refused_on.append(threading.get_ident())
        if len(self.refused_on) == self._release_at:
            self.let_go()

    def let_go(self) -> None:
        close, self._close = self._close, None
        if close is not None:
            close()


@contextlib.contextmanager
def _real_hold(path: Path, share_mode: int, *, release_at: int | None) -> Iterator[_RealHold]:
    hold = _RealHold(path, share_mode, release_at)
    level = aw.logger.level
    aw.logger.setLevel(logging.DEBUG)
    aw.logger.addHandler(hold)
    try:
        yield hold
    finally:
        aw.logger.removeHandler(hold)
        aw.logger.setLevel(level)
        hold.let_go()


def _open_read_write_once(path: Path) -> None:
    os.close(os.open(path, os.O_RDWR))


def _read_once(path: Path) -> None:
    path.read_bytes()


def _swept_home() -> tuple[Path, Path]:
    """The data home with both PID files, and a leftover only the sweep's last pass removes."""
    home = paths.config_dir()
    leftover = home / "sessions" / "leftover"
    leftover.mkdir(parents=True)
    (home / "kiro_session_pids.txt").touch()
    (home / "kiro_session_pids.lock").touch()
    return home, leftover


_HELD_BY_THE_SWEEP = pytest.mark.parametrize(
    ("name", "share_mode", "open_once"),
    [
        ("kiro_session_pids.lock", _FILE_SHARE_READ, _open_read_write_once),
        ("kiro_session_pids.txt", _FILE_SHARE_NONE, _read_once),
    ],
    ids=["lock", "txt"],
)


@_REAL_HOLD
@_HELD_BY_THE_SWEEP
@pytest.mark.asyncio
async def test_the_boot_sweep_waits_out_a_real_windows_hold(
    name: str,
    share_mode: int,
    open_once: Callable[[Path], None],
) -> None:
    """The sweep runs in a worker thread, as the gateway's boot step runs it."""
    home, leftover = _swept_home()
    with _real_hold(home / name, share_mode, release_at=_RELEASE_AT) as hold:
        with pytest.raises(PermissionError):
            open_once(home / name)
        await asyncio.to_thread(session_pid.cleanup_orphaned_sessions, narrow_with_leaders=False)
    assert len(hold.refused_on) == _RELEASE_AT
    assert threading.get_ident() not in hold.refused_on
    assert not leftover.exists()


@_REAL_HOLD
@_HELD_BY_THE_SWEEP
@pytest.mark.asyncio
async def test_one_attempt_against_a_real_windows_hold_ends_the_sweep(
    name: str,
    share_mode: int,
    open_once: Callable[[Path], None],
) -> None:
    """On the loop thread the sweep gets one attempt: the hold alone makes it raise."""
    home, leftover = _swept_home()
    with _real_hold(home / name, share_mode, release_at=None) as hold:
        with pytest.raises(PermissionError):
            open_once(home / name)
        with pytest.raises(PermissionError):
            session_pid.cleanup_orphaned_sessions(narrow_with_leaders=False)
    assert hold.refused_on == [threading.get_ident()]
    assert leftover.exists()


@_REAL_HOLD
def test_the_gateway_lock_waits_out_a_real_windows_hold(tmp_path: Path) -> None:
    path = tmp_path / LOCK_FILENAME
    path.touch()
    with _real_hold(path, _FILE_SHARE_READ, release_at=_RELEASE_AT) as hold:
        with pytest.raises(PermissionError):
            _open_read_write_once(path)
        with pytest.raises(PermissionError):
            os.close(platform_compat.win_open_no_reparse(path, directory=False, links_only=True))
        with GatewayLock(tmp_path):
            assert len(hold.refused_on) == _RELEASE_AT
    assert path.read_text(encoding="utf-8").strip() == str(os.getpid())
