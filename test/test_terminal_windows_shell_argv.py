"""The Windows terminal argv: cmd on a UNC project says why it is not in the project."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from test_terminal_handler_ws import _make_request

from kiro_crew.dashboard.handlers import terminal, terminal_shell

CMD = "C:\\Windows\\System32\\cmd.exe"
UNC = "\\\\host\\C$\\work\\proj"
_CMD_SPECIAL = set('"%!&^|<>(),;=')


@pytest.mark.parametrize("shell", ["cmd", "CMD.EXE", CMD])
@pytest.mark.parametrize(
    "cwd",
    [UNC, "//host/C$/work/proj", "\\\\host\\share\\a&b %PATH%", "\\\\?\\UNC\\host\\share\\proj"],
)
def test_cmd_on_a_unc_dir_echoes_a_fixed_notice(shell, cwd):
    argv = terminal._windows_shell_argv(shell, cwd)
    assert argv[:3] == [shell, "/k", "echo"]
    words = argv[3:]
    assert " ".join(words) == terminal_shell._CMD_UNC_NOTICE
    # Nothing list2cmdline would quote, nothing cmd would reparse, and never the path.
    assert all(" " not in w and "\t" not in w and not (_CMD_SPECIAL & set(w)) for w in words)
    assert not any("host" in w for w in words)


@pytest.mark.parametrize(
    "shell, cwd, expected",
    [
        (CMD, "C:\\work\\proj", [CMD]),
        (CMD, "\\\\?\\C:\\work\\proj", [CMD]),
        (CMD, "\\\\.\\pipe\\x", [CMD]),
        ("C:\\tools\\pwsh.exe", UNC, ["C:\\tools\\pwsh.exe"]),
        (
            "C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe",
            UNC,
            ["C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe", "-NoLogo"],
        ),
    ],
)
def test_other_shells_and_local_dirs_keep_main_argv(shell, cwd, expected):
    assert terminal._windows_shell_argv(shell, cwd) == expected


@pytest.mark.asyncio
async def test_the_handler_spawns_cmd_on_a_unc_dir_with_the_notice(monkeypatch):
    """The Windows spawn uses the helper's argv: a revert to the inline argv fails here."""
    registry: dict = {}
    req = _make_request(registry=registry, session_id="win-unc")
    req.query = MagicMock()
    req.query.get = lambda *a, **k: None
    ws = AsyncMock()
    ws.closed = False
    spawn = MagicMock(side_effect=RuntimeError("stop after the argv is built"))
    monkeypatch.setattr(terminal, "_resolve_cwd", lambda *_args: UNC)
    monkeypatch.setattr(terminal, "_resolve_shell_with_fence_shells", lambda _cfg: (CMD, None, {}))
    monkeypatch.setattr(terminal.os.path, "isdir", lambda _p: True)

    with (
        patch.object(terminal.platform_compat, "IS_POSIX", False),
        patch.object(terminal.platform_compat, "IS_WINDOWS", True),
        patch("kiro_crew.conpty.WindowsPty", spawn),
        patch.object(terminal, "_get_config", return_value={"enabled": True}),
        patch.object(terminal.ws_heartbeat, "LagTolerantWebSocketResponse", return_value=ws),
        patch.object(terminal, "_sel") as mock_sel,
    ):
        mock_sel.return_value.log_api_access = MagicMock()
        assert await terminal.api_terminal_ws(req) is ws

    assert spawn.call_args.args[0] == terminal._windows_shell_argv(CMD, UNC)
    assert spawn.call_args.args[0][:3] == [CMD, "/k", "echo"]
    assert json.loads(ws.send_str.call_args.args[0])["type"] == "error"
