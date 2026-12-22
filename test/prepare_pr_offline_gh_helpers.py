"""A ``gh`` for a child process that answers as in a repository with no GitHub remote."""

from __future__ import annotations

import os
from pathlib import Path


def offline_gh_env(root: Path, extra: dict[str, str]) -> dict[str, str]:
    """A child environment whose ``gh`` answers "no git remotes found" (exit 1).

    A real ``gh`` answers by the host's sign-in (exit 4 when signed out), which a
    child local_review.py reads as labels it cannot see.
    """
    stub = Path(root) / "offline-gh"
    stub.mkdir(exist_ok=True)
    posix = stub / "gh"
    posix.write_text("#!/bin/sh\necho 'no git remotes found' >&2\nexit 1\n", encoding="utf-8")
    posix.chmod(0o755)
    windows = "@echo no git remotes found 1>&2\r\n@exit /b 1\r\n"
    (stub / "gh.cmd").write_text(windows, encoding="utf-8")
    path = str(stub) + os.pathsep + os.environ.get("PATH", "")
    return {**os.environ, **extra, "PATH": path}
