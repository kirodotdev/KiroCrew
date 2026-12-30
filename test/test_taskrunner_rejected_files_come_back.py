"""What a git run's review decided is not lost in the reset and the re-run after it.

The real ``_execute_tasks``, ``execute_single_task``, ``self_review`` and ``git_coord``
run against a real repository; only the agent turn and the review's model are scripted.
"""

from __future__ import annotations

import asyncio
import os
import threading
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from conftest import requires_git
from kiro_crew import context as context_mod
from kiro_crew import git_coord, task_executor
from kiro_crew.taskrunner import Step, StepStatus, TaskRun, TaskRunner
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


@pytest.fixture(autouse=True)
def _passthrough_sandbox(_floor_monkeypatch):
    """Run git unwrapped (no OS sandbox in a test)."""
    _floor_monkeypatch.setattr(
        git_coord,
        "sandboxed_spawn_argv",
        lambda argv, *a, **k: (list(argv), dict(os.environ), None),
    )


async def _git_run(tmp_path: Path, *steps: Step) -> TaskRun:
    repo = tmp_path / "repo"
    repo.mkdir()
    await git_coord._git(str(repo), "init")
    (repo / "seed.txt").write_text("seed")
    await git_coord._git(str(repo), "add", "-A")
    await git_coord._git(str(repo), "commit", "-m", "seed")
    run = TaskRun(spec_path=str(tmp_path / "t.md"), spec_content="s", status="running")
    run.task_id = "come_back"
    run.agent = "agent"
    run.work_dir = str(repo)
    run.tasks = list(steps)
    await git_coord.init_workspace(run)
    assert run.git_enabled and run.branch_name
    return run


def _scripted_runner(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, turn, judge) -> TaskRunner:
    async def execute_task(_run, step, *_a, **_k) -> bool:
        turn(step)
        step.status = StepStatus.PASSED
        return True

    async def review(_client, prompt, **_k) -> dict:
        return judge(prompt)

    sessions = MagicMock(reset=AsyncMock())
    sessions.open_task_session = AsyncMock(return_value=(object(),))
    monkeypatch.setattr(task_executor, "execute_task", execute_task)
    monkeypatch.setattr(task_executor, "stream_and_collect_json", review)
    monkeypatch.setattr(context_mod, "inherit_session_memory", AsyncMock())
    runner = TaskRunner(sessions=sessions, auto_test=False, work_dir=tmp_path)
    monkeypatch.setattr(runner, "_extract_lesson", AsyncMock())
    monkeypatch.setattr(runner, "_try_replan", AsyncMock(return_value=False))
    return runner


@requires_git
@pytest.mark.asyncio
@pytest.mark.parametrize("second_ok", [True, False])
@pytest.mark.parametrize("review_writes", ["", "seed.txt", "report.txt", "seed.txt report.txt"])
async def test_a_re_run_that_makes_the_rejected_files_again_is_reviewed_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, second_ok: bool, review_writes: str
) -> None:
    """Also when a command of the reviewer changed a tracked file, left a new one, or both."""
    step = Step(index=1, title="write a", description="a.txt")
    run = await _git_run(tmp_path, step)
    verdicts = [{"ok": False, "issue": "wrong"}, {"ok": second_ok, "issue": "still wrong"}]
    turns: list[int] = []

    def turn(_step: Step) -> None:
        turns.append(1)
        assert not (Path(run.work_dir) / "a.txt").exists(), "the rejected commit was taken back"
        (Path(run.work_dir) / "a.txt").write_text("the same wrong text")

    def judge(_prompt: str) -> dict:
        for name in review_writes.split():
            (Path(run.work_dir) / name).write_text("from the review")
        return verdicts.pop(0)

    runner = _scripted_runner(monkeypatch, tmp_path, turn, judge)
    await runner._execute_tasks(run, "hk")

    assert len(turns) == 2
    assert not verdicts, "the re-run made exactly the rejected files and was not reviewed"
    assert step.status is (StepStatus.PASSED if second_ok else StepStatus.FAILED)
    await git_coord.finalize(run)


@requires_git
@pytest.mark.asyncio
@pytest.mark.parametrize("corrected", [True, False])
async def test_a_retry_from_a_later_step_keeps_the_file_an_error_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, corrected: bool
) -> None:
    """git failed once at step 1; step 2, retried and rejected, does not delete its file."""
    one = Step(index=1, title="write a", description="a.txt")
    two = Step(index=2, title="write b", description="b.txt")
    run = await _git_run(tmp_path, one, two)
    real_git, asked = git_coord._git, []

    async def fails_once(work_dir: str, *args: str, **kwargs) -> str:
        if args[0] == "symbolic-ref":
            asked.append(args)
            if len(asked) == 2:  # step 1's turn is over, and its commit is next
                raise RuntimeError("git symbolic-ref failed: ")
        return await real_git(work_dir, *args, **kwargs)

    monkeypatch.setattr(git_coord, "_git", fails_once)

    hints: list[str] = []
    prompts: list[str] = []

    def turn(step: Step) -> None:
        hints.append(step.resume_hint)
        text = "corrected" if corrected and step.resume_hint else "made"
        (Path(run.work_dir) / f"{'ab'[step.index - 1]}.txt").write_text(text)

    def judge(prompt: str) -> dict:
        prompts.append(prompt)
        return {"ok": len(prompts) > 1, "issue": "wrong"}

    runner = _scripted_runner(monkeypatch, tmp_path, turn, judge)
    await runner._execute_tasks(run, "hk")
    assert run.status == "failed" and run.worktree_path in run.error
    assert (one.status, two.status) == (StepStatus.FAILED, StepStatus.PENDING)

    # Retry from step 2, as ``retry_from_task`` does.
    assert await runner._ensure_resumable_workspace(run, "retry")
    run.status, run.error = "running", ""
    await runner._execute_tasks(run, "hk")

    assert two.status is StepStatus.PASSED
    # The rejected commit stays, so the re-run is told that, and a second review sees all of it.
    assert len(hints) == 3 and "nothing it did was undone" in hints[2]
    assert len(prompts) == (1 if corrected else 2) and "+++ b/b.txt" in prompts[-1]
    whole = await git_coord.get_step_diff(run, two)
    assert whole.count("+++ b/") == 2 and ("+corrected" if corrected else "+made") in whole
    listed = await real_git(run.repo_root, "ls-tree", "-r", "--name-only", run.branch_name)
    assert {"a.txt", "b.txt"} <= set(listed.split())
    await git_coord.finalize(run)


@requires_git
@pytest.mark.asyncio
async def test_git_and_test_leftovers_are_removed_off_the_event_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stalled network mount must hold a worker thread, not every chat."""
    run = await _git_run(tmp_path, Step(index=1, title="t", description="d"))
    profiles: list[Path] = []

    def spawn(argv, *_a, **_k):
        profiles.append(tmp_path / f"profile-{len(profiles)}")
        profiles[-1].write_text("")
        return list(argv), dict(os.environ), str(profiles[-1])

    monkeypatch.setattr(git_coord, "sandboxed_spawn_argv", spawn)
    monkeypatch.setattr(task_executor, "sandboxed_spawn_argv", spawn)
    real_unlink, on_loop, removed = os.unlink, [], []

    def unlink(path, *args, **kwargs) -> None:
        name = os.path.basename(os.fspath(path))
        if ".kirocrew-" in name or name.startswith("profile-"):
            removed.append(name)
            if threading.current_thread() is threading.main_thread():
                on_loop.append(name)
        real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", unlink)
    assert await git_coord.snapshot(run)
    assert await git_coord._is_git_repo(run.work_dir)
    await task_executor.run_tests(["git", "--version"], Path(run.work_dir))

    assert any(".kirocrew-" in name for name in removed)
    assert profiles and not [p for p in profiles if p.exists()]
    assert on_loop == []


@pytest.mark.asyncio
async def test_a_cancel_leaves_no_file_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    left = tmp_path / "left"
    left.write_text("")
    started, go, done = asyncio.Event(), threading.Event(), asyncio.Event()
    loop, real_unlink = asyncio.get_running_loop(), os.unlink

    def slow(path, *args, **kwargs) -> None:
        if os.fspath(path) != str(left):
            return real_unlink(path, *args, **kwargs)
        loop.call_soon_threadsafe(started.set)
        assert go.wait(10)
        real_unlink(path)
        loop.call_soon_threadsafe(done.set)

    monkeypatch.setattr(os, "unlink", slow)
    removal = asyncio.create_task(git_coord.remove_files(str(left)))
    await started.wait()
    removal.cancel()
    with pytest.raises(asyncio.CancelledError):
        await removal
    go.set()
    await asyncio.wait_for(done.wait(), FALLBACK_TIMEOUT_SECS)
    assert not left.exists()
