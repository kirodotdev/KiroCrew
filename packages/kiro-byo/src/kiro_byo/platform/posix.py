"""POSIX implementation of the Kiro BYO platform contract (macOS and Linux).

POSIX specifics kept here: ``start_new_session``/process groups, SIGINT/
SIGTERM/SIGKILL delivery, ``os.replace``, ``fcntl`` advisory locks, and the
XDG configuration fallback used on macOS and Linux.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from . import common
from .contracts import CONTRACT_VERSION, SignalKind, SpawnOptions

_SIGNAL_NAMES = {
    SignalKind.INTERRUPT: "SIGINT",
    SignalKind.TERMINATE: "SIGTERM",
    SignalKind.KILL: "SIGKILL",
}


class PosixPlatformAdapter:
    """Stateless adapter for macOS 13+ and POSIX/Linux."""

    contract_version = CONTRACT_VERSION

    @property
    def name(self) -> str:
        if sys.platform == "darwin":
            return "macos"
        if sys.platform.startswith("linux"):
            return "linux"
        return "posix"

    @property
    def is_windows(self) -> bool:
        return False

    def python_module_command(self, module: str, *args: str) -> list[str]:
        return common.python_module_command(module, *args)

    def spawn_options(
        self, *, new_process_group: bool = False, no_window: bool = False
    ) -> SpawnOptions:
        # ``no_window`` is a Windows-only concern; POSIX has no console window.
        return SpawnOptions(start_new_session=new_process_group)

    def terminate_process(
        self, process: subprocess.Popen[Any], *, group: bool = False
    ) -> None:
        self._send(process, signal.SIGTERM, group=group, force=False)

    def kill_process(
        self, process: subprocess.Popen[Any], *, group: bool = False
    ) -> None:
        self._send(process, signal.SIGKILL, group=group, force=True)

    def atomic_replace(self, source: Path, target: Path, *, attempts: int = 5) -> None:
        common.validate_replace_attempts(attempts)
        os.replace(source, target)

    @contextmanager
    def file_lock(
        self,
        path: Path,
        *,
        timeout: float | None = common.DEFAULT_LOCK_TIMEOUT,
        message: str | None = None,
    ) -> Iterator[None]:
        import fcntl

        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a+b") as handle:
            if timeout is None:
                # flock(LOCK_EX) blocks until acquired; it is a true blocking
                # wait on POSIX (unlike msvcrt.LK_LOCK on Windows).
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            else:
                common.retry_while_busy(
                    lambda: fcntl.flock(
                        handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB
                    ),
                    timeout=timeout,
                    message=message or f"timed out acquiring file lock: {path.name}",
                )
            try:
                yield
            finally:
                # A failed unlock propagates, as the original call sites did;
                # closing the handle still releases the lock.
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def fsync_directory(self, path: Path) -> None:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def user_config_dir(self, app_name: str) -> Path:
        xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
        if xdg and Path(xdg).is_absolute():
            return Path(xdg) / app_name
        return Path.home() / ".config" / app_name

    def temp_dir(self) -> Path:
        return common.temp_dir()

    def is_executable(self, path: Path) -> bool:
        return common.executable_file(path)

    def paths_equal(self, left: Path, right: Path) -> bool:
        return common.paths_equal(left, right)

    def signal_name(self, kind: SignalKind) -> str:
        return _SIGNAL_NAMES[kind]

    @staticmethod
    def _send(
        process: subprocess.Popen[Any],
        signum: int,
        *,
        group: bool,
        force: bool,
    ) -> None:
        if process.poll() is not None:
            return
        if group:
            try:
                os.killpg(process.pid, signum)
                return
            except ProcessLookupError:
                # The child was not a session/group leader; fall back below.
                pass
        try:
            if force:
                process.kill()
            else:
                process.terminate()
        except ProcessLookupError:
            pass
