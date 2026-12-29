"""A step's independent review reads that step's own commit, not a sibling's.

Steps of one parallel group run together in the run's one worktree
(``run_steps._execute_tasks``). Step 1 commits its file and its review begins;
step 2 commits its own file before step 1's review fetches the diff. The diff
step 1's reviewer is asked to judge must be step 1's commit (``a.txt``), not
step 2's (``b.txt``).

Drives the real ``task_executor.execute_single_task``, the real
``self_review`` and the real ``git_coord`` against a real repository. Only the
agent turn (``execute_task``), the session-memory copy and the review model
stream are scripted, and the two steps are ordered by events, not clocks.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from conftest import requires_git
from kiro_crew import context as context_mod
from kiro_crew import git_coord, task_executor
from kiro_crew.task_models import TaskStatus
from kiro_crew.taskrunner import Step, TaskRun

_WAIT_S = 60  # a signal wait's safety net only; every wait is released by an event


@pytest.fixture(autouse=True)
def _passthrough_sandbox(_floor_monkeypatch):
    """Run git unwrapped, as ``TestGitCoord`` does (no OS sandbox in a test)."""
    _floor_monkeypatch.setattr(
        git_coord,
        "sandboxed_spawn_argv",
        lambda argv, *a, **k: (list(argv), dict(os.environ), None),
    )


async def _repo_run(tmp_path: Path) -> TaskRun:
    repo = tmp_path / "repo"
    repo.mkdir()
    await git_coord._git(str(repo), "init")
    (repo / "seed.txt").write_text("seed")
    await git_coord._git(str(repo), "add", "-A")
    await git_coord._git(str(repo), "commit", "-m", "init")
    run = TaskRun(spec_path="/t.md", spec_content="s")
    run.task_id = "review_own_diff"
    run.work_dir = str(repo)
    await git_coord.init_workspace(run)
    assert run.git_enabled and run.branch_name
    return run


@requires_git
@pytest.mark.asyncio
async def test_parallel_step_review_reads_its_own_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = await _repo_run(tmp_path)
    wt = Path(run.work_dir)
    one = Step(index=1, title="write a", description="create a.txt")
    two = Step(index=2, title="write b", description="create b.txt")
    run.tasks = [one, two]
    one_reviewing = asyncio.Event()
    two_reviewed = asyncio.Event()
    prompts: dict[str, str] = {}
    memory_calls = 0

    async def fake_execute_task(_run, task, *_a, **_k) -> bool:
        if task.index == 1:
            (wt / "a.txt").write_text("alpha\n")
        else:
            await asyncio.wait_for(one_reviewing.wait(), _WAIT_S)
            (wt / "b.txt").write_text("beta\n")
        return True

    async def fake_inherit(*_a, **_k) -> None:
        # The first review to start is step 1's (step 2 waits on it to begin):
        # hold it until step 2 has committed and been reviewed.
        nonlocal memory_calls
        memory_calls += 1
        if memory_calls == 1:
            one_reviewing.set()
            await asyncio.wait_for(two_reviewed.wait(), _WAIT_S)

    async def fake_stream(_client, prompt, **_k):
        title = "write a" if "task 'write a'" in prompt else "write b"
        prompts[title] = prompt
        if title == "write b":
            two_reviewed.set()
        return {"ok": True}

    sessions = MagicMock()
    sessions.open_task_session = AsyncMock(return_value=(object(),))
    sessions.reset = AsyncMock()
    monkeypatch.setattr(task_executor, "execute_task", fake_execute_task)
    monkeypatch.setattr(context_mod, "inherit_session_memory", fake_inherit)
    monkeypatch.setattr(task_executor, "stream_and_collect_json", fake_stream)

    def _step(task: Step):
        return task_executor.execute_single_task(
            run,
            task,
            "hist",
            sessions,
            None,
            "agent",
            AsyncMock(),
            None,
            None,
            False,
            None,
            wt,
            lambda *a: None,
            AsyncMock(),
        )

    results = await asyncio.gather(_step(one), _step(two))

    assert results == [True, True]
    assert one.status is TaskStatus.PASSED and two.status is TaskStatus.PASSED
    assert set(prompts) == {"write a", "write b"}
    one_diff = prompts["write a"].split("## Actual Diff", 1)[1]
    assert "a.txt" in one_diff and "b.txt" not in one_diff, (
        "step 1's reviewer was shown step 2's commit instead of step 1's own:\n" + one_diff
    )
    two_diff = prompts["write b"].split("## Actual Diff", 1)[1]
    assert "b.txt" in two_diff and "a.txt" not in two_diff
    await git_coord.finalize(run)


@requires_git
@pytest.mark.asyncio
async def test_a_commit_that_raises_leaves_no_earlier_attempts_commit_on_the_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = await _repo_run(tmp_path)
    step = Step(index=1, title="write a", description="d")
    (Path(run.work_dir) / "a.txt").write_text("a v1")
    first = await git_coord.commit_step(run, step)
    assert step.commit_sha == first
    real_git = git_coord._git

    async def _git_refusing_commit(work_dir: str, *args: str, **kwargs) -> str:
        if args[:1] == ("commit",):
            raise RuntimeError("git commit failed: pre-commit hook exited 1")
        return await real_git(work_dir, *args, **kwargs)

    monkeypatch.setattr(git_coord, "_git", _git_refusing_commit)
    (Path(run.work_dir) / "a.txt").write_text("a v2")

    with pytest.raises(RuntimeError):
        await git_coord.commit_step(run, step)

    assert step.commit_sha == "", "the failed attempt kept the earlier attempt's commit"
    monkeypatch.setattr(git_coord, "_git", real_git)
    await git_coord.finalize(run)


@requires_git
@pytest.mark.asyncio
async def test_a_step_commit_off_the_ledger_is_still_reviewed_on_its_own_diff(
    tmp_path: Path,
) -> None:
    run = await _repo_run(tmp_path)
    wt = Path(run.work_dir)
    one = Step(index=1, title="write a", description="d")
    (wt / "a.txt").write_text("a")
    assert await git_coord.commit_step(run, one)
    two = Step(index=2, title="write b", description="d")
    (wt / "b.txt").write_text("b")
    assert await git_coord.commit_step(run, two)
    run.commit_hashes.remove(one.commit_sha)  # as a revert of step 1 leaves it

    diff = await git_coord.get_step_diff(run, one)

    assert "a.txt" in diff and "b.txt" not in diff
    await git_coord.finalize(run)


@requires_git
@pytest.mark.asyncio
async def test_a_root_step_commit_reads_as_an_empty_diff(tmp_path: Path) -> None:
    run = await _repo_run(tmp_path)
    root = (await git_coord._git(run.work_dir, "rev-list", "--max-parents=0", "HEAD")).strip()
    step = Step(index=1, title="the first commit", description="d")
    step.commit_sha = root

    assert await git_coord.get_step_diff(run, step) == ""
    await git_coord.finalize(run)
