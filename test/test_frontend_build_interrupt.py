"""An interrupted ``npm run build`` is reaped, not left running.

The build runs in its own session, so a terminal's Ctrl-C (SIGINT to the foreground
process group) never reaches it. ``KeyboardInterrupt`` then leaves the wait in
``_npm_build_and_stage_locked``, and the whole build tree must be killed before it goes
on up: a survivor keeps writing ``website/dist`` after the staging lock is released.
"""

from __future__ import annotations

import os
import signal
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from kiro_crew import frontend, platform_compat
from kiro_crew.testing.wait import wait_until


class _PosixPlatform:
    """``platform_compat`` as ``frontend`` reads it, with ``IS_WINDOWS`` fixed to False.

    As in ``test_frontend_timeout_reap.py``: only ``frontend``'s own reads see the
    fixed value; every other name is the real module's, so the staging lock and the
    rest run as they do on this host.
    """

    IS_WINDOWS = False

    def __getattr__(self, name):
        return getattr(platform_compat, name)


def _checkout(tmp_path: Path) -> Path:
    (tmp_path / "src" / "kiro_crew" / "static").mkdir(parents=True)
    (tmp_path / "website").mkdir()
    return tmp_path


def test_an_interrupted_build_reaps_its_tree_and_the_interrupt_goes_on(tmp_path):
    """The reap the timeout path runs also runs on KeyboardInterrupt, here on POSIX's path.

    ``test_frontend_timeout_reap.py`` covers how that one reap ends a tree on Windows.
    """
    proj = _checkout(tmp_path)
    events: list[str] = []

    class _InterruptedProc:
        pid = 424242
        returncode = None

        def wait(self, timeout=None):
            if "kill424242" not in events:
                raise KeyboardInterrupt
            return -9

    def _descendants(pid):
        events.append("enumerate")
        return [515151]

    def _kill(pid, sig):
        events.append(f"kill{pid}")
        return True

    posix = _PosixPlatform()
    posix.process_descendants = _descendants
    posix.kill_process_tree = _kill
    with (
        patch.object(frontend.subprocess, "Popen", lambda *a, **kw: _InterruptedProc()),
        patch.object(frontend, "platform_compat", posix),
    ):
        with pytest.raises(KeyboardInterrupt):
            frontend.build_and_stage(proj, npm="/usr/bin/true")

    assert events == ["enumerate", "kill424242", "kill515151"], events


def test_an_interrupt_after_the_build_was_reaped_kills_nothing(tmp_path):
    """A reaped child's number is free: the reap must not list or signal it.

    ``_PosixPlatform`` takes POSIX's path on every host, so this holds on Windows too.
    """
    proj = _checkout(tmp_path)
    events: list[str] = []

    class _ReapedProc:
        pid = 424242
        returncode = None

        def wait(self, timeout=None):
            self.returncode = 0
            raise KeyboardInterrupt

    def _descendants(pid):
        events.append("enumerate")
        return []

    def _kill(pid, sig):
        events.append(f"kill{pid}")
        return True

    posix = _PosixPlatform()
    posix.process_descendants = _descendants
    posix.kill_process_tree = _kill
    with (
        patch.object(frontend.subprocess, "Popen", lambda *a, **kw: _ReapedProc()),
        patch.object(frontend, "platform_compat", posix),
    ):
        with pytest.raises(KeyboardInterrupt):
            frontend.build_and_stage(proj, npm="/usr/bin/true")

    assert events == [], events


def test_on_windows_a_reaped_build_is_still_drained():
    """Windows keeps the number while the Popen holds the handle, so the drain runs."""
    drained: list[tuple[int, str, bool]] = []

    class _ReapedProc:
        pid = 424242
        returncode = 0

        def wait(self, timeout=None):
            return 0

    windows = _PosixPlatform()
    windows.IS_WINDOWS = True
    windows.get_process_start_id = lambda pid: "start-id"

    def _end(pid, start_id, *, by_number):
        drained.append((pid, start_id, by_number))

    with (
        patch.object(frontend, "platform_compat", windows),
        patch.object(frontend, "_list_build_descendants", lambda pid: []),
        patch.object(frontend, "_end_build_tree", _end),
    ):
        frontend._reap_build_tree(_ReapedProc(), lambda message: None, "interrupted")

    assert drained == [(424242, "start-id", True)], drained


def _running(pid: int) -> bool:
    """Whether *pid* still runs: gone, or a zombie awaiting its parent's reap, is not."""
    try:
        state = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rsplit(")", 1)[1].split()[0]
    except (OSError, IndexError):
        return False
    return state != "Z"


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc for process state")
def test_a_real_interrupted_build_leaves_no_process_running(tmp_path):
    """A real build tree (the fake npm and the child it starts) is gone after the interrupt."""
    proj = _checkout(tmp_path)
    pids_file = tmp_path / "build.pids"
    fake_npm = tmp_path / "npm"
    fake_npm.write_text(
        f"#!{sys.executable}\n"
        "import os, subprocess, sys\n"
        "if sys.argv[1:] == ['run', 'build']:\n"
        "    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'])\n"
        f"    tmp = {str(pids_file)!r} + '.tmp'\n"
        "    with open(tmp, 'w') as f:\n"
        "        f.write(f'{os.getpid()} {child.pid}\\n')\n"
        f"    os.replace(tmp, {str(pids_file)!r})\n"
        "    child.wait()\n",
        encoding="utf-8",
    )
    fake_npm.chmod(0o755)
    started: list[int] = []

    def _pids() -> list[int] | None:
        try:
            pids = [int(p) for p in pids_file.read_text(encoding="utf-8").split()]
        except FileNotFoundError:
            return None
        return pids if len(pids) == 2 else None

    def _interrupt_once_started(wait, timeout, progress=None):
        started.extend(wait_until(_pids, describe=lambda: "the fake build never started"))
        raise KeyboardInterrupt

    try:
        with patch.object(frontend.step_progress, "wait_reporting", _interrupt_once_started):
            with pytest.raises(KeyboardInterrupt):
                frontend.build_and_stage(proj, npm=str(fake_npm))
        assert len(started) == 2, started
        wait_until(
            lambda: not any(_running(pid) for pid in started),
            describe=lambda: f"still running: {[p for p in started if _running(p)]}",
        )
    finally:
        for pid in started:
            if _running(pid):
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
        # The fake npm is this process's child: collect it if the reap did not.
        for pid in started[:1]:
            try:
                os.waitpid(pid, os.WNOHANG)
            except ChildProcessError:
                pass
