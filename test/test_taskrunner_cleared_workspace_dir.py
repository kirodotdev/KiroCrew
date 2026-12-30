"""Clearing ``taskrunner.workspace_dir`` live sends the next run to the default base.

A gateway that booted with ``taskrunner.workspace_dir`` set builds its runner with
that folder. When the person later clears the field (Settings, or any writer of
``config.json``) the next run entry adopts the cleared value. Empty means the
legacy per-run behaviour: each run gets ``<work_dir>/<spec stem>`` under the base
the gateway handed the runner (its ``taskrunner:main`` session work dir), the same
place a restart with the cleared config uses. The run must not keep landing inside
the folder the person just removed.
"""

from __future__ import annotations

import threading
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.taskrunner import TaskRunner, _resolve_workspace_dir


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
        patch.object(runner, "_grant_run_trust", AsyncMock()),
        patch.object(runner, "_bound_history_key", side_effect=_stop),
        pytest.raises(RuntimeError, match="stop after"),
    ):
        await runner.run(spec)

    work_dir = Path(seen["work_dir"])
    assert project.resolve() not in (work_dir, *work_dir.parents), (
        f"a run started after taskrunner.workspace_dir was cleared works in {work_dir}, "
        f"inside the cleared folder {project.resolve()}"
    )
    assert work_dir == base / "fix-login"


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

    assert seen == [named] == [str(project.resolve() if setting else base / "fix-login")]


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
