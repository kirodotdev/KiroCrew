"""``pause`` by run name reaches the running run when older runs share the name.

A run's name defaults to its spec's stem, so starting one spec again gives two runs with
one name. ``pause`` took the first (oldest) match, so a finished earlier run swallowed the
pause and the running one went on.
"""

from __future__ import annotations

from pathlib import Path

from taskrunner_helpers import _make_mock_sessions

from kiro_crew.taskrunner import TaskRun, TaskRunner


def test_pause_by_name_pauses_the_running_run_not_an_older_namesake(tmp_path: Path) -> None:
    runner = TaskRunner(sessions=_make_mock_sessions(), auto_test=False, work_dir=tmp_path)
    old = TaskRun(task_id="spec_1", spec_path="/spec.md", spec_content="s", name="spec")
    old.status = "completed"
    new = TaskRun(task_id="spec_2", spec_path="/spec.md", spec_content="s", name="spec")
    new.status = "running"
    runner._runs.update({old.task_id: old, new.task_id: new})

    runner.pause("spec")

    assert (old.status, new.status) == ("completed", "pausing")
