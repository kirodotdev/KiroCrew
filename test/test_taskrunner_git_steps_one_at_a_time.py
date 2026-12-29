"""What a passed step of a git run made is on the run's branch when the run ends.

The steps of a git run share one worktree. ``commit_step`` stages every change in it
and ``revert_step`` resets it, so a step that ran beside another one had its files
taken into that one's commit, deleted with it when the reviewer rejected the foreign
file, and still passed: the run said "completed" without them.

These tests drive the real ``_execute_tasks``, ``execute_single_task``, ``self_review``
and ``git_coord`` against a real repository. Only the agent turn and the review's
model stream are scripted.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Awaitable, Callable
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from conftest import requires_git
from kiro_crew import context as context_mod
from kiro_crew import git_coord, task_executor
from kiro_crew.task_executor import build_task_prompt
from kiro_crew.task_reporter import format_completion_summary
from kiro_crew.taskrunner import Step, StepStatus, TaskRun, TaskRunner

Turn = Callable[[Step], Awaitable[None]]
Judge = Callable[[str], dict]


@pytest.fixture(autouse=True)
def _passthrough_sandbox(_floor_monkeypatch):
    """Run git unwrapped, as ``TestGitCoord`` does (no OS sandbox in a test)."""
    _floor_monkeypatch.setattr(
        git_coord,
        "sandboxed_spawn_argv",
        lambda argv, *a, **k: (list(argv), dict(os.environ), None),
    )


async def _git_run(tmp_path: Path, *steps: Step) -> TaskRun:
    """A running run in a worktree of a repository that holds two commits."""
    repo = tmp_path / "repo"
    repo.mkdir()
    await git_coord._git(str(repo), "init")
    for name in ("seed.txt", "users_last_commit.txt"):
        (repo / name).write_text(name)
        await git_coord._git(str(repo), "add", "-A")
        await git_coord._git(str(repo), "commit", "-m", name)
    run = TaskRun(spec_path=str(tmp_path / "t.md"), spec_content="s", status="running")
    run.task_id = "one_at_a_time"
    run.agent = "agent"
    run.work_dir = str(repo)
    run.tasks = list(steps)
    await git_coord.init_workspace(run)
    assert run.git_enabled and run.branch_name
    return run


async def _execute(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    run: TaskRun,
    turn: Turn,
    judge: Judge,
    lessons: AsyncMock | None = None,
) -> list[str]:
    """Run *run*'s steps with scripted *turn* and *judge*; the review prompts, in order."""
    prompts: list[str] = []

    async def execute_task(_run, step, *_a, **_k) -> bool:
        await turn(step)
        step.status = StepStatus.PASSED
        return True

    async def review(_client, prompt, **_k) -> dict:
        prompts.append(prompt)
        return judge(prompt)

    sessions = MagicMock()
    sessions.open_task_session = AsyncMock(return_value=(object(),))
    sessions.reset = AsyncMock()
    monkeypatch.setattr(task_executor, "execute_task", execute_task)
    monkeypatch.setattr(task_executor, "stream_and_collect_json", review)
    monkeypatch.setattr(context_mod, "inherit_session_memory", AsyncMock())
    monkeypatch.setattr("kiro_crew.taskrunner.compute_memory_sized_parallel_cap", lambda _cfg: 8)
    runner = TaskRunner(sessions=sessions, auto_test=False, work_dir=tmp_path, max_parallel_steps=8)
    monkeypatch.setattr(runner, "_extract_lesson", lessons or AsyncMock())
    monkeypatch.setattr(runner, "_try_replan", AsyncMock(return_value=False))
    await runner._execute_tasks(run, "hist")
    return prompts


async def _branch_files(run: TaskRun) -> set[str]:
    listed = await git_coord._git(run.repo_root, "ls-tree", "-r", "--name-only", run.branch_name)
    return set(listed.split())


@requires_git
@pytest.mark.asyncio
async def test_a_rejected_step_never_takes_a_sibling_steps_file_with_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    names = {1: "a.txt", 2: "b.txt", 3: "c.txt"}
    run = await _git_run(
        tmp_path, *(Step(index=i, title=f"write {n}", description=n) for i, n in names.items())
    )
    running = peak = 0

    async def turn(step: Step) -> None:
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        (Path(run.work_dir) / names[step.index]).write_text("made")
        for _ in range(50):  # any step dispatched beside this one gets to write its file
            await asyncio.sleep(0)
        running -= 1

    def judge(prompt: str) -> dict:
        mine = next(n for n in names.values() if f"task 'write {n}'" in prompt)
        foreign = [n for n in names.values() if n != mine and f"+++ b/{n}" in prompt]
        return {"ok": False, "issue": f"{foreign} do not belong here"} if foreign else {"ok": True}

    await _execute(monkeypatch, tmp_path, run, turn, judge)

    assert [t.status for t in run.tasks] == [StepStatus.PASSED] * 3
    assert set(names.values()) <= await _branch_files(run)
    assert peak == 1
    await git_coord.finalize(run)


@requires_git
@pytest.mark.asyncio
@pytest.mark.parametrize("ok", [True, False])
async def test_a_step_that_changed_nothing_is_reviewed_without_someone_elses_diff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ok: bool
) -> None:
    look = Step(index=1, title="look", description="Read seed.txt. Change no file.")
    run = await _git_run(tmp_path, look)

    prompts = await _execute(
        monkeypatch, tmp_path, run, AsyncMock(), lambda _p: {"ok": ok, "issue": "not done"}
    )

    assert "There is no diff of this step" in prompts[0]
    assert "users_last_commit.txt" not in prompts[0]
    # A rejected one runs once more and, with still nothing to show, is reviewed again.
    assert len(prompts) == (1 if ok else 2)
    assert look.status is (StepStatus.PASSED if ok else StepStatus.FAILED)
    assert bool(look.resume_hint) is not ok
    await git_coord.finalize(run)


@requires_git
@pytest.mark.asyncio
async def test_a_step_that_leaves_a_tag_checked_out_is_not_taken_for_one_that_changed_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The next step's commit would land on a detached HEAD, not on the run's branch."""
    look = Step(index=1, title="look", description="check the release")
    run = await _git_run(tmp_path, look)

    async def turn(_step: Step) -> None:
        await git_coord._git(run.work_dir, "checkout", "--detach")

    prompts = await _execute(monkeypatch, tmp_path, run, turn, lambda _p: {"ok": True})

    assert prompts == [] and look.status is StepStatus.FAILED
    await git_coord.finalize(run)


@requires_git
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text, kept",
    [
        ("Write out/report.txt", True),
        ("Write {repo}/out/report.txt.", True),
        ("Save the report in `out/`", True),
        ("Find out why the report in sub/ and in . is empty", False),
    ],
)
@pytest.mark.parametrize("and_a_tracked_file", [True, False])
async def test_a_file_git_ignores_is_not_lost_when_the_step_was_asked_for_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    text: str,
    kept: bool,
    and_a_tracked_file: bool,
) -> None:
    step = Step(index=1, title="report", description="")
    run = await _git_run(tmp_path, step)
    step.description = text.format(repo=run.repo_root)
    exclude = Path(run.repo_root) / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    exclude.write_text("out/\ncache/\n")
    (Path(run.work_dir) / "sub").mkdir()
    (Path(run.work_dir) / "sub" / "tracked.txt").write_text("t")
    await git_coord._git(run.work_dir, "add", "-A")
    await git_coord._git(run.work_dir, "commit", "-m", "sub")
    # A display setting that also hides ignored paths from a plain ``git status``.
    await git_coord._git(run.repo_root, "config", "status.showUntrackedFiles", "no")

    async def turn(_step: Step) -> None:
        for name in ("out/report.txt", "sub/cache/x"):
            (Path(run.work_dir) / name).parent.mkdir(parents=True, exist_ok=True)
            (Path(run.work_dir) / name).write_text("made")
        if and_a_tracked_file:
            (Path(run.work_dir) / "seed.txt").write_text("changed")

    prompts = await _execute(monkeypatch, tmp_path, run, turn, lambda _p: {"ok": True})

    told = "deleted when the run ends:\n- out/\n- sub/cache/\n" in prompts[0]
    assert told is not and_a_tracked_file, "a step with a diff is reviewed on it"
    assert step.status is StepStatus.PASSED
    assert ("git ignores a file" in format_completion_summary(run)) is kept
    await git_coord.finalize(run)
    assert (Path(run.worktree_path) / "out" / "report.txt").exists() is kept


@requires_git
@pytest.mark.asyncio
async def test_a_step_with_no_recorded_start_is_not_shown_an_earlier_commit(
    tmp_path: Path,
) -> None:
    run = await _git_run(tmp_path, Step(index=1, title="look", description="d"))
    assert await git_coord.get_step_diff(run, run.tasks[0]) == ""
    assert await git_coord.get_step_diff(run) != ""
    await git_coord.finalize(run)


@requires_git
@pytest.mark.asyncio
async def test_a_step_that_commits_by_itself_is_reviewed_on_that_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = await _git_run(tmp_path, Step(index=1, title="commit a", description="d"))

    async def turn(_step: Step) -> None:
        for name in ("a.txt", "b.txt", "left_to_the_runner.txt"):
            (Path(run.work_dir) / name).write_text("made")
            if name != "left_to_the_runner.txt":
                await git_coord._git(run.work_dir, "add", "-A")
                await git_coord._git(run.work_dir, "commit", "-m", name)

    prompts = await _execute(monkeypatch, tmp_path, run, turn, lambda _p: {"ok": True})

    assert "+++ b/a.txt" in prompts[0] and "+++ b/b.txt" in prompts[0]
    assert "+++ b/left_to_the_runner.txt" in prompts[0]
    await git_coord.finalize(run)


@requires_git
@pytest.mark.asyncio
@pytest.mark.parametrize("second", ["done", "missing", "no verdict", "review fails"])
async def test_a_re_run_that_makes_nothing_passes_only_when_the_reviewer_agrees(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, second: str
) -> None:
    step = Step(index=1, title="write a", description="a.txt")
    run = await _git_run(tmp_path, step)
    turns: list[int] = []

    async def turn(_step: Step) -> None:
        turns.append(1)
        if len(turns) == 1:
            (Path(run.work_dir) / "a.txt").write_text("made")

    def judge(prompt: str) -> dict:
        if "## Actual Diff" in prompt:
            return {"ok": False, "issue": "wrong text"}
        if second == "review fails":
            raise RuntimeError("the review turn was cut")
        if second == "no verdict":
            return {}
        return {"ok": second == "done", "issue": "a.txt is missing"}

    lessons = AsyncMock()
    prompts = await _execute(monkeypatch, tmp_path, run, turn, judge, lessons)
    found_done = second == "done"

    assert len(turns) == 2 and len(prompts) == 2
    if not found_done:  # a passed step clears it
        assert "wrong text" in step.resume_hint and "do the whole task" in step.resume_hint
    # Only a real rejection teaches something; a review that gave no verdict does not.
    assert lessons.await_count == (1 if second == "missing" else 0)
    assert step.status is (StepStatus.PASSED if found_done else StepStatus.FAILED)
    assert run.status == ("running" if found_done else "failed")
    await git_coord.finalize(run)


@requires_git
@pytest.mark.asyncio
@pytest.mark.parametrize("second", [{"ok": True}, {"ok": False, "issue": "no test"}, {}])
@pytest.mark.parametrize("re_run", ["does nothing", "takes its own commit back"])
async def test_a_commit_of_the_first_attempt_does_not_hide_a_re_run_that_made_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, second: dict, re_run: str
) -> None:
    """The agent's own commit stays when the runner's is taken back."""
    step = Step(index=1, title="add a and its test", description="a.txt, test_a.txt")
    run = await _git_run(tmp_path, step)
    turns: list[int] = []

    async def turn(_step: Step) -> None:
        turns.append(1)
        if len(turns) == 1:
            (Path(run.work_dir) / "a.txt").write_text("made")
            await git_coord._git(run.work_dir, "add", "-A")
            await git_coord._git(run.work_dir, "commit", "-m", "a")
            (Path(run.work_dir) / "test_a.txt").write_text("made")
        elif re_run != "does nothing":
            await git_coord._git(run.work_dir, "reset", "--hard", step.start_sha)

    def judge(prompt: str) -> dict:
        return {"ok": False, "issue": "wrong"} if "+++ b/test_a.txt" in prompt else second

    prompts = await _execute(monkeypatch, tmp_path, run, turn, judge)

    assert len(turns) == 2 and len(prompts) == 2
    assert ("+++ b/a.txt" in prompts[1]) is (re_run == "does nothing")
    assert step.status is (StepStatus.PASSED if second.get("ok") else StepStatus.FAILED)
    await git_coord.finalize(run)


@requires_git
@pytest.mark.asyncio
async def test_a_re_run_that_only_detaches_head_does_not_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    step = Step(index=1, title="write a", description="a.txt")
    run = await _git_run(tmp_path, step)
    turns: list[int] = []

    async def turn(_step: Step) -> None:
        turns.append(1)
        if len(turns) == 1:
            (Path(run.work_dir) / "a.txt").write_text("made")
        else:
            await git_coord._git(run.work_dir, "checkout", "--detach")

    await _execute(monkeypatch, tmp_path, run, turn, lambda _p: {"ok": False, "issue": "wrong"})

    assert len(turns) == 2 and step.status is StepStatus.FAILED
    await git_coord.finalize(run)


@requires_git
@pytest.mark.asyncio
@pytest.mark.parametrize("second_ok", [True, False])
async def test_work_no_commit_took_does_not_hide_a_re_run_that_made_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, second_ok: bool
) -> None:
    """A hook refuses every commit, so the rejected files stay in the worktree."""
    step = Step(index=1, title="write a", description="a.txt")
    run = await _git_run(tmp_path, step)
    hook = Path(run.repo_root) / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    verdicts = iter([{"ok": False, "issue": "wrong"}, {"ok": second_ok, "issue": "wrong"}])

    async def turn(_step: Step) -> None:
        (Path(run.work_dir) / "a.txt").write_text("made")

    await _execute(monkeypatch, tmp_path, run, turn, lambda _p: next(verdicts))

    assert next(verdicts, None) is None, "the re-run has to be reviewed"
    assert step.status is (StepStatus.PASSED if second_ok else StepStatus.FAILED)
    await git_coord.finalize(run)


@requires_git
@pytest.mark.asyncio
async def test_a_rejected_commit_that_holds_a_passed_steps_work_is_not_taken_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Step 1's own commit failed, so step 2's commit took its file along."""
    one = Step(index=1, title="write a", description="a.txt")
    two = Step(index=2, title="write b", description="b.txt", depends_on=[1])
    run = await _git_run(tmp_path, one, two)
    hook = Path(run.repo_root) / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)

    async def turn(step: Step) -> None:
        if step is one:
            (Path(run.work_dir) / "a.txt").write_text("made")
        else:
            hook.unlink(missing_ok=True)
            (Path(run.work_dir) / "b.txt").write_text("made")

    of_two: list[str] = []

    def judge(prompt: str) -> dict:
        if "task 'write b'" in prompt:
            of_two.append(prompt)
        return {"ok": len(of_two) != 1, "issue": "a.txt does not belong here"}

    await _execute(monkeypatch, tmp_path, run, turn, judge)

    assert [one.status, two.status] == [StepStatus.PASSED, StepStatus.PASSED]
    assert {"a.txt", "b.txt"} <= await _branch_files(run)
    assert "a.txt does not belong here" in two.resume_hint
    assert len(of_two) == 2, "its re-run had nothing to add, so the reviewer is asked again"
    await git_coord.finalize(run)


@pytest.mark.asyncio
@pytest.mark.parametrize("branch", ["", "kirocrew/task/x"])
async def test_the_step_prompt_says_parallel_only_when_steps_run_together(
    tmp_path: Path, branch: str
) -> None:
    run = TaskRun(spec_path="/t.md", spec_content="s", branch_name=branch, git_enabled=False)
    run.tasks = [Step(index=i, title=f"S{i}", description="d") for i in (1, 2)]
    prompt = await build_task_prompt(run, run.tasks[0], 1, tmp_path)
    assert ("### Group 1 (parallel)" in prompt) is not bool(branch)
