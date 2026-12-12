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

from kiro_crew import frontend
from kiro_crew.testing.wait import wait_until


def _checkout(tmp_path: Path) -> Path:
    (tmp_path / "src" / "kiro_crew" / "static").mkdir(parents=True)
    (tmp_path / "website").mkdir()
    return tmp_path


def test_an_interrupted_build_reaps_its_tree_and_the_interrupt_goes_on(tmp_path):
    """Every platform: the reap the timeout path runs also runs on KeyboardInterrupt."""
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

    with (
        patch.object(frontend.subprocess, "Popen", lambda *a, **kw: _InterruptedProc()),
        patch.object(frontend.platform_compat, "process_descendants", _descendants),
        patch.object(frontend.platform_compat, "kill_process_tree", _kill),
    ):
        with pytest.raises(KeyboardInterrupt):
            frontend.build_and_stage(proj, npm="/usr/bin/true")

    assert events == ["enumerate", "kill424242", "kill515151"], events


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
