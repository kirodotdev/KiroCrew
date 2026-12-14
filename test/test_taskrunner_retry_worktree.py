"""A retried Task Runner run ends like a first run: worktree removed, history consolidated.

``retry_from_task`` drives its own copy of the run loop. ``execute_plan`` and the resume path
call ``git_coord.finalize`` and ``maybe_consolidate`` when the run ends; the retry copy
must too, but only once ``_ensure_resumable_workspace`` has vouched for the worktree.
"""

from __future__ import annotations

import asyncio
import os
import unittest.mock
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from path_identity import same_path
from taskrunner_helpers import _make_mock_sessions

from conftest import requires_git
from kiro_crew import git_coord
from kiro_crew.taskrunner import Step, StepStatus, TaskRun, TaskRunner
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


@pytest.fixture(autouse=True)
def _passthrough_sandbox(_floor_monkeypatch):
    """Run the real ``git`` unwrapped: these tests exercise worktrees, not the sandbox."""
    _floor_monkeypatch.setattr(
        git_coord,
        "sandboxed_spawn_argv",
        lambda argv, *a, **k: (list(argv), dict(os.environ), None),
    )


async def _failed_run_in_a_worktree(tmp_path: Path) -> tuple[TaskRunner, TaskRun]:
    repo = tmp_path / "repo"
    repo.mkdir()
    await git_coord._git(str(repo), "init")
    (repo / "file.txt").write_text("content")
    await git_coord._git(str(repo), "add", "-A")
    await git_coord._git(str(repo), "commit", "-m", "init")
    run = TaskRun(
        spec_path=str(tmp_path / "t.md"),
        spec_content="s",
        status="failed",
        task_id="plan_1",
        name="demo",
        work_dir=str(repo),
        tasks=[Step(index=1, title="redo", description="d", status=StepStatus.FAILED)],
    )
    await git_coord.init_workspace(run)
    sessions = _make_mock_sessions()
    sessions.admission_closed = False
    runner = TaskRunner(sessions=sessions, auto_test=True, work_dir=tmp_path)
    runner._runs["plan_1"] = run
    runner._notify = AsyncMock()  # type: ignore[method-assign]
    runner._consolidator = Mock()
    return runner, run


async def _retry(runner: TaskRunner, execute: object) -> None:
    with (
        unittest.mock.patch.object(TaskRunner, "_execute_tasks", execute),
        unittest.mock.patch.object(TaskRunner, "_watchdog_loop", AsyncMock()),
    ):
        async with asyncio.timeout(FALLBACK_TIMEOUT_SECS):
            started = await runner.retry_from_task("plan_1", 1)
            await runner._tasks[started]


async def _has_worktree(run: TaskRun) -> bool:
    """Whether git lists ``run.worktree_path``; git prints it with ``/`` on Windows."""
    listing = await git_coord._git(run.repo_root, "worktree", "list", "--porcelain")
    return any(
        same_path(line.removeprefix("worktree "), run.worktree_path)
        for line in listing.splitlines()
        if line.startswith("worktree ")
    )


@requires_git
@pytest.mark.parametrize("outcome", [StepStatus.PASSED, StepStatus.FAILED])
@pytest.mark.asyncio
async def test_a_retried_run_removes_its_worktree_and_consolidates_history(
    tmp_path: Path, outcome: StepStatus
) -> None:
    runner, run = await _failed_run_in_a_worktree(tmp_path)
    assert await _has_worktree(run)

    async def _end(self: TaskRunner, run: TaskRun, _key: str) -> None:
        run.tasks[0].status = outcome
        if outcome is StepStatus.FAILED:
            raise RuntimeError("step failed")

    await _retry(runner, _end)

    assert run.status == ("completed" if outcome is StepStatus.PASSED else "failed")
    assert not Path(run.worktree_path).exists()
    assert not await _has_worktree(run)
    # The branch stays: a later retry re-creates the worktree from it.
    assert run.branch_name in await git_coord._git(run.repo_root, "branch", "--list")
    runner._consolidator.maybe_consolidate.assert_called_once()


@requires_git
@pytest.mark.asyncio
async def test_a_retry_whose_workspace_cannot_be_restored_leaves_the_path_alone(
    tmp_path: Path,
) -> None:
    runner, run = await _failed_run_in_a_worktree(tmp_path)
    execute = AsyncMock()

    with (
        unittest.mock.patch.object(git_coord, "workspace_is_valid", AsyncMock(return_value=False)),
        unittest.mock.patch.object(
            git_coord, "reinit_workspace_for_retry", AsyncMock(return_value=False)
        ),
        unittest.mock.patch.object(git_coord, "finalize", AsyncMock()) as finalize,
    ):
        await _retry(runner, execute)

    assert run.status == "failed"
    execute.assert_not_awaited()
    finalize.assert_not_awaited()


@requires_git
@pytest.mark.asyncio
async def test_a_second_retry_recreates_the_worktree_the_first_one_removed(
    tmp_path: Path,
) -> None:
    runner, run = await _failed_run_in_a_worktree(tmp_path)
    seen: list[bool] = []

    async def _boom(self: TaskRunner, run: TaskRun, _key: str) -> None:
        raise RuntimeError("step failed")

    async def _pass(self: TaskRunner, run: TaskRun, _key: str) -> None:
        seen.append(Path(run.worktree_path).is_dir())
        run.tasks[0].status = StepStatus.PASSED

    await _retry(runner, _boom)
    assert not Path(run.worktree_path).exists()
    await _retry(runner, _pass)

    assert (run.status, seen) == ("completed", [True])
    assert not Path(run.worktree_path).exists()
