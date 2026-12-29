"""Tests for POST /api/reveal — local gate and action routing."""

from __future__ import annotations

import os
from unittest.mock import DEFAULT, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.dashboard.handlers.files import api_reveal_path


def _make_app() -> web.Application:
    app = web.Application()
    app.router.add_post("/api/reveal", api_reveal_path)
    return app


def _desktop_spawns():
    """Stand in for every desktop spawn the route can reach, all in ``platform_compat``.

    Patched at that seam rather than as ``subprocess.Popen``: the sensitive-path gate
    the route runs first resolves paths in child processes that the resolver pool's
    own thread spawns with ``subprocess.Popen``, and a process-wide stand-in would
    hand that pool fake children which refuse the path.
    """
    return patch.multiple(
        "kiro_crew.dashboard.handlers.files.platform_compat",
        desktop_launcher_available=DEFAULT,
        open_with_default_app=DEFAULT,
        reveal_in_file_manager=DEFAULT,
    )


def _assert_nothing_spawned(spawns: dict) -> None:
    for name, mock in spawns.items():
        assert not mock.called, f"{name} was called for a remote request"


@pytest.fixture(autouse=True)
def _sensitive_gate_admits():
    """Admit every path at the sensitive-path gate the route runs first.

    These tests exercise the branches after that gate. Left real, the gate resolves
    the path through the bounded resolver pool, and a loaded host's pool refuses
    fail-closed, so the route answers 403 whatever branch the test is about. The
    gate's own denial is tested below by patching it to True inside the test.
    """
    with patch(
        "kiro_crew.dashboard.handlers.files.is_sensitive_path", return_value=False
    ):
        yield


@pytest.fixture
def mock_sel():
    with patch("kiro_crew.sel.sel") as m:
        instance = MagicMock()
        m.return_value = instance
        yield instance


@pytest.mark.asyncio
async def test_reveal_path_no_crash(mock_sel, tmp_path):
    """Given a valid file path, when POST /api/reveal is called with action="reveal",
    then response status is 200 (not 500 TypeError)."""
    f = tmp_path / "hello.txt"
    f.write_text("hi")
    with patch(
        "kiro_crew.dashboard.handlers.files.is_direct_local_request", return_value=True
    ), patch("kiro_crew.dashboard.handlers.files.platform_compat."
             "reveal_in_file_manager", return_value=True):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.post(
                "/api/reveal",
                json={"path": str(f), "action": "reveal"},
            )
            assert resp.status == 200
            body = await resp.json()
            assert body == {"ok": True}
            mock_sel.log_tool_invocation.assert_called_with(
                session_key="api",
                source="api",
                tool_name="reveal_path",
                outcome="success",
                resources=str(f),
                metadata={"action": "reveal"},
            )


@pytest.mark.asyncio
async def test_reveal_path_sensitive_denied(mock_sel):
    """Given a path containing ~/.ssh/id_rsa, when POST /api/reveal is called,
    then response is 403 with {"error": "access denied"} and SEL logs the denial."""
    with patch(
        "kiro_crew.dashboard.handlers.files.is_sensitive_path", return_value=True
    ):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.post(
                "/api/reveal",
                json={"path": "/home/user/.ssh/id_rsa", "action": "reveal"},
            )
            assert resp.status == 403
            body = await resp.json()
            assert body == {"error": "access denied"}
            mock_sel.log_tool_invocation.assert_called_with(
                session_key="api",
                source="api",
                tool_name="reveal_path",
                outcome="denied",
                error="sensitive_path",
                resources="/home/user/.ssh/id_rsa",
                metadata={"action": "reveal"},
            )


@pytest.mark.asyncio
async def test_reveal_path_traversal_rejected(mock_sel):
    """Given a path containing '..', when POST /api/reveal is called,
    then response is 400 with {"error": "invalid path"}."""
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.post(
            "/api/reveal",
            json={"path": "/tmp/../etc/passwd", "action": "reveal"},
        )
        assert resp.status == 400
        body = await resp.json()
        assert body == {"error": "invalid path"}
        mock_sel.log_tool_invocation.assert_not_called()


@pytest.mark.asyncio
async def test_reveal_remote_request_returns_copy_fallback(mock_sel, tmp_path):
    """A remote (non-direct-local) reveal request returns the copy fallback
    without spawning a subprocess."""
    f = tmp_path / "readme.md"
    f.write_text("hello")
    with patch(
        "kiro_crew.dashboard.handlers.files.is_direct_local_request", return_value=False
    ), _desktop_spawns() as spawns:
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.post(
                "/api/reveal",
                json={"path": str(f), "action": "reveal"},
            )
            assert resp.status == 200
            body = await resp.json()
            # The degrade response carries `copy` (the path to write); the
            # remote cause lives in the SEL audit record below, not the wire body.
            assert body == {"ok": True, "copy": str(f)}
            _assert_nothing_spawned(spawns)
            mock_sel.log_tool_invocation.assert_called_with(
                session_key="api",
                source="api",
                tool_name="reveal_path",
                outcome="denied",
                error="remote_request",
                resources=str(f),
                metadata={"action": "reveal"},
            )


@pytest.mark.asyncio
async def test_reveal_remote_request_open_action_returns_copy(mock_sel, tmp_path):
    """A remote request with action=open also returns the copy fallback."""
    f = tmp_path / "doc.txt"
    f.write_text("data")
    with patch(
        "kiro_crew.dashboard.handlers.files.is_direct_local_request", return_value=False
    ), _desktop_spawns() as spawns:
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.post(
                "/api/reveal",
                json={"path": str(f), "action": "open"},
            )
            assert resp.status == 200
            body = await resp.json()
            assert body == {"ok": True, "copy": str(f)}
            _assert_nothing_spawned(spawns)


@pytest.mark.asyncio
async def test_reveal_local_headless_returns_no_desktop_copy(mock_sel, tmp_path):
    """A direct-local reveal on a host whose file manager could not be
    launched degrades to the clipboard: the response carries `copy`, the path
    to write, and the grant is still SUCCESS in the audit log."""
    f = tmp_path / "notes.md"
    f.write_text("local but headless")
    with patch(
        "kiro_crew.dashboard.handlers.files.is_direct_local_request", return_value=True
    ), patch("kiro_crew.dashboard.handlers.files.platform_compat."
             "reveal_in_file_manager", return_value=False):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.post(
                "/api/reveal",
                json={"path": str(f), "action": "reveal"},
            )
            assert resp.status == 200
            body = await resp.json()
            assert body == {"ok": True, "copy": str(f)}
            # A granted decision whose host had no launcher is still SUCCESS in
            # the audit log — the copy is what happened, not a denial.
            mock_sel.log_tool_invocation.assert_called_with(
                session_key="api",
                source="api",
                tool_name="reveal_path",
                outcome="success",
                resources=str(f),
                metadata={"action": "reveal"},
            )


@pytest.mark.asyncio
async def test_open_action_spawns_opener_for_file(mock_sel, tmp_path):
    """A direct-local open action on a regular file spawns the opener."""
    f = tmp_path / "image.png"
    f.write_bytes(b"\x89PNG")
    with patch(
        "kiro_crew.dashboard.handlers.files.is_direct_local_request", return_value=True
    ), patch("kiro_crew.dashboard.handlers.files.platform_compat."
             "open_with_default_app", return_value=True):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.post(
                "/api/reveal",
                json={"path": str(f), "action": "open"},
            )
            assert resp.status == 200
            body = await resp.json()
            assert body == {"ok": True}


@pytest.mark.asyncio
async def test_open_action_on_directory_returns_400(mock_sel, tmp_path):
    """action=open on a directory returns 400 'not a regular file'."""
    d = tmp_path / "subdir"
    d.mkdir()
    with patch(
        "kiro_crew.dashboard.handlers.files.is_direct_local_request", return_value=True
    ):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.post(
                "/api/reveal",
                json={"path": str(d), "action": "open"},
            )
            assert resp.status == 400
            body = await resp.json()
            assert body == {"error": "not a regular file"}


@pytest.mark.asyncio
async def test_open_action_on_a_refused_share_copies_without_a_stat(mock_sel):
    """A share the gateway must not contact (``unc_root_refused``, Windows only) is
    not stat-ed for action=open: the stat would connect to it. Windows never opens
    by association, so the answer is the clipboard, as for an existing file there."""
    share = "//127.0.0.2/share/a.txt"
    real_isfile = os.path.isfile
    with patch(
        "kiro_crew.dashboard.handlers.files.is_direct_local_request", return_value=True
    ), patch(
        "kiro_crew.dashboard.handlers.files.unc_root_refused",
        side_effect=lambda raw: raw == share,
        create=True,  # a tree without the share check fails the asserts, not the patch
    ), patch("os.path.isfile", side_effect=real_isfile) as isfile, _desktop_spawns() as spawns:
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.post("/api/reveal", json={"path": share, "action": "open"})
            assert resp.status == 200
            assert await resp.json() == {"ok": True, "copy": share}
    assert share not in [c.args[0] for c in isfile.call_args_list if c.args]
    spawns["open_with_default_app"].assert_not_called()


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A scratch home folder with ``Documents/ISO`` in it, as ``~`` reads it here."""
    home = tmp_path / "home"
    (home / "Documents" / "ISO").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))  # what ``~`` reads on Windows
    return home


async def _reveal(json: dict) -> tuple[int, dict]:
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.post("/api/reveal", json=json)
        return resp.status, await resp.json()


@pytest.mark.asyncio
@pytest.mark.parametrize("spelling, under_home", [("~/Documents/ISO", "Documents/ISO"), ("~", "")])
async def test_reveal_expands_a_leading_tilde_to_home(mock_sel, home, spelling, under_home):
    """A chip written ``~/Documents/ISO`` reveals that folder under this
    user's home, as the absolute spelling does: the launcher gets no ``~``, so the
    parent it opens exists."""
    expected = os.path.normpath(home / under_home)
    with (
        patch("kiro_crew.dashboard.handlers.files.is_direct_local_request", return_value=True),
        _desktop_spawns() as spawns,
    ):
        spawns["reveal_in_file_manager"].return_value = True
        status, body = await _reveal({"path": spelling, "action": "reveal"})
    assert (status, body) == (200, {"ok": True})
    (handed,), _ = spawns["reveal_in_file_manager"].call_args
    assert not handed.startswith("~")
    assert os.path.normpath(handed) == expected
    assert os.path.isdir(os.path.dirname(handed))
    assert mock_sel.log_tool_invocation.call_args.kwargs["resources"] == handed


@pytest.mark.asyncio
async def test_open_action_gets_the_expanded_path(mock_sel, home):
    """``action: "open"`` stats and launches the file under home, not ``~/...``."""
    f = home / "Documents" / "ISO" / "notes.txt"
    f.write_text("x")
    with (
        patch("kiro_crew.dashboard.handlers.files.is_direct_local_request", return_value=True),
        _desktop_spawns() as spawns,
    ):
        spawns["open_with_default_app"].return_value = True
        status, body = await _reveal({"path": "~/Documents/ISO/notes.txt", "action": "open"})
    assert (status, body) == (200, {"ok": True})
    (handed,), _ = spawns["open_with_default_app"].call_args
    assert os.path.normpath(handed) == str(f)


@pytest.mark.asyncio
async def test_a_tilde_path_to_a_sensitive_location_is_refused_as_its_absolute_spelling(
    mock_sel, home
):
    """The sensitive-path gate sees the expanded path, so ``~/.ssh/id_rsa`` gets
    the same 403 and the same denied audit record as its absolute spelling."""
    absolute = os.path.expanduser("~/.ssh/id_rsa")
    answers = []
    for spelling in ("~/.ssh/id_rsa", absolute):
        mock_sel.reset_mock()
        with (
            patch(
                "kiro_crew.dashboard.handlers.files.is_sensitive_path",
                side_effect=lambda p: p == absolute,
            ),
            _desktop_spawns() as spawns,
        ):
            answers.append(await _reveal({"path": spelling, "action": "reveal"}))
        _assert_nothing_spawned(spawns)
        mock_sel.log_tool_invocation.assert_called_once_with(
            session_key="api",
            source="api",
            tool_name="reveal_path",
            outcome="denied",
            error="sensitive_path",
            resources=absolute,
            metadata={"action": "reveal"},
        )
    assert answers == [(403, {"error": "access denied"})] * 2


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", ["~nosuchuser/x", "/srv/~/x", "~~/x"])
async def test_other_tilde_spellings_reach_the_launcher_as_sent(mock_sel, home, raw):
    """Only ``~`` and ``~/`` mean this user's home. A ``~user`` form is not
    expanded (that is a passwd lookup on the event loop), and a ``~`` elsewhere
    in the path is an ordinary name."""
    with (
        patch("kiro_crew.dashboard.handlers.files.is_direct_local_request", return_value=True),
        _desktop_spawns() as spawns,
    ):
        spawns["reveal_in_file_manager"].return_value = True
        status, _ = await _reveal({"path": raw, "action": "reveal"})
    assert status == 200
    spawns["reveal_in_file_manager"].assert_called_once_with(raw)


@pytest.mark.asyncio
async def test_with_no_home_set_a_tilde_path_goes_on_as_sent(mock_sel, monkeypatch):
    """With no HOME, POSIX ``expanduser`` asks the passwd database, which can block
    on a directory service, so the path is not expanded and goes on as sent, as a
    ``~user`` form does. Windows reads its own variables and expands it."""
    monkeypatch.delenv("HOME", raising=False)
    real = os.path.expanduser
    with patch(
        "kiro_crew.dashboard.handlers.files.is_direct_local_request", return_value=True
    ), patch("os.path.expanduser", side_effect=real) as expand, _desktop_spawns() as spawns:
        spawns["reveal_in_file_manager"].return_value = True
        status, _ = await _reveal({"path": "~/Documents/ISO", "action": "reveal"})
    assert status == 200
    asked = [c for c in expand.call_args_list if c.args == ("~/Documents/ISO",)]
    assert bool(asked) == (os.name == "nt")
    if os.name != "nt":
        spawns["reveal_in_file_manager"].assert_called_once_with("~/Documents/ISO")


@pytest.mark.asyncio
async def test_a_remote_caller_gets_back_the_tilde_spelling_it_sent(mock_sel, home):
    """A remote or tunneled caller's clipboard answer is the path as it sent it, so
    it learns no home folder; the audit records the expanded path."""
    with patch(
        "kiro_crew.dashboard.handlers.files.is_direct_local_request", return_value=False
    ), _desktop_spawns() as spawns:
        status, body = await _reveal({"path": "~/Documents/ISO", "action": "reveal"})
    assert (status, body) == (200, {"ok": True, "copy": "~/Documents/ISO"})
    _assert_nothing_spawned(spawns)
    logged = mock_sel.log_tool_invocation.call_args.kwargs
    assert (logged["error"], os.path.normpath(logged["resources"])) == (
        "remote_request",
        str(home / "Documents" / "ISO"),
    )


@pytest.mark.asyncio
async def test_a_local_clipboard_answer_also_keeps_the_tilde_spelling(mock_sel, home):
    """A direct-local caller can be a browser behind an SSH port forward, so the
    clipboard answer of a host whose file manager did not start is the path as
    sent too, while the launcher was handed the expanded one."""
    with patch(
        "kiro_crew.dashboard.handlers.files.is_direct_local_request", return_value=True
    ), _desktop_spawns() as spawns:
        spawns["reveal_in_file_manager"].return_value = False
        status, body = await _reveal({"path": "~/Documents/ISO", "action": "reveal"})
    assert (status, body) == (200, {"ok": True, "copy": "~/Documents/ISO"})
    (handed,), _ = spawns["reveal_in_file_manager"].call_args
    assert os.path.normpath(handed) == str(home / "Documents" / "ISO")
