"""A folder ``project_dir`` naming a Windows network share is refused before it is resolved.

On Windows ``realpath``/``isdir`` on ``\\\\host\\share`` opens an SMB connection to
that host, so the folder validator refuses a share outside ``unc_probe_allowed``
that no drive letter is mapped to, lexically, when it is saved, as
``_validate_steering_dirs`` does. A path the gateway resolved itself or stored (a
folder project, a chat's own project, a scaffolded path, a code channel's worktree,
the project a mate's folder inherits; a mapped drive resolves to its share) is
checked again without that refusal.
The tests run against the chat folder modules' own ``os`` binding replaced by a
Windows stand-in whose ``path`` records every call, so nothing outside those
modules sees the stand-in and no test opens a share.
"""

from __future__ import annotations

import ctypes
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state

import kiro_crew.dashboard.chat_folders as cf
from kiro_crew import hooks
from kiro_crew.dashboard import chat_folders_routes, create_rate_limit
from kiro_crew.dashboard.chat_folders import (
    FolderCreateError,
    _resolve_folder_project_dir,
    _validate_project_dir,
    create_folder_record,
)
from kiro_crew.dashboard.session_control_parts.session_create import _inherited_project_dir
from kiro_crew.dashboard.state import DashboardState, _ChatSlot
from kiro_crew.dashboard.token_auth import MEMBER_CHAT_PRINCIPAL_KEY
from kiro_crew.slack.code_channels.workspace import folders as channel_folders

_SHARE_SPELLINGS = (
    "\\\\host.invalid\\share\\proj",
    "//host.invalid/share/proj",
    "\\\\?\\UNC\\host.invalid\\share\\proj",
)
_SHARE = "\\\\host.invalid\\share\\proj"
_REFUSAL = "Project directory must not be a network (UNC) path"


@pytest.fixture
def windows(monkeypatch) -> SimpleNamespace:
    """The chat folder modules see ``os.name == "nt"``; every ``os.path`` call is recorded."""
    fake_os = SimpleNamespace(name="nt", path=MagicMock(wraps=os.path))
    monkeypatch.setattr(cf, "os", fake_os)
    monkeypatch.setattr(cf, "canonical_path_refusal", MagicMock(return_value=None))
    monkeypatch.setattr(cf, "unc_probe_allowed", lambda raw: False)
    monkeypatch.setattr(cf, "_mapped_shares", frozenset, raising=False)
    return fake_os


@pytest.fixture
def share_on_disk(windows) -> SimpleNamespace:
    """A share that exists: resolving any path answers ``_SHARE``, with no real call."""
    windows.path.isabs.return_value = True
    windows.path.realpath.return_value = _SHARE
    windows.path.isdir.return_value = True
    return windows


@pytest.mark.parametrize("share", _SHARE_SPELLINGS)
def test_a_share_is_refused_before_anything_resolves_it(windows, share):
    assert _validate_project_dir(share) == ("", _REFUSAL)
    assert windows.path.mock_calls == []
    cf.canonical_path_refusal.assert_not_called()


def test_a_mapped_drive_still_validates(share_on_disk, tmp_path):
    assert _validate_project_dir(str(tmp_path)) == (_SHARE, None)


@pytest.mark.parametrize("share", _SHARE_SPELLINGS)
def test_a_share_a_drive_is_mapped_to_still_validates(share_on_disk, monkeypatch, share):
    """The folder picker lists a mapped drive's folders spelled as its share."""
    monkeypatch.setattr(
        cf, "_mapped_shares", lambda: frozenset({"\\\\host.invalid\\share"}), raising=False
    )

    assert _validate_project_dir(share.upper()) == (_SHARE, None)
    assert _validate_project_dir("\\\\host.invalid\\other\\proj") == ("", _REFUSAL)


def test_the_mapped_drive_table_names_each_drives_share(monkeypatch):
    """Each connected drive letter counts as the share it is linked to, at any depth."""
    remotes = {"Y:": "\\\\fs\\Team\\sub", "Z:": "//FS2/home/", "X:": "\\\\gone\\share"}

    def _connection(drive, remote, size):
        if drive not in remotes:
            return 2250  # ERROR_NOT_CONNECTED: a local drive
        remote.value = remotes[drive]
        return 1201 if drive == "X:" else 0  # ERROR_CONNECTION_UNAVAIL: remembered only

    monkeypatch.setattr(
        ctypes,
        "WinDLL",
        lambda *a, **k: SimpleNamespace(WNetGetConnectionW=_connection),
        raising=False,
    )
    drives = ["C:\\", "X:\\", "Y:\\", "Z:\\"]
    # The table is read by the tool gate too, so it lives on ``kiro_crew.hooks``.
    monkeypatch.setattr(
        hooks, "os", SimpleNamespace(name="nt", path=os.path, listdrives=lambda: drives)
    )

    assert cf._mapped_shares() == frozenset({"\\\\fs\\team", "\\\\fs2\\home"})


def test_an_allowed_share_still_reaches_resolution(windows, monkeypatch):
    """A share under the gateway's own folders resolves as before, like the sibling."""
    monkeypatch.setattr(cf, "unc_probe_allowed", lambda raw: True)
    windows.path.realpath.return_value = _SHARE
    windows.path.isdir.return_value = False

    assert _validate_project_dir("//host.invalid/share/proj") == (
        "",
        "Project directory must be an existing directory",
    )
    windows.path.realpath.assert_called_once()


def test_a_local_and_a_home_path_still_validate(windows, monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    (tmp_path / "proj").mkdir()
    expected = os.path.realpath(tmp_path / "proj")

    assert _validate_project_dir(str(tmp_path / "proj")) == (expected, None)
    assert _validate_project_dir("~/proj") == (expected, None)


@pytest.mark.skipif(os.name == "nt", reason="a POSIX path: on Windows it names a host")
def test_off_windows_a_double_slash_path_is_unchanged(tmp_path):
    assert _validate_project_dir("/" + str(tmp_path)) == (os.path.realpath(tmp_path), None)


def test_a_stored_share_project_still_starts_a_chat(share_on_disk):
    """A folder saved with a mapped drive stores its share; a chat start keeps it."""
    folders = [{"id": "f", "name": "F", "project_dir": _SHARE}]

    assert _resolve_folder_project_dir(folders, "f") == (_SHARE, None)


def test_a_child_keeps_its_callers_share_project(share_on_disk):
    """The caller already works in its share, so its child starts there as before."""
    assert _inherited_project_dir(_SHARE, "default") == _SHARE


@pytest.mark.asyncio
async def test_a_scaffolded_share_is_kept_and_a_sent_one_refused(
    share_on_disk, monkeypatch, tmp_path
):
    """The scaffold passes a path it resolved under a validated root; a client's text is judged."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path / "home")
    (tmp_path / "home").mkdir()
    monkeypatch.setattr(cf, "_folder_project_overlap_denied", lambda resolved: None)
    state = _make_state(Path(tmp_path))

    folder = await create_folder_record(
        state, name="pkg", project_dir=_SHARE, require_resolved_project_dir=True
    )
    assert folder["project_dir"] == _SHARE
    with pytest.raises(FolderCreateError, match="network"):
        await create_folder_record(state, name="sent", project_dir=_SHARE)


@pytest.mark.asyncio
async def test_a_code_channel_worktree_on_a_share_keeps_its_folder(
    share_on_disk, monkeypatch, tmp_path
):
    """The channel's worktree is cut beside the project the gateway resolved."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path / "home")
    (tmp_path / "home").mkdir()
    monkeypatch.setattr(cf, "_folder_project_overlap_denied", lambda resolved: None)
    monkeypatch.setattr(channel_folders, "_audit", lambda *args: None)
    state = _make_state(Path(tmp_path))

    folder_id = await channel_folders.create_channel_folder(state, "", "fix", _SHARE)

    assert folder_id
    assert [f["project_dir"] for f in state._folders if f["id"] == folder_id] == [_SHARE]


def _mate_app(folders: list[dict[str, Any]]) -> web.Application:
    """The folder create route as a verified mate's internal request reaches it."""
    state = MagicMock(spec=DashboardState)
    state._folders = folders
    slot = _ChatSlot("chat-1-100")
    state._slots = {slot.key: slot}
    state.get_slot = state._slots.get
    state.sessions = MagicMock(
        get_mirror_link=MagicMock(return_value=None),
        get_slack_link=MagicMock(return_value=(None, None)),
    )
    state.conversation_log = None

    async def _mutate(fn: Any, on_committed: Any = None) -> Any:
        return fn(state._folders)[1]

    state.mutate_folders = _mutate
    app = web.Application()
    app["state"] = state

    @web.middleware
    async def _as_mate(request: web.Request, handler: Any) -> Any:
        request["app"] = ""
        request[MEMBER_CHAT_PRINCIPAL_KEY] = "member:crew-conductor"
        return await handler(request)

    app.middlewares.append(_as_mate)
    app.router.add_post("/api/chat/folders", cf.api_chat_folder_create)
    return app


@pytest.mark.asyncio
async def test_a_mates_folder_keeps_the_share_project_it_inherits(share_on_disk, monkeypatch):
    """Filed home from a person's folder, it takes that folder's stored project."""

    async def _filed_home(state, principal, parent_id, project_dir):
        return "", project_dir if project_dir.strip() else _SHARE

    monkeypatch.setattr(chat_folders_routes, "home_create_target", _filed_home)
    monkeypatch.setattr(cf, "_folder_project_overlap_denied", lambda resolved: None)
    create_rate_limit.reset_for_tests()
    folders: list[dict[str, Any]] = []
    headers = {
        "X-Session-Key": "dashboard:chat-1-100",
        "X-Internal-Secret": "s3cret",
        "X-Internal-Caller": "kirocrew-dashboard",
    }
    async with TestClient(TestServer(_mate_app(folders))) as client:
        kept = await client.post("/api/chat/folders", json={"name": "w"}, headers=headers)
        sent = await client.post(
            "/api/chat/folders", json={"name": "s", "project_dir": _SHARE}, headers=headers
        )
        assert kept.status == 201, await kept.text()
        assert (await kept.json())["project_dir"] == _SHARE
        assert sent.status == 400
        assert "network" in (await sent.json())["error"]
