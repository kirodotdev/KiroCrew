"""The review chat of a finished git run names a folder that still holds its work.

A run started in a git repository executes in its own worktree
(``<repo parent>/.kirocrew-work/<task_id>``), which ``git_coord.finalize`` removes as
the run ends. The work stays on the run's branch in the repository. So the review
prompt ``api_taskrunner_to_chat`` writes must name a folder that exists once the run
has ended and holds the branch it names, and say that branch is not checked out there,
since the agent acts on the prompt. A run with no worktree of its own names its own
folder, as before.

The worktree is the real one ``git_coord`` makes and removes; the chat turn is stubbed.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from handlers_taskrunner_coverage_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _chat_state,
    _request,
    _runner,
    _stub_sel,
)

from conftest import requires_git
from kiro_crew import git_coord
from kiro_crew.dashboard.handlers.taskrunner import api_taskrunner_to_chat
from kiro_crew.shell_quoting import shell_quoted
from kiro_crew.taskrunner import Step, StepStatus, TaskRun


@pytest.fixture(autouse=True)
def _passthrough_sandbox(_floor_monkeypatch):
    """Run the real git unwrapped, as test_git_coord_detached_base does."""
    _floor_monkeypatch.setattr(
        git_coord,
        "sandboxed_spawn_argv",
        lambda argv, *a, **k: (list(argv), dict(os.environ), None),
    )


async def _noop_run_chat(*_a: Any, **_kw: Any) -> None:
    return None


async def _review_summary(tmp_path: Path, run: TaskRun) -> str:
    runner = _runner(tmp_path)
    runner._runs[run.task_id] = run
    state = _chat_state(runner)
    with patch("kiro_crew.dashboard.chat._run_chat", new=_noop_run_chat):
        await api_taskrunner_to_chat(_request(state, match_info={"task_id": run.task_id}))
        for task in list(state._background_tasks):
            await task
    return state.get_or_create_slot.return_value.append.call_args.args[1]


async def _repo(root: Path, name: str = "shop") -> Path:
    repo = root / name
    repo.mkdir()
    await git_coord._git(str(repo), "init", "-b", "main")
    await git_coord._git(str(repo), "config", "user.email", "runner@example.invalid")
    await git_coord._git(str(repo), "config", "user.name", "runner")
    (repo / "README.md").write_text("# shop\n", encoding="utf-8")
    await git_coord._git(str(repo), "add", "-A")
    await git_coord._git(str(repo), "commit", "-m", "initial")
    return repo


async def _finished_git_run(
    repo: Path, status: str, last_step: StepStatus, task_id: str = ""
) -> TaskRun:
    """A run that worked in its own worktree, committed one step and was finalized."""
    run = TaskRun(
        task_id=task_id or f"t-{status}",
        spec_path="/specs/cart.md",
        spec_content="add a cart",
        work_dir=str(repo),
    )
    await git_coord.init_workspace(run)
    assert run.worktree_path, "the run did not get a worktree; nothing to check"
    first = Step(index=1, title="Add the cart", description="", status=StepStatus.PASSED)
    (Path(run.work_dir) / "cart.py").write_text("CART = []\n", encoding="utf-8")
    await git_coord.commit_step(run, first)
    run.tasks = [first, Step(index=2, title="Add tests", description="", status=last_step)]
    run.status = status
    await git_coord.finalize(run)
    return run


async def _assert_holds_branch(folder: str, run: TaskRun) -> None:
    assert Path(
        folder
    ).is_dir(), f"the review chat names {folder}, which the run removed as it ended"
    shown = await git_coord._git(folder, "show", f"{run.branch_name}:cart.py")
    assert shown.strip() == "CART = []"


def _work_dir_line(summary: str) -> str:
    named = re.search(r"^\*\*Work dir\*\*: `([^`]*)`$", summary, re.M)
    assert named, summary
    return named.group(1)


async def _assert_prompt_points_at_the_branch(summary: str, run: TaskRun) -> None:
    prompt = summary.rsplit("\n---\n", 1)[1]
    where = re.search(r"on branch `([^`]*)` in `([^`]*)`; that branch is not checked out", prompt)
    assert where, prompt
    assert where.group(1) == run.branch_name
    await _assert_holds_branch(where.group(2), run)
    # The checked-out tree is on the base branch, so the prompt must not send the
    # agent there.
    assert "make the changes directly" not in prompt
    assert "Review the changes in" not in prompt
    repo_arg = shell_quoted(where.group(2))
    assert f"git -C {repo_arg} worktree add <new folder> {shell_quoted(run.branch_name)}" in prompt
    # A retry re-adds the run's own worktree on its branch, which git refuses while
    # another worktree holds it.
    assert f"git -C {repo_arg} worktree remove <new folder>" in prompt


@requires_git
@pytest.mark.asyncio
async def test_a_completed_git_runs_review_names_the_repository(tmp_path: Path) -> None:
    run = await _finished_git_run(await _repo(tmp_path), "completed", StepStatus.PASSED)
    summary = await _review_summary(tmp_path, run)
    assert "completed successfully" in summary
    await _assert_holds_branch(_work_dir_line(summary), run)
    await _assert_prompt_points_at_the_branch(summary, run)


@requires_git
@pytest.mark.asyncio
async def test_a_failed_git_runs_review_names_the_repository(tmp_path: Path) -> None:
    run = await _finished_git_run(await _repo(tmp_path), "failed", StepStatus.FAILED)
    summary = await _review_summary(tmp_path, run)
    assert "failed at Step 2" in summary
    await _assert_holds_branch(_work_dir_line(summary), run)
    await _assert_prompt_points_at_the_branch(summary, run)
    assert "The work dir and git branch" not in summary


@requires_git
@pytest.mark.asyncio
async def test_a_cancelled_git_runs_review_names_the_repository(tmp_path: Path) -> None:
    run = await _finished_git_run(await _repo(tmp_path), "cancelled", StepStatus.SKIPPED)
    summary = await _review_summary(tmp_path, run)
    assert "Review this task run." in summary
    await _assert_holds_branch(_work_dir_line(summary), run)
    await _assert_prompt_points_at_the_branch(summary, run)


@requires_git
@pytest.mark.asyncio
async def test_the_suggested_git_commands_quote_a_folder_and_branch_a_shell_splits(
    tmp_path: Path,
) -> None:
    # A spec named ``feature(v2).md`` gives the task id, and so the branch, a ``(``.
    repo = await _repo(tmp_path, "my shop (copy)")
    run = await _finished_git_run(repo, "completed", StepStatus.PASSED, "t-feature(v2)")
    summary = await _review_summary(tmp_path, run)
    await _assert_prompt_points_at_the_branch(summary, run)
    # Windows quotes only whitespace, so its form of the branch is the branch itself.
    if shell_quoted(run.branch_name) != run.branch_name:
        assert f"<new folder> {run.branch_name}`" not in summary
    assert f"git -C {repo} " not in summary


@requires_git
@pytest.mark.asyncio
async def test_a_retried_git_run_whose_worktree_survives_names_that_worktree(
    tmp_path: Path,
) -> None:
    run = await _finished_git_run(await _repo(tmp_path), "completed", StepStatus.PASSED)
    # A retry restores the run's worktree and its end does not remove it again.
    assert await git_coord.reinit_workspace_for_retry(run)
    assert Path(run.worktree_path).is_dir()
    summary = await _review_summary(tmp_path, run)
    assert _work_dir_line(summary) == run.work_dir == run.worktree_path
    assert f"Review the changes in `{run.work_dir}`" in summary
    assert "not checked out" not in summary
    await git_coord.finalize(run)


def _plain_run(folder: Path, status: str, last_step: StepStatus) -> TaskRun:
    return TaskRun(
        task_id=f"t-plain-{status}",
        spec_path="/specs/cart.md",
        spec_content="add a cart",
        work_dir=str(folder),
        status=status,
        tasks=[Step(index=1, title="Add the cart", description="", status=last_step)],
    )


@pytest.mark.asyncio
async def test_a_run_without_a_worktree_names_its_own_folder(tmp_path: Path) -> None:
    folder = tmp_path / "plain"
    folder.mkdir()
    done = await _review_summary(tmp_path, _plain_run(folder, "completed", StepStatus.PASSED))
    assert _work_dir_line(done) == str(folder)
    assert f"Review the changes in `{folder}`" in done
    assert "make the changes directly" in done
    failed = await _review_summary(tmp_path, _plain_run(folder, "failed", StepStatus.FAILED))
    assert _work_dir_line(failed) == str(folder)
    assert "The work dir and git branch have the partial progress" in failed
    stopped = await _review_summary(tmp_path, _plain_run(folder, "cancelled", StepStatus.SKIPPED))
    assert _work_dir_line(stopped) == str(folder)
    assert "Review this task run. Check the results" in stopped
    for summary in (done, failed, stopped):
        assert "not checked out" not in summary
