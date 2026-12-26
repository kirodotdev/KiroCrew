"""Clearing ``taskrunner.workspace_dir`` live sends the next run to the default base.

A gateway that booted with ``taskrunner.workspace_dir`` set builds its runner with
that folder. When the person later clears the field (Settings, or any writer of
``config.json``) the next run entry adopts the cleared value. Empty means the
per-spec behaviour: each spec path gets ``<work_dir>/<spec stem>-<hash>`` under the base
the gateway handed the runner (its ``taskrunner:main`` session work dir), the same
place a restart with the cleared config uses. The run must not keep landing inside
the folder the person just removed.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.taskrunner import TaskRunner, _resolve_workspace_dir
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


def _sessions() -> MagicMock:
    sessions = MagicMock()
    sessions.get_pid = MagicMock(return_value=None)
    sessions.get_or_create = AsyncMock()
    sessions.release = MagicMock()
    return sessions


def _cfg(workspace_dir: str) -> KiroCrewConfig:
    cfg = KiroCrewConfig()
    cfg.taskrunner.workspace_dir = workspace_dir
    return cfg


def _runner(base: Path, workspace: str) -> TaskRunner:
    # The gateway passes the config value as the ctor argument, so the baseline
    # and the ctor value agree (service_boot.py builds it this way).
    with (
        patch("kiro_crew.taskrunner.compute_memory_sized_parallel_cap", return_value=9),
        patch("kiro_crew.taskrunner.KiroCrewConfig.load", return_value=_cfg(workspace)),
    ):
        return TaskRunner(
            sessions=_sessions(), auto_test=False, work_dir=base, workspace_dir=workspace
        )


def _refresh(runner: TaskRunner, cfg: KiroCrewConfig) -> None:
    with (
        patch("kiro_crew.taskrunner.live.snapshot", return_value=cfg),
        patch("kiro_crew.taskrunner.compute_memory_sized_parallel_cap", return_value=9),
    ):
        runner._refresh_from_config()


def _dirs(tmp_path: Path) -> tuple[Path, Path, Path]:
    base = tmp_path / "taskrunner-main"
    project = tmp_path / "project"
    other = tmp_path / "other"
    for d in (base, project, other):
        d.mkdir()
    return base, project, other


def test_clearing_the_boot_workspace_returns_to_the_default_base(tmp_path: Path) -> None:
    base, project, _ = _dirs(tmp_path)
    runner = _runner(base, str(project))
    assert Path(runner._workspace_dir) == project.resolve()

    _refresh(runner, _cfg(""))

    assert runner._workspace_dir == ""
    assert runner._work_dir == base, (
        f"after taskrunner.workspace_dir was cleared the next run's base is "
        f"{runner._work_dir}, the folder that was cleared, not the default {base}"
    )


def test_clearing_after_a_live_move_returns_to_the_default_base(tmp_path: Path) -> None:
    base, project, other = _dirs(tmp_path)
    runner = _runner(base, str(project))
    _refresh(runner, _cfg(str(other)))
    assert runner._work_dir == other.resolve()

    _refresh(runner, _cfg(""))

    assert runner._work_dir == base


def test_writing_the_boot_value_back_still_restores_it(tmp_path: Path) -> None:
    """Unchanged behaviour the fix must keep: back to the ctor value is the ctor target."""
    base, project, other = _dirs(tmp_path)
    runner = _runner(base, str(project))
    _refresh(runner, _cfg(str(other)))
    _refresh(runner, _cfg(str(project)))
    assert Path(runner._workspace_dir) == project.resolve()
    assert runner._work_dir == project.resolve()


def test_no_boot_workspace_keeps_its_base(tmp_path: Path) -> None:
    """Unchanged behaviour: a runner built with no workspace returns to its base."""
    base, project, _ = _dirs(tmp_path)
    runner = _runner(base, "")
    _refresh(runner, _cfg(str(project)))
    assert runner._work_dir == project.resolve()
    _refresh(runner, _cfg(""))
    assert runner._work_dir == base


@pytest.mark.asyncio
async def test_a_run_after_the_clear_works_outside_the_cleared_folder(tmp_path: Path) -> None:
    """What a person sees: the run's folder (``run.work_dir``) after the clear."""
    base, project, _ = _dirs(tmp_path)
    runner = _runner(base, str(project))
    spec = tmp_path / "fix-login.md"
    spec.write_text("# Fix login\nMake the login form work.", encoding="utf-8")
    seen: dict[str, str] = {}

    async def _stop(run, *_a, **_k):
        seen["work_dir"] = run.work_dir
        raise RuntimeError("stop after the work dir is bound")

    with (
        patch("kiro_crew.taskrunner.live.snapshot", return_value=_cfg("")),
        patch("kiro_crew.taskrunner.compute_memory_sized_parallel_cap", return_value=9),
        patch.object(runner, "_grant_run_trust", side_effect=_stop),
        pytest.raises(RuntimeError, match="stop after"),
    ):
        await runner.run(spec)

    work_dir = Path(seen["work_dir"])
    assert project.resolve() not in (work_dir, *work_dir.parents), (
        f"a run started after taskrunner.workspace_dir was cleared works in {work_dir}, "
        f"inside the cleared folder {project.resolve()}"
    )
    assert work_dir.parent == base and work_dir.name.startswith("fix-login-")


@pytest.mark.parametrize("setting", ["", "project"])
@pytest.mark.asyncio
async def test_a_start_names_the_folder_its_run_works_in(tmp_path: Path, setting: str) -> None:
    """The folder a start answers is read from the same setting the run reads."""
    base, project, _ = _dirs(tmp_path)
    runner = _runner(base, "" if setting else str(project))
    spec = tmp_path / "fix-login.md"
    spec.write_text("# Fix login\nMake the login form work.", encoding="utf-8")
    seen: list[str] = []

    async def _stop(run, *_a, **_k):
        seen.append(run.work_dir)
        raise RuntimeError("stop after the work dir is bound")

    live = _cfg(str(project) if setting else "")
    with (
        patch("kiro_crew.taskrunner.live.snapshot", return_value=live),
        patch("kiro_crew.taskrunner.compute_memory_sized_parallel_cap", return_value=9),
        patch.object(runner, "_grant_run_trust", side_effect=_stop),
    ):
        task_id = await runner.start_background(spec)
        named = runner._runs[task_id].work_dir
        await runner._tasks[task_id]

    assert seen == [named]
    if setting:
        assert named == str(project.resolve())
    else:
        assert Path(named).parent == base and Path(named).name.startswith("fix-login-")


@pytest.mark.asyncio
async def test_the_folder_pick_touches_no_spec_path_the_file_gate_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The folder of a refused spec path is named from its file name, as on main: until
    ``start_background`` returns, picking it neither resolves, stats nor lists the path.
    A share, which the gate refuses on Windows, where a probe of it is a network logon.
    What the run does with the path after that is not checked here."""
    from kiro_crew import hooks

    base, _, _ = _dirs(tmp_path)
    runner = _runner(base, "")
    spec = Path("//server/share/fix-login.md")
    monkeypatch.setattr(hooks, "validate_file_path", lambda raw, **_k: None)
    gate = hooks.validate_file_path
    assert gate(str(spec)) is None
    probes: list[str] = []
    in_gate = threading.local()

    def _gated(raw: str, **kw):
        in_gate.on = True
        try:
            return gate(raw, **kw)
        finally:
            in_gate.on = False

    def _recording(name: str, real):
        def probe(target, *a, **k):
            if not getattr(in_gate, "on", False) and str(target).endswith("fix-login.md"):
                probes.append(f"{name} {target}")
            return real(target, *a, **k)

        return probe

    monkeypatch.setattr(hooks, "validate_file_path", _gated)
    monkeypatch.setattr(Path, "resolve", _recording("resolve", Path.resolve))
    monkeypatch.setattr(Path, "stat", _recording("stat", Path.stat))
    monkeypatch.setattr("os.stat", _recording("os.stat", os.stat))
    monkeypatch.setattr("os.listdir", _recording("listdir", os.listdir))
    monkeypatch.setattr("os.scandir", _recording("scandir", os.scandir))

    async def _stop(run, *_a, **_k):
        raise RuntimeError("stop after the work dir is bound")

    with (
        patch("kiro_crew.taskrunner.live.snapshot", return_value=_cfg("")),
        patch("kiro_crew.taskrunner.compute_memory_sized_parallel_cap", return_value=9),
        patch.object(runner, "_grant_run_trust", side_effect=_stop),
    ):
        task_id = await runner.start_background(spec)
        started = list(probes)
        named = runner._runs[task_id].work_dir
        await runner._tasks[task_id]

    assert started == []
    assert Path(named) == base / "fix-login"
    assert not runner._runs[task_id].owns_task_dir


@pytest.mark.asyncio
async def test_a_start_never_resolves_a_saved_runs_spec_path_the_file_gate_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A saved run of a refused share path worked in the ``<stem>`` folder. A later start of
    a local spec with that stem compares saved runs' spec paths with its own, and skips
    that one unresolved and unlisted: on Windows a probe of a share is a network logon."""
    from kiro_crew import hooks

    base, _, _ = _dirs(tmp_path)
    runner = _runner(base, "")
    real_gate = hooks.validate_file_path
    monkeypatch.setattr(
        hooks,
        "validate_file_path",
        lambda raw, **kw: (
            None if raw.replace("\\", "/").startswith("//server/") else real_gate(raw, **kw)
        ),
    )
    local = tmp_path / "proj" / "fix-login.md"
    local.parent.mkdir()
    local.write_text("# Fix login\nMake the login form work.", encoding="utf-8")

    async def _stop(run, *_a, **_k):
        raise RuntimeError("stop after the work dir is bound")

    with (
        patch("kiro_crew.taskrunner.live.snapshot", return_value=_cfg("")),
        patch("kiro_crew.taskrunner.compute_memory_sized_parallel_cap", return_value=9),
        patch.object(runner, "_grant_run_trust", side_effect=_stop),
    ):
        shared = Path("//server/share/fix-login.md")
        first = await runner.start_background(shared, input_content="# Fix login\nDo it.")
        await runner._tasks[first]
        assert Path(runner._runs[first].work_dir) == base / "fix-login"
        (base / "fix-login").mkdir(exist_ok=True)

        probes: list[str] = []

        def _recording(name: str, real):
            def probe(target=".", *a, **k):
                if str(target).replace("\\", "/").startswith("//server"):
                    probes.append(f"{name} {target}")
                return real(target, *a, **k)

            return probe

        monkeypatch.setattr(Path, "resolve", _recording("resolve", Path.resolve))
        monkeypatch.setattr(os, "listdir", _recording("listdir", os.listdir))
        second = await runner.start_background(local)
        named = Path(runner._runs[second].work_dir)
        await runner._tasks[second]

    assert probes == []
    assert named.parent == base and named.name.startswith("fix-login-")


@pytest.mark.asyncio
async def test_a_setting_that_moves_after_the_start_leaves_its_folder(tmp_path: Path) -> None:
    """The run works in the folder its start named, and the loop never resolves the setting."""
    base, first, second = _dirs(tmp_path)
    runner = _runner(base, "")
    spec = tmp_path / "fix-login.md"
    spec.write_text("# Fix login\nMake the login form work.", encoding="utf-8")
    seen: list[str] = []
    on_loop: list[str] = []
    resolve = _resolve_workspace_dir

    def _resolve(raw: str) -> str:
        if raw and threading.current_thread() is threading.main_thread():
            on_loop.append(raw)
        return resolve(raw)

    async def _stop(run, *_a, **_k):
        seen.append(run.work_dir)
        raise RuntimeError("stop after the work dir is bound")

    with (
        patch("kiro_crew.taskrunner.live.snapshot", return_value=_cfg(str(first))) as setting,
        patch("kiro_crew.taskrunner.compute_memory_sized_parallel_cap", return_value=9),
        patch("kiro_crew.taskrunner._resolve_workspace_dir", _resolve),
        patch.object(runner, "_grant_run_trust", side_effect=_stop),
    ):
        task_id = await runner.start_background(spec)
        assert on_loop == []
        setting.return_value = _cfg(str(second))
        await runner._tasks[task_id]

    assert seen == [str(first.resolve())]


@pytest.mark.parametrize("setting", ["", "project"])
@pytest.mark.asyncio
async def test_a_run_owns_the_folder_its_start_found_only_when_the_runner_made_it(
    tmp_path: Path, setting: str
) -> None:
    """A start's folder from the setting stays the user's when the setting is cleared later."""
    base, project, _ = _dirs(tmp_path)
    runner = _runner(base, "")
    spec = tmp_path / "fix-login.md"
    spec.write_text("# Fix login\nMake the login form work.", encoding="utf-8")
    seen: list[tuple[str, bool]] = []

    async def _stop(run, *_a, **_k):
        seen.append((run.work_dir, run.owns_task_dir))
        raise RuntimeError("stop after the work dir is bound")

    with (
        patch(
            "kiro_crew.taskrunner.live.snapshot", return_value=_cfg(setting and str(project))
        ) as cfg,
        patch("kiro_crew.taskrunner.compute_memory_sized_parallel_cap", return_value=9),
        patch.object(runner, "_grant_run_trust", side_effect=_stop),
    ):
        task_id = await runner.start_background(spec)
        cfg.return_value = _cfg("")
        await runner._tasks[task_id]

    [(work_dir, owned)] = seen
    assert owned is not bool(setting)
    assert work_dir == (str(project.resolve()) if setting else runner._runs[task_id].work_dir)


async def _start_in_legacy_folder(runner: TaskRunner, spec: Path, on_bind=None) -> tuple:
    """Start *spec* with no workspace set; the run's folder and ownership as its step sees them."""
    seen: list[tuple[str, bool]] = []

    async def _stop(run, *_a, **_k):
        seen.append((run.work_dir, run.owns_task_dir))
        if on_bind is not None:
            await on_bind(run)
        raise RuntimeError("stop after the work dir is bound")

    with (
        patch("kiro_crew.taskrunner.live.snapshot", return_value=_cfg("")),
        patch("kiro_crew.taskrunner.compute_memory_sized_parallel_cap", return_value=9),
        patch.object(runner, "_grant_run_trust", side_effect=_stop),
    ):
        task_id = await runner.start_background(spec)
        await runner._tasks[task_id]
    return seen[0]


@pytest.mark.asyncio
async def test_an_old_folder_a_saved_run_worked_in_is_kept_as_the_users(tmp_path: Path) -> None:
    """A run kept in the ``<stem>`` folder a saved run used does not own it: it may be a workspace."""
    from kiro_crew.taskrunner import TaskRun

    base, _, _ = _dirs(tmp_path)
    legacy = base / "fix-login"
    legacy.mkdir(parents=True)
    spec = tmp_path / "fix-login.md"
    spec.write_text("# Fix login\nMake the login form work.", encoding="utf-8")
    runner = _runner(base, "")
    earlier = TaskRun(spec_path=str(spec), spec_content="s", status="completed")
    earlier.task_id, earlier.work_dir = "earlier", str(legacy)
    runner._runs["earlier"] = earlier

    assert await _start_in_legacy_folder(runner, spec) == (str(legacy), False)


@pytest.mark.asyncio
async def test_an_old_folder_a_checkpoint_points_to_is_kept_as_the_users(tmp_path: Path) -> None:
    """A checkpoint beside the spec keeps the ``<stem>`` folder, which the run does not own."""
    from kiro_crew.task_models import Task, TaskStatus
    from kiro_crew.task_reporter import save_progress
    from kiro_crew.taskrunner import TaskRun

    base, _, _ = _dirs(tmp_path)
    legacy = base / "fix-login"
    legacy.mkdir(parents=True)
    spec = tmp_path / "fix-login.md"
    spec.write_text("# Fix login\nMake the login form work.", encoding="utf-8")
    ran = TaskRun(spec_path=str(spec), spec_content="s", status="completed")
    ran.work_dir = str(legacy)  # the workspace the user had set, owned by nobody here
    ran.tasks = [Task(index=1, title="Fix login", description="d", status=TaskStatus.PASSED)]
    save_progress(ran)
    runner = _runner(base, "")

    assert await _start_in_legacy_folder(runner, spec) == (str(legacy), False)


def _committed_repo(path: Path) -> None:
    """*path* as a repository with one commit of a file in *path*."""
    import subprocess

    (path / "login.py").write_text("print('login')\n", encoding="utf-8")
    for args in (("init", "-b", "main"), ("add", "-A"), ("commit", "-qm", "a step's work")):
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t", *args],
            cwd=path,
            check=True,
            capture_output=True,
            timeout=FALLBACK_TIMEOUT_SECS,
        )


@pytest.mark.asyncio
async def test_a_repository_in_the_old_folder_gets_a_worktree_and_keeps_its_files(
    tmp_path: Path, _floor_monkeypatch
) -> None:
    """The ``<stem>`` folder a run made on main, now a repository, is isolated and kept."""
    import os

    from kiro_crew import git_coord
    from kiro_crew.task_models import Task, TaskStatus
    from kiro_crew.task_reporter import save_progress
    from kiro_crew.taskrunner import TaskRun

    _floor_monkeypatch.setattr(
        git_coord,
        "sandboxed_spawn_argv",
        lambda argv, *a, **k: (list(argv), dict(os.environ), None),
    )
    base, _, _ = _dirs(tmp_path)
    legacy = base / "fix-login"
    legacy.mkdir(parents=True)
    _committed_repo(legacy)
    spec = tmp_path / "fix-login.md"
    spec.write_text("# Fix login\nMake the login form work.", encoding="utf-8")
    ran = TaskRun(spec_path=str(spec), spec_content="s", status="completed")
    ran.work_dir = str(legacy)
    ran.tasks = [Task(index=1, title="Fix login", description="d", status=TaskStatus.PASSED)]
    save_progress(ran)
    runner = _runner(base, "")
    isolated: list[tuple[bool, str]] = []

    async def _init(run) -> None:
        await git_coord.init_workspace(run)
        isolated.append((run.git_enabled, run.worktree_path))

    assert await _start_in_legacy_folder(runner, spec, _init) == (str(legacy), False)
    [(git_enabled, worktree)] = isolated
    assert git_enabled and worktree and Path(worktree) != legacy
    assert (legacy / "login.py").read_text(encoding="utf-8") == "print('login')\n"


@pytest.mark.asyncio
async def test_the_old_folder_is_found_again_after_its_run_got_a_worktree(
    tmp_path: Path, _floor_monkeypatch
) -> None:
    """A saved run that worked in a worktree of the old folder still leads the next start there."""
    import os

    from kiro_crew import git_coord
    from kiro_crew.task_models import Task, TaskStatus
    from kiro_crew.task_reporter import save_progress
    from kiro_crew.taskrunner import TaskRun

    _floor_monkeypatch.setattr(
        git_coord,
        "sandboxed_spawn_argv",
        lambda argv, *a, **k: (list(argv), dict(os.environ), None),
    )
    base, _, _ = _dirs(tmp_path)
    legacy = base / "fix-login"
    legacy.mkdir(parents=True)
    _committed_repo(legacy)
    spec = tmp_path / "fix-login.md"
    spec.write_text("# Fix login\nMake the login form work.", encoding="utf-8")
    first = TaskRun(spec_path=str(spec), spec_content="s", status="completed")
    first.task_id, first.work_dir = "first", str(legacy)
    await git_coord.init_workspace(first)  # the old folder is not the run's: it gets a worktree
    assert first.worktree_path == first.work_dir != str(legacy) == first.repo_root
    runner = _runner(base, "")
    runner._runs["first"] = first
    other = TaskRun(spec_path=str(tmp_path / "add-signup.md"), spec_content="s", status="completed")
    other.tasks = [Task(index=1, title="Add signup", description="d", status=TaskStatus.PASSED)]
    save_progress(other)  # the checkpoint beside both specs now belongs to the other one

    assert await _start_in_legacy_folder(runner, spec) == (str(legacy), False)


async def _worktree_run(spec: Path, start: Path, floor) -> object:
    """A finished run of *spec* that started in *start* and that ``init_workspace`` isolated."""
    import os

    from kiro_crew import git_coord
    from kiro_crew.taskrunner import TaskRun

    floor.setattr(
        git_coord,
        "sandboxed_spawn_argv",
        lambda argv, *a, **k: (list(argv), dict(os.environ), None),
    )
    run = TaskRun(spec_path=str(spec), spec_content="s", status="completed")
    run.task_id, run.work_dir = "first", str(start)
    await git_coord.init_workspace(run)
    assert run.worktree_path == run.work_dir != str(start)
    return run


@pytest.mark.asyncio
async def test_an_old_folder_inside_a_larger_repository_is_found_again(
    tmp_path: Path, _floor_monkeypatch
) -> None:
    """The old folder's run worked in a worktree of the repository around it; it is still found."""
    base, _, _ = _dirs(tmp_path)
    legacy = base / "fix-login"
    legacy.mkdir()
    _committed_repo(tmp_path)  # the runner's work dir sits inside this repository
    spec = tmp_path / "fix-login.md"
    spec.write_text("# Fix login\nMake the login form work.", encoding="utf-8")
    runner = _runner(base, "")
    runner._runs["first"] = await _worktree_run(spec, legacy, _floor_monkeypatch)
    assert runner._runs["first"].repo_root == str(tmp_path)

    assert await _start_in_legacy_folder(runner, spec) == (str(legacy), False)


@pytest.mark.asyncio
async def test_a_run_from_a_folder_inside_the_old_one_does_not_lead_a_start_there(
    tmp_path: Path, _floor_monkeypatch
) -> None:
    """A saved run that started in a subfolder of the old ``<stem>`` repository names that subfolder."""
    base, _, _ = _dirs(tmp_path)
    legacy = base / "fix-login"
    legacy.mkdir()
    _committed_repo(legacy)
    (legacy / "sub").mkdir()  # the workspace the user had set
    spec = tmp_path / "fix-login.md"
    spec.write_text("# Fix login\nMake the login form work.", encoding="utf-8")
    runner = _runner(base, "")
    runner._runs["first"] = await _worktree_run(spec, legacy / "sub", _floor_monkeypatch)
    assert runner._runs["first"].repo_root == str(legacy)

    work_dir, owned = await _start_in_legacy_folder(runner, spec)
    assert Path(work_dir).parent == base and Path(work_dir).name.startswith("fix-login-")
    assert owned is True
