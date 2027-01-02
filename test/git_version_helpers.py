"""The version of the ``git`` a test runs, for behaviour only some versions have.

A test gates on it where the subject itself does not exist in an older git: a setting it
does not read, a hook or a flag it does not have. It is no way out of a red test whose
subject every git has.
"""

from __future__ import annotations

import functools
import re
import shutil
import subprocess

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


@functools.lru_cache(maxsize=None)
def git_version() -> tuple[int, int]:
    """``(major, minor)`` of the ``git`` on ``PATH``, ``(0, 0)`` where there is none.

    Read once per process: a ``skipif`` condition asks at collection, in every worker.
    """
    if shutil.which("git") is None:
        return (0, 0)
    out = subprocess.run(
        ["git", "--version"], capture_output=True, check=True, timeout=FALLBACK_TIMEOUT_SECS
    ).stdout.decode()
    found = re.search(r"(\d+)\.(\d+)", out)
    assert found, out
    return int(found.group(1)), int(found.group(2))
