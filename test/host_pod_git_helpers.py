"""The one ``git`` the host-pod tests run: no user config, maintenance off, a timeout.

Six host-pod test files each built the same env by hand (no ``GIT_*`` from the outer
environment, a test identity, no global or system config), which dropped the suite's git
maintenance floor and ran ``git`` with no timeout. They share this helper instead:
``git_maintenance_off_entries`` is applied to the finished env, and every child gets
``FALLBACK_TIMEOUT_SECS``.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from git_maintenance_helpers import git_maintenance_off_entries

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


def git_env(*, lazy: bool = True) -> dict[str, str]:
    """The env of a test's ``git``; with ``lazy=False`` a missing object is never fetched."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        GIT_AUTHOR_NAME="t",
        GIT_AUTHOR_EMAIL="t@example.test",
        GIT_COMMITTER_NAME="t",
        GIT_COMMITTER_EMAIL="t@example.test",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
    )
    if not lazy:
        env["GIT_NO_LAZY_FETCH"] = "1"
    env.update(git_maintenance_off_entries(env))
    return env


def git(cwd: Path, *args: str, lazy: bool = True) -> str:
    """Run ``git *args`` in *cwd*; its stripped stdout. Fails the test on a nonzero exit."""
    done = subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=git_env(lazy=lazy),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


__all__ = ["git", "git_env"]
