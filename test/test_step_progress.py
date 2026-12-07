"""``step_progress``: a long update step says it is still running, under its one budget.

``kirocrew update``'s npm install and build wait through :func:`wait_reporting`, and
the KAS engine install through the update's one child spawn, whose poll loop calls
the build context's ``progress``.
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

from kiro_crew.platform import wheel_engine
from kiro_crew.platform.wheel_engine_contract import _BuildContext
from kiro_crew.platform_compat import IS_POSIX
from kiro_crew.testing.wait import default_timeout


@pytest.fixture
def step_progress():
    # Imported here, not at the top: prove.py runs these tests on a tree with the
    # change reverted, where the module is absent, and a top-level import would stop
    # that whole run at collection.
    from kiro_crew import step_progress as module

    return module


def test_the_slices_add_up_to_the_budget_and_its_end_still_times_out(step_progress):
    assert step_progress.PROGRESS_SECS == 30
    asked: list[float] = []

    def never_done(timeout):
        asked.append(timeout)
        raise subprocess.TimeoutExpired("npm", timeout)

    heard: list[int] = []
    with pytest.raises(subprocess.TimeoutExpired):
        step_progress.wait_reporting(never_done, 100, heard.append)
    assert asked == [30, 30, 30, 10]
    assert heard == [30, 60, 90]


@pytest.mark.skipif(not IS_POSIX, reason="the update's child spawn is POSIX-only")
def test_the_update_child_spawn_reports_while_its_child_runs(monkeypatch, step_progress):
    """The child blocks on a pipe the second report closes, so it exits only after two."""
    monkeypatch.setattr(step_progress, "PROGRESS_SECS", 0)
    read_end, write_end = os.pipe()
    heard: list[int] = []

    def progress(secs: int) -> None:
        heard.append(secs)
        if len(heard) == 2:
            os.close(write_end)

    try:
        rc, _out, _err = wheel_engine._spawn_build_child(
            [sys.executable, "-c", "import os, sys; os.read(int(sys.argv[1]), 1)", str(read_end)],
            default_timeout(),
            "probe",
            ctx=_BuildContext(trusted_env=False, progress=progress),
            extra_fds=(read_end,),
        )
    finally:
        os.close(read_end)
        if len(heard) < 2:
            os.close(write_end)
    assert rc == 0
    assert len(heard) >= 2 and heard == sorted(heard)
