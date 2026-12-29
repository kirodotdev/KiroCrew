"""The Windows terminal on a UNC project: cmd starts in a mapped drive letter's spelling of
it, else says why it is not in the project."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from test_terminal_handler_ws import _make_request

from kiro_crew.dashboard import chat_folders_paths
from kiro_crew.dashboard.handlers import terminal, terminal_shell

CMD = "C:\\Windows\\System32\\cmd.exe"
PS = "C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe"
UNC = "\\\\host\\C$\\work\\proj"
NOTICE = [CMD, "/k", "echo", *terminal_shell._CMD_UNC_NOTICE.split()]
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


async def _spawn_on_unc(monkeypatch, shell):
    """Open a Windows terminal for *shell* on ``UNC``; return the ConPTY spawn mock and socket."""
    registry: dict = {}
    req = _make_request(registry=registry, session_id="win-unc")
    req.query = MagicMock()
    req.query.get = lambda *a, **k: None
    ws = AsyncMock()
    ws.closed = False
    spawn = MagicMock(side_effect=RuntimeError("stop after the argv is built"))
    monkeypatch.setattr(terminal, "_resolve_cwd", lambda *_args: UNC)
    monkeypatch.setattr(
        terminal, "_resolve_shell_with_fence_shells", lambda _cfg: (shell, None, {})
    )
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
    return spawn, ws


@pytest.mark.asyncio
async def test_the_handler_spawns_cmd_on_a_unc_dir_with_the_notice(monkeypatch):
    """The Windows spawn uses the helper's argv: a revert to the inline argv fails here."""
    monkeypatch.setattr(chat_folders_paths, "_mapped_drives", lambda: {})

    spawn, ws = await _spawn_on_unc(monkeypatch, CMD)

    assert spawn.call_args.args[0] == terminal._windows_shell_argv(CMD, UNC)
    assert spawn.call_args.args[0][:3] == [CMD, "/k", "echo"]
    assert json.loads(ws.send_str.call_args.args[0])["type"] == "error"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "shell, drives, argv, cwd",
    [
        (CMD, {"Y:": "\\\\other\\C$", "Z:": "\\\\HOST\\c$"}, [CMD], "Z:\\work\\proj"),
        (CMD, {"Z:": "\\\\host\\C$\\work\\proj"}, [CMD], "Z:\\"),
        (CMD, {"Z:": "\\\\host\\C$\\work\\pro"}, NOTICE, UNC),
        (CMD, {}, NOTICE, UNC),
        (PS, {"Z:": "\\\\host\\C$"}, [PS, "-NoLogo"], UNC),
    ],
    ids=["mapped-above", "mapped-exact", "sibling-prefix", "unmapped", "powershell"],
)
async def test_cmd_on_a_unc_dir_starts_in_a_drive_letter_mapped_to_a_folder_holding_it(
    monkeypatch, shell, drives, argv, cwd
):
    """cmd.exe refuses a UNC working directory and starts in C:\\Windows. A drive letter
    already linked to a folder that contains the project names the same folder, so cmd
    starts there without the notice. With no such letter (one linked to a sibling folder
    whose name is a prefix of the project's counts as none), cmd keeps the notice and the
    UNC cwd. PowerShell is unchanged.
    """
    monkeypatch.setattr(chat_folders_paths, "_mapped_drives", lambda: drives)

    spawn, _ws = await _spawn_on_unc(monkeypatch, shell)

    got = spawn.call_args.args[0]
    if shell == PS:
        assert got[:3] == [PS, "-NoLogo", "-NoExit"]
    else:
        assert got == argv
    assert spawn.call_args.kwargs["cwd"] == cwd


@pytest.mark.parametrize(
    "shell, head",
    [(PS, [PS, "-NoLogo"]), ("C:\\tools\\pwsh.exe", ["C:\\tools\\pwsh.exe"])],
)
def test_powershell_argv_with_token_writes_the_marker_after_the_profile(shell, head):
    argv = terminal._windows_shell_argv(shell, "C:\\work", "abc123")
    tail = ["-NoExit", "-Command", "Microsoft.PowerShell.Utility\\Write-Host", "-NoNewline"]
    assert argv == [*head, *tail, argv[-1]]
    assert "-NoProfile" not in argv
    assert "KiroCrewReady;abc123" in argv[-1]
    # No argument holds a space, so the ConPTY command line quotes none of them.
    assert all(" " not in a for a in argv[len(head) :])


@pytest.mark.parametrize(
    "shell, is_ps",
    [
        ("C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe", True),
        ("C:\\Program Files\\PowerShell\\7\\pwsh.exe", True),
        ("C:\\Users\\u\\AppData\\Local\\Microsoft\\WindowsApps\\pwsh-preview.exe", True),
        ("C:\\tools\\PowerShell\\cmd.exe", False),
        ("C:\\Windows\\System32\\cmd.exe", False),
    ],
)
def test_powershell_is_matched_by_executable_name_not_folder(shell, is_ps):
    assert terminal_shell._is_powershell(shell) is is_ps


@pytest.mark.asyncio
async def test_first_conpty_byte_does_not_ready_a_powershell_session_with_a_marker():
    """ConPTY's start-up bytes arrive before the profile runs."""
    from kiro_crew.dashboard.handlers.terminal_transport import (
        _record_and_forward_terminal_output,
    )

    marker = b"\x1b]697;KiroCrewReady;abc123\x07"
    sess = terminal._TerminalSession(
        session_id="ps-ready",
        master_fd=-1,  # wokeignore:rule=master
        proc=None,
        winpty=MagicMock(),
        ws=MagicMock(),
        shell=PS,
    )
    sess.ready_marker = marker
    await _record_and_forward_terminal_output(sess, b"\x1b[?9001h")
    assert sess.shell_ready is False
    await _record_and_forward_terminal_output(sess, b"profile\r\n" + marker)
    assert sess.shell_ready is True
