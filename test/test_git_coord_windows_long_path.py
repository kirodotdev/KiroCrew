"""A Windows task run at a long repo path fails, not in place; real folders, faked git answers."""

from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Callable, Iterator
from unittest.mock import AsyncMock, patch

import pytest
from taskrunner_helpers import _make_mock_sessions
from test_taskrunner_v2_scenarios import _make_provider, _mock_sessions
from tmpdir_helpers import SHORT_TMP_PREFIX, short_tmp_base

from kiro_crew import git_coord, taskrunner
from kiro_crew.taskrunner import Step, StepStatus, TaskRun, TaskRunner
from kiro_crew.testing.links import make_dir_link
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_LIMIT = git_coord.WINDOWS_REPO_PATH_LIMIT


@pytest.fixture(name="tmp_path")
def _short_root() -> Iterator[Path]:  # a deep basetemp would leave no room for the exact lengths
    with tempfile.TemporaryDirectory(prefix=SHORT_TMP_PREFIX, dir=short_tmp_base()) as made:
        yield Path(os.path.realpath(made))
        shutil.rmtree("\\\\?\\" + os.path.abspath(made) if os.name == "nt" else made)  # long leaves


def _units(path: Path) -> int:
    return len(str(path).encode("utf-16-le", "surrogatepass")) // 2  # as the product counts


def _folder_of_length(base: Path, length: int) -> Path:  # a real one, exactly *length* units
    path = Path(os.path.realpath(base))
    assert _units(path) + 2 <= length, path
    while _units(path) < length:
        room = length - _units(path) - 1  # units left for the next name
        take = min(room, 100) - (room == 101)  # never leave one unit, which no name can fill
        path = path / ("d" * take)
    # The extended form, so a Windows host with long paths off can create it too.
    (Path("\\\\?\\" + str(path)) if os.name == "nt" else path).mkdir(parents=True)
    return path


def _git_layout(root: Path) -> Path:  # git's own three, written directly: git itself is faked
    for name in ("objects", "refs"):
        (root / ".git" / name).mkdir(parents=True)
    (root / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    return root


def _repo_folder(tmp_path: Path, length: int) -> Path:  # inside a repository rooted above it
    return _folder_of_length(_git_layout(Path(os.path.realpath(tmp_path)) / "repo"), length)


def _run(work_dir: Path) -> TaskRun:
    return TaskRun(spec_path="/t.md", spec_content="s", task_id="long_path", work_dir=str(work_dir))


async def _plain_argv(argv: list[str], **_k: object) -> tuple[list[str], dict[str, str], None]:
    return list(argv), dict(os.environ), None


def windows(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> pytest.MonkeyPatch:
    monkeypatch.setattr(git_coord.platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(git_coord, "sandboxed_spawn_argv_async", _plain_argv)
    # The ``.git`` walk sees nothing above ``tmp_path``, which may sit in a checkout.
    top, real = Path(os.path.realpath(tmp_path)), git_coord._holds_a_repository

    def _within(folder: Path) -> bool:
        plain = git_coord.platform_compat.strip_extended_length_prefix(folder)
        return plain.is_relative_to(top) and real(folder)

    monkeypatch.setattr(git_coord, "_holds_a_repository", _within)
    return monkeypatch


def _spawn_raises(error: OSError) -> Callable[[pytest.MonkeyPatch], None]:
    async def _raise(*_a: object, **_k: object) -> object:
        raise error

    return lambda mp: mp.setattr(git_coord, "create_subprocess_limited", _raise)


_WINERROR_267 = _spawn_raises(NotADirectoryError(267, "The directory name is invalid"))


def _git_answers_not_a_repo(monkeypatch: pytest.MonkeyPatch) -> None:  # Git for Windows' no
    async def _exit_128(*_a: object, **_k: object) -> SimpleNamespace:
        return SimpleNamespace(returncode=128)

    monkeypatch.setattr(git_coord, "sandboxed_spawn_argv_async", _plain_argv)
    monkeypatch.setattr(git_coord, "create_subprocess_limited", _exit_128)
    monkeypatch.setattr(git_coord, "_read_git_output", AsyncMock())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "length, refuse",
    [(302, _WINERROR_267), (_LIMIT, _git_answers_not_a_repo), (255, _git_answers_not_a_repo)],
    ids=["winerror-267", "git-128-at-the-limit", "git-128-at-255-past-a-stale-.git"],
)
async def test_a_long_repo_folder_is_refused_with_its_length(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, length: int, refuse: Callable[..., None]
) -> None:
    work = _repo_folder(tmp_path, length)
    if length == 255:  # an interrupted git init between the folder and its repository
        (work.parent / ".git").mkdir()
    refuse(windows(monkeypatch, tmp_path))
    run = _run(work)
    with pytest.raises(git_coord.WorkspacePathTooLong) as excinfo:
        await git_coord.init_workspace(run)
    message = str(excinfo.value)
    assert f"{length} characters" in message and str(work) in message
    assert f"{_LIMIT} characters or more" in message
    assert run.git_enabled is False and run.worktree_path == ""


_STALE = {
    "stale empty .git": [],
    "stale HEAD only": ["HEAD"],
    "stale no refs": ["HEAD", "objects/"],
    "stale empty HEAD": ["HEAD", "objects/", "refs/"],
}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "where",
    [
        "one under the limit",
        "one under, extended spelling",
        "no repository above",
        *_STALE,
        "gitdir file",
        "linked .git",
        "missing folder",
        "missing git",
        "posix",
    ],
)
async def test_these_folders_run_in_place_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    (root := tmp_path / "plain").mkdir()
    if where in _STALE:  # what an interrupted git init can leave
        (root / ".git").mkdir()
        for name in _STALE[where]:
            (root / ".git" / name).mkdir() if name.endswith("/") else (root / ".git" / name).touch()
    elif where in ("gitdir file", "linked .git"):  # a submodule or link inside a repository
        outer = _git_layout(Path(os.path.realpath(tmp_path)))
        if where == "gitdir file":
            (root / ".git").write_text(f"gitdir: {outer / '.git'}\n", encoding="utf-8")
        else:
            make_dir_link(root / ".git", outer / ".git")  # a junction on Windows
    if where in ("one under the limit", "posix", "missing git", "missing folder"):
        work = _repo_folder(tmp_path, _LIMIT - 1 if where == "one under the limit" else 300)
    elif where == "one under, extended spelling":  # the prefix is not part of the folder's path
        work = Path("\\\\?\\" + str(_repo_folder(tmp_path, _LIMIT - 1)))
        if os.name != "nt":  # POSIX reads the prefix as a folder: an uncounted prefix finds it
            monkeypatch.chdir(tmp_path)
            (Path(os.path.realpath(tmp_path)) / "\\\\?\\").symlink_to("/")
    else:
        work = _folder_of_length(root, 300)
    if where == "posix":
        monkeypatch.setattr(git_coord.platform_compat, "IS_WINDOWS", False)
    else:
        windows(monkeypatch, tmp_path)
    _git_answers_not_a_repo(monkeypatch)
    if where == "missing folder":
        work = work / "gone"
        _WINERROR_267(monkeypatch)
    elif where == "missing git":
        _spawn_raises(FileNotFoundError(2, "No such file or directory", "git"))(monkeypatch)
    run = _run(work)
    await git_coord.init_workspace(run)
    assert run.git_enabled is False and run.work_dir == str(work)
    assert run.worktree_path == "" and run.branch_name == ""


@pytest.mark.asyncio
async def test_a_retry_refuses_only_where_a_first_start_would(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    windows(monkeypatch, tmp_path)
    long = _repo_folder(tmp_path / "b", _LIMIT)
    await git_coord.refuse_a_long_repo_path(str(tmp_path / "\udcff"))  # a non-UTF-8 byte, escaped
    with pytest.MonkeyPatch.context() as mp:
        _spawn_raises(OSError(24, "Too many open files"))(mp)  # a short path runs no git
        await git_coord.refuse_a_long_repo_path(str(_repo_folder(tmp_path, _LIMIT - 1)))
        _spawn_raises(FileNotFoundError(2, "No such file or directory", "git"))(mp)
        await git_coord.refuse_a_long_repo_path(str(long))  # no git: in place, as on main
    _git_answers_not_a_repo(monkeypatch)
    with pytest.raises(git_coord.WorkspacePathTooLong):
        await git_coord.refuse_a_long_repo_path(str(long))


# ── The callers fail the run with the refusal ──


_MESSAGE = "The project folder's path is 300 characters long"


async def _refuse_workspace(*_a: object) -> None:
    raise git_coord.WorkspacePathTooLong(_MESSAGE)


def _runner(tmp_path: Path, sessions: object) -> tuple[TaskRunner, list[tuple[str, str]]]:
    runner = TaskRunner(sessions=sessions, auto_test=False, work_dir=tmp_path)
    notes: list[tuple[str, str]] = []

    async def _notify(title: str, body: str = "", **_kw: object) -> None:
        notes.append((title, body))

    runner._notify = _notify  # type: ignore[method-assign]
    return runner, notes


@pytest.mark.asyncio
async def test_the_spec_path_fails_the_run_with_the_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sessions = _mock_sessions()
    sessions.get_or_create = AsyncMock(return_value=(_make_provider(), True, False))
    runner, notes = _runner(tmp_path, sessions)
    (spec := tmp_path / "spec.md").write_text("# Feature\nBuild it.", encoding="utf-8")
    execute = AsyncMock()
    monkeypatch.setattr(git_coord, "init_workspace", _refuse_workspace)
    plan = [Step(index=1, title="a", description="d")]
    with (
        patch.object(runner, "_decompose", return_value=plan),
        patch.object(runner, "_execute_tasks", execute),
    ):
        async with asyncio.timeout(FALLBACK_TIMEOUT_SECS):
            run = await runner.run(spec)
    execute.assert_not_called()
    assert (run.status, run.error) == ("failed", _MESSAGE)
    assert ("Error: Task error", _MESSAGE) in notes


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["plan", "restart", "retry"])
async def test_a_plan_fails_and_a_restart_or_retry_is_refused_with_the_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    sessions = _make_mock_sessions()
    sessions.admission_closed = False
    runner, notes = _runner(tmp_path, sessions)
    status = "planned" if path == "plan" else "failed"
    step = Step(index=1, title="a", description="d", status=StepStatus.PENDING, result="kept")
    run = TaskRun(spec_path="/t.md", spec_content="s", task_id="long", work_dir=str(tmp_path))
    run.status, run.tasks = status, [step]
    runner._runs["long"] = run
    execute = AsyncMock()
    monkeypatch.setattr(git_coord, "init_workspace", _refuse_workspace)
    monkeypatch.setattr(taskrunner, "refuse_a_long_repo_path", _refuse_workspace)
    with (
        patch.object(TaskRunner, "_execute_tasks", execute),
        patch.object(TaskRunner, "_watchdog_loop", AsyncMock()),
    ):
        async with asyncio.timeout(FALLBACK_TIMEOUT_SECS):
            if path == "plan":
                await runner._tasks[await runner.execute_plan("long")]
            else:  # refused before its steps are reset: the person keeps their results
                again = (
                    runner.execute_plan("long")
                    if path == "restart"
                    else runner.retry_from_task("long", 1)
                )
                with pytest.raises(ValueError, match=_MESSAGE):
                    await again
    execute.assert_not_called()
    assert (run.status, step.result) == ("failed", "kept")
    if path == "plan":
        assert run.error == _MESSAGE and ("Error: Task error", _MESSAGE) in notes
