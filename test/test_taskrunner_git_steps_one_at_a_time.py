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
import contextlib
import os
from collections.abc import Awaitable, Callable
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from conftest import requires_git
from kiro_crew import context as context_mod
from kiro_crew import git_coord, shutdown_event, task_executor, task_review_verdict
from kiro_crew.task_executor import build_task_prompt
from kiro_crew.taskrunner import Step, StepStatus, TaskRun, TaskRunner
from kiro_crew.testing.synthetic_credentials import github_classic

Turn = Callable[[Step], Awaitable[bool | None]]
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


def _ignore(run: TaskRun, *patterns: str) -> None:
    exclude = Path(run.repo_root) / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    exclude.write_text("".join(f"{pattern}\n" for pattern in patterns))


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
        if await turn(step) is False:
            return False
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
@pytest.mark.parametrize("tracked_edit", [True, False])
async def test_the_reviewer_is_asked_about_files_that_go_away_with_the_worktree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tracked_edit: bool
) -> None:
    run = await _git_run(tmp_path, Step(index=1, title="report", description="out/report.txt"))
    _ignore(run, "out/", "*.log")
    # A display setting that also hides ignored paths from a plain ``git status``.
    await git_coord._git(run.repo_root, "config", "status.showUntrackedFiles", "no")

    async def turn(_step: Step) -> None:
        (Path(run.work_dir) / "out").mkdir(exist_ok=True)
        (Path(run.work_dir) / "out" / "report.txt").write_text("made")
        (Path(run.work_dir) / "report.log").write_text("made")
        if tracked_edit:
            (Path(run.work_dir) / "seed.txt").write_text("edited")

    prompts = await _execute(monkeypatch, tmp_path, run, turn, lambda _p: {"ok": True})

    assert ("## Actual Diff" in prompts[0]) is tracked_edit
    assert "deleted when the\nrun ends:\n- report.log\n- out/\n" in prompts[0]
    assert "inside a folder listed there" in prompts[0]
    await git_coord.finalize(run)


@requires_git
@pytest.mark.asyncio
@pytest.mark.parametrize("force_add", [True, False])
async def test_a_re_run_that_leaves_the_file_ignored_is_reviewed_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, force_add: bool
) -> None:
    step = Step(index=1, title="report", description="out/report.txt and a line in seed.txt")
    run = await _git_run(tmp_path, step)
    _ignore(run, "out/")
    turns: list[int] = []

    async def turn(_step: Step) -> None:
        turns.append(1)
        (Path(run.work_dir) / "seed.txt").write_text("edited")
        (Path(run.work_dir) / "out").mkdir(exist_ok=True)
        (Path(run.work_dir) / "out" / "report.txt").write_text("made")
        if len(turns) == 2 and force_add:
            await git_coord._git(run.work_dir, "add", "-f", "out/report.txt")

    def judge(prompt: str) -> dict:
        return {"ok": "- out/\n" not in prompt, "issue": "git ignores out/report.txt"}

    prompts = await _execute(monkeypatch, tmp_path, run, turn, judge)

    assert len(turns) == 2 and len(prompts) == 2
    assert step.status is (StepStatus.PASSED if force_add else StepStatus.FAILED)
    assert ("out/report.txt" in await _branch_files(run)) is force_add
    if not force_add:
        assert "`git add -f <path>`" in step.resume_hint
        assert "nothing it did was undone" in step.resume_hint
    await git_coord.finalize(run)


@requires_git
@pytest.mark.asyncio
async def test_a_file_only_forced_into_the_index_counts_as_the_re_runs_work(
    tmp_path: Path,
) -> None:
    step = Step(index=1, title="report", description="report.txt")
    run = await _git_run(tmp_path, step)
    _ignore(run, "report.txt")
    await git_coord.mark_step_start(run, step)
    (Path(run.work_dir) / "report.txt").write_text("made")
    before = await git_coord.snapshot(run)
    assert before == step.start_tree
    await git_coord._git(run.work_dir, "add", "-f", "report.txt")

    assert not await git_coord.re_run_needs_review(run, step, before)
    await git_coord.finalize(run)


@pytest.mark.parametrize(
    ("ignored", "shown"),
    [
        ([], None),
        (None, "the list could not be read"),
        ([f"{n}.csv" for n in range(25)], "- 19.csv\n- and 5 more: run"),
    ],
)
def test_the_reviewer_is_told_what_the_list_leaves_out(
    ignored: list[str] | None, shown: str | None
) -> None:
    prompt = task_review_verdict.step_review_prompt(
        Step(index=1, title="t", description="d"), "+x", ignored
    )
    assert (shown in prompt) if shown else ("Git ignores these paths" not in prompt)


@requires_git
@pytest.mark.asyncio
async def test_what_git_cannot_tell_is_never_taken_for_done(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    step = Step(index=1, title="write a", description="a.txt")
    run = await _git_run(tmp_path, step)
    await git_coord.mark_step_start(run, step)
    before, start = await git_coord.snapshot(run), step.start_tree
    (Path(run.work_dir) / "a.txt").write_text("made")
    assert not await git_coord.re_run_needs_review(run, step, before)
    assert await git_coord.re_run_needs_review(run, step, "")
    step.start_tree = ""
    assert await git_coord.re_run_needs_review(run, step, before)

    step.start_tree = start
    monkeypatch.setattr(git_coord, "_git", AsyncMock(side_effect=RuntimeError("no git")))
    assert await git_coord.ignored_paths(run) is None
    assert await git_coord.re_run_needs_review(run, step, before)
    assert await git_coord.left_run_branch(run, step)


@requires_git
@pytest.mark.asyncio
async def test_a_snapshot_leaves_an_open_merge_conflict_as_it_is(tmp_path: Path) -> None:
    run = await _git_run(tmp_path, Step(index=1, title="merge", description="d"))
    seed = Path(run.work_dir) / "seed.txt"
    for branch, text in (("side", "theirs"), (run.branch_name, "ours")):
        await git_coord._git(
            run.work_dir, "checkout", *(["-b"] if text == "theirs" else []), branch
        )
        seed.write_text(text)
        await git_coord._git(run.work_dir, "commit", "-am", text)
    with pytest.raises(RuntimeError):
        await git_coord._git(run.work_dir, "merge", "side")
    unmerged = await git_coord._git(run.work_dir, "ls-files", "-u")

    assert unmerged and await git_coord.snapshot(run)

    assert await git_coord._git(run.work_dir, "ls-files", "-u") == unmerged
    git_dir = Path((await git_coord._git(run.work_dir, "rev-parse", "--absolute-git-dir")).strip())
    assert not list(git_dir.glob("*.kirocrew-*"))
    await git_coord.finalize(run)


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
@pytest.mark.parametrize("attempt", [1, 2])
@pytest.mark.parametrize("edits", [True, False])
async def test_a_step_that_leaves_the_runs_branch_ends_the_run_and_a_retry_gets_past_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, attempt: int, edits: bool
) -> None:
    step = Step(index=1, title="write a", description="a.txt")
    after = Step(index=2, title="write b", description="b.txt")
    run = await _git_run(tmp_path, step, after)
    turns: list[int] = []

    async def turn(at: Step) -> None:
        assert at is step, "a later step ran in a folder that left the run's branch"
        turns.append(1)
        if len(turns) == attempt:
            await git_coord._git(run.work_dir, "checkout", "--detach")
        if edits or len(turns) != attempt:
            (Path(run.work_dir) / "a.txt").write_text(f"made {len(turns)}")

    prompts = await _execute(
        monkeypatch, tmp_path, run, turn, lambda _p: {"ok": False, "issue": "wrong"}
    )

    assert len(turns) == attempt and len(prompts) == attempt - 1
    assert (step.status, after.status) == (StepStatus.FAILED, StepStatus.PENDING)
    assert run.status == "failed" and run.worktree_path in run.error
    assert not run.commit_hashes
    assert await _branch_files(run) == {"seed.txt", "users_last_commit.txt"}
    kept = run.worktree_path
    await git_coord.finalize(run)
    listed = await git_coord._git(run.repo_root, "worktree", "list", "--porcelain")

    runner = TaskRunner(sessions=MagicMock(), work_dir=tmp_path)
    assert await runner._ensure_resumable_workspace(run, "retry")

    assert run.work_dir == run.worktree_path != kept
    assert not (Path(run.worktree_path) / "a.txt").exists()
    await git_coord.finalize(run)
    assert not Path(run.worktree_path).exists()
    # What the step left is as it was, its registration and its detached HEAD included.
    assert (Path(kept) / "a.txt").exists() is edits
    assert await git_coord._git(run.repo_root, "worktree", "list", "--porcelain") == listed


def _detach(run: TaskRun) -> None:
    """``git checkout --detach``, without an event loop."""
    pointer = (Path(run.work_dir) / ".git").read_text().partition("gitdir: ")[2].strip()
    ref = Path(run.repo_root) / ".git" / "refs" / "heads" / run.branch_name
    (Path(run.work_dir) / pointer / "HEAD").write_text(ref.read_text())


@requires_git
@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["pause", "cancel", "review"])
async def test_a_folder_off_the_runs_branch_is_kept_whatever_ends_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    step = Step(index=1, title="write a", description="a.txt")
    after = Step(index=2, title="write b", description="b.txt")
    # A cancel goes through to the driver when the step runs on its own.
    run = await _git_run(tmp_path, *([step] if how == "cancel" else [step, after]))
    turns: list[int] = []

    async def turn(at: Step) -> bool:
        turns.append(at.index)
        (Path(run.work_dir) / "a.txt").write_text("made")
        if how != "review":
            _detach(run)
        if how == "cancel":
            raise asyncio.CancelledError
        if how == "pause":
            step.status, run.status = StepStatus.PENDING, "paused"
        return how != "pause"

    def judge(_prompt: str) -> dict:
        _detach(run)
        return {"ok": True}

    with contextlib.suppress(asyncio.CancelledError):
        await _execute(monkeypatch, tmp_path, run, turn, judge)
        assert how != "cancel"

    assert turns == [1] and after.status is StepStatus.PENDING
    if how == "review":
        assert run.status == "failed" and f'"{after.title}" did not start' in run.error
    runner = TaskRunner(sessions=MagicMock(), work_dir=tmp_path)
    saved = AsyncMock()
    monkeypatch.setattr(runner, "_apersist_runs", saved)
    await runner._finalize_git(run)
    assert (Path(run.worktree_path) / "a.txt").exists()
    assert run.error.count(run.worktree_path) == 1
    assert saved.await_count == (0 if how == "review" else 1)


def _fail_head_read(monkeypatch: pytest.MonkeyPatch, nth: int, then: Callable[[], None]) -> None:
    """git fails at its *nth* question about ``HEAD``, as when a signal ends it."""
    real_git, asked = git_coord._git, []

    async def once(work_dir: str, *args: str, **kwargs: object) -> str:
        if args[0] == "symbolic-ref":
            asked.append(args)
            if len(asked) == nth:
                then()
                raise RuntimeError("git symbolic-ref failed: ")
        return await real_git(work_dir, *args, **kwargs)

    monkeypatch.setattr(git_coord, "_git", once)


@requires_git
@pytest.mark.asyncio
@pytest.mark.parametrize("nth", [2, 3], ids=["before the commit", "before the next step"])
async def test_a_folder_an_error_names_is_kept_when_git_failed_only_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, nth: int
) -> None:
    a = Step(index=1, title="write a", description="a.txt")
    b = Step(index=2, title="write b", description="b.txt")
    run = await _git_run(tmp_path, a, b)
    _fail_head_read(monkeypatch, nth, lambda: None)

    async def turn(at: Step) -> None:
        (Path(run.work_dir) / f"{'ab'[at.index - 1]}.txt").write_text("made")

    await _execute(monkeypatch, tmp_path, run, turn, lambda _p: {"ok": True})

    assert run.status == "failed" and run.worktree_path in run.error
    assert b.status is StepStatus.PENDING
    runner = TaskRunner(sessions=MagicMock(), work_dir=tmp_path)
    runner._runs[run.task_id] = run
    await runner._apersist_runs()
    await runner._finalize_git(run)
    assert (Path(run.worktree_path) / "a.txt").exists()

    # A retry after a restart ends with finalize too, also when it fails again.
    again = TaskRunner(sessions=MagicMock(), work_dir=tmp_path)
    again._load_runs()
    run = again._runs[run.task_id]
    assert await again._ensure_resumable_workspace(run, "retry")
    await again._finalize_git(run)
    assert (Path(run.worktree_path) / "a.txt").exists()

    # The next commit takes what is there, so the folder can go.
    await git_coord.commit_step(run, run.tasks[0])
    await again._finalize_git(run)
    assert not Path(run.worktree_path).exists()
    assert "a.txt" in await _branch_files(run)


@requires_git
@pytest.mark.asyncio
@pytest.mark.parametrize("nth", [2, 3], ids=["before the commit", "before the next step"])
async def test_a_gateway_stop_that_ends_git_leaves_the_run_to_the_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, nth: int
) -> None:
    a = Step(index=1, title="write a", description="a.txt")
    b = Step(index=2, title="write b", description="b.txt")
    run = await _git_run(tmp_path, a, b)
    _fail_head_read(monkeypatch, nth, shutdown_event.set)
    turns: list[int] = []

    async def turn(at: Step) -> None:
        turns.append(at.index)
        (Path(run.work_dir) / f"{'ab'[at.index - 1]}.txt").write_text("made")

    try:
        await _execute(monkeypatch, tmp_path, run, turn, lambda _p: {"ok": True})
    finally:
        shutdown_event.clear()

    assert run.status == "running" and run.error == ""
    assert turns == [1] and b.status is StepStatus.PENDING
    assert (Path(run.worktree_path) / "a.txt").exists()

    stopped = TaskRunner(sessions=MagicMock(), work_dir=tmp_path)
    stopped._runs[run.task_id] = run
    await stopped._apersist_runs()
    started = TaskRunner(sessions=MagicMock(), work_dir=tmp_path)
    started._load_runs()
    run = started._runs[run.task_id]
    assert run.status == "paused"
    assert await started._ensure_resumable_workspace(run, "resume")
    for step in run.tasks:  # as ``execute_plan`` does
        if step.status is not StepStatus.PASSED:
            step.status = StepStatus.PENDING
    run.status = "running"
    await _execute(monkeypatch, tmp_path, run, turn, lambda _p: {"ok": True})
    assert [step.status for step in run.tasks] == [StepStatus.PASSED] * 2
    assert turns == ([1, 1, 2] if nth == 2 else [1, 2])
    assert {"a.txt", "b.txt"} <= await _branch_files(run)
    await git_coord.finalize(run)


@requires_git
@pytest.mark.asyncio
async def test_a_retry_names_the_folder_that_has_the_runs_branch(tmp_path: Path) -> None:
    run = await _git_run(tmp_path, Step(index=1, title="write a", description="a.txt"))
    _detach(run)
    elsewhere = tmp_path / "elsewhere"
    await git_coord._git(run.repo_root, "worktree", "add", str(elsewhere), run.branch_name)
    runner = TaskRunner(sessions=MagicMock(), work_dir=tmp_path)

    assert not await runner._ensure_resumable_workspace(run, "retry")

    assert run.status == "failed" and "could not be restored before retry" in run.error
    assert run.error.endswith(
        f"its branch {run.branch_name} is checked out in {elsewhere.as_posix()}"
    )


@requires_git
@pytest.mark.asyncio
async def test_what_git_printed_on_a_failed_retry_is_not_repeated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A checkout filter's output is part of what git says: not for the error, nor the log."""
    run = await _git_run(tmp_path, Step(index=1, title="write a", description="a.txt"))
    await git_coord.finalize(run)
    token = github_classic()
    attributes = Path(run.repo_root) / ".git" / "info" / "attributes"
    attributes.parent.mkdir(exist_ok=True)
    attributes.write_text("* filter=remote\n")
    for key, value in (("required", "true"), ("smudge", f"echo cannot use {token} >&2; exit 1 #")):
        await git_coord._git(run.repo_root, "config", f"filter.remote.{key}", value)
    runner = TaskRunner(sessions=MagicMock(), work_dir=tmp_path)
    notified = AsyncMock()
    monkeypatch.setattr(runner, "_notify", notified)

    assert not await runner._ensure_resumable_workspace(run, "retry")

    assert run.error.endswith("could not be restored before retry")
    assert notified.await_args.args[1] == "Workspace could not be restored"
    assert f"run {run.task_id}: its worktree could not be added" in caplog.text
    assert "cannot use" not in caplog.text and token not in caplog.text


@requires_git
@pytest.mark.asyncio
@pytest.mark.parametrize("ignored", [[], ["report.csv"], None])
async def test_a_review_that_gives_no_verdict_fails_a_step_that_left_ignored_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ignored: list[str] | None
) -> None:
    step = Step(index=1, title="write a", description="a.txt")
    run = await _git_run(tmp_path, step)
    monkeypatch.setattr(git_coord, "ignored_paths", AsyncMock(return_value=ignored))

    async def turn(_step: Step) -> None:
        (Path(run.work_dir) / "a.txt").write_text("made")

    await _execute(monkeypatch, tmp_path, run, turn, lambda _p: {})

    assert step.status is (StepStatus.PASSED if ignored == [] else StepStatus.FAILED)
    await git_coord.finalize(run)


@requires_git
@pytest.mark.asyncio
async def test_only_the_sandboxed_git_reads_the_index_for_a_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A step can make its index a link to a file that only the gateway may read."""
    run = await _git_run(tmp_path, Step(index=1, title="t", description="d"))
    index = Path((await git_coord._git(run.work_dir, "rev-parse", "--git-path", "index")).strip())
    index = Path(run.work_dir) / index
    private = tmp_path / "private"
    private.write_text("only for the gateway")
    index.unlink()
    index.symlink_to(private)
    real_git, copies = git_coord._git, []

    async def sandboxed(work_dir: str, *args: str, **kwargs: object) -> str:
        if "copy-index" in args:
            copies.append(args)
            raise RuntimeError("cp: Permission denied")
        return await real_git(work_dir, *args, **kwargs)

    monkeypatch.setattr(git_coord, "_git", sandboxed)

    assert await git_coord.snapshot(run) == ""
    assert len(copies) == 1
    assert not list(index.parent.glob("*.kirocrew-*"))


@requires_git
@pytest.mark.asyncio
@pytest.mark.parametrize("second_ok", [True, False])
async def test_a_re_run_back_at_the_files_the_step_began_with_is_reviewed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, second_ok: bool
) -> None:
    """The step began with a file no commit had taken, so its start is not a commit."""
    step = Step(index=1, title="write b", description="b.txt")
    run = await _git_run(tmp_path, step)
    earlier = Step(index=2, title="write a", description="a.txt", status=StepStatus.PASSED)
    earlier.uncommitted_work = earlier.commit_failed = True
    run.tasks.append(earlier)
    (Path(run.work_dir) / "a.txt").write_text("made")
    turns: list[int] = []

    async def turn(_step: Step) -> None:
        turns.append(1)
        b = Path(run.work_dir) / "b.txt"
        b.write_text("made") if len(turns) == 1 else b.unlink()

    prompts = await _execute(
        monkeypatch, tmp_path, run, turn, lambda _p: {"ok": second_ok and len(turns) == 2}
    )

    assert len(prompts) == 2
    assert step.status is (StepStatus.PASSED if second_ok else StepStatus.FAILED)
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
    assert ("Stay on the git branch `kirocrew/task/x` in this directory" in prompt) is bool(branch)


@requires_git
@pytest.mark.asyncio
async def test_a_step_that_cannot_start_off_the_branch_says_why(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    steps = [Step(index=n, title=f"write {n}", description="d") for n in (1, 2)]
    steps[1].depends_on = [1]
    run = await _git_run(tmp_path, *steps)
    notices: list[tuple[str, str]] = []

    async def notify(_self, title: str, body: str, run: TaskRun | None = None) -> None:
        notices.append((title, body))

    monkeypatch.setattr(TaskRunner, "_notify", notify)
    save = TaskRunner._apersist_runs

    async def leave_the_branch_after_step_1(self) -> None:
        # The save at the end of a step's group: past every check of that step.
        await save(self)
        if run.tasks[0].status is StepStatus.PASSED and run.status == "running":
            await git_coord._git(run.work_dir, "checkout", "-B", "elsewhere")

    monkeypatch.setattr(TaskRunner, "_apersist_runs", leave_the_branch_after_step_1)

    async def turn(step: Step) -> None:
        (Path(run.work_dir) / f"{step.index}.txt").write_text("made")

    await _execute(monkeypatch, tmp_path, run, turn, lambda _p: {"ok": True})

    assert (run.status, steps[1].status) == ("failed", StepStatus.PENDING)
    assert run.error == (
        'Restart this run to do its tasks again. "write 2" did not start. '
        f"Git did not find the run's folder on the branch {run.branch_name}. "
        f"Work that is not on that branch is in {run.worktree_path}"
    )
    assert ("Error: Task failed", run.error) in notices
    assert "1.txt" in await _branch_files(run)
