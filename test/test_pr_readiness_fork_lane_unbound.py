"""PR Readiness marks a pending that waits on a fork review lane with no row.

A fork lane is read from the check-run it posts on the head, bound to this pull
request and the current Fast Gate attempt by its external_id. When no such row
is complete, the lane reads "(not started)" and the description leads with
``[fork-lane-unbound]``, which is how the sweep knows to look for that lane's
run (rerun_stranded_fork_lanes.py). Every other pending leaves it out.

Runs the real "Evaluate current revision" script with the ``gh`` stub of
test_pr_readiness_evaluate.py.
"""

import json
from pathlib import Path

import pytest
from test_pr_readiness_evaluate import pytestmark  # noqa: F401 - same POSIX bash + jq skip
from test_pr_readiness_evaluate import RUN_ID, Runner, _lane_files

TOKEN = "[fork-lane-unbound]"
FORK_PREFIXES = (
    "internal-content-scan-pr-",
    "opus-pr-",
    "gpt-pr-",
    "design-pr-",
    "ux-pr-",
    "first-principles-pr-",
    "scope-pr-",
)


@pytest.fixture()
def runner(tmp_path: Path) -> Runner:
    return Runner(tmp_path)


def _rows(runner: Runner, prefixes, status: str = "completed") -> None:
    rows = [
        {
            "id": 90000 + n,
            "status": status,
            "conclusion": "success" if status == "completed" else None,
            "external_id": f"{prefix}{runner.env['PR']}-{RUN_ID}-1",
        }
        for n, prefix in enumerate(prefixes)
    ]
    (runner.fixtures / "check_runs.json").write_text(json.dumps({"check_runs": rows}))


def test_a_fork_lane_with_no_row_for_this_attempt_is_marked(runner: Runner):
    _rows(runner, [p for p in FORK_PREFIXES if p != "scope-pr-"])
    proc, outputs = runner.evaluate(fork=True)
    assert proc.returncode == 0, proc.stderr
    assert outputs["status_state"] == "pending"
    assert outputs["description"].startswith(TOKEN + " ")
    summary = (runner.temp / "pr-readiness-summary.md").read_text()
    assert "Security Scope Review (not started)" in summary


def test_a_row_still_in_progress_is_marked_too(runner: Runner):
    _rows(runner, [p for p in FORK_PREFIXES if p != "scope-pr-"])
    rows = json.loads((runner.fixtures / "check_runs.json").read_text())["check_runs"]
    rows.append(
        {
            "id": 99999,
            "status": "in_progress",
            "conclusion": None,
            "external_id": f"scope-pr-{runner.env['PR']}-{RUN_ID}-1",
        }
    )
    (runner.fixtures / "check_runs.json").write_text(json.dumps({"check_runs": rows}))
    proc, outputs = runner.evaluate(fork=True)
    assert proc.returncode == 0, proc.stderr
    assert outputs["description"].startswith(TOKEN + " ")


def test_every_fork_lane_unbound_still_fits_the_status_limit(runner: Runner):
    proc, outputs = runner.evaluate(fork=True)
    assert proc.returncode == 0, proc.stderr
    assert outputs["status_state"] == "pending"
    assert outputs["description"].startswith(TOKEN + " ")
    assert "readiness check(s) still pending; waiting on" in outputs["description"]
    assert len(outputs["description"]) <= 140


def test_a_fork_with_every_lane_row_is_not_marked(runner: Runner):
    _rows(runner, FORK_PREFIXES)
    proc, outputs = runner.evaluate(fork=True)
    assert proc.returncode == 0, proc.stderr
    assert TOKEN not in outputs["description"]


def test_a_same_repo_lane_that_has_not_started_is_not_marked(runner: Runner):
    runner.env["LANE_FILES"] = " ".join(
        f for f in _lane_files() if f not in ("ci.yml", "first-principles-review.yml")
    )
    proc, outputs = runner.evaluate()
    assert proc.returncode == 0, proc.stderr
    assert outputs["status_state"] == "pending"
    assert TOKEN not in outputs["description"]
