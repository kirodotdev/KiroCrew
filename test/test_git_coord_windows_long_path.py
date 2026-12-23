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
from test_taskrunner_v2_scenarios import _make_provider
from tmpdir_helpers import SHORT_TMP_PREFIX, short_tmp_base

from kiro_crew import git_coord, taskrunner
from kiro_crew.atomic_write import rename_with_retry
from kiro_crew.taskrunner import Step, StepStatus, TaskRun, TaskRunner
from kiro_crew.taskrunner_parts import run_lifecycle
from kiro_crew.testing.links import make_dir_link
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_LIMIT = git_coord.WINDOWS_REPO_PATH_LIMIT
_plain_argv = AsyncMock(side_effect=lambda argv, **_k: (list(argv), dict(os.environ), None))


@pytest.fixture(name="tmp_path")
def _short_root() -> Iterator[Path]:  # a deep basetemp would leave no room for the exact lengths
    with tempfile.TemporaryDirectory(prefix=SHORT_TMP_PREFIX, dir=short_tmp_base()) as made:
        yield Path(os.path.realpath(made))
        shutil.rmtree(git_coord.long_path_spelling(made))  # long leaves, also on a share


def _units(path: Path) -> int:
    return len(str(path).encode("utf-16-le", "surrogatepass")) // 2  # as the product counts


def _folder_of_length(base: Path, length: int) -> Path:  # a real one, exactly *length* units
    path = Path(os.path.realpath(base))
    assert _units(path) + 2 <= length, path
    while _units(path) < length:
        room = length - _units(path) - 1  # units left for the next name
        path /= "d" * (min(room, 100) - (room == 101))  # never leave one unit: no name fills it
    Path(git_coord.long_path_spelling(str(path))).mkdir(parents=True)  # long paths off
    return path


def _git_layout(root: Path) -> Path:  # git's own three, written directly: git itself is faked
    for name in ("objects", "refs"):
        (root / ".git" / name).mkdir(parents=True)
    (root / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    return root


def _repo_folder(tmp_path: Path, length: int) -> Path:  # inside a repository rooted above it
    return _folder_of_length(_git_layout(Path(os.path.realpath(tmp_path)) / "repo"), length)


def _run(work_dir: Path, task_id: str = "long_path") -> TaskRun:  # its spec in the test's folder
    spec = str(work_dir / "t.md")
    return TaskRun(spec_path=spec, spec_content="s", task_id=task_id, work_dir=str(work_dir))


def windows(mp: pytest.MonkeyPatch, tmp_path: Path) -> pytest.MonkeyPatch:
    mp.setattr(git_coord.platform_compat, "IS_WINDOWS", True)
    mp.setattr(git_coord, "sandboxed_spawn_argv_async", _plain_argv)
    top, real = Path(os.path.realpath(tmp_path)), git_coord._holds_a_repository
    plain = git_coord.platform_compat.strip_extended_length_prefix  # no repository above tmp_path
    mp.setattr(git_coord, "_holds_a_repository", lambda f: plain(f).is_relative_to(top) and real(f))
    return mp


def _spawn_raises(error: OSError) -> Callable[[pytest.MonkeyPatch], None]:
    spawn = AsyncMock(side_effect=error)
    return lambda mp: mp.setattr(git_coord, "create_subprocess_limited", spawn)


_WINERROR_267 = _spawn_raises(NotADirectoryError(267, "The directory name is invalid"))


def _git_answers_not_a_repo(monkeypatch: pytest.MonkeyPatch, code: int = 128) -> None:  # its no
    exit_code = AsyncMock(return_value=SimpleNamespace(returncode=code))  # after windows()
    monkeypatch.setattr(git_coord, "create_subprocess_limited", exit_code)
    monkeypatch.setattr(git_coord, "_read_git_output", AsyncMock())


def _git_probe_pauses(mp: pytest.MonkeyPatch, tr: TaskRunner, task_id: str) -> None:  # once
    probes: list[bool] = []

    async def _probe(*_a: object, **_k: object) -> SimpleNamespace:  # then git's no
        if not probes:
            probes.append(True)
            tr.pause(task_id)  # the operator pauses while git probes
            await asyncio.sleep(0)  # where the pause's cancel lands
        return SimpleNamespace(returncode=128)

    mp.setattr(git_coord, "create_subprocess_limited", _probe)  # after _git_answers_not_a_repo


def _reparse_tag(monkeypatch: pytest.MonkeyPatch, tag: int) -> None:  # Windows' lstat of a .git
    def _lstat(path: str, real: Callable = os.lstat, **kw: object) -> object:  # tag added
        if ".git" not in Path(os.fsdecode(path)).parts:  # the temp root's rmtree reads it plain
            return real(path, **kw)
        st, tags = real(path, **kw), {"st_file_attributes": 0x400, "st_reparse_tag": tag}
        return SimpleNamespace(**{k: getattr(st, k) for k in dir(st) if k[:3] == "st_"} | tags)

    monkeypatch.setattr(git_coord.os, "lstat", _lstat)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "length, refuse",
    [(302, _WINERROR_267)]
    + [(n, _git_answers_not_a_repo) for n in (_LIMIT, 255, 250, 251)]
    + [(252, _spawn_raises(PermissionError(13, "Access is denied")))],  # git cannot start there
    ids=["winerror-267", "git-128-at-the-limit", "past-a-stale-.git", "gitdir-file", "cloud-.git"]
    + ["git-cannot-start"],
)
async def test_a_long_repo_folder_is_refused_with_its_length(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, length: int, refuse: Callable[..., None]
) -> None:
    work = _repo_folder(tmp_path, length)
    if length == 255:  # an interrupted git init between the folder and its repository
        (work.parent / ".git").mkdir()
    elif length == 250:  # a submodule or linked worktree: a gitdir: file in place, never read
        (work.parent / ".git").write_text("gitdir: elsewhere\n", encoding="utf-8")
    elif length == 251:  # a cloud-files placeholder: a reparse point holding its own data
        _reparse_tag(monkeypatch, 0x9000001A)
    refuse(windows(monkeypatch, tmp_path))
    with pytest.raises(git_coord.WorkspacePathTooLong) as excinfo:
        await git_coord.init_workspace(run := _run(work))
    assert f"{length} characters" in (message := str(excinfo.value)) and str(work) in message
    assert f"{_LIMIT} characters or more" in message
    assert run.git_enabled is False and run.worktree_path == ""


_IN_PLACE = "one under the limit|one under, extended spelling|no repository above|stale .git"
_IN_PLACE += "|stale .git HEAD|stale .git HEAD objects/|stale .git HEAD objects/ refs/|linked .git"
_IN_PLACE += "|junction .git|empty .git file|missing folder|missing git|posix"


@pytest.mark.asyncio
@pytest.mark.parametrize("where", _IN_PLACE.split("|"))
async def test_these_folders_run_in_place_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    (root := tmp_path / "plain").mkdir()
    if where.startswith("stale"):  # what an interrupted git init can leave; HEAD empty
        (root / ".git").mkdir()
        for name in where.split()[2:]:
            (root / ".git" / name).mkdir() if name.endswith("/") else (root / ".git" / name).touch()
    elif where == "empty .git file":  # git refuses it as a gitdir: file and stops there
        (root / ".git").touch()
    elif where == "linked .git":  # a link inside a repository, a junction on Windows
        make_dir_link(root / ".git", _git_layout(Path(os.path.realpath(tmp_path))) / ".git")
    elif where == "junction .git":  # a name surrogate: a link to another name, never followed
        _reparse_tag(monkeypatch, 0xA0000003) if _git_layout(root) else None
    if where in ("one under the limit", "posix", "missing git", "missing folder"):
        work = _repo_folder(tmp_path, _LIMIT - 1 if where == "one under the limit" else 300)
    elif where == "one under, extended spelling":  # the prefix is not part of the folder's path
        made = str(_repo_folder(tmp_path, _LIMIT - 1))
        work = Path(git_coord.long_path_spelling(made) if os.name == "nt" else "\\\\?\\" + made)
        if os.name != "nt":  # POSIX reads the prefix as a folder: an uncounted prefix finds it
            monkeypatch.chdir(tmp_path)
            (Path(os.path.realpath(tmp_path)) / "\\\\?\\").symlink_to("/")
    else:
        work = _folder_of_length(root, 300)
    _git_answers_not_a_repo(windows(monkeypatch, tmp_path))
    if where == "posix":  # the Windows check is off: POSIX keeps main's answer
        monkeypatch.setattr(git_coord.platform_compat, "IS_WINDOWS", False)
    if where == "missing folder":
        work = work / "gone"
        _WINERROR_267(monkeypatch)
    elif where == "missing git":
        _spawn_raises(FileNotFoundError(2, "No such file or directory", "git"))(monkeypatch)
    await git_coord.init_workspace(run := _run(work))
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
    _git_answers_not_a_repo(monkeypatch, 0)  # git reads it: a restart makes its worktree
    await git_coord.refuse_a_long_repo_path(str(long))
    with pytest.raises(git_coord.WorkspacePathTooLong, match="Start a new run from its spec"):
        await git_coord.refuse_a_long_repo_path(str(long), no_worktree=True)  # a retry has none


def test_the_long_spelling_keeps_a_share_a_share() -> None:  # Windows' own forms, on any host
    for plain, long in [
        ("C:\\w\\d", "\\\\?\\C:\\w\\d"),
        ("\\\\srv\\sh\\d", "\\\\?\\UNC\\srv\\sh\\d"),
    ]:
        assert git_coord._extended_spelling(plain) == long
        assert git_coord._extended_spelling(long) == long  # already extended: as it is


@pytest.mark.asyncio
async def test_a_kept_record_outlives_a_restart_and_a_cancel_of_the_paused_run(
    tmp_path: Path,
) -> None:
    (progress := tmp_path / "TASK_PROGRESS.md").write_bytes(before := "- ✅ Task 1\n".encode())
    tr = TaskRunner(sessions=_make_mock_sessions(), auto_test=False, work_dir=tmp_path)
    run = _run(tmp_path, "kept")  # paused while the length check ran, before it planned
    run.status, run.progress_kept, tr._runs["kept"] = "paused", True, run
    tr._persist_runs()
    again = TaskRunner(sessions=_make_mock_sessions(), auto_test=False, work_dir=tmp_path)
    async with asyncio.timeout(FALLBACK_TIMEOUT_SECS):
        assert await again.cancel_paused("kept")
    assert (again._runs["kept"].status, progress.read_bytes()) == ("cancelled", before)


@pytest.mark.asyncio
@pytest.mark.parametrize("check", ["refuse_a_long_repo_path", "init_workspace", "_notify"])
async def test_the_mark_is_saved_before_a_length_check_a_crash_can_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, check: str
) -> None:
    tr = TaskRunner(
        sessions=(sessions := _make_mock_sessions()), auto_test=False, work_dir=tmp_path
    )
    tr._notify = AsyncMock()  # type: ignore[method-assign]
    saved: list[bool] = []

    async def _crash_in_the_check(*_a: object, **_k: object) -> None:  # a restart reads this
        again = TaskRunner(sessions=sessions, auto_test=False, work_dir=tmp_path)
        saved.append(again._runs["long"].progress_kept)
        raise asyncio.CancelledError

    if check == "_notify":  # cancelled before the check starts: no mark, no steps, as on main
        tr._notify = AsyncMock(side_effect=asyncio.CancelledError)  # type: ignore[method-assign]
    else:
        mod = taskrunner if check[0] == "r" else git_coord
        monkeypatch.setattr(mod, check, _crash_in_the_check)
    work = _repo_folder(windows(monkeypatch, tmp_path) and tmp_path, 300)
    _git_answers_not_a_repo(monkeypatch, 0)  # git reads it: the first check lets it plan
    (spec := tmp_path / "spec.md").write_text("# Feature\nBuild it.", encoding="utf-8")
    step = Step(index=1, title="a", description="d")
    with patch.object(tr, "_decompose", return_value=[step]):
        async with asyncio.timeout(FALLBACK_TIMEOUT_SECS):
            run = await tr.run(spec, task_id="long", workspace_dir=str(work))
    kept = check != "_notify"
    assert (saved, run.status, run.progress_kept) == ([True] * kept, "cancelled", kept)


_MESSAGE = "The project folder's path is 300 characters long"
_refuse_workspace = AsyncMock(side_effect=git_coord.WorkspacePathTooLong(_MESSAGE))
_PATHS = "spec|spec-while-the-gateway-stops|spec-with-no-plan|plan|plan-while-the-gateway-stops"
_PATHS += "|restart|retry|retry-once-git-reads-it|restart-with-no-plan|retry-cancelled-with-no-plan"
_PATHS += "|retry-with-no-plan-at-the-long-path|spec-git-launch-refused-at-the-long-path"
_PATHS += "|restart-with-no-steps-on-posix|retry-with-no-steps-at-a-short-windows-path"
_PATHS += "|restart-with-no-steps-in-a-long-plain-folder"  # restarts as on main
_PATHS += "|spec-git-launch-refused-at-a-short-windows-path"  # that one plans as on main
_PATHS += "|spec-git-launch-cancelled-at-the-long-path|plan-git-launch-cancelled-at-the-long-path"
_PATHS += "|plan-git-launch-refused-at-the-long-path"


@pytest.mark.asyncio
@pytest.mark.parametrize("path", _PATHS.split("|"))  # "-with-no-plan": stopped before it planned
async def test_a_start_fails_and_a_restart_or_retry_is_refused_with_the_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    (sessions := _make_mock_sessions()).admission_closed = False
    sessions.get_or_create = AsyncMock(return_value=(_make_provider(), True, False))
    tr = TaskRunner(sessions=sessions, auto_test=False, work_dir=tmp_path)
    tr._notify = AsyncMock()  # type: ignore[method-assign]
    monkeypatch.setattr(tr, "_stopping", lambda: path.endswith("stops"))
    step = Step(index=1, title="a", description="d", status=StepStatus.PENDING, result="kept")
    run, ran = _run(tmp_path, "long"), "no-steps" in path  # those restart as on main
    run.status = "planned" if path.startswith("plan") else "failed"
    tr._runs["long"], run.tasks = run, [] if "no-" in path else [step]
    (spec := tmp_path / "spec.md").write_text("# Feature\nBuild it.", encoding="utf-8")
    (progress := tmp_path / "TASK_PROGRESS.md").write_bytes(before := "- ✅ Task 1\n".encode())
    if not ran and "launch" not in path:  # the refusal, faked, at a long Windows repository
        monkeypatch.setattr(git_coord, "init_workspace", _refuse_workspace)
        _git_answers_not_a_repo(windows(monkeypatch, tmp_path), 0)  # the spec's first check
        run.work_dir = str(_repo_folder(tmp_path / "first", 300))
    run.progress_kept = "no-plan" in path  # the length check stopped it before it planned
    if path.endswith("no-plan") and path[:4] != "spec":  # at the long path, moved away since
        run.work_dir = str(tmp_path.joinpath(*["moved"] * 50))
        run.error, run.status = ("", "cancelled") if "cancel" in path else (_MESSAGE, run.status)
    if path.endswith(("git-reads-it", "long-path", "windows-path")):  # git's answer: yes or no
        _git_answers_not_a_repo(windows(monkeypatch, tmp_path), 0 if "-git-r" in path else 128)
        run.work_dir = str(_repo_folder(tmp_path, _LIMIT - ("short" in path)))
        if "launch" in path:  # git cannot start there
            cancel = asyncio.CancelledError() if "cancel" in path else None
            _spawn_raises(cancel or PermissionError(13, "Access is denied"))(monkeypatch)
    elif path.endswith("plain-folder"):  # long, with no repository: no check ever stopped it
        _git_answers_not_a_repo(windows(monkeypatch, tmp_path))
        run.work_dir = str(_folder_of_length(tmp_path, 300))
    elif path in ("spec-with-no-plan", "restart", "retry"):  # the others: a moved, short folder
        monkeypatch.setattr(taskrunner, "refuse_a_long_repo_path", _refuse_workspace)
    with (
        patch.object(TaskRunner, "_execute_tasks", new_callable=AsyncMock) as execute,
        patch.object(TaskRunner, "_watchdog_loop", AsyncMock()),
        patch.object(tr, "_decompose", return_value=[step] * ("launch" not in path)) as decompose,
    ):
        async with asyncio.timeout(FALLBACK_TIMEOUT_SECS):
            call = tr.retry_from_task("long", 1) if "retry" in path else None
            if path.startswith("spec"):
                run = await tr.run(spec, workspace_dir=run.work_dir)
            elif path.startswith("plan") or ran:
                await tr._tasks[await (call or tr.execute_plan("long"))]
            else:  # refused before its steps are reset: the person keeps their results
                why = "Start the spec again" if "no-plan" in path else "The project folder's"
                if path.endswith("git-reads-it"):  # git reads it, but a retry has no worktree
                    why = "Start a new run from its spec"
                with pytest.raises(ValueError, match=why):
                    await (call or tr.execute_plan("long"))
    assert (execute.called, step.result) == (ran, "kept")  # a run that ran writes its progress
    assert (progress.read_bytes() == before) is (not ran and "short" not in path)
    assert run.status == ("completed" if ran else "cancelled" if "cancel" in path else "failed")
    if path.startswith(("spec", "plan")) and "launch" not in path:
        assert run.error == _MESSAGE
        tr._notify.assert_any_await("Error: Task error", _MESSAGE, run=run)
    if "launch-refused-at-the-long" in path:  # git could not start, where it cannot work anyway
        assert run.error.startswith(f"The project folder's path is {_LIMIT} characters long")
    assert decompose.called is (path[:4] == "spec" and not path.endswith(("plan", "long-path")))


@pytest.mark.asyncio
@pytest.mark.parametrize("call", ["restart", "retry"])
async def test_a_run_deleted_while_the_path_check_runs_does_not_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, call: str
) -> None:
    (sessions := _make_mock_sessions()).admission_closed = False
    tr = TaskRunner(sessions=sessions, auto_test=False, work_dir=tmp_path)
    step = Step(index=1, title="a", description="d", status=StepStatus.FAILED, result="kept")
    run = _run(tmp_path, "long")
    run.status, run.tasks, tr._runs["long"] = "failed", [step], run

    async def _deleted_meanwhile(*_a: object, **_k: object) -> None:  # the check lets it start
        assert await tr.delete_run("long")

    deleted = AsyncMock(side_effect=_deleted_meanwhile)
    monkeypatch.setattr(taskrunner, "refuse_a_long_repo_path", deleted)
    with patch.object(TaskRunner, "_execute_tasks", new_callable=AsyncMock) as execute:
        async with asyncio.timeout(FALLBACK_TIMEOUT_SECS):
            with pytest.raises(ValueError, match="Run long not found"):
                await (
                    tr.retry_from_task("long", 1) if call == "retry" else tr.execute_plan("long")
                )
    assert (deleted.await_count, execute.called) == (1, False) and "long" not in tr._tasks
    assert (step.status, step.result, tr._runs) == (StepStatus.FAILED, "kept", {})


@pytest.mark.asyncio
@pytest.mark.parametrize("call", ["restart", "retry"])
@pytest.mark.parametrize("left", ["nothing at the old path", "an empty folder at the old path"])
@pytest.mark.parametrize("stop", ["refused", "paused in the check"])
async def test_a_restart_or_retry_after_the_repository_moved_keeps_the_checkpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, call: str, left: str, stop: str
) -> None:  # the refusal says to move the repository and run it again; the spec stays put
    (sessions := _make_mock_sessions()).admission_closed = False
    sessions.get_or_create = AsyncMock(return_value=(_make_provider(), True, False))
    tr = TaskRunner(sessions=sessions, auto_test=False, work_dir=tmp_path)
    tr._notify = AsyncMock()  # type: ignore[method-assign]
    _git_answers_not_a_repo(windows(monkeypatch, tmp_path))
    (specs := tmp_path / "specs").mkdir()
    work = _repo_folder(tmp_path, 300)
    (spec := specs / "spec.md").write_text("# Feature\nBuild it.", encoding="utf-8")
    (progress := specs / "TASK_PROGRESS.md").write_bytes(before := "- ✅ Task 1\n".encode())
    step = Step(index=1, title="a", description="d", status=StepStatus.PENDING, result="kept")
    run = TaskRun(spec_path=str(spec), spec_content="s", task_id="moved", work_dir=str(work))
    run.status, run.tasks, tr._runs["moved"] = "planned", [step], run
    if stop == "paused in the check":
        _git_probe_pauses(monkeypatch, tr, "moved")
    with (
        patch.object(TaskRunner, "_execute_tasks", new_callable=AsyncMock) as execute,
        patch.object(TaskRunner, "_watchdog_loop", AsyncMock()),
    ):
        async with asyncio.timeout(FALLBACK_TIMEOUT_SECS):
            await tr._tasks[await tr.execute_plan("moved")]  # the length check stops it
            assert (run.status, run.progress_kept, progress.read_bytes()) == (
                "failed" if stop == "refused" else "paused",
                True,
                before,
            )
            await asyncio.to_thread(rename_with_retry, tmp_path / "repo", tmp_path / "moved-repo")
            if left.startswith("an empty"):  # the contents moved, or the folder made again
                Path(git_coord.long_path_spelling(str(work))).mkdir(parents=True)
            with pytest.raises(ValueError, match="no longer holds its repository"):
                await (
                    tr.retry_from_task("moved", 1) if call == "retry" else tr.execute_plan("moved")
                )
    assert (execute.called, step.result, progress.read_bytes()) == (False, "kept", before)


@pytest.mark.asyncio
@pytest.mark.parametrize("call", ["restart", "retry"])
@pytest.mark.parametrize("stop", ["paused in the check", "its first save failed"])
async def test_a_run_stopped_at_the_check_in_a_long_plain_folder_resumes_as_on_main(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, call: str, stop: str
) -> None:  # no repository there, so no mark: the check never stops that run
    (sessions := _make_mock_sessions()).admission_closed = False
    sessions.get_or_create = AsyncMock(return_value=(_make_provider(), True, False))
    tr = TaskRunner(sessions=sessions, auto_test=False, work_dir=tmp_path)
    tr._notify = AsyncMock()  # type: ignore[method-assign]
    _git_answers_not_a_repo(windows(monkeypatch, tmp_path))
    run = _run(_folder_of_length(tmp_path, 300), "plain")
    run.tasks = [Step(index=1, title="a", description="d", status=StepStatus.PENDING)]
    run.status, tr._runs["plain"] = "planned", run
    if stop == "paused in the check":
        _git_probe_pauses(monkeypatch, tr, "plain")
    else:  # the save that follows the mark's own check, once
        save, failed = tr._apersist_runs, []

        async def _disk_full() -> None:
            if run.status == "running" and not failed:
                failed.append(True)
                raise OSError(28, "No space left on device")
            await save()

        monkeypatch.setattr(tr, "_apersist_runs", _disk_full)
    with (
        patch.object(TaskRunner, "_execute_tasks", new_callable=AsyncMock) as execute,
        patch.object(TaskRunner, "_watchdog_loop", AsyncMock()),
    ):
        async with asyncio.timeout(FALLBACK_TIMEOUT_SECS):
            await tr._tasks[await tr.execute_plan("plain")]
            assert run.status == ("paused" if stop.startswith("paused") else "failed")
            started = (
                tr.retry_from_task("plain", 1) if call == "retry" else tr.execute_plan("plain")
            )
            await tr._tasks[await started]
    assert (execute.called, run.status, run.progress_kept) == (True, "completed", False)


@pytest.mark.asyncio
async def test_a_spec_start_gets_the_check_where_only_the_long_spelling_reaches_its_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:  # Windows with long paths off: past 259 units the plain spelling is refused
    tr = TaskRunner(sessions=_make_mock_sessions(), auto_test=False, work_dir=tmp_path)
    tr._notify = AsyncMock()  # type: ignore[method-assign]
    _git_answers_not_a_repo(windows(monkeypatch, tmp_path))
    work = _repo_folder(tmp_path, 300)
    (spec := tmp_path / "spec.md").write_text("# Feature\nBuild it.", encoding="utf-8")
    real_mkdir = Path.mkdir

    def _mkdir(self: Path, *args: object, **kwargs: object) -> None:
        if _units(self) > 259 and not str(self).startswith("\\\\?\\"):
            raise FileNotFoundError(3, "The system cannot find the path specified", str(self))
        real_mkdir(self, *args, **kwargs)  # type: ignore[arg-type]

    step = Step(index=1, title="a", description="d")
    with pytest.MonkeyPatch.context() as mp, patch.object(tr, "_decompose", return_value=[step]):
        mp.setattr(Path, "mkdir", _mkdir)  # undone before the temp folder is removed
        if os.name != "nt":  # Windows' spelling, read on POSIX through a folder named for it
            mp.setattr(
                run_lifecycle, "long_path_spelling", lambda p: "\\\\?\\" + os.path.abspath(p)
            )
            mp.chdir(tmp_path)
            (Path(os.path.realpath(tmp_path)) / "\\\\?\\").symlink_to("/")
        async with asyncio.timeout(FALLBACK_TIMEOUT_SECS):
            run = await tr.run(spec, workspace_dir=str(work))
    assert (run.status, run.tasks) == ("failed", [])  # refused before it planned
    assert run.error.startswith("The project folder's path is 300 characters long")


@pytest.mark.asyncio
@pytest.mark.parametrize("length", [_LIMIT - 1, _LIMIT])
async def test_only_a_long_spec_folder_is_made_in_the_long_spelling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, length: int
) -> None:  # a shorter folder is made in its own spelling, as on main
    tr = TaskRunner(sessions=_make_mock_sessions(), auto_test=False, work_dir=tmp_path)
    tr._notify = AsyncMock(side_effect=asyncio.CancelledError)  # type: ignore[method-assign]
    work = _folder_of_length(windows(monkeypatch, tmp_path) and tmp_path, length)
    (spec := tmp_path / "spec.md").write_text("# Feature\nBuild it.", encoding="utf-8")
    made: list[str] = []
    real_mkdir = Path.mkdir

    def _mkdir(self: Path, *args: object, **kwargs: object) -> None:
        made.append(str(self))
        real_mkdir(self, *args, **kwargs)  # type: ignore[arg-type]

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(Path, "mkdir", _mkdir)  # undone before the temp folder is removed
        if os.name != "nt":  # Windows' spelling, read on POSIX through a folder named for it
            mp.setattr(
                run_lifecycle, "long_path_spelling", lambda p: "\\\\?\\" + os.path.abspath(p)
            )
            mp.chdir(tmp_path)
            (Path(os.path.realpath(tmp_path)) / "\\\\?\\").symlink_to("/")
        async with asyncio.timeout(FALLBACK_TIMEOUT_SECS):
            await tr.run(spec, workspace_dir=str(work))
    spelled = [m for m in made if m.endswith(work.name)]
    assert spelled and all(m.startswith("\\\\?\\") is (length >= _LIMIT) for m in spelled), made
