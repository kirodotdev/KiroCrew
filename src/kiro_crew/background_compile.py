"""One bytecode build at a time, in a low-priority child the gateway can always stop.

The gateway makes two caches of compiled code for later starts after it is ready:
:mod:`kiro_crew.opt2_pycache` and :mod:`kiro_crew.boot_image_refresh`. Both run a script
of this package in a child process, and both must hold the same line: the child yields
CPU and disk to the chats, it is killed whole by a timeout, an error or the gateway's
exit, and none starts once an exit began. That line lives here.
"""

from __future__ import annotations

import contextlib
import logging
import os
import subprocess
import sys
import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import BinaryIO

logger = logging.getLogger(__name__)


class BackgroundCompile:
    """The child of one cache. ``running`` and ``stopping`` change only under the lock,
    which also spans the spawn: a child is either refused or published before a stop
    reads it."""

    def __init__(self, what: str) -> None:
        self._what = what
        self._lock = threading.Lock()
        self._kill: Callable[[subprocess.Popen[bytes]], None] = _kill_group
        self.running: subprocess.Popen[bytes] | None = None
        self.stopping = False

    def run(
        self,
        command: list[str],
        *,
        env: Mapping[str, str],
        cwd: str,
        log: Path,
        timeout: float,
        stdin: bytes | None = None,
        own_group: bool = True,
    ) -> int | None:
        """Run *command* to its end and return its exit status.

        ``None`` when it ran out of *timeout* or the gateway is stopping. The child's
        stderr goes to *log*, a file, never a pipe: a pipe would keep this wait open for
        as long as any orphaned worker holds it. Raises ``OSError`` when it cannot start.

        The child leads a process group of its own, killed whole. Without *own_group* it
        stays in this process's: for a caller that is a killable child itself, so that a
        kill of the caller's group ends the build too. Such a child starts no workers.
        """
        with create_exclusive(log) as err, self._lock:
            if self.stopping:
                logger.info("%s not started: the gateway is stopping", self._what)
                return None
            proc = subprocess.Popen(
                [*_idle_io(), *command],
                env=dict(env),
                stdin=subprocess.DEVNULL if stdin is None else subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=err,
                cwd=cwd,
                start_new_session=own_group,
                creationflags=_WINDOWS_FLAGS,
            )
            self.running = proc
            self._kill = _kill_group if own_group else subprocess.Popen.kill
        returncode: int | None = None
        try:
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.communicate(stdin, timeout=timeout)
                returncode = proc.returncode
        finally:
            if proc.returncode != 0:
                self._kill(proc)  # a timeout, or a parent that died before its workers
                proc.wait()
            with self._lock:
                self.running = None
        return returncode

    def stop(self) -> None:
        """Kill a running child, its whole process group when it leads one, and refuse any
        later one in this process (the gateway is exiting or restarting). Safe to repeat;
        never raises. BLOCKING: for as long as a spawn takes, and on Windows until the
        child's tree has ended."""
        with self._lock:
            self.stopping = True
            proc = self.running
        if proc is not None:
            self._kill(proc)


#: Windows has no ``nice``: the priority class is the spawn's to set. No console window.
_WINDOWS_FLAGS = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0) | getattr(
    subprocess, "CREATE_NO_WINDOW", 0
)


def _idle_io() -> list[str]:
    """The prefix that puts a child in the idle I/O class, never ahead of a chat."""
    from kiro_crew import platform_compat  # noqa: PLC0415  package init imports the launcher

    # Never from PATH: it can lead with agent-writable dirs (a venv's bin).
    ionice = (
        platform_compat.trusted_system_bin_quiet("ionice")
        if sys.platform.startswith("linux")
        else None
    )
    return [ionice, "-c", "3"] if ionice else []


def create_exclusive(path: Path) -> BinaryIO:
    """A new file at *path*, never one that is there or that a link names, with the mode
    Python gives a ``.pyc``: another account's write access never comes from the umask."""
    with contextlib.suppress(FileNotFoundError):
        os.unlink(path)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    return os.fdopen(os.open(path, flags, 0o644), "wb")


def _kill_group(proc: subprocess.Popen[bytes]) -> None:
    """End the child and what it started: its own process group (``start_new_session``:
    its id is the pid), also once the child itself is gone and only its workers are left.
    Windows has no groups to kill: there the child's tree ends while the child is alive."""
    from kiro_crew import platform_compat  # noqa: PLC0415  package init imports the launcher

    if not platform_compat.IS_POSIX:
        platform_compat.kill_popen_tree(proc)
        return
    with contextlib.suppress(OSError, ValueError):
        platform_compat.kill_process_group(proc.pid, platform_compat.SIGKILL)


def log_tail(log: Path) -> str:
    """The end of a child's log, for one line of ours."""
    try:
        return log.read_bytes()[-600:].decode("utf-8", errors="replace").strip()
    except OSError:
        return ""
