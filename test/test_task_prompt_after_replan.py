"""A revised step's prompt must not list the steps a replan replaced as work to do.

After ``_try_replan`` (taskrunner_parts/run_steps.py) the run keeps the failed
step (FAILED, superseded) and the original's unstarted steps (SKIPPED, superseded),
and appends the revised plan. ``build_task_prompt`` lists every task in
"## Full Execution Plan (follow strictly)", so the replaced steps come back as
``[todo]`` work, the failed one in the current step's own group.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kiro_crew.task_executor import build_task_prompt
from kiro_crew.task_models import Project, Task, TaskStatus


def _replanned_run() -> tuple[Project, Task]:
    run = Project(spec_path="/spec.md", spec_content="Build the CSV importer")
    run.branch_name = ""  # no git: the prompt reads nothing from disk
    done = Task(index=1, title="Create the parser module", description="parser.py")
    done.status = TaskStatus.PASSED
    failed = Task(
        index=2,
        title="Wire the importer into legacy_cli",
        description="edit legacy_cli.py",
        depends_on=[1],
    )
    failed.status = TaskStatus.FAILED
    failed.error = "legacy_cli.py does not exist"
    unstarted = Task(
        index=3,
        title="Document the legacy_cli flag",
        description="README section",
        depends_on=[2],
    )
    # What _try_replan does to the original plan.
    failed.superseded = True
    unstarted.status = TaskStatus.SKIPPED
    unstarted.superseded = True
    revised_1 = Task(index=4, title="Add an import subcommand to cli.py", description="cli.py")
    revised_2 = Task(
        index=5, title="Document the import subcommand", description="README", depends_on=[4]
    )
    run.tasks = [done, failed, unstarted, revised_1, revised_2]
    return run, revised_1


@pytest.mark.asyncio
async def test_revised_step_prompt_leaves_out_replaced_steps(tmp_path: Path) -> None:
    run, current = _replanned_run()

    prompt = await build_task_prompt(run, current, attempt=1, work_dir=tmp_path)
    plan = prompt.split("## Full Execution Plan", 1)[1].split("## Original", 1)[0]

    assert "Wire the importer into legacy_cli" not in plan, plan
    assert "Document the legacy_cli flag" not in plan, plan
    assert "[done] 1. Create the parser module" in plan
    assert "[now] 4. Add an import subcommand to cli.py" in plan
    assert "[todo] 5. Document the import subcommand" in plan


@pytest.mark.asyncio
async def test_plan_without_replan_is_unchanged(tmp_path: Path) -> None:
    run = Project(spec_path="/spec.md", spec_content="s")
    first = Task(index=1, title="One", description="d1")
    first.status = TaskStatus.PASSED
    second = Task(index=2, title="Two", description="d2", depends_on=[1])
    third = Task(index=3, title="Three", description="d3", depends_on=[1])
    run.tasks = [first, second, third]

    prompt = await build_task_prompt(run, second, attempt=1, work_dir=tmp_path)

    assert "[done] 1. One" in prompt
    assert "### Group 1 (parallel)" in prompt
    assert "[now] 2. Two (depends on: 1) ← YOU ARE HERE" in prompt
    assert "[todo] 3. Three (depends on: 1)" in prompt
    assert "## Current Task (2/3)" in prompt
