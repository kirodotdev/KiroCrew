"""The lifeline's teardown waits for its sleepers, and fails when one outlives it."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
import spawn_lifeline
from spawn_lifeline import lifeline, sleeper

from kiro_crew import platform_compat
from kiro_crew.testing.wait import wait_until

pytestmark = [
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX fd passing"),
    # Each case starts an interpreter tree; one group keeps their cold starts apart.
    pytest.mark.xdist_group(name="spawn_lifeline_real_tree"),
]


def _start(fd: int, tmp_path: Path, code: str) -> int:
    """Start *code* as a grandchild holding *fd*; its root exits at once. Its pid."""
    root = (
        "import subprocess, sys; "
        f"p = subprocess.Popen([sys.executable, '-c', {code!r}], pass_fds=({fd},)); "
        f"open({str(tmp_path / 'pid')!r}, 'w').write(str(p.pid))"
    )
    subprocess.run([sys.executable, "-c", root], pass_fds=(fd,), check=True)
    return int((tmp_path / "pid").read_text())


def _gone(pid: int) -> bool:
    return not platform_compat.pid_exists(pid) or platform_compat.pid_is_zombie(pid) is True


def test_a_sleeper_has_let_go_when_the_lifeline_ends(tmp_path: Path) -> None:
    with lifeline() as fd:
        root = (
            "import subprocess, sys; "
            f"p = {sleeper(fd)}; "
            f"open({str(tmp_path / 'pid')!r}, 'w').write(str(p.pid))"
        )
        subprocess.run([sys.executable, "-c", root], pass_fds=(fd,), check=True)
        pid = int((tmp_path / "pid").read_text())
        assert platform_compat.pid_exists(pid)
    # Its end of the pair is released: it is exiting, and nothing signals it.
    wait_until(lambda: _gone(pid), describe=lambda: f"sleeper {pid} still running")


def test_a_sleeper_that_keeps_its_end_fails_the_teardown(tmp_path: Path, monkeypatch) -> None:
    """One that ignores EOF fails the test instead of being signalled by number."""
    monkeypatch.setattr(
        spawn_lifeline, "EXIT_WAIT_SECS", 0.2
    )  # flake-ok: the bound this test exceeds on purpose
    with pytest.raises(AssertionError, match="outlived its test"):
        with lifeline() as fd:
            pid = _start(fd, tmp_path, "import time; time.sleep(3)")  # ends by itself
    wait_until(lambda: _gone(pid), describe=lambda: f"sleeper {pid} still running")
