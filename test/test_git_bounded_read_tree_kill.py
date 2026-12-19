"""A bounded git read that is cut short ends the whole git process tree.

On Windows the process the Git panel and a code channel's capped diff start is
Git for Windows' ``cmd\\git.exe`` launcher, and the real ``git.exe`` behind it
holds the output pipe. Killing only the launcher leaves git running and the
reader blocked on that pipe. These tests drive both runners on any host with a
fake launcher whose pipe closes only when its tree is killed, and a recording
tree kill: no child is spawned.
"""

from __future__ import annotations

import subprocess
import threading
from collections.abc import Callable
from typing import Any

import pytest

from kiro_crew import platform_compat
from kiro_crew.dashboard.handlers import files
from kiro_crew.slack.code_channels.workspace import git_ops
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_CAP = 4


class _HeldPipe:
    """The launcher's stdout, which the real git keeps open until the tree is killed."""

    def __init__(self, output: bytes, *, held: bool) -> None:
        self._output = output
        self.closed = threading.Event()
        if not held:
            self.closed.set()

    def read(self, _size: int) -> bytes:
        if self._output:
            chunk, self._output = self._output, b""
            return chunk
        self.closed.wait(FALLBACK_TIMEOUT_SECS)
        return b""


class _Launcher:
    """A ``Popen`` for the launcher: ``kill()`` ends it, never the git behind it."""

    def __init__(self, output: bytes, *, held: bool) -> None:
        self.pid = UNALLOCATABLE_PID
        self.returncode: int | None = None
        self.stdin = None
        self.stdout = _HeldPipe(output, held=held)
        self.stderr = None
        self.events: list[str] = []

    def kill(self) -> None:
        self.events.append("kill")
        self.returncode = 1

    def wait(self, timeout: float | None = None) -> int:
        if self.returncode is None:
            raise subprocess.TimeoutExpired("git", timeout or 0)
        return self.returncode


def _kill_tree(proc: _Launcher) -> None:
    proc.events.append("kill_tree")
    proc.returncode = 1
    proc.stdout.closed.set()


def _passthrough(argv: list[str], mode: str, env: dict | None = None) -> tuple[Any, ...]:
    return list(argv), dict(env or {}), None


def _git_panel(
    monkeypatch: pytest.MonkeyPatch, proc: _Launcher, timeout: float
) -> tuple[int, bool]:
    monkeypatch.setattr(files, "sandboxed_spawn_argv", _passthrough)
    monkeypatch.setattr(files, "popen_limited", lambda *_a, **_k: proc)
    rc, _text, truncated = files._run_git_bounded(
        ["git", "status"], cwd=".", env={}, timeout=timeout, cap=_CAP
    )
    return rc, truncated


def _code_channel(
    monkeypatch: pytest.MonkeyPatch, proc: _Launcher, timeout: float
) -> tuple[int, bool]:
    monkeypatch.setattr(git_ops, "config_hook_disable_args_sandboxed", lambda *_a, **_k: [])
    monkeypatch.setattr(git_ops, "sandboxed_spawn_argv", _passthrough)
    monkeypatch.setattr(git_ops, "popen_limited", lambda *_a, **_k: proc)
    rc, _out, truncated = git_ops.run_git_capped(["diff"], ".", cap=_CAP, timeout=timeout)
    return rc, truncated


@pytest.mark.parametrize("run", [_git_panel, _code_channel], ids=["git-panel", "code-channel"])
@pytest.mark.parametrize(
    ("output", "held", "timeout", "expected"),
    [
        # git writes nothing and the call's time is up.
        (b"", True, 0, (1, True)),
        # git writes more than the cap.
        (b"x" * (_CAP + 1), True, FALLBACK_TIMEOUT_SECS, (1, True)),
        # git closed its output, but the launcher has not exited.
        (b"", False, FALLBACK_TIMEOUT_SECS, (-9, False)),
    ],
    ids=["timed-out", "overflowed", "exit-wait-expired"],
)
def test_a_cut_short_read_kills_the_launcher_with_the_git_behind_it(
    run: Callable[[pytest.MonkeyPatch, _Launcher, float], tuple[int, bool]],
    output: bytes,
    held: bool,
    timeout: float,
    expected: tuple[int, bool],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(platform_compat, "kill_popen_tree", _kill_tree)
    proc = _Launcher(output, held=held)
    try:
        assert run(monkeypatch, proc, timeout) == expected
        assert proc.events == ["kill_tree"]
    finally:
        proc.stdout.closed.set()
