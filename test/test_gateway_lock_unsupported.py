"""A home whose file system cannot take a lock is refused as such, not as held.

A Windows ``\\\\wsl.localhost`` share answers ``msvcrt.locking`` with ``EINVAL``;
some network mounts answer ``flock`` with ``ENOLCK``. ``GatewayLock.acquire``
must refuse to start there with a :class:`LockFileError` that names the file
system, never with "another gateway already owns", and never start unlocked.
A lock another holder has keeps main's refusal text.
"""

from __future__ import annotations

import errno
import os
import sys
from types import SimpleNamespace

import pytest

from kiro_crew import platform_compat
from kiro_crew.gateway_lock import GatewayLock, GatewayLockError, LockFileError

_UNSUPPORTED = [errno.EINVAL, errno.ENOLCK]


def _assert_unlockable(excinfo, home, code) -> None:
    exc = excinfo.value
    assert isinstance(exc, LockFileError)
    assert exc.holder_pid is None
    assert not exc.live_holder
    text = str(exc)
    assert "another gateway" not in text
    assert "cannot take a file lock" in text
    assert errno.errorcode[code] in text
    assert str(home) in text


def _assert_held(excinfo) -> None:
    assert not isinstance(excinfo.value, LockFileError)
    assert "cannot take a file lock" not in str(excinfo.value)


@pytest.mark.skipif(not platform_compat.IS_POSIX, reason="the POSIX flock arm")
class TestPosixFlock:
    @pytest.mark.parametrize("code", _UNSUPPORTED)
    def test_a_flock_the_file_system_refuses_is_not_another_gateway(
        self, tmp_path, monkeypatch, code
    ):
        def flock(fd, op):
            raise OSError(code, os.strerror(code))

        monkeypatch.setattr(platform_compat.fcntl, "flock", flock)
        lock = GatewayLock(tmp_path)
        with pytest.raises(GatewayLockError) as excinfo:
            lock.acquire()
        _assert_unlockable(excinfo, tmp_path, code)
        assert lock._fd is None and lock._home_fd is None

    def test_a_held_flock_keeps_the_held_refusal(self, tmp_path, monkeypatch):
        def flock(fd, op):
            raise BlockingIOError(errno.EWOULDBLOCK, os.strerror(errno.EWOULDBLOCK))

        monkeypatch.setattr(platform_compat.fcntl, "flock", flock)
        with pytest.raises(GatewayLockError) as excinfo:
            GatewayLock(tmp_path).acquire()
        _assert_held(excinfo)

    def test_a_real_second_gateway_is_still_refused_as_held(self, tmp_path):
        first = GatewayLock(tmp_path).acquire()
        try:
            with pytest.raises(GatewayLockError) as excinfo:
                GatewayLock(tmp_path).acquire()
            _assert_held(excinfo)
            assert excinfo.value.holder_pid == os.getpid()
        finally:
            first.release()


_HELD_ON_WINDOWS = [errno.EACCES, getattr(errno, "EDEADLOCK", errno.EDEADLK)]


def _fake_msvcrt(code):
    def locking(fd, mode, nbytes):
        if code is not None and mode == fake.LK_NBLCK:
            raise OSError(code, os.strerror(code))

    fake = SimpleNamespace(LK_NBLCK=2, LK_UNLCK=0, locking=locking)
    return fake


class TestWindowsLockCallClassification:
    """The lock call's Windows arm tells held from unsupported, on any host.

    Only ``IS_POSIX`` is switched, the one flag the lock helper reads, and a
    stand-in ``msvcrt`` answers the byte lock.
    """

    @pytest.fixture
    def fd(self, tmp_path, monkeypatch):
        monkeypatch.setattr(platform_compat, "IS_POSIX", False)
        fd = os.open(tmp_path / "lock", os.O_RDWR | os.O_CREAT, 0o600)
        yield fd
        os.close(fd)

    @pytest.mark.parametrize("code", _UNSUPPORTED)
    def test_a_share_that_cannot_lock_raises(self, fd, monkeypatch, code):
        monkeypatch.setattr(platform_compat, "msvcrt", _fake_msvcrt(code), raising=False)
        with pytest.raises(OSError) as excinfo:
            platform_compat.try_acquire_lock_or_raise(fd, exclusive=True)
        assert excinfo.value.errno == code
        assert platform_compat.try_acquire_lock(fd, exclusive=True) is False

    @pytest.mark.parametrize("code", _HELD_ON_WINDOWS)
    def test_a_held_byte_reads_as_not_taken(self, fd, monkeypatch, code):
        monkeypatch.setattr(platform_compat, "msvcrt", _fake_msvcrt(code), raising=False)
        assert platform_compat.try_acquire_lock_or_raise(fd, exclusive=True) is False


@pytest.mark.skipif(sys.platform != "win32", reason="the gateway start's own Windows file handling")
class TestWindowsGatewayStart:
    @pytest.mark.parametrize("code", _UNSUPPORTED)
    def test_a_share_that_cannot_lock_is_not_another_gateway(self, tmp_path, monkeypatch, code):
        monkeypatch.setattr(platform_compat.msvcrt, "locking", _fake_msvcrt(code).locking)
        lock = GatewayLock(tmp_path)
        with pytest.raises(GatewayLockError) as excinfo:
            lock.acquire()
        _assert_unlockable(excinfo, tmp_path, code)
        assert lock._fd is None
