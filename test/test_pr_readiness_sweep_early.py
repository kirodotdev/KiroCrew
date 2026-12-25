"""The readiness sweep re-fires a stale pull request as soon as its row is read.

Before, the first pass only collected stale rows and the second pass dispatched
them oldest-first after the whole scan, about five minutes after a row was read.
The second pass and its order stay for what they protect -- the MAX_DISPATCH cap
and the rate-limit reserve -- and now only see what was not re-fired early. A row
is re-fired early only while the REST pool has room for the full MAX_DISPATCH and
fewer than EARLY_DISPATCH rows went early, and never past the active-dispatch skip
set, so under pressure the sweep behaves exactly as before.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest
from pr_readiness_sweep_helpers import SCANNER, WORKFLOW, Runner, _gnu_date, _script

pytestmark = pytest.mark.skipif(
    not WORKFLOW.exists()
    or not SCANNER.exists()
    or os.name == "nt"
    or shutil.which("bash") is None
    or shutil.which("jq") is None
    or not _gnu_date(),
    reason="requires the workflow plus a POSIX bash, jq and GNU date",
)

SHA = "4328fd0f941f09ff10f245fbdb4accf7c246febe"
REFIRE = "PR #2064: PR Readiness pending"
SECOND_PASS = "dispatching oldest-first."


@pytest.fixture(scope="module")
def script() -> str:
    return _script()


@pytest.fixture
def runner(tmp_path: Path, script: str) -> Runner:
    return Runner(tmp_path, script)


def _stale(runner: Runner, **kwargs) -> list[str]:
    return runner.sweep(
        state="pending",
        status_at="2020-01-01T00:00:00Z",
        check_completed_at="2020-01-01T00:30:00Z",
        **kwargs,
    )


def _refire_line(stdout: str) -> int:
    lines = stdout.splitlines()
    hits = [i for i, line in enumerate(lines) if line.startswith(REFIRE) and "re-firing" in line]
    assert len(hits) == 1, stdout
    return hits[0]


def _second_pass_line(stdout: str) -> int:
    lines = stdout.splitlines()
    hits = [i for i, line in enumerate(lines) if SECOND_PASS in line]
    assert len(hits) == 1, stdout
    return hits[0]


def test_a_stale_row_is_re_fired_in_the_first_pass_with_a_healthy_pool(runner: Runner) -> None:
    dispatched = _stale(runner, rate_remaining=15000)
    assert len(dispatched) == 1 and f"sha={SHA}" in dispatched[0]
    out = runner.last_stdout
    assert _refire_line(out) < _second_pass_line(out)


def test_the_second_pass_does_not_re_fire_a_row_already_re_fired(runner: Runner) -> None:
    dispatched = _stale(runner, rate_remaining=15000)
    assert len(dispatched) == 1
    assert "Re-fired 1 recompute(s)" in runner.last_stdout


def test_a_pool_without_room_for_the_whole_cap_keeps_the_oldest_first_pass(
    runner: Runner,
) -> None:
    # Room for 5 recomputes above the 20% reserve against MAX_DISPATCH=10: the
    # sweep must keep today's order, so the re-fire waits for the second pass.
    remaining = 15000 * 20 // 100 + 5 * 25
    dispatched = _stale(runner, rate_remaining=remaining)
    assert len(dispatched) == 1
    out = runner.last_stdout
    assert _refire_line(out) > _second_pass_line(out)


def test_an_unreadable_pool_keeps_the_oldest_first_pass(runner: Runner) -> None:
    dispatched = _stale(runner, rate_remaining=None)
    assert len(dispatched) == 1
    out = runner.last_stdout
    assert _refire_line(out) > _second_pass_line(out)


def test_early_dispatch_zero_turns_it_off(runner: Runner) -> None:
    runner.env["EARLY_DISPATCH"] = "0"
    dispatched = _stale(runner, rate_remaining=15000)
    assert len(dispatched) == 1
    out = runner.last_stdout
    assert _refire_line(out) > _second_pass_line(out)


def test_an_active_dispatch_is_not_re_fired_early_either(runner: Runner) -> None:
    dispatched = _stale(
        runner,
        rate_remaining=15000,
        active_wd_runs=[{"id": 9, "pr": "2064", "sha": SHA, "status": "queued"}],
    )
    assert dispatched == []
