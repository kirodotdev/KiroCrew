"""A git run's steps and their reviewer work in the run's worktree, not in the checkout.

The plan is written before the worktree exists, so its paths name the checkout. An agent
that follows such a path runs its commands on the wrong tree and leaves files there.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import context, git_coord, task_executor
from kiro_crew.taskrunner import Project, Task

WORKTREE = "/w/.kirocrew-work/r"
SERVICE = "Create deploy/app.service with WorkingDirectory=/w/app, then run pytest in /w/app"


def _run(repo_root: str = "/w/app") -> Project:
    task = Task(index=1, title="a", description=SERVICE)
    run = Project(task_id="r", spec_path="", spec_content="", work_dir=WORKTREE, tasks=[task])
    run.original_input = SERVICE
    if repo_root:
        run.branch_name, run.repo_root, run.worktree_path = "task/r", repo_root, WORKTREE
    return run


async def _step_prompt(run: Project, _monkeypatch: pytest.MonkeyPatch) -> str:
    return await task_executor.build_task_prompt(run, run.tasks[0], 1, Path(run.work_dir))


async def _review_prompt(run: Project, monkeypatch: pytest.MonkeyPatch, diff: str = "+x") -> str:
    review = AsyncMock(return_value={"ok": True})
    sessions = MagicMock(reset=AsyncMock())
    sessions.open_task_session = AsyncMock(return_value=(object(),))
    monkeypatch.setattr(git_coord, "get_step_diff", AsyncMock(return_value=diff))
    monkeypatch.setattr(git_coord, "step_changed_nothing", AsyncMock(return_value=True))
    monkeypatch.setattr(git_coord, "ignored_paths", AsyncMock(return_value=[]))
    monkeypatch.setattr(context, "inherit_session_memory", AsyncMock())
    monkeypatch.setattr(task_executor, "stream_and_collect_json", review)
    assert await task_executor.self_review(run, run.tasks[0], sessions, "agent")
    return review.await_args.args[1]


async def _review_without_diff(run: Project, monkeypatch: pytest.MonkeyPatch) -> str:
    return await _review_prompt(run, monkeypatch, diff="")


@pytest.mark.asyncio
@pytest.mark.parametrize("prompt_of", [_step_prompt, _review_prompt, _review_without_diff])
async def test_the_checkout_is_named_as_a_place_not_to_work_in(
    prompt_of, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompt = await prompt_of(_run(), monkeypatch)

    assert f"`/w/app` is the user's own checkout, and `{WORKTREE}` is this run's" in prompt
    assert "never run a command or a test there" in prompt
    # The folder a file has to name is the real one, so the task reads as it was written.
    assert SERVICE in prompt
    assert "name the project's real folder says `/w/app`" in prompt


@pytest.mark.asyncio
@pytest.mark.parametrize("prompt_of", [_step_prompt, _review_prompt])
async def test_a_run_without_git_has_no_second_folder(
    prompt_of, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert "own checkout" not in await prompt_of(_run(repo_root=""), monkeypatch)
