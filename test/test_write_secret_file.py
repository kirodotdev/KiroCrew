"""Tests for _write_secret_file helper."""

from __future__ import annotations

import asyncio
import ctypes
import os
import stat
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator
from unittest.mock import patch

import pytest
from windows_sim import (
    atomic_write_retries_as_on_windows,
    open_sharing_violation,
    unlink_sharing_violation,
)

from kiro_crew import atomic_write, platform_compat
from kiro_crew.dashboard.server import _write_secret_file
from kiro_crew.testing.links import make_dir_link


class TestWriteSecretFile:
    def test_happy_path(self, tmp_path):
        secret_path = tmp_path / ".local_secret"

        _write_secret_file(secret_path, "my-secret")

        assert secret_path.read_text(encoding="utf-8") == "my-secret"
        assert stat.S_IMODE(secret_path.stat().st_mode) == 0o600

    def test_os_open_fails_removes_file(self, tmp_path):
        secret_path = tmp_path / ".local_secret"

        with patch("kiro_crew.dashboard.server.os.open", side_effect=OSError("disk full")):
            with pytest.raises(OSError, match="disk full"):
                _write_secret_file(secret_path, "s")

        assert not secret_path.exists()

    def test_unlink_failure_still_raises_original(self, tmp_path):
        secret_path = tmp_path / ".local_secret"

        with patch("kiro_crew.dashboard.server.os.open", side_effect=OSError("fail")), \
             patch.object(type(secret_path), "unlink", side_effect=OSError("unlink fail")):
            with pytest.raises(OSError, match="fail"):
                _write_secret_file(secret_path, "s")

    @pytest.mark.parametrize("attribute", ["read-only", "hidden", "system"])
    def test_an_existing_file_is_replaced_whatever_its_attribute(self, tmp_path, attribute):
        secret_path = tmp_path / ".local_secret"
        secret_path.write_text("old", encoding="utf-8")
        if attribute == "read-only":
            # The read-only attribute on Windows, mode 0o400 on POSIX.
            os.chmod(secret_path, stat.S_IREAD)
        elif os.name != "nt":
            pytest.skip("hidden and system are Windows file attributes")
        else:
            flag = {"hidden": 0x2, "system": 0x4}[attribute]
            assert ctypes.windll.kernel32.SetFileAttributesW(str(secret_path), flag)

        try:
            _write_secret_file(secret_path, "new")
            _write_secret_file(secret_path, "newer")
        except OSError as exc:
            pytest.fail(f"an existing {attribute} secret file was not replaced: {exc!r}")

        assert secret_path.read_text(encoding="utf-8") == "newer"

    def test_a_link_at_the_name_does_not_pass_the_mode_change_on(self, tmp_path):
        target = tmp_path / "elsewhere"
        target.mkdir(mode=0o755)
        before = stat.S_IMODE(target.stat().st_mode)
        secret_path = tmp_path / ".local_secret"
        make_dir_link(secret_path, target)

        with pytest.raises(OSError):
            _write_secret_file(secret_path, "s")

        assert stat.S_IMODE(target.stat().st_mode) == before


class TestWriteSecretFileHeldByAnotherProgram:
    """A Windows handle that denies write sharing refuses the open of an existing secret."""

    def test_a_brief_hold_delays_the_write(self, tmp_path):
        secret_path = tmp_path / "gateway-1.secret"
        secret_path.write_text("old", encoding="utf-8")
        os.chmod(secret_path, 0o644)

        with (
            patch.object(
                platform_compat, "restrict_to_owner", wraps=platform_compat.restrict_to_owner
            ) as lockdown,
            atomic_write_retries_as_on_windows(),
            open_sharing_violation(match=secret_path.name, times=2) as held,
        ):
            _write_secret_file(secret_path, "new")

        assert held["n"] == 3
        assert secret_path.read_text(encoding="utf-8") == "new"
        lockdown.assert_called_once_with(secret_path)
        if os.name != "nt":
            assert stat.S_IMODE(secret_path.stat().st_mode) == 0o600

    def test_a_hold_that_outlasts_the_retry_raises_and_removes_the_file(self, tmp_path):
        secret_path = tmp_path / "gateway-1.secret"
        secret_path.write_text("old", encoding="utf-8")

        with (
            atomic_write_retries_as_on_windows(),
            open_sharing_violation(match=secret_path.name, times=10_000) as held,
        ):
            with pytest.raises(PermissionError, match="sharing violation"):
                _write_secret_file(secret_path, "new")

        assert held["n"] == atomic_write._REPLACE_MAX_ATTEMPTS
        assert not secret_path.exists()

    def test_a_holder_that_also_denies_delete_still_raises_the_open_error(self, tmp_path):
        secret_path = tmp_path / "gateway-1.secret"
        secret_path.write_text("old", encoding="utf-8")

        with (
            atomic_write_retries_as_on_windows(),
            open_sharing_violation(match=secret_path.name, times=10_000),
            unlink_sharing_violation(match=secret_path.name, times=10_000),
        ):
            with pytest.raises(PermissionError, match="opening"):
                _write_secret_file(secret_path, "new")

        assert secret_path.read_text(encoding="utf-8") == "old"

    @pytest.mark.skipif(os.name == "nt", reason="Windows retries a refused open")
    def test_posix_reports_a_refused_open_at_once(self, tmp_path):
        secret_path = tmp_path / "gateway-1.secret"

        with open_sharing_violation(match=secret_path.name, times=10_000) as held:
            with pytest.raises(PermissionError):
                _write_secret_file(secret_path, "new")

        assert held["n"] == 1

    @pytest.mark.asyncio
    async def test_the_wait_runs_in_the_executor_and_never_on_the_event_loop(self, tmp_path):
        secret_path = tmp_path / "gateway-1.secret"
        secret_path.write_text("old", encoding="utf-8")

        with (
            atomic_write_retries_as_on_windows(),
            open_sharing_violation(match=secret_path.name, times=2) as held,
        ):
            await _write_off_the_loop(secret_path, "new")
        assert held["n"] == 3
        assert secret_path.read_text(encoding="utf-8") == "new"

        with (
            atomic_write_retries_as_on_windows(),
            open_sharing_violation(match=secret_path.name, times=10_000) as held,
        ):
            with pytest.raises(PermissionError):
                _write_secret_file(secret_path, "newer")
        assert held["n"] == 1


async def _write_off_the_loop(secret_path: Path, secret: str) -> None:
    """Write the secret from an executor, as the gateway start does."""
    await asyncio.get_running_loop().run_in_executor(None, _write_secret_file, secret_path, secret)


class _RealHold:
    """A Win32 handle on a file that shares reading only."""

    def __init__(self, path: Path) -> None:
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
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
        generic_read, file_share_read, open_existing, file_attribute_normal = (
            0x80000000,
            0x1,
            3,
            0x80,
        )
        handle = kernel32.CreateFileW(
            str(path),
            generic_read,
            file_share_read,
            None,
            open_existing,
            file_attribute_normal,
            None,
        )
        if handle in (None, wintypes.HANDLE(-1).value):  # NULL or INVALID_HANDLE_VALUE
            raise ctypes.WinError(ctypes.get_last_error())

        self._close = lambda: kernel32.CloseHandle(handle)
        self._held = True

    def release(self) -> None:
        """Close the handle. A second call does nothing."""
        if self._held:
            self._held = False
            self._close()


@contextmanager
def _really_held(path: Path, *, refusals: int | None) -> Iterator[list[PermissionError]]:
    """Hold *path* with a real handle until the writer's open was refused *refusals* times.

    ``None`` holds it for the whole block. The refusals come from Windows; the
    ``os.open`` wrapper only counts them and says when to let go, so the hold ends
    after a number of attempts and not after a time. Yields the refusals seen.
    """
    real_open = os.open
    seen: list[PermissionError] = []
    hold = _RealHold(path)

    def counting_open(name, flags, mode=0o777, *, dir_fd=None):  # type: ignore[no-untyped-def]
        try:
            return real_open(name, flags, mode, dir_fd=dir_fd)
        except PermissionError as exc:
            if os.fspath(name) == str(path):
                seen.append(exc)
                if len(seen) == refusals:
                    hold.release()
            raise

    try:
        # The control: Windows refuses an ordinary write, and the content stays.
        with pytest.raises(PermissionError):
            path.write_text("intruder", encoding="utf-8")
        assert path.read_text(encoding="utf-8") == "old"
        with patch("os.open", counting_open):
            yield seen
    finally:
        hold.release()


@pytest.mark.skipif(sys.platform != "win32", reason="a sharing violation is a Windows refusal")
class TestWriteSecretFileHeldByARealWindowsHandle:
    """The same waits against a real ``CreateFileW`` handle, with the real backoff."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("name", [".local_secret", "run/gateway-1.secret"])
    async def test_the_write_waits_until_the_holder_closes(self, tmp_path, name):
        secret_path = tmp_path / name
        secret_path.parent.mkdir(exist_ok=True)
        secret_path.write_text("old", encoding="utf-8")

        with _really_held(secret_path, refusals=3) as seen:
            await _write_off_the_loop(secret_path, "new")

        assert len(seen) == 3
        assert secret_path.read_text(encoding="utf-8") == "new"

    def test_a_holder_that_stays_raises_after_every_attempt(self, tmp_path):
        secret_path = tmp_path / "gateway-1.secret"
        secret_path.write_text("old", encoding="utf-8")

        with _really_held(secret_path, refusals=None) as seen:
            with pytest.raises(PermissionError):
                _write_secret_file(secret_path, "new")

        assert len(seen) == atomic_write._REPLACE_MAX_ATTEMPTS
        # The holder shares no delete either, so the old file is still there.
        assert secret_path.read_text(encoding="utf-8") == "old"
