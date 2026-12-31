"""A plan step's approval flag sent as text is read as the boolean it names.

A model can send ``"requires_approval": "false"``, and every non-empty text is
truthy, so the step waited for an approval nobody asked for. A flag that names no
boolean still asks for the approval.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from kiro_crew.task_models import Project, Task
from kiro_crew.task_planner import parse_tasks, update_plan_tasks
from kiro_crew.taskrunner import TaskRunner

_READINGS = [
    (False, False),
    (True, True),
    ("false", False),
    (" False ", False),
    ("true", True),
    ("maybe", True),
    ("no", True),
    (1, True),
    (0, False),
    ("", False),
    (None, False),
]


def _run() -> Project:
    run = Project(spec_path="", spec_content="s")
    run.task_id = "t1"
    run.status = "planned"
    run.tasks = [Task(index=1, title="Rename", description="d", force_approval=True)]
    return run


@pytest.mark.parametrize("field", ["requires_approval", "force_approval"])
@pytest.mark.parametrize(("value", "waits"), _READINGS)
def test_a_plan_reply_and_a_plan_edit_read_the_flag(field: str, value: object, waits: bool) -> None:
    item = {"title": "Rename", field: value}

    assert getattr(parse_tasks(json.dumps([item]))[0], field) is waits
    assert getattr(update_plan_tasks(_run(), [item]).tasks[0], field) is waits


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["requires_approval", "force_approval"])
@pytest.mark.parametrize(("value", "waits"), _READINGS)
async def test_a_pending_task_edit_reads_the_flag(
    field: str, value: object, waits: bool, tmp_path: Path
) -> None:
    runner = TaskRunner(sessions=MagicMock(), auto_test=False, work_dir=tmp_path)
    runner._runs["t1"] = _run()

    assert (await runner.update_task("t1", 1, {field: value}))[field] is waits
