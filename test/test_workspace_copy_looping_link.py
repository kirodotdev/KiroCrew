"""Creating a workspace from a copied folder that holds a link looping on itself.

The copy screens every entry through ``is_sensitive_path`` on its resolved path. On
the Python floor, resolving a link that loops on itself raises ``RuntimeError``, which
neither create path caught: the CLI ended in a traceback and the dashboard handler
let the error out, and either way nothing was registered. An entry that cannot be
resolved is left out of the copy and the rest of the folder comes across.
"""

from __future__ import annotations

import json
import os
import unittest.mock
from pathlib import Path
from typing import Callable

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from body_stream_helpers import BodyStreamPayload
from dashboard_owner_helpers import NoConfiguredOwner

from conftest import requires_symlinks
from kiro_crew import cli_commands  # noqa: F401
from kiro_crew.cli import main
from kiro_crew.config.loader import KiroCrewConfig, WorkspaceConfig
from kiro_crew.dashboard.handlers import api_workspaces_create

_LOAD = "kiro_crew.config.loader.KiroCrewConfig.load"
_CFGDIR = "kiro_crew.config.loader.config_dir"
_DATAHOME = "kiro_crew.dashboard.handlers.files.data_home"
_SEL = "kiro_crew.sel.sel"

_real_resolve = Path.resolve


@pytest.fixture(autouse=True)
def _mock_sel():
    with unittest.mock.patch(_SEL):
        yield


def _source(tmp_path: Path, *, loop: bool = False, dangling: bool = False) -> Path:
    src = tmp_path / "workspace-staging"
    (src / "sub").mkdir(parents=True)
    (src / "notes.md").write_text("notes\n", encoding="utf-8")
    (src / "sub" / "data.txt").write_text("data\n", encoding="utf-8")
    (src / "secret.txt").write_text("hidden\n", encoding="utf-8")
    if dangling:
        os.symlink("missing-target", src / "dangling")
    if loop:
        os.symlink("latest", src / "latest")
    return src


def _create_with_cli(tmp_path: Path) -> tuple[str, Path]:
    """Run ``kirocrew workspace create copied --copy-from staging``; return (how it ended, folder)."""
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(
        json.dumps(
            {
                "workspaces": {
                    "default": {"dir": "workspace"},
                    "staging": {"dir": "workspace-staging"},
                },
                "default_workspace": "default",
                "agents": {
                    "default": {
                        "kiro_agent": "kirocrew",
                        "workspace": "default",
                        "memory_store": "default",
                    }
                },
                "default_agent": "default",
                "memory_stores": {"default": {}},
            }
        ),
        encoding="utf-8",
    )
    argv = ["kirocrew", "workspace", "create", "--name", "copied", "--copy-from", "staging"]
    with (
        unittest.mock.patch("kiro_crew.config.loader.config_path", return_value=cfg_path),
        unittest.mock.patch("kiro_crew.config.loader.config_dir", return_value=tmp_path),
        unittest.mock.patch("kiro_crew.cli_commands.config_dir", return_value=tmp_path),
        unittest.mock.patch("sys.argv", argv),
    ):
        try:
            main()
            ended = "returned"
        except SystemExit as exc:
            ended = f"exit {exc.code}"
        except RuntimeError as exc:
            ended = f"RuntimeError: {str(exc)[:40]}"
    registered = "copied" in json.loads(cfg_path.read_text(encoding="utf-8"))["workspaces"]
    return f"{ended}; registered={registered}", tmp_path / "workspace-copied"


def _req(body: dict) -> web.Request:
    raw = json.dumps(body).encode()
    app = web.Application()
    app["state"] = NoConfiguredOwner()
    request = make_mocked_request(
        "POST",
        "/api/workspaces",
        match_info={},
        headers={"Content-Length": str(len(raw)), "Content-Type": "application/json"},
        payload=BodyStreamPayload(raw),
        app=app,
    )
    request["user"] = "local-app"
    request["app"] = ""
    return request


async def _create_with_dashboard(tmp_path: Path) -> tuple[str, Path]:
    cfg = KiroCrewConfig(
        workspaces={
            "default": WorkspaceConfig(dir="workspace"),
            "staging": WorkspaceConfig(dir="workspace-staging"),
        },
        default_workspace="default",
        agents={},
    )
    (tmp_path / "config.json").write_text(
        json.dumps(
            {
                "workspaces": {
                    "default": {"dir": "workspace"},
                    "staging": {"dir": "workspace-staging"},
                },
                "default_workspace": "default",
                "agents": {},
            }
        ),
        encoding="utf-8",
    )
    with (
        unittest.mock.patch(_LOAD, return_value=cfg),
        unittest.mock.patch(_CFGDIR, return_value=tmp_path),
        unittest.mock.patch(_DATAHOME, return_value=tmp_path),
    ):
        resp = await api_workspaces_create(_req({"name": "copied", "copy_from": "staging"}))
    doc = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    return (
        f"{resp.status}; registered={'copied' in doc['workspaces']}",
        tmp_path / "workspace-copied",
    )


def _listing(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir())


def _apart_from_the_loop(folder: Path) -> list[str]:
    """The copied entries without the looping link.

    The Python floor cannot resolve such a link, so the copy leaves it out; an
    interpreter that resolves it copies it as the link it is, like a dangling one.
    """
    link = folder / "latest"
    assert link.is_symlink() or not os.path.lexists(link)
    return [name for name in _listing(folder) if name != "latest"]


def _no_staging_left(tmp_path: Path) -> None:
    assert [p.name for p in tmp_path.iterdir() if ".staging-" in p.name] == []


def _mark_secret_sensitive(monkeypatch: pytest.MonkeyPatch) -> None:
    """Flag ``secret.txt`` as sensitive in both screens, each patched through its facade."""

    def flag(path: str, *args: object, **kwargs: object) -> bool:
        return Path(path).name == "secret.txt"

    monkeypatch.setattr("kiro_crew.cli_commands.is_sensitive_path", flag)
    monkeypatch.setattr("kiro_crew.dashboard.handlers.files.is_sensitive_path", flag)


def _resolve_raises_for(name: str) -> Callable[[Path], Path]:
    """A ``Path.resolve`` that raises the loop error for one entry name, as the floor does for a loop."""

    def resolve(self: Path, *args: object, **kwargs: object) -> Path:
        if self.name == name:
            raise RuntimeError(f"Symlink loop from {str(self)!r}")
        return _real_resolve(self, *args, **kwargs)

    return resolve  # type: ignore[return-value]


@requires_symlinks
class TestCliCopyWithLoopingLink:
    def test_a_link_that_loops_on_itself_is_left_out_and_the_rest_comes_across(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _mark_secret_sensitive(monkeypatch)
        _source(tmp_path, loop=True, dangling=True)
        ended, dst = _create_with_cli(tmp_path)
        assert ended == "returned; registered=True"
        assert _apart_from_the_loop(dst) == ["dangling", "notes.md", "sub"]
        assert (dst / "sub" / "data.txt").read_text(encoding="utf-8") == "data\n"
        _no_staging_left(tmp_path)

    def test_a_forced_resolve_error_leaves_that_entry_out_on_every_interpreter(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _mark_secret_sensitive(monkeypatch)
        _source(tmp_path)
        (tmp_path / "workspace-staging" / "latest").write_text("plain\n", encoding="utf-8")
        monkeypatch.setattr(Path, "resolve", _resolve_raises_for("latest"))
        ended, dst = _create_with_cli(tmp_path)
        assert ended == "returned; registered=True"
        assert _listing(dst) == ["notes.md", "sub"]
        _no_staging_left(tmp_path)

    def test_control_a_plain_folder_with_a_dangling_link_copies_as_before(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _mark_secret_sensitive(monkeypatch)
        _source(tmp_path, dangling=True)
        ended, dst = _create_with_cli(tmp_path)
        assert ended == "returned; registered=True"
        assert _listing(dst) == ["dangling", "notes.md", "sub"]
        assert os.readlink(dst / "dangling") == "missing-target"

    @pytest.mark.parametrize("loop", [False, True])
    def test_an_entry_the_screen_flags_stays_out_and_a_looping_link_is_not_copied(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, loop: bool
    ) -> None:
        _mark_secret_sensitive(monkeypatch)
        _source(tmp_path, loop=loop)
        _, dst = _create_with_cli(tmp_path)
        assert _apart_from_the_loop(dst) == ["notes.md", "sub"]


@requires_symlinks
class TestDashboardCopyWithLoopingLink:
    @pytest.mark.asyncio
    async def test_a_link_that_loops_on_itself_is_left_out_and_the_rest_comes_across(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _mark_secret_sensitive(monkeypatch)
        _source(tmp_path, loop=True, dangling=True)
        ended, dst = await _create_with_dashboard(tmp_path)
        assert ended == "200; registered=True"
        assert _apart_from_the_loop(dst) == ["dangling", "notes.md", "sub"]
        _no_staging_left(tmp_path)

    @pytest.mark.asyncio
    async def test_a_forced_resolve_error_leaves_that_entry_out_on_every_interpreter(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _mark_secret_sensitive(monkeypatch)
        _source(tmp_path)
        (tmp_path / "workspace-staging" / "latest").write_text("plain\n", encoding="utf-8")
        monkeypatch.setattr(Path, "resolve", _resolve_raises_for("latest"))
        ended, dst = await _create_with_dashboard(tmp_path)
        assert ended == "200; registered=True"
        assert _listing(dst) == ["notes.md", "sub"]
        _no_staging_left(tmp_path)

    @pytest.mark.asyncio
    async def test_control_a_plain_folder_with_a_dangling_link_copies_as_before(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _mark_secret_sensitive(monkeypatch)
        _source(tmp_path, dangling=True)
        ended, dst = await _create_with_dashboard(tmp_path)
        assert ended == "200; registered=True"
        assert _listing(dst) == ["dangling", "notes.md", "sub"]
        assert os.readlink(dst / "dangling") == "missing-target"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("loop", [False, True])
    async def test_an_entry_the_screen_flags_stays_out_and_a_looping_link_is_not_copied(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, loop: bool
    ) -> None:
        _mark_secret_sensitive(monkeypatch)
        _source(tmp_path, loop=loop)
        _, dst = await _create_with_dashboard(tmp_path)
        assert _apart_from_the_loop(dst) == ["notes.md", "sub"]
