"""The Git panel's status runs carry ``core.longpaths=true`` on Windows.

Without the key Git for Windows prints "Filename too long", exits 0 and leaves the
file out, so a changed file under a path past 260 characters goes missing from the
status list. Elsewhere the argv is unchanged.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner
from git_maintenance_helpers import git_maintenance_off_entries

from kiro_crew import platform_compat
from kiro_crew.dashboard.handlers import api_project_git_status
from kiro_crew.dashboard.handlers import files as files_mod
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_LONG_PATHS = ["-c", "core.longpaths=true"]


class _Slot:
    def __init__(self, project: str) -> None:
        self.project = project


class _State:
    def __init__(self, project: str) -> None:
        self._slots = {"s0": _Slot(project)}


@pytest.fixture(autouse=True)
def passthrough_sandbox(_floor_monkeypatch):
    """Run Git unwrapped; production answers 503 when no sandbox backend exists."""
    _floor_monkeypatch.setattr(
        files_mod,
        "sandboxed_spawn_argv",
        lambda argv, mode="standard", **kw: (list(argv), dict(kw.get("env") or os.environ), None),
    )


@pytest.fixture(autouse=True)
def mock_sel():
    with patch("kiro_crew.dashboard.handlers.sel") as m:
        m.return_value = MagicMock()
        yield m.return_value


def _git(cwd: Path, *args: str) -> None:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "T",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "T",
        "GIT_COMMITTER_EMAIL": "t@example.com",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
    }
    env.update(git_maintenance_off_entries(env))
    subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        check=True,
        capture_output=True,
        env=env,
        timeout=FALLBACK_TIMEOUT_SECS,
    )


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    """One commit and one uncommitted edit."""
    root = tmp_path / "proj"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    (root / "a.txt").write_text("one\n")
    _git(root, "add", "a.txt")
    _git(root, "commit", "-qm", "initial")
    (root / "a.txt").write_text("changed\n")
    return root


def _has_long_paths(argv: list[str]) -> bool:
    return any(argv[i : i + 2] == _LONG_PATHS for i in range(len(argv) - 1))


@pytest.mark.asyncio
@pytest.mark.parametrize("windows", [True, False], ids=["windows", "elsewhere"])
async def test_status_runs_carry_core_longpaths_only_on_windows(
    repo: Path, monkeypatch, windows: bool
) -> None:
    reads = {"status", "diff"}
    ran: list[list[str]] = []
    real_run = files_mod._run_git_bounded

    def _spy(args: list[str], *rest, **kwargs):
        ran.append(list(args))
        return real_run(args, *rest, **kwargs)

    monkeypatch.setattr(files_mod, "_run_git_bounded", _spy)
    monkeypatch.setattr(files_mod.platform_compat, "IS_WINDOWS", windows)
    app = web.Application()
    app["state"] = _State(str(repo))
    app.router.add_get("/api/project/git/status", api_project_git_status)
    async with TestClient(TestServer(as_owner(app))) as client:
        resp = await client.get("/api/project/git/status", params={"path": str(repo)})
        assert resp.status == 200, await resp.text()

    path_runs = [argv for argv in ran if reads & set(argv)]
    assert {sub for argv in path_runs for sub in reads & set(argv)} == reads
    assert [_has_long_paths(argv) for argv in path_runs] == [windows] * len(path_runs)


def _long(path: Path) -> str:
    """The extended-length form, which reaches the path whatever the host's registry says."""
    if not platform_compat.IS_WINDOWS:
        return str(path)
    full = os.path.abspath(path)
    if full.startswith("\\\\?\\"):
        return full
    if full.startswith("\\\\"):
        return "\\\\?\\UNC\\" + full[2:]
    return "\\\\?\\" + full


@pytest.mark.asyncio
async def test_status_lists_a_changed_file_past_260_characters(tmp_path: Path, monkeypatch) -> None:
    """The real status run, with no user or system config to supply the key.

    It lists both the edited deep file and a new file beside it.
    """
    system = tmp_path / "system.gitconfig"
    system.write_text("", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", str(system))
    monkeypatch.delenv("GIT_CONFIG_NOSYSTEM", raising=False)
    root = tmp_path / "proj"
    root.mkdir()
    deep = root.joinpath(*(["d" * 40] * 7), "f.txt")
    assert len(os.path.abspath(deep)) > 260
    name = deep.relative_to(root).as_posix()
    _git(root, "init", "-q", "-b", "main")
    os.makedirs(_long(deep.parent))
    with open(_long(deep), "w", encoding="utf-8") as handle:
        handle.write("one\n")
    _git(root, "-c", "core.longpaths=true", "add", "-A")
    _git(root, "-c", "core.longpaths=true", "commit", "-qm", "deep")
    with open(_long(deep), "w", encoding="utf-8") as handle:
        handle.write("two\n")
    new = deep.with_name("g.txt")
    with open(_long(new), "w", encoding="utf-8") as handle:
        handle.write("new\n")

    app = web.Application()
    app["state"] = _State(str(root))
    app.router.add_get("/api/project/git/status", api_project_git_status)
    async with TestClient(TestServer(as_owner(app))) as client:
        resp = await client.get("/api/project/git/status", params={"path": str(root)})
        assert resp.status == 200, await resp.text()
        body = await resp.json()

    listed = sorted((f["path"], f["status"]) for f in body["files"])
    assert listed == sorted([(name, "M"), (new.relative_to(root).as_posix(), "?")])
