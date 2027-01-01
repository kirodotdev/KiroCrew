"""A rejected step's revert undoes that step's own commit, never a sibling's.

Steps of one parallel group run together in the run's one worktree
(``run_steps._execute_tasks``). Step 1 commits and its review starts; step 2
finishes, commits and passes its review; step 1's review then rejects it. The
revert before step 1's re-run must take back step 1's commit only: step 2 is
already ``passed`` and its file must stay on the run's branch.

Drives the real ``task_executor.execute_single_task`` and the real
``git_coord`` against a real repository; only the agent turn
(``execute_task``) and the review verdict (``self_review``) are scripted, and
the two steps are ordered by events, not clocks.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from conftest import requires_git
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
    run.task_id = "revert_sibling"
    run.work_dir = str(repo)
    await git_coord.init_workspace(run)
    assert run.git_enabled and run.branch_name
    return run


@requires_git
@pytest.mark.asyncio
async def test_rejected_step_revert_keeps_a_passed_siblings_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = await _repo_run(tmp_path)
    wt = Path(run.work_dir)
    one = Step(index=1, title="write a", description="d")
    two = Step(index=2, title="write b", description="d")
    run.tasks = [one, two]
    one_review_started = asyncio.Event()
    two_reviewed = asyncio.Event()
    calls = {1: 0, 2: 0}

    async def fake_execute_task(_run, task, *_a, **_k) -> bool:
        calls[task.index] += 1
        if task.index == 1:
            (wt / "a.txt").write_text(f"a v{calls[1]}")
        else:
            await asyncio.wait_for(one_review_started.wait(), _WAIT_S)
            (wt / "b.txt").write_text("b")
        return True

    async def fake_self_review(_run, task, *_a, **_k) -> bool:
        if task.index == 2:
            two_reviewed.set()
            return True
        if calls[1] == 2:  # no start was recorded here, so the re-run is reviewed too
            return True
        one_review_started.set()
        await asyncio.wait_for(two_reviewed.wait(), _WAIT_S)
        task.error = "review: a.txt is wrong"
        return False

    monkeypatch.setattr(task_executor, "execute_task", fake_execute_task)
    monkeypatch.setattr(task_executor, "self_review", fake_self_review)

    def _step(task: Step):
        return task_executor.execute_single_task(
            run,
            task,
            "hist",
            None,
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
    assert two.status is TaskStatus.PASSED
    assert calls == {1: 2, 2: 1}  # step 1 re-ran once after its rejection
    tip = f"refs/heads/{run.branch_name}"
    # Step 2 passed, so its committed file must still be on the run's branch.
    names = (await git_coord._git(run.repo_root, "ls-tree", "--name-only", tip)).split()
    assert "b.txt" in names, (
        "step 1's revert dropped step 2's commit: the passed step's work is gone "
        f"from branch {run.branch_name} (files: {names})"
    )
    assert (wt / "b.txt").exists()
    # Step 1's re-run is what the branch holds for a.txt, not its rejected first try.
    assert (await git_coord._git(run.repo_root, "show", f"{tip}:a.txt")) == "a v2"
    await git_coord.finalize(run)


async def _commit(run: TaskRun, index: int, name: str, text: str) -> Step:
    (Path(run.work_dir) / name).write_text(text)
    step = Step(index=index, title=f"write {name}", description="d")
    assert await git_coord.commit_step(run, step)
    return step


@requires_git
@pytest.mark.asyncio
async def test_a_revert_that_conflicts_leaves_the_branch_and_ledger_as_they_were(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    run = await _repo_run(tmp_path)
    one = await _commit(run, 1, "a.txt", "a")
    await _commit(run, 2, "a.txt", "a edited by step 2")
    ledger = list(run.commit_hashes)

    await git_coord.revert_step(run, one)

    assert run.commit_hashes == ledger
    assert (Path(run.work_dir) / "a.txt").read_text() == "a edited by step 2"
    assert not (await git_coord._git(run.work_dir, "status", "--porcelain")).strip()
    warnings = [r for r in caplog.records if r.name == "kiro_crew.git_coord"]
    assert any("git revert of" in r.getMessage() for r in warnings)
    await git_coord.finalize(run)


@requires_git
@pytest.mark.asyncio
async def test_a_step_commit_already_taken_back_is_not_reverted_again(tmp_path: Path) -> None:
    run = await _repo_run(tmp_path)
    one = await _commit(run, 1, "a.txt", "a")
    await _commit(run, 2, "b.txt", "b")
    await git_coord.revert_step(run, one)
    head = await git_coord._git(run.work_dir, "rev-parse", "HEAD")

    await git_coord.revert_step(run, one)

    assert await git_coord._git(run.work_dir, "rev-parse", "HEAD") == head
    assert (Path(run.work_dir) / "b.txt").exists()
    await git_coord.finalize(run)


@requires_git
@pytest.mark.asyncio
async def test_a_later_rejection_takes_back_its_own_commit_not_an_earlier_revert(
    tmp_path: Path,
) -> None:
    run = await _repo_run(tmp_path)
    one = await _commit(run, 1, "a.txt", "a")
    two = await _commit(run, 2, "b.txt", "b")
    await git_coord.revert_step(run, one)  # HEAD is now the revert commit, not two's

    await git_coord.revert_step(run, two)

    wt = Path(run.work_dir)
    assert not (wt / "a.txt").exists() and not (wt / "b.txt").exists()
    assert run.commit_hashes == []
    await git_coord.finalize(run)


@requires_git
@pytest.mark.asyncio
async def test_the_reset_of_a_step_commit_still_at_head_holds_the_commit_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = await _repo_run(tmp_path)
    await _commit(run, 1, "seed2.txt", "s")
    two = await _commit(run, 2, "b.txt", "b")
    real_git = git_coord._git
    lock_held_at_reset: list[bool] = []

    async def _git_watching_reset(work_dir: str, *args: str, **kwargs) -> str:
        if args[:1] == ("reset",):
            lock_held_at_reset.append(git_coord._commit_lock(run).locked())
        return await real_git(work_dir, *args, **kwargs)

    monkeypatch.setattr(git_coord, "_git", _git_watching_reset)

    await git_coord.revert_step(run, two)

    assert lock_held_at_reset == [True], (
        "the reset ran without the commit lock, so a sibling's waiting commit can land "
        "between the HEAD check and the reset and be the one taken back"
    )
    assert two.commit_sha not in run.commit_hashes and len(run.commit_hashes) == 1
    assert not (Path(run.work_dir) / "b.txt").exists()
    monkeypatch.setattr(git_coord, "_git", real_git)
    await git_coord.finalize(run)


@requires_git
@pytest.mark.asyncio
async def test_a_revert_after_a_hook_refused_commit_still_lands(tmp_path: Path) -> None:
    run = await _repo_run(tmp_path)
    wt = Path(run.work_dir)
    one = await _commit(run, 1, "a.txt", "a")
    await _commit(run, 2, "b.txt", "b")
    hooks = Path(run.repo_root) / ".git" / "hooks"
    hooks.mkdir(parents=True, exist_ok=True)
    hook = hooks / "pre-commit"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    (wt / "c.txt").write_text("step 3, refused by the hook")
    three = Step(index=3, title="write c.txt", description="d")
    with pytest.raises(RuntimeError):
        await git_coord.commit_step(run, three)  # leaves c.txt staged after add -A
    (wt / "seed.txt").write_text("a sibling's edit, not staged")

    await git_coord.revert_step(run, one)  # the refusing hook is still in place

    assert not (wt / "a.txt").exists(), "the staged index blocked the revert of step 1"
    reverted = await git_coord._git(run.work_dir, "show", "--name-only", "--format=", "HEAD")
    assert reverted.split() == ["a.txt"], "the revert commit took more than step 1's file"
    assert one.commit_sha not in run.commit_hashes
    assert (wt / "b.txt").read_text() == "b"
    assert (wt / "c.txt").read_text() == "step 3, refused by the hook"
    assert (wt / "seed.txt").read_text() == "a sibling's edit, not staged"
    await git_coord.finalize(run)


@requires_git
@pytest.mark.asyncio
@pytest.mark.parametrize("sibling_edits", ["a.txt", "b.txt"])
async def test_a_rejected_steps_rerun_is_told_whether_its_work_was_undone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sibling_edits: str
) -> None:
    run = await _repo_run(tmp_path)
    wt = Path(run.work_dir)
    one = Step(index=1, title="write a", description="d")
    run.tasks = [one]
    hints: list[str] = []

    async def fake_execute_task(_run, task, *_a, **_k) -> bool:
        hints.append(task.resume_hint)
        if len(hints) == 1:
            (wt / "a.txt").write_text("a")
        return True

    async def fake_self_review(_run, task, *_a, **_k) -> bool:
        if len(hints) == 2:  # the re-run made nothing, so the reviewer is asked again
            return True
        await _commit(run, 2, sibling_edits, "step 2")  # on top of the step under review
        task.error = "review: a.txt is wrong"
        return False

    monkeypatch.setattr(task_executor, "execute_task", fake_execute_task)
    monkeypatch.setattr(task_executor, "self_review", fake_self_review)

    await task_executor.execute_single_task(
        run,
        one,
        "hist",
        None,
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

    assert hints[0] == "" and len(hints) == 2
    if sibling_edits == "a.txt":  # the revert conflicts, so the first try is still there
        assert "a.txt is wrong" in hints[1] and "was undone" in hints[1]
    else:
        assert "a.txt is wrong" in hints[1] and "was then taken back" in hints[1]
    await git_coord.finalize(run)
