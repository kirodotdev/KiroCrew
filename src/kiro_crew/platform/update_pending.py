"""The record that a source-checkout update moved the tree but has not installed it.

Written just before the reset and removed only after the build and install succeed.
A later run that finds it at an up-to-date exit finishes instead of reporting the
checkout up to date. The git directory is agent-writable, so presence is one
``lstat`` and the write replaces the name rather than following it. A planted record
cannot pick a commit or skip the tracked-edit and driver checks. It can add a build
and install. With a local commit or an unreadable commit count it also holds back the
rebuild of a stale dashboard, because the finish refuses and keeps the record. A
planted file or link is removed after the first finish that succeeds. A planted folder
cannot be unlinked, so it stays until removed by hand and each finish repeats.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from kiro_crew.atomic_write import atomic_write
from kiro_crew.subprocess_utf8 import UTF8_TEXT

#: The record's name in the checkout's git directory (``git rev-parse --git-path``).
MARKER_NAME = "kirocrew-update-pending"


def git_path(proj: str, name: str, env: dict[str, str]) -> Path | None:
    """The path git gives *name* in *proj*'s own git directory, or ``None``.

    Asked without ``--path-format=absolute``: that form resolves a link at *name*
    itself, so a planted link would hand back its target. The plain answer is
    relative to *proj*, never the process's working directory.
    """
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--git-path", name],
            cwd=proj,
            env=dict(env),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=10,
            **UTF8_TEXT,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    answer = (result.stdout or "").strip()
    if result.returncode != 0 or not answer or "\n" in answer:
        return None
    return Path(os.path.abspath(proj), answer)


def marker_path(proj: str, env: dict[str, str]) -> Path | None:
    return git_path(proj, MARKER_NAME, env)


def present(path: Path | None) -> bool:
    """Whether anything is at *path*: a file, link, FIFO or folder."""
    if path is None:
        return False
    try:
        os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True


def write(path: Path, target: str) -> None:
    """Record the commit the unfinished update was moving to. Raises ``OSError``."""
    atomic_write(path, target + "\n")


def remove(path: Path) -> None:
    """Remove the record; an absent one is fine. Raises ``OSError`` otherwise."""
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


__all__ = ["MARKER_NAME", "git_path", "marker_path", "present", "remove", "write"]
