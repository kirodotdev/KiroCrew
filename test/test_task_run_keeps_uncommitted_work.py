"""A git run keeps its worktree while it holds a passed step's work that no commit took.

The runs are the real ``TaskRunner.execute_plan`` on a real repository; only the
step's model turn (``task_executor.execute_task``) and the reviewer's reply
(``task_executor.stream_and_collect_json``) are stubbed. Steps run one after
another, and nothing pins the number of steps.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from taskrunner_helpers import _GENEROUS_DEADLINE, _make_mock_sessions

from conftest import requires_git
from kiro_crew import git_coord, task_executor
from kiro_crew.taskrunner import Step, StepStatus, TaskRun, TaskRunner
from kiro_crew.workflows.service import WorkflowService

_REFUSE_ALL = "#!/bin/sh\necho 'refused by the pre-commit hook' >&2\nexit 1\n"
_REFUSE_WHILE_BLOCKED = "#!/bin/sh\nif [ -e BLOCK ]; then echo 'BLOCK present' >&2; exit 1; fi\n"


@pytest.fixture(autouse=True)
def _passthrough_sandbox(_floor_monkeypatch):
    """Run the real git unwrapped, as test_taskrunner_completion_folder does."""
    _floor_monkeypatch.setattr(
        git_coord,
        "sandboxed_spawn_argv",
        lambda argv, *a, **k: (list(argv), dict(os.environ), None),
    )


async def _git(cwd: Path | str, *args: str) -> str:
    return await git_coord._git(str(cwd), *args)


async def _repo(root: Path, hook: str = "") -> Path:
    repo = root / "shop"
    repo.mkdir()
    await _git(repo, "init", "-b", "main")
    await _git(repo, "config", "user.email", "runner@example.invalid")
    await _git(repo, "config", "user.name", "runner")
    (repo / "README.md").write_text("# shop\n", encoding="utf-8")
    await _git(repo, "add", "-A")
    await _git(repo, "commit", "-m", "initial")
    if hook:
        path = repo / ".git" / "hooks" / "pre-commit"
        path.parent.mkdir(exist_ok=True)
        path.write_text(hook, encoding="utf-8", newline="\n")
        path.chmod(0o755)
    return repo


def _turn(writes: dict[tuple[int, int], dict[str, str | None]], ask: bool = False):
    """The step's model turn: ``writes[(step, attempt)]`` maps a file to its text (None deletes)."""
    attempts: dict[int, int] = {}

    async def _execute_task(project, task, *_a, **_k) -> bool:
        attempts[task.index] = attempts.get(task.index, 0) + 1
        for name, text in writes.get((task.index, attempts[task.index]), {}).items():
            path = Path(project.work_dir) / name
            if text is None:
                path.unlink()
            else:
                # newline="\n": a text write on Windows stores \r\n, and a test compares
                # the bytes the commit took.
                path.write_text(text, encoding="utf-8", newline="\n")
        task.result = f"step {task.index} done"
        if ask:
            # A reply that ends with an ask: execute_task pauses the run on it.
            task.result += "\n\nWhich name should the cart use?\n[OPTIONS: cart | basket]"
            await task_executor._pause_on_options(project, task, AsyncMock())
            return False
        return True

    return _execute_task


_APPROVE = {"ok": True}
_REJECT = {"ok": False, "issue": "the cart needs a total"}


async def _finish(monkeypatch, root: Path, steps, turn, *, hook: str = "", review=_APPROVE):
    repo = await _repo(root, hook)
    base = (await _git(repo, "rev-parse", "HEAD")).strip()
    sessions = _make_mock_sessions()
    sessions.get_or_create = AsyncMock(return_value=(MagicMock(), True, False))
    runner = TaskRunner(
        sessions=sessions,
        auto_test=False,
        work_dir=repo,
        workflow_service=WorkflowService(sessions=sessions, persist=False),
    )
    runner._decompose = AsyncMock(return_value=steps)
    run = await runner.plan("build the shop")
    notes: list[tuple[str, str]] = []

    async def _notify(title: str, body: str = "", **_kw: object) -> None:
        notes.append((title, body))

    runner._notify = _notify  # type: ignore[method-assign]
    monkeypatch.setattr(task_executor, "execute_task", turn)
    answers = {"side_effect": review} if isinstance(review, list) else {"return_value": review}
    monkeypatch.setattr(task_executor, "stream_and_collect_json", AsyncMock(**answers))
    await runner.execute_plan(run.task_id)
    await asyncio.wait_for(runner._tasks[run.task_id], timeout=_GENEROUS_DEADLINE)
    assert run.branch_name, "the run did not get a worktree; nothing to check"
    done = [body for title, body in notes if title == "Task completed"]
    return run, base, done


def _one_step() -> list[Step]:
    return [Step(index=1, title="Add the cart", description="write cart.py")]


def _two_steps() -> list[Step]:
    return [
        Step(index=1, title="Add the cart", description="write cart.py"),
        Step(index=2, title="Add the checkout", description="write checkout.py", depends_on=[1]),
    ]


def _assert_mains_notice(run: TaskRun, done: str) -> None:
    """The notice is the one main writes for this run, its elapsed line aside."""
    lines = done.splitlines()
    assert lines[1].startswith("Elapsed: "), done
    n = len(run.tasks)
    assert [lines[0], *lines[2:]] == [
        f"**{n}/{n}** tasks passed",
        f"0/{n} verified · {n} not run",
        f"Folder: `{run.repo_root}`",
        f"Branch: `{run.branch_name}`",
        "",
        "**Tasks:**",
        *(f"  Passed {t.title}" for t in run.tasks),
    ]


@requires_git
@pytest.mark.asyncio
async def test_a_step_whose_commit_fails_leaves_its_work_in_the_kept_worktree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    turn = _turn({(1, 1): {"cart.py": "CART = []\n"}})
    run, base, _done = await _finish(monkeypatch, tmp_path, _one_step(), turn, hook=_REFUSE_ALL)

    assert run.status == "completed"
    assert [t.status for t in run.tasks] == [StepStatus.PASSED] * len(run.tasks)
    worktree = Path(run.worktree_path)
    assert worktree.is_dir(), "the run removed the only folder that holds the step's work"
    assert (worktree / "cart.py").read_text(encoding="utf-8") == "CART = []\n"
    assert "cart.py" in await _git(worktree, "status", "--porcelain")
    assert (await _git(run.repo_root, "rev-parse", run.branch_name)).strip() == base


@requires_git
@pytest.mark.asyncio
async def test_the_notice_names_the_kept_folder_and_says_the_work_is_uncommitted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    turn = _turn({(1, 1): {"cart.py": "CART = []\n"}})
    run, _base, done = await _finish(monkeypatch, tmp_path, _one_step(), turn, hook=_REFUSE_ALL)

    assert len(done) == 1, done
    lines = done[0].splitlines()
    named = f"Folder: `{run.worktree_path}`"
    assert named in lines, done[0]
    at = lines.index(named)
    assert lines[at + 1 : at + 3] == [
        "Worktree kept: it holds a step's uncommitted work or a nested git repository,"
        " which the branch does not",
        f"Branch: `{run.branch_name}` (checked out in that folder)",
    ]
    assert (Path(run.worktree_path) / "cart.py").is_file()


@requires_git
@pytest.mark.asyncio
async def test_a_review_rerun_whose_commit_fails_keeps_its_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The first attempt commits; the review sends it back, the commit is reverted,
    # and the hook refuses the re-run's commit.
    turn = _turn(
        {(1, 1): {"cart.py": "CART = []\n"}, (1, 2): {"cart.py": "CART = [0]\n", "BLOCK": ""}}
    )
    run, _base, done = await _finish(
        monkeypatch,
        tmp_path,
        _one_step(),
        turn,
        hook=_REFUSE_WHILE_BLOCKED,
        review=[_REJECT, _APPROVE],
    )

    assert run.status == "completed"
    worktree = Path(run.worktree_path)
    assert worktree.is_dir(), "the run removed the only folder that holds the re-run's work"
    assert (worktree / "cart.py").read_text(encoding="utf-8") == "CART = [0]\n"
    assert f"Folder: `{run.worktree_path}`" in done[0].splitlines()


@requires_git
@pytest.mark.asyncio
@pytest.mark.parametrize("reply", [{}, {"issue": "the check still fails"}, {"ok": "maybe"}])
async def test_a_changed_re_run_does_not_pass_on_a_reply_with_no_readable_ok(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reply: dict
) -> None:
    turn = _turn({(1, 1): {"cart.py": "CART = []\n"}, (1, 2): {"cart.py": "CART = [0]\n"}})
    run, _base, _done = await _finish(
        monkeypatch, tmp_path, _one_step(), turn, review=[_REJECT, reply]
    )
    # No later step has a scripted review, so only a pass here could complete the run.
    assert run.status == "failed"


@requires_git
@pytest.mark.asyncio
async def test_a_new_file_no_commit_took_is_kept_where_status_hides_untracked_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def turn(project, task, *_a, **_k) -> bool:
        # The repository hides untracked files from `git status`, and a stale index
        # lock makes the step's `git add -A` fail, so its new file stays untracked.
        work = Path(project.work_dir)
        await _git(work, "config", "status.showUntrackedFiles", "no")
        (work / "cart.py").write_text("CART = []\n", encoding="utf-8", newline="\n")
        git_dir = (await _git(work, "rev-parse", "--absolute-git-dir")).strip()
        (Path(git_dir) / "index.lock").write_text("", encoding="utf-8")
        task.result = "step 1 done"
        return True

    run, _base, _done = await _finish(monkeypatch, tmp_path, _one_step(), turn)

    assert run.status == "completed"
    worktree = Path(run.worktree_path)
    assert worktree.is_dir(), "the run removed the only folder that holds the step's new file"
    assert (worktree / "cart.py").read_text(encoding="utf-8") == "CART = []\n"
    assert await _git(worktree, "status", "--porcelain") == ""  # the repository's own view


@requires_git
@pytest.mark.asyncio
async def test_a_run_whose_commits_succeed_removes_its_worktree_and_notice_is_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    turn = _turn({(1, 1): {"cart.py": "CART = []\n"}})
    run, _base, done = await _finish(monkeypatch, tmp_path, _one_step(), turn)

    assert run.status == "completed"
    assert not Path(run.worktree_path).exists()
    assert (await _git(run.repo_root, "show", f"{run.branch_name}:cart.py")) == "CART = []\n"
    assert len(done) == 1, done
    _assert_mains_notice(run, done[0])


@requires_git
@pytest.mark.asyncio
async def test_a_failed_commit_a_later_commit_takes_still_removes_the_worktree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Step 1's commit is refused; step 2 lifts the block, and its commit takes both steps' work.
    turn = _turn(
        {
            (1, 1): {"cart.py": "CART = []\n", "BLOCK": ""},
            (2, 1): {"checkout.py": "PAID = False\n", "BLOCK": None},
        }
    )
    run, _base, done = await _finish(
        monkeypatch, tmp_path, _two_steps(), turn, hook=_REFUSE_WHILE_BLOCKED
    )

    assert run.status == "completed"
    assert not Path(run.worktree_path).exists()
    for name in ("cart.py", "checkout.py"):
        assert await _git(run.repo_root, "show", f"{run.branch_name}:{name}")
    _assert_mains_notice(run, done[0])


@requires_git
@pytest.mark.asyncio
async def test_a_paused_step_with_no_failed_commit_still_loses_its_worktree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    turn = _turn({(1, 1): {"draft.py": "DRAFT = 1\n"}}, ask=True)
    run, _base, done = await _finish(monkeypatch, tmp_path, _one_step(), turn)

    assert run.status == "paused"
    assert done == []
    assert not Path(run.worktree_path).exists(), "a paused step's edits go with the worktree"


def _steps_run(folder: Path, *steps: Step) -> TaskRun:
    where = str(folder)
    return TaskRun(
        spec_path="", spec_content="s", work_dir=where, worktree_path=where, tasks=[*steps]
    )


@requires_git
@pytest.mark.asyncio
async def test_a_failed_commit_marks_its_step_and_the_next_commit_clears_it(
    tmp_path: Path,
) -> None:
    # No commit to compare with yet: the commit raises while the folder holds nothing.
    (empty := tmp_path / "empty").mkdir()
    await _git(empty, "init", "-b", "main")
    (step,) = _one_step()
    with pytest.raises(RuntimeError):
        await git_coord.commit_step(_steps_run(empty, step), step)
    assert step.uncommitted_work is False
    repo = await _repo(tmp_path, _REFUSE_WHILE_BLOCKED)
    cart, checkout = _two_steps()
    run = _steps_run(repo, cart, checkout)
    (repo / "BLOCK").write_text("", encoding="utf-8")
    with pytest.raises(RuntimeError):
        await git_coord.commit_step(run, cart)
    assert cart.uncommitted_work is True
    assert git_coord.keeps_worktree(run) is False, "only a step that passed counts"
    cart.status = StepStatus.PASSED
    assert git_coord.keeps_worktree(run) is True
    # `git add -A` stages every change: a commit that succeeds, or finds nothing
    # to commit, leaves no step's work uncommitted.
    (repo / "BLOCK").unlink()
    (repo / "checkout.py").write_text("PAID = False\n", encoding="utf-8")
    assert await git_coord.commit_step(run, checkout)
    assert cart.uncommitted_work is False and git_coord.keeps_worktree(run) is False
    cart.uncommitted_work = True
    assert await git_coord.commit_step(run, checkout) == ""
    assert cart.uncommitted_work is False
    # A status that cannot be read counts as a change; no worktree, nothing to keep.
    run.work_dir = run.worktree_path = str(tmp_path / "gone")
    with pytest.raises(OSError):
        await git_coord.commit_step(run, checkout)
    assert checkout.uncommitted_work is True
    checkout.status = StepStatus.PASSED
    run.worktree_path = ""
    assert git_coord.keeps_worktree(run) is False


@requires_git
@pytest.mark.asyncio
async def test_two_steps_of_one_level_commit_one_after_the_other(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Steps of one level share the worktree. While the first is inside its commit, the
    # second writes its file and starts its own commit: it has to wait its turn, or its
    # `git add` meets the first one's index lock and the first one's success clears a
    # mark for a file that commit never staged.
    repo = await _repo(tmp_path)
    cart, checkout = _two_steps()
    run = _steps_run(repo, cart, checkout)
    (repo / "cart.py").write_text("CART = []\n", encoding="utf-8", newline="\n")
    real_git, real_own = git_coord._git, git_coord._git_runs_in_own_worktree
    calls: list[str] = []
    start_second, second_entered = asyncio.Event(), asyncio.Event()

    def _who() -> str:
        task = asyncio.current_task()
        return task.get_name() if task else ""

    def _own(project: TaskRun) -> bool:
        if _who() == "checkout":
            second_entered.set()
        return real_own(project)

    async def _recording_git(work_dir: str, *args: str, **kwargs: str) -> str:
        calls.append(_who())
        if _who() == "cart" and args[0] == "commit":
            (repo / "checkout.py").write_text("PAID = False\n", encoding="utf-8", newline="\n")
            start_second.set()
            await second_entered.wait()
        return await real_git(work_dir, *args, **kwargs)

    async def _second() -> str:
        await start_second.wait()
        return await git_coord.commit_step(run, checkout)

    monkeypatch.setattr(git_coord, "_git", _recording_git)
    monkeypatch.setattr(git_coord, "_git_runs_in_own_worktree", _own)
    first = asyncio.create_task(git_coord.commit_step(run, cart), name="cart")
    # A first commit that fails before its `git commit` still lets the second one start.
    first.add_done_callback(lambda _task: start_second.set())
    second = asyncio.create_task(_second(), name="checkout")
    shas = await asyncio.wait_for(
        asyncio.gather(first, second, return_exceptions=True), timeout=_GENEROUS_DEADLINE
    )

    assert calls == sorted(calls), "the second step's git calls ran inside the first one's commit"
    assert run.commit_hashes == shas
    names = [await real_git(str(repo), "show", "--name-only", "--format=", sha) for sha in shas]
    assert [n.split() for n in names] == [["cart.py"], ["checkout.py"]]
    assert not cart.uncommitted_work and not checkout.uncommitted_work
    assert await real_git(str(repo), "status", "--porcelain", "--untracked-files=all") == ""


def test_the_mark_survives_a_restart_and_is_left_out_when_unset(tmp_path: Path) -> None:
    runner = TaskRunner(sessions=MagicMock(), auto_test=False, work_dir=tmp_path)
    run = TaskRun(spec_path="", spec_content="s", task_id="kept", status="completed")
    run.tasks = _two_steps()
    for step in run.tasks:
        step.status = StepStatus.PASSED
    run.tasks[0].uncommitted_work = run.tasks[0].commit_failed = True
    runner._runs[run.task_id] = run
    runner._persist_runs()

    rows = json.loads(runner._runs_path().read_text(encoding="utf-8"))
    details = rows[0]["task_details"]
    assert details[0].get("uncommitted_work") is True
    assert "uncommitted_work" not in details[1] and "commit_failed" not in details[1]
    assert details[0].get("commit_failed") is True
    reloaded = TaskRunner(sessions=MagicMock(), auto_test=False, work_dir=tmp_path)
    reloaded._load_runs()
    assert [t.uncommitted_work for t in reloaded._runs["kept"].tasks] == [True, False]
    assert [t.commit_failed for t in reloaded._runs["kept"].tasks] == [True, False]


def test_a_row_saved_before_the_failed_commit_flag_reads_its_mark_as_a_failed_commit(
    tmp_path: Path,
) -> None:
    """A nested repository's mark is saved with the flag off, so it stays a mark only."""
    runner = TaskRunner(sessions=MagicMock(), auto_test=False, work_dir=tmp_path)
    run = TaskRun(spec_path="", spec_content="s", task_id="kept", status="paused")
    run.tasks = _two_steps()
    for step in run.tasks:
        step.status = StepStatus.PASSED
        step.uncommitted_work = True
    runner._runs[run.task_id] = run
    runner._persist_runs()

    path = runner._runs_path()
    rows = json.loads(path.read_text(encoding="utf-8"))
    assert [d["commit_failed"] for d in rows[0]["task_details"]] == [False, False]
    del rows[0]["task_details"][0]["commit_failed"]
    path.write_text(json.dumps(rows), encoding="utf-8")
    reloaded = TaskRunner(sessions=MagicMock(), auto_test=False, work_dir=tmp_path)
    reloaded._load_runs()
    assert [t.commit_failed for t in reloaded._runs["kept"].tasks] == [True, False]
