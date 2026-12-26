"""A passed step's files survive when the step put them in a git repository of their own.

``git add -A`` records a folder that is a repository with a commit as one pointer (a
gitlink, mode 160000), so the run's branch holds none of its files and the run's worktree
is their only copy. The runs are the real ``TaskRunner`` on real repositories; only the
model's turns are stand-ins. A file counts as kept wherever a person could still get it:
anywhere on disk, or in a commit of the run's branch in the user's repository.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from conftest import make_dir_link, requires_git
from kiro_crew import git_coord
from kiro_crew.atomic_write import rename_with_retry
from kiro_crew.providers.base import LLMEvent
from kiro_crew.taskrunner import Task, TaskRunner
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = requires_git

FILES = 20


@pytest.fixture(autouse=True)
def _passthrough_sandbox(_floor_monkeypatch):
    """Run the real git unwrapped, as test_task_run_keeps_uncommitted_work does."""
    _floor_monkeypatch.setattr(
        git_coord,
        "sandboxed_spawn_argv",
        lambda argv, *a, **k: (list(argv), dict(os.environ), None),
    )


def git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-c", "user.name=runner", "-c", "user.email=runner", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    return done.stdout


def _user_repo(root: Path) -> Path:
    repo = root / "shop"
    repo.mkdir(parents=True)
    git(repo, "init", "-b", "main")
    # Identity for the runner's own commits, which use the repository's config.
    git(repo, "config", "user.name", "runner")
    git(repo, "config", "user.email", "runner")
    (repo / "README.md").write_text("# shop\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "initial")
    return repo


@dataclass
class Outcome:
    seen_by_step2: int = -1  # step 1 files on disk when step 2's last attempt began
    status_after_stop: str = ""
    status: str = ""
    step_status: list[str] = field(default_factory=list)
    kept: set[str] = field(default_factory=set)  # on disk or on the run's branch, at the end
    notices: list[tuple[str, str]] = field(default_factory=list)

    def kept_of(self, step: int) -> int:
        return sum(1 for name in self.kept if name.startswith(f"step{step}_"))


async def run_scenario(root: Path, *, nested: bool, stop: str, steps: int = 2) -> Outcome:
    """Run a plan in a user's repository; *stop* is none, pause, cancel or fail.

    Step 1 writes ``newapp/`` (a repository with a commit of its own when *nested*).
    Step 2, when the plan has it, is stopped once and the run is then resumed (pause,
    cancel) or retried from step 2 (fail).
    """
    out = Outcome()
    repo = _user_repo(root)
    step2_started = asyncio.Event()
    stopped = False  # True once the stop has happened; step 2 then does its work

    async def step1(app: Path) -> None:
        app.mkdir()
        for i in range(FILES):
            (app / f"step1_{i}.txt").write_text(f"step 1 file {i}\n", encoding="utf-8")
        if nested:
            git(app, "init", "-b", "main")
            git(app, "add", "-A")
            git(app, "commit", "-m", "scaffold newapp")

    async def step2(app: Path) -> None:
        if stop != "none" and not stopped:
            step2_started.set()
            if stop == "fail":
                raise RuntimeError("step 2 broke")
            await asyncio.Event().wait()  # until pause() or cancel() cancels the driver
        out.seen_by_step2 = len(list(app.glob("step1_*"))) if app.is_dir() else 0
        app.mkdir(exist_ok=True)
        for i in range(FILES):
            (app / f"step2_{i}.txt").write_text(f"step 2 file {i}\n", encoding="utf-8")

    async def open_session(_parent, key, *, agent=None, cwd=None, **_kw):
        async def stream(_prompt):
            if key.endswith(":review"):
                text = '{"ok": true}'
            else:
                await {"task1": step1, "task2": step2}[key.rsplit(":", 1)[1]](Path(cwd) / "newapp")
                text = "done"
            yield LLMEvent(kind="text_chunk", text=text)
            yield LLMEvent(kind="complete")

        client = MagicMock(spec=["stream", "context_usage_pct"])
        client.stream = stream
        client.context_usage_pct = MagicMock(return_value=0.0)
        return client, True, False

    sessions = MagicMock()
    sessions.admission_closed = False
    sessions.get_pid = MagicMock(return_value=None)
    sessions._lock = asyncio.Lock()
    sessions._sessions = {}
    for name in ("reset", "record_failure", "release_subagent_runtime", "close_all"):
        setattr(sessions, name, AsyncMock())
    sessions.compact_if_needed = AsyncMock(return_value="absent")
    sessions.open_task_session = open_session

    async def on_notify(title, body="", *_a, **_kw):
        out.notices.append((title, body))

    runner = TaskRunner(sessions=sessions, on_notify=on_notify, auto_test=False, work_dir=repo)
    plan = [
        Task(index=1, title="Scaffold newapp", description="make newapp/"),
        Task(index=2, title="Add pages", description="write files in newapp/", depends_on=[1]),
    ][:steps]
    # The second answer is the re-plan asked for after a failed step: no new plan.
    runner._decompose = AsyncMock(side_effect=[plan, []])
    run = await runner.plan("build newapp", workspace_dir=str(repo))

    async def drive(start) -> None:
        async with asyncio.timeout(FALLBACK_TIMEOUT_SECS):
            task_id = await start
            await asyncio.wait({runner._tasks[task_id]})

    first = asyncio.ensure_future(drive(runner.execute_plan(run.task_id)))
    if stop in ("pause", "cancel"):
        async with asyncio.timeout(FALLBACK_TIMEOUT_SECS):
            await step2_started.wait()
        getattr(runner, stop)(run.task_id)
    await first
    if stop != "none":
        out.status_after_stop = run.status
        stopped = True
        if stop == "fail":
            await drive(runner.retry_from_task(run.task_id, 2))
        else:
            await drive(runner.execute_plan(run.task_id))

    out.status = run.status
    out.step_status = [str(getattr(t.status, "value", t.status)) for t in run.tasks]
    names = git(repo, "ls-tree", "-r", "--name-only", run.branch_name).split()
    in_branch = {Path(n).name for n in names if n.startswith("newapp/")}
    # Anywhere under the test root counts as kept: a kept worktree or the checkout.
    out.kept = in_branch | {p.name for p in root.rglob("step*_*.txt")}
    return out


@pytest.mark.asyncio
@pytest.mark.parametrize("nested", [True, False], ids=["nested-repo", "plain-folder"])
async def test_a_passed_steps_files_survive_the_completed_run(tmp_path: Path, nested: bool) -> None:
    got = await run_scenario(tmp_path, nested=nested, stop="none", steps=1)
    assert (got.status, got.step_status) == ("completed", ["passed"])
    assert got.kept_of(1) == FILES
    completed = [body for title, body in got.notices if title.endswith("Task completed")]
    assert len(completed) == 1
    # A kept worktree is named in the notice; a plain folder's work is on the branch.
    assert ("only in this folder" in completed[0]) is nested


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["pause", "cancel", "fail"])
@pytest.mark.parametrize("nested", [True, False], ids=["nested-repo", "plain-folder"])
async def test_a_passed_steps_nested_repository_survives_a_stop(
    tmp_path: Path, stop: str, nested: bool
) -> None:
    got = await run_scenario(tmp_path, nested=nested, stop=stop)
    # The premise: step 1 was accepted, the stop took effect, the resumed run ended well.
    assert (
        got.status_after_stop == {"pause": "paused", "cancel": "cancelled", "fail": "failed"}[stop]
    )
    assert (got.status, got.step_status) == ("completed", ["passed", "passed"])
    found = {
        "step 1 files step 2 saw": got.seen_by_step2,
        "step 1 files kept": got.kept_of(1),
        "step 2 files kept": got.kept_of(2),
    }
    assert found == dict.fromkeys(found, FILES)


async def _repo_run(tmp_path: Path) -> object:
    from kiro_crew.taskrunner import TaskRun

    repo = _user_repo(tmp_path)
    run = TaskRun(spec_path="/t.md", spec_content="s")
    run.task_id = "nested"
    run.work_dir = str(repo)
    await git_coord.init_workspace(run)
    assert run.git_enabled and run.worktree_path
    return run


@pytest.mark.asyncio
async def test_a_submodule_pointer_keeps_no_worktree_and_its_checkout_keeps_it(
    tmp_path: Path,
) -> None:
    """A gitlink whose folder is empty is a bare pointer; a checked-out one may hold edits."""
    upstream = tmp_path / "lib"
    upstream.mkdir()
    git(upstream, "init", "-b", "main")
    (upstream / "lib.txt").write_text("lib\n", encoding="utf-8")
    git(upstream, "add", "-A")
    git(upstream, "commit", "-m", "lib")
    run = await _repo_run(tmp_path)
    work = Path(run.work_dir)
    git(work, "-c", "protocol.file.allow=always", "submodule", "add", str(upstream), "vendor/lib")
    one = Task(index=1, title="add the lib", description="d")
    two = Task(index=2, title="drop the checkout", description="d")
    run.tasks = [one, two]
    assert await git_coord.commit_step(run, one)
    one.status = one.status.PASSED
    assert git_coord.keeps_worktree(run)

    git(work, "submodule", "deinit", "-f", "vendor/lib")
    assert await git_coord.commit_step(run, two) == ""  # nothing new to commit
    two.status = two.status.PASSED

    assert not git_coord.keeps_worktree(run)
    await git_coord.finalize(run)
    assert not Path(run.worktree_path).exists()


@pytest.mark.asyncio
async def test_a_clone_of_the_users_repository_with_edits_keeps_the_worktree(
    tmp_path: Path,
) -> None:
    """Its commit is in the user's repository, but the edits in it are only on disk."""
    run = await _repo_run(tmp_path)
    clone = Path(run.work_dir) / "copy"
    git(Path(run.work_dir), "clone", "-q", run.repo_root, str(clone))
    (clone / "README.md").write_text("# shop, edited\n", encoding="utf-8")
    step = Task(index=1, title="edit a copy", description="d")
    run.tasks = [step]
    assert await git_coord.commit_step(run, step)
    step.status = step.status.PASSED

    assert git_coord.keeps_worktree(run)
    await git_coord.finalize(run)
    assert (clone / "README.md").read_text(encoding="utf-8") == "# shop, edited\n"


@pytest.mark.asyncio
async def test_a_later_step_that_moves_the_nested_repository_away_keeps_no_worktree(
    tmp_path: Path,
) -> None:
    run = await _repo_run(tmp_path)
    app = Path(run.work_dir) / "newapp"
    app.mkdir()
    (app / "a.txt").write_text("a\n", encoding="utf-8")
    git(app, "init", "-b", "main")
    git(app, "add", "-A")
    git(app, "commit", "-m", "scaffold")
    one = Task(index=1, title="scaffold", description="d")
    two = Task(index=2, title="flatten", description="d")
    run.tasks = [one, two]
    assert await git_coord.commit_step(run, one)
    one.status = one.status.PASSED
    assert git_coord.keeps_worktree(run)

    # Step 2 moves newapp/ out of the worktree, so the branch drops its pointer.
    await asyncio.to_thread(rename_with_retry, app, tmp_path / "newapp-moved")
    assert await git_coord.commit_step(run, two)
    two.status = two.status.PASSED

    assert not git_coord.keeps_worktree(run)
    await git_coord.finalize(run)
    assert not Path(run.worktree_path).exists()


@pytest.mark.asyncio
async def test_a_sibling_commit_during_review_keeps_the_reviewed_steps_mark(
    tmp_path: Path,
) -> None:
    """A parallel step that commits while the scaffolding step is in review leaves its mark."""
    run = await _repo_run(tmp_path)
    app = Path(run.work_dir) / "newapp"
    app.mkdir()
    (app / "a.txt").write_text("a\n", encoding="utf-8")
    git(app, "init", "-b", "main")
    git(app, "add", "-A")
    git(app, "commit", "-m", "scaffold")
    one = Task(index=1, title="scaffold", description="d")
    two = Task(index=2, title="sibling", description="d")
    run.tasks = [one, two]
    assert await git_coord.commit_step(run, one)
    one.status = one.status.REVIEWING

    (Path(run.work_dir) / "b.txt").write_text("b\n", encoding="utf-8")
    assert await git_coord.commit_step(run, two)
    one.status = one.status.PASSED
    two.status = two.status.FAILED

    assert one.uncommitted_work
    assert git_coord.keeps_worktree(run)
    await git_coord.finalize(run)
    assert (app / "a.txt").exists()


@pytest.mark.asyncio
async def test_a_link_in_place_of_the_nested_repository_is_not_followed(tmp_path: Path) -> None:
    """A link where the gitlink's folder was counts as holding work; its target is not read."""
    run = await _repo_run(tmp_path)
    app = Path(run.work_dir) / "newapp"
    app.mkdir()
    (app / "a.txt").write_text("a\n", encoding="utf-8")
    git(app, "init", "-b", "main")
    git(app, "add", "-A")
    git(app, "commit", "-m", "scaffold")
    step = Task(index=1, title="scaffold", description="d")
    run.tasks = [step]
    assert await git_coord.commit_step(run, step)

    await asyncio.to_thread(rename_with_retry, app, tmp_path / "newapp-moved")
    empty = tmp_path / "outside"
    empty.mkdir()
    make_dir_link(app, empty)

    assert await git_coord._holds_a_nested_repo_pointer(run)
