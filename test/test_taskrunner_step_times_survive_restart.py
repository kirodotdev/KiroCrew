"""A step's created, started and finished times survive a gateway restart.

``status()`` returns each step's ``created_at``, ``started_at`` and ``finished_at``,
and the Projects page's step panel shows them as Created, Duration, Started and
Finished. ``runs.json`` must carry them, or every step of every project reads
as never started once the gateway restarts.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from kiro_crew.taskrunner import Step, StepStatus, TaskRun, TaskRunner


def _runner(tmp_path: Path) -> TaskRunner:
    return TaskRunner(sessions=MagicMock(), work_dir=tmp_path)


def _run_with_steps(count: int) -> TaskRun:
    steps = []
    for i in range(1, count + 1):
        step = Step(index=i, title=f"step {i}", description="do it", status=StepStatus.PASSED)
        step.attempts = 1
        step.created_at = 1_771_800_000.0 + i
        step.started_at = 1_771_800_100.0 + i * 10
        step.finished_at = 1_771_800_105.0 + i * 10
        steps.append(step)
    return TaskRun(
        spec_path="",
        spec_content="",
        task_id="t1",
        name="demo run",
        status="completed",
        source="text",
        work_dir="C:/work/project",
        tasks=steps,
        started_at=1_771_800_000.0,
        finished_at=1_771_809_999.0,
    )


@pytest.mark.parametrize("count", [3, 20, 100])
def test_step_times_survive_a_restart(tmp_path: Path, count: int) -> None:
    runner = _runner(tmp_path)
    run = _run_with_steps(count)
    runner._runs[run.task_id] = run
    before = [
        (d["created_at"], d["started_at"], d["finished_at"])
        for d in runner.status()["runs"][0]["task_details"]
    ]
    runner._persist_runs()

    reloaded = _runner(tmp_path)
    reloaded._load_runs()
    after = [
        (d["created_at"], d["started_at"], d["finished_at"])
        for d in reloaded.status()["runs"][0]["task_details"]
    ]
    assert len(after) == len(before) == count
    lost = sum(1 for b, a in zip(before, after) if b != a)
    assert lost == 0, (
        f"after a restart {lost} of {count} steps lost their created/started/finished "
        f"times (first step before {before[0]}, after {after[0]})"
    )


def test_a_registry_written_before_the_fields_still_loads(tmp_path: Path) -> None:
    """An older ``runs.json`` row with no step times loads with none, as before."""
    runner = _runner(tmp_path)
    run = _run_with_steps(2)
    runner._runs[run.task_id] = run
    runner._persist_runs()
    path = runner._runs_path()
    data = json.loads(path.read_text(encoding="utf-8"))
    for row in data[0]["task_details"]:
        for key in ("created_at", "started_at", "finished_at"):
            row.pop(key, None)
    path.write_text(json.dumps(data), encoding="utf-8")
    reloaded = _runner(tmp_path)
    reloaded._load_runs()
    details = reloaded.status()["runs"][0]["task_details"]
    assert [(d["created_at"], d["started_at"], d["finished_at"]) for d in details] == [
        (None, None, None),
        (None, None, None),
    ]
