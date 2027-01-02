"""Each spec path gets its own work folder when ``taskrunner.workspace_dir`` is unset.

A folder named by the spec stem alone, ``<work dir>/<spec stem>``, is one every project's
``TASK.md`` shares: a continued run reads the other project's files, and a repository
one run leaves there makes the next run work in a worktree its end removes. The real
planner, checkpoint, step executor, review and git run; only the model is a stand-in,
doing each step's file work in the folder the runner opened its session in.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import unicodedata
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from taskrunner_helpers import _make_mock_provider, _make_mock_sessions

from conftest import make_dir_link, requires_git, requires_symlinks
from kiro_crew import git_coord, task_reporter
from kiro_crew.atomic_write import rename_with_retry
from kiro_crew.providers.base import LLMEvent
from kiro_crew.task_models import TaskStatus
from kiro_crew.task_reporter import PROGRESS_FILE, TASK_STATUS_ICONS
from kiro_crew.taskrunner import Task, TaskRun, TaskRunner
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_PLAN = {
    "steps": [
        {"title": "Write report.txt", "description": "Collect the figures", "depends_on": []},
        {"title": "Write summary.txt", "description": "Sum up report.txt", "depends_on": [1]},
    ]
}

_IDENT = {
    "GIT_AUTHOR_NAME": "runner",
    "GIT_AUTHOR_EMAIL": "runner@example.invalid",
    "GIT_COMMITTER_NAME": "runner",
    "GIT_COMMITTER_EMAIL": "runner@example.invalid",
}


@pytest.fixture(autouse=True)
def _real_git_unwrapped(tmp_path, _floor_monkeypatch):
    """Git runs without the OS sandbox, and never finds a repository above tmp_path."""
    for name, value in {**_IDENT, "GIT_CEILING_DIRECTORIES": str(tmp_path)}.items():
        _floor_monkeypatch.setenv(name, value)
    _floor_monkeypatch.setattr(
        git_coord,
        "sandboxed_spawn_argv",
        lambda argv, *a, **k: (list(argv), dict(os.environ), None),
    )


def git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        encoding="utf-8",
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    return done.stdout


class Model:
    """Plans two steps; step 1 writes report.txt, step 2 sums it up into summary.txt."""

    def __init__(self, *, use_git: bool = False) -> None:
        self.outage = False  # step 2 and the re-plan both error while it is on
        self.use_git = use_git  # step 1 also runs git init and commits, as told
        self.steps: list[tuple[str, int]] = []
        self.sessions = _make_mock_sessions()
        self.sessions.open_task_session = self._open

    async def _open(self, _parent, key, *, agent=None, cwd=None, **_kw):
        provider = _make_mock_provider()

        async def _stream(prompt: str):
            yield LLMEvent(kind="text_chunk", text=self._answer(key, prompt, cwd))
            yield LLMEvent(kind="complete")

        provider.stream = _stream
        return provider, True, False

    def _answer(self, key: str, prompt: str, cwd: str | None) -> str:
        if key.endswith(":decompose"):
            if "You are a planning agent. A task in the pipeline failed." in prompt:
                raise RuntimeError("model unavailable")
            return json.dumps(_PLAN)
        if key.endswith(":review"):
            return '{"ok": true}'
        step = re.search(r":task(\d+)$", key)
        if not step:  # the after-run lesson turn
            return "[]"
        number = int(step.group(1))
        project = re.search(r"Project: (\w+)", prompt).group(1)
        if number == 2 and self.outage:
            raise RuntimeError("model unavailable")
        folder = Path(cwd)
        self.steps.append((project, number))
        if number == 1:
            (folder / "report.txt").write_text(f"figures of {project}", encoding="utf-8")
            if self.use_git:
                git(folder, "init", "-q", "-b", "main")
                git(folder, "add", "-A")
                git(folder, "commit", "-q", "-m", f"{project}'s work")
        else:
            report = (folder / "report.txt").read_text(encoding="utf-8")
            (folder / "summary.txt").write_text(f"{project} sums up: {report}", encoding="utf-8")
        return "done"


def _runner(model: Model, base: Path) -> TaskRunner:
    base.mkdir(exist_ok=True)
    return TaskRunner(sessions=model.sessions, auto_test=False, work_dir=base)


def _spec(tmp_path: Path, project: str, name: str = "TASK.md") -> Path:
    (tmp_path / project).mkdir(exist_ok=True)
    spec = tmp_path / project / name
    spec.write_text(f"# Report\nProject: {project}\nWrite a report, then sum it up.\n", "utf-8")
    return spec


async def _run_again(runner, task_id, spec_a, model, base):
    return await _runner(model, base).run(spec_a)


async def _retry_from_step_2(runner, task_id, spec_a, model, base):
    await runner.retry_from_task(task_id, 2)
    await runner._tasks[task_id]
    return runner._runs[task_id]


async def _resume(runner, task_id, spec_a, model, base):
    await runner.execute_plan(task_id)
    await runner._tasks[task_id]
    return runner._runs[task_id]


_WAYS = [_run_again, _retry_from_step_2, _resume]


async def _continue_a(tmp_path, way, *, b_name: str | None):
    """a fails at step 2, b's spec runs (unless *b_name* is None), a is continued."""
    model = Model()
    base = tmp_path / "base"
    runner = _runner(model, base)
    assert not runner._workspace_dir
    spec_a = _spec(tmp_path, "alpha")

    model.outage = True
    async with asyncio.timeout(FALLBACK_TIMEOUT_SECS):
        task_id = await runner.start_background(str(spec_a), source="dashboard")
        await runner._tasks[task_id]
    first = runner._runs[task_id]
    assert (first.status, [t.status.value for t in first.tasks]) == ("failed", ["passed", "failed"])
    assert first.branch_name == ""  # not a git folder: no worktree
    model.outage = False

    if b_name:
        async with asyncio.timeout(FALLBACK_TIMEOUT_SECS):
            run_b = await _runner(model, base).run(_spec(tmp_path, "beta", b_name))
        assert run_b.status == "completed"

    model.steps.clear()
    async with asyncio.timeout(FALLBACK_TIMEOUT_SECS):
        run_a = await way(runner, task_id, spec_a, model, base)
    return run_a, model.steps, (Path(run_a.work_dir) / "summary.txt").read_text("utf-8")


@pytest.mark.parametrize("way", _WAYS)
@pytest.mark.asyncio
async def test_continuing_after_another_projects_task_md_uses_its_own_files(tmp_path, way):
    run_a, steps, summary = await _continue_a(tmp_path, way, b_name="TASK.md")
    assert run_a.status == "completed"
    assert steps == [("alpha", 2)]
    assert summary == "alpha sums up: figures of alpha", (
        f"{way.__name__}: ran {steps}, work dir {Path(run_a.work_dir).name}/ held the other "
        f"project's file: {summary!r}"
    )


@pytest.mark.parametrize("way", _WAYS)
@pytest.mark.parametrize("b_name", [None, "b.md"])
@pytest.mark.asyncio
async def test_control_no_shared_spec_name_no_mix_up(tmp_path, way, b_name):
    run_a, steps, summary = await _continue_a(tmp_path, way, b_name=b_name)
    assert run_a.status == "completed"
    assert steps == [("alpha", 2)]
    assert summary == "alpha sums up: figures of alpha"


async def _finish(runner: TaskRunner, spec: Path):
    task_id = await runner.start_background(spec, source="chat")
    task = runner._tasks.get(task_id)
    if task is not None:
        async with asyncio.timeout(FALLBACK_TIMEOUT_SECS):
            await task
    return runner._runs[task_id]


@requires_git
@pytest.mark.parametrize("second", ["project-b", "project-a"], ids=["other-project", "same-spec"])
@pytest.mark.asyncio
async def test_a_repository_a_run_left_is_not_taken_for_the_users(tmp_path, second):
    """A later run's files stay on disk, not only on a branch of an earlier run's repository."""
    model = Model(use_git=True)
    base = tmp_path / "base"
    first = await _finish(_runner(model, base), _spec(tmp_path, "project-a"))
    assert first.status == "completed", first.error
    assert first.branch_name == ""
    toplevel = git(Path(first.work_dir), "rev-parse", "--show-toplevel").strip()
    assert os.path.samefile(toplevel, first.work_dir)

    model.use_git = False
    spec = _spec(tmp_path, second)
    spec.write_text(spec.read_text("utf-8").replace("project", "again"), "utf-8")
    second_run = await _finish(_runner(model, base), spec)
    assert second_run.status == "completed", second_run.error
    assert second_run.branch_name == ""
    assert (Path(second_run.work_dir) / "summary.txt").is_file()


@pytest.mark.asyncio
async def test_a_spec_whose_runs_used_the_stem_folder_keeps_finding_its_files(tmp_path):
    """An install that ran a spec before each spec path had its own folder."""
    model = Model()
    base = tmp_path / "base"
    spec = _spec(tmp_path, "alpha")
    legacy = base / "TASK"
    legacy.mkdir(parents=True)
    (legacy / "report.txt").write_text("figures of alpha", encoding="utf-8")
    # The checkpoint an earlier run of this spec wrote beside it: step 1 passed.
    passed, failed = TASK_STATUS_ICONS[TaskStatus.PASSED], TASK_STATUS_ICONS[TaskStatus.FAILED]
    (spec.parent / PROGRESS_FILE).write_text(
        f"# Task Progress\n\n**Spec:** `TASK.md`\n\n## Tasks\n\n"
        f"- {passed} **Task 1:** Write report.txt\n- {failed} **Task 2:** Write summary.txt\n",
        encoding="utf-8",
    )

    async with asyncio.timeout(FALLBACK_TIMEOUT_SECS):
        run = await _runner(model, base).run(spec)

    assert run.status == "completed", run.error
    assert model.steps == [("alpha", 2)]
    assert Path(run.work_dir) == legacy
    assert (legacy / "summary.txt").read_text("utf-8") == "alpha sums up: figures of alpha"


@pytest.mark.parametrize("last_run", ["completed", "changed-text"])
@pytest.mark.asyncio
async def test_a_spec_whose_last_stem_folder_run_is_no_checkpoint_keeps_that_folder(
    tmp_path, last_run
):
    """The checkpoint of a finished run, or of another text of the spec, resumes no step, and
    the spec still runs in the ``<work dir>/<stem>`` folder its earlier runs used."""
    model = Model()
    base = tmp_path / "base"
    spec = _spec(tmp_path, "alpha")
    legacy = base / "TASK"
    legacy.mkdir(parents=True)
    (legacy / "earlier.txt").write_text("files of earlier runs", encoding="utf-8")
    text = spec.read_text("utf-8") if last_run == "completed" else "# An older text\n"
    status = "completed" if last_run == "completed" else "failed"
    passed = TASK_STATUS_ICONS[TaskStatus.PASSED]
    (spec.parent / PROGRESS_FILE).write_text(
        f"# Task Progress\n\n**Spec:** `TASK.md`\n**Text:** `{task_reporter._spec_mark(text)}`\n"
        f"**Status:** {status}\n\n## Tasks\n\n- {passed} **Task 1:** Write report.txt\n",
        encoding="utf-8",
    )

    async with asyncio.timeout(FALLBACK_TIMEOUT_SECS):
        run = await _runner(model, base).run(spec)

    assert run.status == "completed", run.error
    assert model.steps == [("alpha", 1), ("alpha", 2)]
    assert Path(run.work_dir) == legacy
    assert (legacy / "earlier.txt").read_text("utf-8") == "files of earlier runs"
    assert (legacy / "summary.txt").read_text("utf-8") == "alpha sums up: figures of alpha"


@requires_git
@pytest.mark.asyncio
async def test_a_planned_run_resumed_after_its_step_made_a_repository_stays_in_its_folder(
    tmp_path,
):
    """Plan mode's runner-made ``plan_<id>`` folder: a resume must not worktree it."""
    base = tmp_path / "base"
    base.mkdir()
    started = asyncio.Event()
    stopped = False

    async def step1(folder: Path) -> None:
        (folder / "a.txt").write_text("a", encoding="utf-8")
        git(folder, "init", "-q", "-b", "main")
        git(folder, "add", "-A")
        git(folder, "commit", "-q", "-m", "step 1")
        (folder / "untracked.txt").write_text("u", encoding="utf-8")

    async def step2(folder: Path) -> None:
        if not stopped:
            started.set()
            await asyncio.Event().wait()  # until pause() cancels the driver
        (folder / "b.txt").write_text("b", encoding="utf-8")

    sessions = _make_mock_sessions()

    async def open_session(_parent, key, *, agent=None, cwd=None, **_kw):
        provider = _make_mock_provider()

        async def _stream(_prompt):
            if not key.endswith(":review"):
                await {"task1": step1, "task2": step2}[key.rsplit(":", 1)[1]](Path(cwd))
            yield LLMEvent(
                kind="text_chunk", text='{"ok": true}' if key.endswith(":review") else "done"
            )
            yield LLMEvent(kind="complete")

        provider.stream = _stream
        return provider, True, False

    sessions.open_task_session = open_session
    runner = TaskRunner(sessions=sessions, auto_test=False, work_dir=base)
    runner._decompose = AsyncMock(
        side_effect=[
            [
                Task(index=1, title="one", description="d"),
                Task(index=2, title="two", description="d", depends_on=[1]),
            ],
            [],
        ]
    )
    run = await runner.plan("build")
    folder = Path(run.work_dir)

    async def drive(start) -> None:
        async with asyncio.timeout(FALLBACK_TIMEOUT_SECS):
            task_id = await start
            await asyncio.wait({runner._tasks[task_id]})

    first = asyncio.ensure_future(drive(runner.execute_plan(run.task_id)))
    async with asyncio.timeout(FALLBACK_TIMEOUT_SECS):
        await started.wait()
    runner.pause(run.task_id)
    await first
    assert run.status == "paused"
    stopped = True
    await drive(runner.execute_plan(run.task_id))

    assert (run.status, run.branch_name, run.work_dir) == ("completed", "", str(folder))
    assert {p.name for p in folder.iterdir()} >= {"a.txt", "untracked.txt", "b.txt"}


def _user_repo(root: Path) -> Path:
    repo = root / "shop"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "README.md").write_text("# shop\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "initial")
    return repo


@requires_git
@pytest.mark.asyncio
async def test_a_plan_run_in_a_repository_chosen_at_its_start_gets_a_worktree(tmp_path):
    """The plan made no folder of its own then, so the repository is the user's checkout."""
    base = tmp_path / "base"
    base.mkdir()
    repo = _user_repo(tmp_path)
    sessions = _make_mock_sessions()

    async def open_session(_parent, key, *, agent=None, cwd=None, **_kw):
        provider = _make_mock_provider()

        async def _stream(_prompt):
            if not key.endswith(":review"):
                (Path(cwd) / "page.txt").write_text("page", encoding="utf-8")
            yield LLMEvent(
                kind="text_chunk", text='{"ok": true}' if key.endswith(":review") else "done"
            )
            yield LLMEvent(kind="complete")

        provider.stream = _stream
        return provider, True, False

    sessions.open_task_session = open_session
    runner = TaskRunner(sessions=sessions, auto_test=False, work_dir=base)
    runner._decompose = AsyncMock(side_effect=[[Task(index=1, title="page", description="d")], []])
    run = await runner.plan("write a page")
    async with asyncio.timeout(FALLBACK_TIMEOUT_SECS):
        task_id = await runner.execute_plan(run.task_id, workspace_dir=str(repo))
        await asyncio.wait({runner._tasks[task_id]})

    assert run.status == "completed", run.error
    assert run.branch_name
    assert git(repo, "status", "--porcelain") == ""
    assert "page.txt" in git(repo, "ls-tree", "--name-only", run.branch_name).split()


@requires_git
@pytest.mark.asyncio
async def test_a_runners_folder_that_links_to_a_checkout_gets_a_worktree(tmp_path):
    """A link is not a folder the runner made, whatever it points at."""
    repo = _user_repo(tmp_path)
    folder = tmp_path / "base" / "TASK"
    folder.parent.mkdir()
    make_dir_link(folder, repo)
    run = TaskRun(spec_path="/t.md", spec_content="s", owns_task_dir=True)
    run.task_id = "linked"
    run.work_dir = str(folder)
    await git_coord.init_workspace(run)
    assert run.git_enabled and run.worktree_path


@pytest.mark.asyncio
async def test_a_spec_folder_moved_with_its_checkpoint_resumes_in_the_folder_it_ran_in(tmp_path):
    """The moved spec's path hashes to a new folder; its checkpoint names the old one."""
    model = Model()
    base = tmp_path / "base"
    spec = _spec(tmp_path, "alpha")
    model.outage = True
    async with asyncio.timeout(FALLBACK_TIMEOUT_SECS):
        first = await _runner(model, base).run(spec)
    assert [t.status.value for t in first.tasks] == ["passed", "failed"]
    model.outage = False
    model.steps.clear()
    moved = tmp_path / "moved"
    await asyncio.to_thread(rename_with_retry, tmp_path / "alpha", moved)

    async with asyncio.timeout(FALLBACK_TIMEOUT_SECS):
        run = await _runner(model, base).run(moved / "TASK.md")

    assert run.status == "completed", run.error
    assert model.steps == [("alpha", 2)]
    assert run.work_dir == first.work_dir
    assert (Path(run.work_dir) / "summary.txt").read_text("utf-8") == (
        "alpha sums up: figures of alpha"
    )


@pytest.mark.parametrize("then", ["fails-again", "completes"])
@pytest.mark.asyncio
async def test_a_moved_spec_keeps_its_folder_on_every_later_run(tmp_path, then):
    """After the first run of a moved spec, its checkpoint names the spec itself."""
    model = Model()
    base = tmp_path / "base"
    spec = _spec(tmp_path, "alpha")
    model.outage = True
    async with asyncio.timeout(FALLBACK_TIMEOUT_SECS):
        first = await _runner(model, base).run(spec)
    assert [t.status.value for t in first.tasks] == ["passed", "failed"]
    moved = tmp_path / "moved"
    await asyncio.to_thread(rename_with_retry, tmp_path / "alpha", moved)
    model.outage = then == "fails-again"
    async with asyncio.timeout(FALLBACK_TIMEOUT_SECS):
        second = await _runner(model, base).run(moved / "TASK.md")
    assert second.work_dir == first.work_dir
    model.outage = False
    model.steps.clear()

    async with asyncio.timeout(FALLBACK_TIMEOUT_SECS):
        third = await _runner(model, base).run(moved / "TASK.md")

    assert third.status == "completed", third.error
    assert third.work_dir == first.work_dir
    assert (Path(third.work_dir) / "summary.txt").read_text("utf-8") == (
        "alpha sums up: figures of alpha"
    )


def test_a_spec_in_a_folder_whose_name_is_not_utf8_still_gets_its_checkpoint(tmp_path):
    """The spec's path cannot be written as text there, so the header escapes it."""
    try:  # Windows decodes file names strictly, so the name itself can fail there
        folder = tmp_path / os.fsdecode(b"proj-\xff")
        folder.mkdir()
    except (OSError, UnicodeError):
        pytest.skip("this filesystem refuses a folder name that is not UTF-8")
    spec = folder / "TASK.md"
    spec.write_text("# Report\n", "utf-8")
    run = TaskRun(
        spec_path=str(spec),
        spec_content="# Report",
        status="failed",
        task_id="t1",
        work_dir=str(tmp_path / "work" / "TASK-1234abcd"),
        owns_task_dir=True,
    )
    run.tasks = [Task(index=1, title="Write report.txt", description="d")]
    run.tasks[0].status = TaskStatus.PASSED

    task_reporter.save_progress(run)

    text = (folder / PROGRESS_FILE).read_text("utf-8")
    assert "**Folder:** `TASK-1234abcd`" in text
    assert "proj-\\udcff" in text and "(escaped, not one line of UTF-8)" in text
    assert task_reporter.load_checkpoint_steps(spec) == {("1", "write report.txt")}


@pytest.mark.parametrize("how", ["moved", "copied"])
@pytest.mark.asyncio
async def test_a_project_in_a_folder_whose_name_is_not_utf8_resumes_in_its_folder(tmp_path, how):
    """Moved or copied with its checkpoint, it resumes in the folder that has its files."""
    try:  # Windows decodes file names strictly, so the name itself can fail there
        folder = tmp_path / os.fsdecode(b"alpha-\xff")
        folder.mkdir()
    except (OSError, UnicodeError):
        pytest.skip("this filesystem refuses a folder name that is not UTF-8")
    spec = folder / "TASK.md"
    spec.write_text("# Report\nProject: alpha\nWrite a report, then sum it up.\n", "utf-8")
    model = Model()
    base = tmp_path / "base"
    model.outage = True
    async with asyncio.timeout(FALLBACK_TIMEOUT_SECS):
        first = await _runner(model, base).run(spec)
    assert [t.status.value for t in first.tasks] == ["passed", "failed"]
    model.outage = False
    model.steps.clear()
    other = tmp_path / os.fsdecode(b"other-\xff")
    if how == "moved":
        await asyncio.to_thread(rename_with_retry, folder, other)
    else:
        await asyncio.to_thread(shutil.copytree, folder, other)

    async with asyncio.timeout(FALLBACK_TIMEOUT_SECS):
        run = await _runner(model, base).run(other / "TASK.md")

    # As on main, where every TASK.md shares one folder: step 1's files are there.
    assert run.status == "completed", run.error
    assert run.work_dir == first.work_dir
    assert model.steps == [("alpha", 2)]


@pytest.mark.asyncio
async def test_a_spec_folder_copied_with_its_checkpoint_does_not_write_into_the_originals(
    tmp_path,
):
    """The copy's checkpoint names the original's folder, whose spec is still there."""
    model = Model()
    base = tmp_path / "base"
    spec = _spec(tmp_path, "alpha")
    model.outage = True
    async with asyncio.timeout(FALLBACK_TIMEOUT_SECS):
        first = await _runner(model, base).run(spec)
    assert [t.status.value for t in first.tasks] == ["passed", "failed"]
    model.outage = False
    model.steps.clear()
    before = sorted(p.name for p in Path(first.work_dir).iterdir())
    original_checkpoint = (spec.parent / PROGRESS_FILE).read_text("utf-8")
    copied = tmp_path / "copied"
    await asyncio.to_thread(shutil.copytree, tmp_path / "alpha", copied)
    _spec(tmp_path, "copied")  # the copy's own project name, so its output can be told apart

    async with asyncio.timeout(FALLBACK_TIMEOUT_SECS):
        run = await _runner(model, base).run(copied / "TASK.md")

    assert run.work_dir != first.work_dir
    assert sorted(p.name for p in Path(first.work_dir).iterdir()) == before
    assert (spec.parent / PROGRESS_FILE).read_text("utf-8") == original_checkpoint
    # The checkpoint it carried is the original's: the copy runs from step 1, in its folder.
    assert run.status == "completed", run.error
    assert model.steps == [("copied", 1), ("copied", 2)]
    assert (Path(run.work_dir) / "summary.txt").read_text("utf-8") == (
        "copied sums up: figures of copied"
    )


@pytest.mark.parametrize("named", ["..", "../elsewhere", "a/b", "a\\b", ""])
def test_a_checkpoint_folder_that_is_not_one_plain_name_is_not_used(tmp_path, named):
    spec = _spec(tmp_path, "alpha")
    (spec.parent / PROGRESS_FILE).write_text(
        f"# Task Progress\n\n**Spec:** `TASK.md`\n\n**Folder:** `{named}`\n", encoding="utf-8"
    )
    assert task_reporter.load_checkpoint_folder(spec) is None


def test_a_folder_line_in_a_checkpoints_error_text_is_not_read(tmp_path):
    spec = _spec(tmp_path, "alpha")
    (spec.parent / PROGRESS_FILE).write_text(
        "# Task Progress\n\n**Spec:** `TASK.md`\n\n## Tasks\n\n## Error\n**Folder:** `picked`\n",
        encoding="utf-8",
    )
    assert task_reporter.load_checkpoint_folder(spec) is None


def test_a_checkpoint_folder_that_is_a_link_is_not_used(tmp_path):
    """A link in the work dir is not a folder a run of this spec ran in, even by its name."""
    from kiro_crew.taskrunner_parts import run_lifecycle

    spec = _spec(tmp_path, "alpha")
    outside = tmp_path / "outside"
    outside.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    make_dir_link(work / "TASK-1234abcd", outside)
    (spec.parent / PROGRESS_FILE).write_text(
        "# Task Progress\n\n**Spec:** `TASK.md`\n\n**Folder:** `TASK-1234abcd`\n", encoding="utf-8"
    )
    chosen = run_lifecycle._spec_work_dir(work, spec, [])
    assert chosen.parent == work and chosen.name != "TASK-1234abcd"
    assert re.fullmatch(r"TASK-[0-9a-f]{8}", chosen.name) and not chosen.exists()


@pytest.mark.parametrize("named", ["shop", "plan_1798", "TASK-1234abc", "other-1234abcd"])
def test_a_checkpoint_folder_not_named_for_the_spec_is_not_used(tmp_path, named):
    """Only a ``<stem>-<8 hex>`` folder is one a run of this spec made, wherever it was."""
    from kiro_crew.taskrunner_parts import run_lifecycle

    spec = _spec(tmp_path, "alpha")
    work = tmp_path / "work"
    (work / named).mkdir(parents=True)
    (spec.parent / PROGRESS_FILE).write_text(
        f"# Task Progress\n\n**Spec:** `TASK.md`\n\n**Folder:** `{named}`\n", encoding="utf-8"
    )
    chosen = run_lifecycle._spec_work_dir(work, spec, [])
    assert chosen.name != named
    assert re.fullmatch(r"TASK-[0-9a-f]{8}", chosen.name) and not chosen.exists()


@pytest.mark.asyncio
async def test_a_runs_checkpoint_is_read_off_the_event_loop(tmp_path, monkeypatch):
    """Reading it stats the spec path its header names, which may sit on a slow mount."""
    from kiro_crew.taskrunner_parts import run_lifecycle

    on_loop: list[bool] = []
    read = run_lifecycle.load_checkpoint_steps

    def recording(spec_path, *rest):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            on_loop.append(False)
        else:
            on_loop.append(True)
        return read(spec_path, *rest)

    monkeypatch.setattr(run_lifecycle, "load_checkpoint_steps", recording)
    async with asyncio.timeout(FALLBACK_TIMEOUT_SECS):
        run = await _runner(Model(), tmp_path / "base").run(_spec(tmp_path, "alpha"))

    assert run.status == "completed", run.error
    assert on_loop and not any(on_loop)


@pytest.mark.asyncio
async def test_the_ran_for_line_names_the_spec_as_run_and_still_finds_its_folder(tmp_path):
    """The path as given, made absolute with no file system call; the identity check is
    the same-file compare a later run makes, which follows the link."""
    model = Model()
    base = tmp_path / "base"
    spec = _spec(tmp_path, "alpha")
    make_dir_link(tmp_path / "via", spec.parent)
    model.outage = True
    async with asyncio.timeout(FALLBACK_TIMEOUT_SECS):
        first = await _runner(model, base).run(tmp_path / "via" / "TASK.md")
    text = (spec.parent / PROGRESS_FILE).read_text("utf-8")
    assert f"**Ran for:** `{os.path.abspath(tmp_path / 'via' / 'TASK.md')}`\n" in text
    model.outage = False
    model.steps.clear()

    async with asyncio.timeout(FALLBACK_TIMEOUT_SECS):
        run = await _runner(model, base).run(tmp_path / "via" / "TASK.md")

    assert run.status == "completed", run.error
    assert model.steps == [("alpha", 2)] and run.work_dir == first.work_dir


@pytest.mark.parametrize(
    "ran_for",
    [
        "\\\\server\\share\\alpha\\TASK.md",
        "//server/share/alpha/TASK.md",
        "\\??\\UNC\\server\\share\\alpha\\TASK.md",
        "/??/UNC/server/share/alpha/TASK.md",
        "alpha/TASK.md",
    ],
    ids=["unc", "double-slash", "nt-namespace", "nt-namespace-slashes", "relative"],
)
@pytest.mark.asyncio
async def test_a_checkpoint_whose_ran_for_is_not_a_local_path_starts_a_fresh_run(tmp_path, ran_for):
    """Such a path is never probed (on Windows a stat of a share is a network logon), so
    nothing shows it is this spec: the run takes neither the folder nor the steps."""
    model = Model()
    base = tmp_path / "base"
    spec = _spec(tmp_path, "alpha")
    named = base / "TASK-1234abcd"
    named.mkdir(parents=True)
    (named / "report.txt").write_text("someone else's figures", "utf-8")
    passed = TASK_STATUS_ICONS[TaskStatus.PASSED]
    (spec.parent / PROGRESS_FILE).write_text(
        "# Task Progress\n\n**Spec:** `TASK.md`\n**Folder:** `TASK-1234abcd`\n"
        f"**Ran for:** `{ran_for}`\n\n## Tasks\n- {passed} **Task 1:** Write report.txt\n",
        encoding="utf-8",
    )

    async with asyncio.timeout(FALLBACK_TIMEOUT_SECS):
        run = await _runner(model, base).run(spec)

    assert run.status == "completed", run.error
    assert model.steps == [("alpha", 1), ("alpha", 2)]
    assert Path(run.work_dir) != named
    assert (named / "report.txt").read_text("utf-8") == "someone else's figures"


@pytest.mark.skipif(os.name == "nt", reason="a // path is a share on Windows, not this folder")
@pytest.mark.asyncio
async def test_a_spec_whose_path_reads_as_a_share_still_resumes_from_its_checkpoint(tmp_path):
    """The Ran for line names this very spec as run, so it needs no probe to be trusted;
    a ``//`` spelling stands in for a spec on a share or a WSL path."""
    model = Model()
    base = tmp_path / "base"
    spec = Path("/" + str(_spec(tmp_path, "alpha")))
    assert str(spec).startswith("//")
    model.outage = True
    async with asyncio.timeout(FALLBACK_TIMEOUT_SECS):
        first = await _runner(model, base).run(spec)
    assert [t.status.value for t in first.tasks] == ["passed", "failed"]
    model.outage = False
    model.steps.clear()

    async with asyncio.timeout(FALLBACK_TIMEOUT_SECS):
        run = await _runner(model, base).run(spec)

    assert run.status == "completed", run.error
    assert model.steps == [("alpha", 2)] and run.work_dir == first.work_dir


@pytest.mark.asyncio
async def test_a_ran_for_path_the_windows_link_screen_refuses_starts_fresh(tmp_path, monkeypatch):
    """On Windows a link above the path may lead to a share: the path is probed only
    through the shared screen's vetted target, and a refusal means a fresh run. The screen
    is simulated here as refusing that link, as it does one whose target is a share."""
    screened: list[str] = []

    def refuse(path):
        screened.append(str(path))
        return None

    monkeypatch.setattr(task_reporter, "_LINKS_MAY_REACH_A_SHARE", True)
    monkeypatch.setattr(task_reporter, "screen_windows_linked_ancestors", refuse)
    model = Model()
    base = tmp_path / "base"
    spec = _spec(tmp_path, "alpha")
    named = base / "TASK-1234abcd"
    named.mkdir(parents=True)
    (named / "report.txt").write_text("someone else's figures", "utf-8")
    (tmp_path / "elsewhere").mkdir()
    make_dir_link(tmp_path / "linked", tmp_path / "elsewhere")
    gone = tmp_path / "linked" / "alpha" / "TASK.md"
    passed = TASK_STATUS_ICONS[TaskStatus.PASSED]
    (spec.parent / PROGRESS_FILE).write_text(
        "# Task Progress\n\n**Spec:** `TASK.md`\n**Folder:** `TASK-1234abcd`\n"
        f"**Ran for:** `{gone}`\n\n## Tasks\n- {passed} **Task 1:** Write report.txt\n",
        encoding="utf-8",
    )

    async with asyncio.timeout(FALLBACK_TIMEOUT_SECS):
        run = await _runner(model, base).run(spec)

    assert run.status == "completed", run.error
    assert model.steps == [("alpha", 1), ("alpha", 2)]
    assert Path(run.work_dir) != named
    assert (named / "report.txt").read_text("utf-8") == "someone else's figures"
    assert str(gone) in screened


@pytest.mark.asyncio
async def test_a_project_moved_with_a_link_left_at_its_old_path_resumes_in_its_folder(tmp_path):
    """The Ran for path now runs through that link to the same spec: it is this spec."""
    model = Model()
    base = tmp_path / "base"
    spec = _spec(tmp_path, "alpha")
    model.outage = True
    async with asyncio.timeout(FALLBACK_TIMEOUT_SECS):
        first = await _runner(model, base).run(spec)
    assert [t.status.value for t in first.tasks] == ["passed", "failed"]
    model.outage = False
    model.steps.clear()
    (tmp_path / "projects").mkdir()
    await asyncio.to_thread(rename_with_retry, tmp_path / "alpha", tmp_path / "projects" / "alpha")
    make_dir_link(tmp_path / "alpha", tmp_path / "projects" / "alpha")

    async with asyncio.timeout(FALLBACK_TIMEOUT_SECS):
        run = await _runner(model, base).run(tmp_path / "projects" / "alpha" / "TASK.md")

    assert run.status == "completed", run.error
    assert model.steps == [("alpha", 2)] and run.work_dir == first.work_dir


@pytest.mark.parametrize("how", ["run-again", "moved"])
@pytest.mark.asyncio
async def test_a_project_in_a_folder_whose_name_holds_a_line_break_resumes_in_its_folder(
    tmp_path, how
):
    """The line break would split the Ran for line, so the path is written escaped and
    marked: a run again, or one after a move, finds the folder with step 1's output."""
    try:  # Windows refuses a newline in a file name
        folder = tmp_path / "pro\nject"
        folder.mkdir()
    except OSError:
        pytest.skip("this filesystem refuses a newline in a folder name")
    spec = folder / "TASK.md"
    spec.write_text("# Report\nProject: alpha\nWrite a report, then sum it up.\n", "utf-8")
    model = Model()
    base = tmp_path / "base"
    model.outage = True
    async with asyncio.timeout(FALLBACK_TIMEOUT_SECS):
        first = await _runner(model, base).run(spec)
    assert [t.status.value for t in first.tasks] == ["passed", "failed"]
    model.outage = False
    model.steps.clear()
    if how == "moved":
        await asyncio.to_thread(rename_with_retry, folder, tmp_path / "moved")
        spec = tmp_path / "moved" / "TASK.md"

    async with asyncio.timeout(FALLBACK_TIMEOUT_SECS):
        run = await _runner(model, base).run(spec)

    assert run.status == "completed", run.error
    assert model.steps == [("alpha", 2)] and run.work_dir == first.work_dir


@pytest.mark.parametrize("status", ["completed", "failed"])
def test_a_spec_whose_own_folder_was_deleted_does_not_take_another_projects_stem_folder(
    tmp_path, status
):
    """Project beta's ``TASK.md`` ran in its own folder, since deleted; alpha's old
    ``<work dir>/TASK`` is no folder of beta's."""
    from kiro_crew.taskrunner_parts import run_lifecycle

    work = tmp_path / "work"
    (work / "TASK").mkdir(parents=True)
    spec = _spec(tmp_path, "beta")
    own = run_lifecycle._spec_work_dir(work, spec, [])
    assert own != work / "TASK"
    (spec.parent / PROGRESS_FILE).write_text(
        f"# Task Progress\n\n**Spec:** `TASK.md`\n**Folder:** `{own.name}`\n"
        f"**Ran for:** `{spec.resolve()}`\n**Status:** {status}\n\n## Tasks\n",
        encoding="utf-8",
    )

    assert not task_reporter.checkpoint_names_spec(spec)
    assert run_lifecycle._spec_work_dir(work, spec, []) == own


def test_a_folder_line_with_no_readable_ran_for_line_keeps_no_steps(tmp_path):
    """A header that names a folder but not, readably, the spec it ran for: no steps."""
    spec = _spec(tmp_path, "alpha")
    passed = TASK_STATUS_ICONS[TaskStatus.PASSED]
    (spec.parent / PROGRESS_FILE).write_text(
        "# Task Progress\n\n**Spec:** `TASK.md`\n**Folder:** `TASK-1234abcd`\n"
        "**Ran for:** `/split\nhere/TASK.md`\n\n## Tasks\n"
        f"- {passed} **Task 1:** Write report.txt\n",
        encoding="utf-8",
    )
    assert task_reporter.load_checkpoint_steps(spec) is None


def _folding_same_file(a: Path, b: Path) -> bool:
    """A macOS volume's answer: spellings that differ in case or Unicode form are one file."""
    return _folded(os.path.normpath(a)) == _folded(os.path.normpath(b))


def _folded(name: str) -> str:
    return unicodedata.normalize("NFC", name).casefold()


CAFE_NFC, CAFE_NFD = unicodedata.normalize("NFC", "caf\u00e9"), unicodedata.normalize(
    "NFD", "caf\u00e9"
)


@pytest.mark.parametrize(
    ("listed", "other"),
    [
        ("Proj/TASK.md", "Proj/task.md"),
        ("Proj/TASK.md", "proj/TASK.md"),
        (f"Proj/{CAFE_NFC}.md", f"Proj/{CAFE_NFD}.md"),
    ],
    ids=["file-case", "folder-case", "unicode-form"],
)
def test_two_spellings_of_one_spec_share_a_folder(tmp_path, monkeypatch, listed, other):
    """Simulated macOS volume, which folds case and Unicode form: either spelling opens the spec."""
    from kiro_crew.taskrunner_parts import run_lifecycle

    spec = tmp_path / listed
    spec.parent.mkdir()
    spec.write_text("# Report\n", "utf-8")
    monkeypatch.setattr(run_lifecycle, "_same_file", _folding_same_file)

    first = run_lifecycle._spec_work_dir(tmp_path / "work", spec, [])
    second = run_lifecycle._spec_work_dir(tmp_path / "work", tmp_path / other, [])

    assert second == first


def test_names_that_differ_only_in_case_get_a_folder_per_file(tmp_path):
    """Two specs on a case-sensitive volume, one spec on a case-insensitive one."""
    from kiro_crew.taskrunner_parts import run_lifecycle

    upper, lower = tmp_path / "TASK.md", tmp_path / "task.md"
    upper.write_text("# Upper\n", "utf-8")
    lower.write_text("# Lower\n", "utf-8")
    files = 1 if os.path.samefile(upper, lower) else 2

    folders = {run_lifecycle._spec_work_dir(tmp_path / "work", p, []) for p in (upper, lower)}

    assert len(folders) == files


@requires_symlinks
@pytest.mark.parametrize("earlier_run", ["checkpoint", "registry"])
def test_a_linked_spec_keeps_the_stem_folder_its_earlier_runs_used(tmp_path, earlier_run):
    """``proj/TASK.md`` linked to ``specs/login-fix.md`` ran in ``<work dir>/TASK``."""
    from kiro_crew.taskrunner_parts import run_lifecycle

    target = tmp_path / "specs" / "login-fix.md"
    target.parent.mkdir()
    target.write_text("# Report\n", "utf-8")
    spec = tmp_path / "proj" / "TASK.md"
    spec.parent.mkdir()
    spec.symlink_to(target)
    legacy = tmp_path / "work" / "TASK"
    legacy.mkdir(parents=True)
    earlier: list[tuple[str, str]] = []
    if earlier_run == "checkpoint":
        passed = TASK_STATUS_ICONS[TaskStatus.PASSED]
        (spec.parent / PROGRESS_FILE).write_text(
            f"# Task Progress\n\n## Tasks\n\n- {passed} **Task 1:** One\n", "utf-8"
        )
    else:
        earlier.append((str(spec), str(legacy)))

    assert run_lifecycle._spec_work_dir(tmp_path / "work", spec, earlier) == legacy


def test_a_spec_run_as_another_case_on_main_keeps_its_registry_folder(tmp_path, monkeypatch):
    """Simulated macOS volume: main ran ``task.md`` in ``work/task``; ``TASK.md`` finds it."""
    from kiro_crew.taskrunner_parts import run_lifecycle

    spec = tmp_path / "proj" / "TASK.md"
    spec.parent.mkdir()
    spec.write_text("# Report\n", "utf-8")
    ran_in = tmp_path / "work" / "task"
    ran_in.mkdir(parents=True)
    monkeypatch.setattr(run_lifecycle, "_same_file", _folding_same_file)
    # The volume opens work/TASK for work/task, which this one cannot show.
    monkeypatch.setattr(Path, "is_dir", lambda p: _folded(str(p)) == _folded(str(ran_in)))
    earlier = [(str(tmp_path / "proj" / "task.md"), str(ran_in))]

    assert (
        run_lifecycle._spec_work_dir(tmp_path / "work", spec, earlier) == tmp_path / "work" / "TASK"
    )


def test_the_folder_pick_uses_the_path_the_file_gate_admitted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A link on the way to the spec swapped right after the gate passed it is not followed
    again: the folder and the spec key both come from the path the gate checked, so a link
    turned to a share in between is never listed, and the two always agree."""
    import hashlib

    from kiro_crew import hooks
    from kiro_crew.taskrunner_parts import run_lifecycle

    admitted, swapped = tmp_path / "admitted", tmp_path / "swapped"
    for folder in (admitted, swapped):
        folder.mkdir()
        (folder / "TASK.md").write_text("# Task", encoding="utf-8")
    linked = tmp_path / "linked"
    spec = linked / "TASK.md"
    real_gate = hooks.validate_file_path

    def _gate_then_swap(raw: str, **kw):
        passed = real_gate(raw, **kw)
        (os.rmdir if os.name == "nt" else os.unlink)(linked)
        make_dir_link(linked, swapped)
        return passed

    monkeypatch.setattr(hooks, "validate_file_path", _gate_then_swap)
    checked = run_lifecycle._listed_spelling(admitted.resolve() / "TASK.md")
    key = os.path.normcase(str(checked))
    work = tmp_path / "work"

    make_dir_link(linked, admitted)
    folder = run_lifecycle._spec_work_dir(work, spec, [])
    (os.rmdir if os.name == "nt" else os.unlink)(linked)
    make_dir_link(linked, admitted)
    spec_key = run_lifecycle._spec_key(spec)

    assert folder == work / f"TASK-{hashlib.sha256(os.fsencode(key)).hexdigest()[:8]}"
    assert spec_key == key
