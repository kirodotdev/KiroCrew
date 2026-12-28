"""A gateway inside WSL names the Linux spelling of a Windows-spelled project folder.

A person who runs the gateway in WSL picks folders in the Windows browser and pastes
``\\\\wsl.localhost\\<distro>\\...``, ``\\\\wsl$\\<distro>\\...`` or ``D:\\...``.
The text is still refused (nothing new is accepted), and the refusal now names the
spelling that works. WSL is stood in by replacing the module's ``is_wsl``.
"""

from __future__ import annotations

import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.dashboard import chat_folders_paths
from kiro_crew.dashboard.chat import api_chat_slot_project
from kiro_crew.dashboard.chat_folders_paths import _validate_project_dir
from kiro_crew.dashboard.state import DashboardState, _ChatSlot

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the gateway under test runs on Linux")

_PROJ = "/home/me/proj"


def wsl_spelling_hint(raw: str) -> str:
    return chat_folders_paths.wsl_spelling_hint(raw)


@pytest.fixture
def wsl(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.setattr(chat_folders_paths, "is_wsl", lambda: True, raising=False)
    monkeypatch.setattr(chat_folders_paths, "is_docker_container", lambda: False)
    monkeypatch.setenv("WSL_DISTRO_NAME", "Ubuntu")
    monkeypatch.setattr(chat_folders_paths, "_WSL_CONF", tmp_path / "missing.conf")


@pytest.mark.parametrize(
    ("raw", "linux"),
    [
        ("\\\\wsl.localhost\\Ubuntu\\home\\me\\proj", _PROJ),
        ("\\\\wsl$\\ubuntu\\home\\me\\proj\\", _PROJ),
        ("//wsl.localhost/Ubuntu/home/me/proj", _PROJ),
        ("\\\\wsl.localhost\\Ubuntu", "/"),
        ("D:\\work\\proj", "/mnt/d/work/proj"),
        ("c:/Users/me", "/mnt/c/Users/me"),
        ("D:\\", "/mnt/d"),
    ],
)
def test_a_windows_spelling_names_its_linux_spelling(wsl: None, raw: str, linux: str) -> None:
    assert wsl_spelling_hint(raw).endswith(f"Linux spelling: {linux}")


@pytest.mark.parametrize(
    "raw",
    [
        "\\\\wsl.localhost\\Debian\\home\\me\\proj",  # another distro: not visible here
        "\\\\host.invalid\\share\\proj",
        "D:work",
        "proj",
        _PROJ,
        "",
    ],
)
def test_other_text_gets_no_hint(wsl: None, raw: str) -> None:
    assert wsl_spelling_hint(raw) == ""


def test_no_hint_outside_wsl(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chat_folders_paths, "is_wsl", lambda: False, raising=False)
    assert wsl_spelling_hint("D:\\work\\proj") == ""


@pytest.mark.parametrize("raw", ["D:\\work\\proj", "\\\\wsl.localhost\\Ubuntu\\home\\me\\proj"])
def test_no_hint_in_a_container_on_a_wsl_kernel(
    wsl: None, monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    """A container shares the WSL 2 kernel string but is no WSL distro."""
    monkeypatch.setattr(chat_folders_paths, "is_docker_container", lambda: True)
    monkeypatch.setattr(chat_folders_paths, "_wsl_interop", lambda: False)
    assert wsl_spelling_hint(raw) == ""


def test_a_distro_imported_from_a_container_image_keeps_its_hint(
    wsl: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``docker export`` then ``wsl --import`` leaves ``/.dockerenv`` in a real distro."""
    monkeypatch.setattr(chat_folders_paths, "is_docker_container", lambda: True)
    monkeypatch.setattr(chat_folders_paths, "_wsl_interop", lambda: True)
    assert wsl_spelling_hint("D:\\work").endswith("Linux spelling: /mnt/d/work")


@pytest.mark.parametrize("distro", [None, ""])
def test_share_gets_no_hint_without_wsl_distro_name(
    wsl: None, monkeypatch: pytest.MonkeyPatch, distro: str | None
) -> None:
    if distro is None:
        monkeypatch.delenv("WSL_DISTRO_NAME", raising=False)
    else:
        monkeypatch.setenv("WSL_DISTRO_NAME", distro)
    assert wsl_spelling_hint("\\\\wsl.localhost\\Ubuntu\\home\\me\\proj") == ""
    assert wsl_spelling_hint("\\\\wsl$\\Debian\\home\\me\\proj") == ""
    assert wsl_spelling_hint("D:\\work\\proj").endswith("Linux spelling: /mnt/d/work/proj")


@pytest.mark.parametrize(
    ("raw", "first"),
    [
        ("\\\\wsl.localhost\\Ubuntu\\home\\me\\proj", "must be an absolute path"),
        ("D:\\work\\proj", "must be an absolute path"),
        ("//wsl.localhost/Ubuntu/home/me/proj", "must be an existing directory"),
    ],
)
def test_the_folder_refusal_names_the_spelling_and_still_refuses(
    wsl: None, raw: str, first: str
) -> None:
    resolved, err = _validate_project_dir(raw)
    assert resolved == ""
    assert err is not None and first in err
    assert "Linux spelling" in err


def test_a_linux_refusal_reads_as_before(wsl: None, tmp_path) -> None:
    assert _validate_project_dir("proj") == ("", "Project directory must be an absolute path")
    missing = str(tmp_path / "missing")
    assert _validate_project_dir(missing) == ("", "Project directory must be an existing directory")


def _state(slot: _ChatSlot) -> DashboardState:
    state = MagicMock(spec=DashboardState)
    state._slots = {slot.key: slot}
    state.push_slots_update = MagicMock()
    state.sessions = MagicMock()
    state.sessions.reset = AsyncMock()
    state.sessions.get_provider = MagicMock(return_value=None)
    state.sessions.session_keys = MagicMock(return_value=frozenset())
    return state


@pytest.mark.asyncio
async def test_the_chat_project_pick_names_the_spelling(wsl: None) -> None:
    slot = _ChatSlot("test")
    app = web.Application()
    app["state"] = _state(slot)
    app.router.add_post("/api/chat/slots/{slot}/project", api_chat_slot_project)
    with patch("kiro_crew.dashboard.chat_handlers._save_recent_project"):
        async with TestClient(TestServer(app)) as client:
            resp = await client.post(
                "/api/chat/slots/test/project",
                json={"project": "\\\\wsl.localhost\\Ubuntu\\home\\me\\proj"},
            )
            assert resp.status == 400
            error = (await resp.json())["error"]
    assert error.startswith("Not a directory. ")
    assert error.endswith(f"Linux spelling: {_PROJ}")
    assert not slot.project


@pytest.mark.parametrize(
    ("content", "raw", "linux"),
    [
        ("[automount]\nroot = /windir/\n", "C:\\work\\proj", "/windir/c/work/proj"),
        ("[automount]\nroot = /windir\n", "D:\\", "/windir/d"),
        ("[automount]\nroot = /\n", "C:\\Users\\me", "/c/Users/me"),
        ("[automount]\nroot = /mnt/win/\n", "c:/Users/me", "/mnt/win/c/Users/me"),
        ("[automount]\nroot = relative\n", "D:\\work\\proj", "/mnt/d/work/proj"),
        ("[automount]\nenabled = true\n", "D:\\work\\proj", "/mnt/d/work/proj"),
        ("not valid ini", "D:\\work\\proj", "/mnt/d/work/proj"),
    ],
)
def test_drive_hint_uses_wsl_conf_automount_root(
    wsl: None, monkeypatch: pytest.MonkeyPatch, tmp_path, content: str, raw: str, linux: str
) -> None:
    wsl_conf = tmp_path / "wsl.conf"
    wsl_conf.write_text(content, encoding="utf-8")
    monkeypatch.setattr(chat_folders_paths, "_WSL_CONF", wsl_conf)
    assert wsl_spelling_hint(raw).endswith(f"Linux spelling: {linux}")


def test_drive_hint_defaults_to_mnt_when_wsl_conf_missing(
    wsl: None, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    monkeypatch.setattr(chat_folders_paths, "_WSL_CONF", tmp_path / "missing.conf")
    assert wsl_spelling_hint("D:\\work\\proj").endswith("Linux spelling: /mnt/d/work/proj")


@pytest.mark.parametrize(
    ("raw", "first"),
    [
        ("\\\\wsl.localhost\\Ubuntu\\home\\me\\proj", "must be an absolute path"),
        ("D:\\work\\proj", "must be an absolute path"),
        ("//wsl.localhost/Ubuntu/home/me/proj", "must be an existing directory"),
    ],
)
def test_the_folder_refusal_names_the_spelling_and_still_refuses(
    wsl: None, raw: str, first: str
) -> None:
    resolved, err = _validate_project_dir(raw)
    assert resolved == ""
    assert err is not None and first in err
    assert "Linux spelling" in err


def test_a_linux_refusal_reads_as_before(wsl: None, tmp_path) -> None:
    assert _validate_project_dir("proj") == ("", "Project directory must be an absolute path")
    missing = str(tmp_path / "missing")
    assert _validate_project_dir(missing) == ("", "Project directory must be an existing directory")


def _state(slot: _ChatSlot) -> DashboardState:
    state = MagicMock(spec=DashboardState)
    state._slots = {slot.key: slot}
    state.push_slots_update = MagicMock()
    state.sessions = MagicMock()
    state.sessions.reset = AsyncMock()
    state.sessions.get_provider = MagicMock(return_value=None)
    state.sessions.session_keys = MagicMock(return_value=frozenset())
    return state


@pytest.mark.asyncio
async def test_the_chat_project_pick_names_the_spelling(wsl: None) -> None:
    slot = _ChatSlot("test")
    app = web.Application()
    app["state"] = _state(slot)
    app.router.add_post("/api/chat/slots/{slot}/project", api_chat_slot_project)
    with patch("kiro_crew.dashboard.chat_handlers._save_recent_project"):
        async with TestClient(TestServer(app)) as client:
            resp = await client.post(
                "/api/chat/slots/test/project",
                json={"project": "\\\\wsl.localhost\\Ubuntu\\home\\me\\proj"},
            )
            assert resp.status == 400
            error = (await resp.json())["error"]
    assert error.startswith("Not a directory. ")
    assert error.endswith(f"Linux spelling: {_PROJ}")
    assert not slot.project
