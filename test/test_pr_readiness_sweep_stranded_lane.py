"""The sweep's route to the stranded fork lane re-runner (pr-readiness-sweep.yml).

A pending verdict that PR Readiness stamped ``[fork-lane-unbound]`` and that has
no later check evidence is handed to rerun_stranded_fork_lanes.py while the
verdict is younger than the sweep's window. The script's reads fail on the
harness's ``gh`` stub, so its "could not read the pull request" line is what
shows the sweep reached it; its decisions are unit-tested in
test_rerun_stranded_fork_lanes.py.

Uses the same harness as test_pr_readiness_sweep.py: the real run block, the
real scanner, and a ``gh`` stub.
"""

from __future__ import annotations

import os
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from pr_readiness_sweep_helpers import SCANNER, WORKFLOW, Runner, _gnu_date, _script

pytestmark = pytest.mark.skipif(
    not WORKFLOW.exists()
    or not SCANNER.exists()
    or os.name == "nt"
    or shutil.which("bash") is None
    or not _gnu_date(),
    reason="requires the workflow plus a POSIX bash and GNU date",
)

REACHED = "PR #2064: could not read the pull request; the next sweep retries."
LANE_PENDING = (
    "[fork-lane-unbound] 1 readiness check(s) still pending;"
    " waiting on Security Scope Review (not started)"
)


def _ago(minutes: float) -> str:
    # The sweep compares these stamps with its own live `date -u +%s`.
    now = datetime.now(timezone.utc)  # flake-ok: the sweep under test reads the real clock
    return (now - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture(scope="module")
def script() -> str:
    return _script()


@pytest.fixture
def runner(tmp_path: Path, script: str) -> Runner:
    return Runner(tmp_path, script)


def test_a_lane_pending_inside_the_window_reaches_the_rerunner(runner: Runner) -> None:
    dispatched = runner.sweep(
        state="pending",
        status_at=_ago(60),
        check_completed_at=_ago(70),
        description=LANE_PENDING,
    )
    assert dispatched == []
    assert REACHED in runner.last_stdout
    assert "not re-firing" in runner.last_stdout


@pytest.mark.parametrize(
    "status_minutes_ago, description",
    [
        (9 * 60, LANE_PENDING),
        (60, "1 readiness check(s) still pending; waiting on CI (not started)"),
    ],
    ids=["older-than-the-window", "no-token"],
)
def test_other_pendings_do_not_reach_the_rerunner(
    runner: Runner, status_minutes_ago: int, description: str
) -> None:
    runner.sweep(
        state="pending",
        status_at=_ago(status_minutes_ago),
        check_completed_at=_ago(status_minutes_ago + 10),
        description=description,
    )
    assert REACHED not in runner.last_stdout


def test_a_read_failure_pending_naming_a_lane_is_still_recomputed(runner: Runner) -> None:
    dispatched = runner.sweep(
        state="pending",
        status_at=_ago(60),
        check_completed_at=_ago(70),
        description="[read-failed] " + LANE_PENDING,
    )
    assert REACHED in runner.last_stdout
    assert len(dispatched) == 1
    assert "after a read failure" in runner.last_stdout


def test_a_withheld_verdict_pending_naming_a_lane_reaches_both_recoveries(
    runner: Runner,
) -> None:
    dispatched = runner.sweep(
        state="pending",
        status_at=_ago(60),
        check_completed_at=_ago(70),
        description="[verdict-unpublished] " + LANE_PENDING,
    )
    assert REACHED in runner.last_stdout
    assert "withheld advisory verdict" in runner.last_stdout
    assert dispatched == []
