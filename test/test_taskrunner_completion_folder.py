"""The completion notice of a git run names a folder that still holds the run's work.

A run started in a git repository executes in its own worktree
(``<repo parent>/.kirocrew-work/<task_id>``), and the run's ``finally`` removes that
worktree (``git_coord.finalize``) right after the "Task completed" notice goes out.
The work stays on the run's branch in the repository. So the notice's ``Folder:``
line must name a folder that exists once the run has ended, and the ``Branch:`` it
names must be there.

The test runs the real ``execute_plan`` on a real repository and waits on the run's
own task, not a clock. The steps are stubbed: one writes a file and commits it the
way a passed step does (``git_coord.commit_step``).
"""

from __future__ import annotations

import asyncio
import os
import re
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from taskrunner_helpers import _GENEROUS_DEADLINE, _make_mock_sessions

from conftest import requires_git
from kiro_crew import git_coord
from kiro_crew.task_reporter import format_completion_summary
from kiro_crew.taskrunner import Step, StepStatus, TaskRun, TaskRunner
from kiro_crew.workflows.service import WorkflowService


@pytest.fixture(autouse=True)
def _passthrough_sandbox(_floor_monkeypatch):
    """Run the real git unwrapped, as test_git_coord_detached_base does."""
    _floor_monkeypatch.setattr(
        git_coord,
        "sandboxed_spawn_argv",
        lambda argv, *a, **k: (list(argv), dict(os.environ), None),
    )


async def _repo(root: Path) -> Path:
    repo = root / "shop"
    repo.mkdir()
    await git_coord._git(str(repo), "init", "-b", "main")
    await git_coord._git(str(repo), "config", "user.email", "runner@example.invalid")
    await git_coord._git(str(repo), "config", "user.name", "runner")
    (repo / "README.md").write_text("# shop\n", encoding="utf-8")
    await git_coord._git(str(repo), "add", "-A")
    await git_coord._git(str(repo), "commit", "-m", "initial")
    return repo


@requires_git
@pytest.mark.asyncio
async def test_the_folder_a_finished_git_run_names_still_holds_its_branch(
    tmp_path: Path,
) -> None:
    repo = await _repo(tmp_path)
    sessions = _make_mock_sessions()
    runner = TaskRunner(
        sessions=sessions,
        auto_test=False,
        work_dir=repo,
        workflow_service=WorkflowService(sessions=sessions, persist=False),
    )
    runner._decompose = AsyncMock(
        return_value=[Step(index=1, title="Add the cart", description="write cart.py")]
    )
    run = await runner.plan("add a cart")
    notes: list[tuple[str, str]] = []

    async def _notify(title: str, body: str = "", **_kw: object) -> None:
        notes.append((title, body))

    runner._notify = _notify  # type: ignore[method-assign]

    async def _steps(project: TaskRun, _history_key: str) -> None:
        step = project.tasks[0]
        (Path(project.work_dir) / "cart.py").write_text("CART = []\n", encoding="utf-8")
        await git_coord.commit_step(project, step)
        step.status = StepStatus.PASSED

    runner._execute_tasks = AsyncMock(side_effect=_steps)
    await runner.execute_plan(run.task_id)
    await asyncio.wait_for(runner._tasks[run.task_id], timeout=_GENEROUS_DEADLINE)

    assert run.status == "completed"
    assert run.branch_name, "the run did not get a worktree; nothing to check"
    done = [body for title, body in notes if title == "Task completed"]
    assert len(done) == 1, notes
    named = re.search(r"^Folder: `([^`]*)`$", done[0], re.M)
    assert named, done[0]
    folder = named.group(1)
    assert f"Branch: `{run.branch_name}`" in done[0]
    assert Path(
        folder
    ).is_dir(), f"the completion notice names Folder: {folder}, which the run removed as it ended"
    # The folder named holds the branch named, with the step's work on it.
    shown = await git_coord._git(folder, "show", f"{run.branch_name}:cart.py")
    assert shown.strip() == "CART = []"


def test_a_run_without_a_worktree_names_its_own_folder(tmp_path: Path) -> None:
    run = TaskRun(spec_path="", spec_content="s", work_dir=str(tmp_path), started_at=1.0)
    run.tasks = [Step(index=1, title="A", description="d", status=StepStatus.PASSED)]
    assert f"Folder: `{tmp_path}`" in format_completion_summary(run)
    assert "Branch:" not in format_completion_summary(run)
