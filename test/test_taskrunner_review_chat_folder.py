"""The review chat of a finished git run names a folder that still holds its work.

A run started in a git repository works in its own worktree
(``<repo parent>/.kirocrew-work/<task_id>``), which ``git_coord.finalize`` removes as
the run ends; the work stays on the run's branch in the repository. So the review
``POST /api/taskrunner/{task_id}/to-chat`` opens names that repository and the
branch, and says the branch is not checked out there, since the agent acts on the
prompt. A worktree that is still in place, and a run with no worktree, are named as
the run's work folder.

The worktree is the real one ``git_coord`` adds and removes; the chat turn is stubbed.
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


async def _review(tmp_path: Path, run: TaskRun) -> str:
    """The summary the real handler writes into the review chat it opens."""
    runner = _runner(tmp_path)
    runner._runs[run.task_id] = run
    state = _chat_state(runner)
    with patch("kiro_crew.dashboard.chat._run_chat", new=_noop_run_chat):
        await api_taskrunner_to_chat(_request(state, match_info={"task_id": run.task_id}))
        for task in list(state._background_tasks):
            await task
    return state.get_or_create_slot.return_value.append.call_args.args[1]


async def _git_run(tmp_path: Path, status: str, last_step: StepStatus) -> TaskRun:
    """A run that worked in its own worktree, committed one step and was finalized."""
    repo = tmp_path / "shop"
    repo.mkdir()
    await git_coord._git(str(repo), "init", "-b", "main")
    await git_coord._git(str(repo), "config", "user.email", "runner@example.invalid")
    await git_coord._git(str(repo), "config", "user.name", "runner")
    (repo / "README.md").write_text("# shop\n", encoding="utf-8")
    await git_coord._git(str(repo), "add", "-A")
    await git_coord._git(str(repo), "commit", "-m", "initial")
    run = TaskRun(
        task_id=f"t-{status}",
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


@requires_git
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status, last_step, outcome",
    [
        ("completed", StepStatus.PASSED, "This task completed successfully."),
        ("failed", StepStatus.FAILED, "This task failed at Step 2."),
        ("cancelled", StepStatus.PENDING, "Review this task run."),
    ],
)
async def test_a_finished_git_runs_review_names_the_repository_holding_its_branch(
    tmp_path: Path, status: str, last_step: StepStatus, outcome: str
) -> None:
    run = await _git_run(tmp_path, status, last_step)
    summary = await _review(tmp_path, run)

    assert run.worktree_path not in summary, summary
    named = re.search(r"^\*\*Repository\*\*: `([^`]*)`$", summary, re.M)
    assert named, summary
    folder = named.group(1)
    assert Path(folder).is_dir(), f"the review chat names {folder}, which does not exist"
    shown = await git_coord._git(folder, "show", f"{run.branch_name}:cart.py")
    assert shown.strip() == "CART = []"
    assert f"**Branch**: `{run.branch_name}`" in summary

    prompt = summary.rsplit("\n---\n", 1)[1]
    assert prompt.startswith(outcome), prompt
    # The repository's checkout is on the base branch, so the agent is not sent to
    # edit it, and a worktree it adds for the branch must go before a retry adds
    # the run's own again.
    assert f"on branch `{run.branch_name}` in `{folder}`, which is not checked out there" in prompt
    assert "work in a separate worktree of that branch, never in that checkout" in prompt
    assert "remove that worktree when done so the run can be retried" in prompt
    assert "make the changes directly" not in prompt
    assert "work dir" not in prompt.lower()


@requires_git
@pytest.mark.asyncio
async def test_a_retried_git_run_whose_worktree_is_back_names_that_worktree(
    tmp_path: Path,
) -> None:
    run = await _git_run(tmp_path, "completed", StepStatus.PASSED)
    assert await git_coord.reinit_workspace_for_retry(run)
    summary = await _review(tmp_path, run)

    assert f"**Work dir**: `{run.worktree_path}`" in summary
    assert "**Repository**" not in summary
    assert f"Review the changes in `{run.worktree_path}`" in summary


@pytest.mark.asyncio
async def test_a_run_without_a_worktree_names_its_own_folder(tmp_path: Path) -> None:
    run = TaskRun(
        task_id="t-plain",
        spec_path="/specs/notes.md",
        spec_content="tidy the notes",
        work_dir=str(tmp_path / "notes"),
        status="completed",
        tasks=[Step(index=1, title="Tidy", description="", status=StepStatus.PASSED)],
    )
    summary = await _review(tmp_path, run)

    assert f"**Work dir**: `{run.work_dir}`" in summary
    assert f"Review the changes in `{run.work_dir}`" in summary
    assert "make the changes directly" in summary
