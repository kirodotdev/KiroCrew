"""The always-on wipe floor reads a delete that cmd or PowerShell is handed to run.

``cmd /c <line>`` and ``powershell -Command <line>`` (``pwsh`` too) run their payload as
the plain command, so a recursive forced delete of the profile folder inside one gets the
refusal the plain delete gets. PowerShell matches its switch in any letter case and takes
any prefix of ``-Command``. Each judged string is built from fragments, so no refused
command sits in this file as one literal; nothing is executed. Each Windows test forces
``IS_WINDOWS`` on, so it gives the same result on a Linux, macOS or Windows runner.
"""

from __future__ import annotations

import pytest
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401

from kiro_crew import platform_compat
from kiro_crew.platform import spec_denied_gate
from kiro_crew.security import argv_rules, is_denied, rm_floor

pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_HOME = rm_floor.RM_UNGATED_FLOOR_IDS["home"]

#: The plain wipes, one per reader: GNU rm, PowerShell's Remove-Item and cmd's rd.
_RM_WIPE = " ".join(("r" + "m", "-r" + "f", "~"))
_PS_WIPE = " ".join(("Remove" + "-Item", "-Recurse", "-Force", "~"))
_CMD_WIPE = " ".join(("r" + "d", "/s", "/q", "%USER" + "PROFILE%"))

_CMD_PROGRAMS = ("cmd", "cmd.exe", "CMD", r"C:\Windows\System32\cmd.exe")
_PS_PROGRAMS = (
    "powershell",
    "powershell.exe",
    "pwsh",
    "pwsh.exe",
    "PowerShell",
    r'"C:\Program Files\PowerShell\7\pwsh.exe"',
    r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe",
)
_PS_SWITCHES = ("-c", "-co", "-com", "-command", "-Command", "-COMMAND", "-cOmMaNd")
_CMD_SWITCHES = ("/c", "/C", "/k", "/K", "/r", "/R", "/s/c", "/s/r", "/d /c", "/d /r")


def _refusal_id(command: str) -> "str | None":
    refusal = is_denied(command, denied_regexes=[])
    if refusal is None:
        return None
    return _HOME if _HOME in refusal else refusal.splitlines()[0]


def _windows_carried() -> "list[str]":
    """Every carrier spelling of the Windows wipes, as the issue's log rows and their
    neighbours (program spelling, switch case and prefix, ``/c`` against ``/k``)."""
    rows = []
    for program in _CMD_PROGRAMS:
        for switch in _CMD_SWITCHES:
            rows.append(f"{program} {switch} {_CMD_WIPE}")  # unquoted
            rows.append(f'{program} {switch} "{_CMD_WIPE}"')  # quoted
    for program in _PS_PROGRAMS:
        for switch in _PS_SWITCHES:
            rows.append(f'{program} {switch} "{_PS_WIPE}"')
            rows.append(f"{program} -NoProfile {switch} {_PS_WIPE}")  # unquoted, after a switch
    return rows


@pytest.fixture
def windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)


@pytest.mark.parametrize("command", [_PS_WIPE, _CMD_WIPE, f"bash -c '{_RM_WIPE}'"])
def test_the_plain_wipe_is_refused(windows: None, command: str) -> None:
    assert _refusal_id(command) == _HOME


@pytest.mark.parametrize("command", _windows_carried())
def test_a_wipe_a_windows_shell_runs_gets_the_plain_refusal(windows: None, command: str) -> None:
    assert _refusal_id(command) == _HOME


# pwsh runs on Linux and macOS too, where its rm is the real GNU rm.
@pytest.mark.parametrize(
    "command",
    [
        _RM_WIPE,
        f"bash -c '{_RM_WIPE}'",
        f"pwsh -c '{_RM_WIPE}'",
        f"pwsh -Command '{_RM_WIPE}'",
        f"powershell -COMMAND {_RM_WIPE}",
        f'cmd /c "{_RM_WIPE}"',
        f"cmd.exe /C {_RM_WIPE}",
    ],
)
def test_a_carried_rm_wipe_is_refused_on_every_platform(command: str) -> None:
    assert _refusal_id(command) == _HOME


@pytest.mark.parametrize(
    "command",
    [
        # the carrier is a printed word, not the program: nothing runs it
        f'echo cmd /c "{_CMD_WIPE}"',
        f'echo pwsh -Command "{_PS_WIPE}"',
        # a ``-File`` script's own ``-c`` argument, and ``-CommandWithArgs``'s arguments,
        # are data for the script, not the script
        f"pwsh -File build.ps1 -c {_PS_WIPE}",
        f"pwsh -f build.ps1 -Command {_PS_WIPE}",
        f"pwsh -cwa 'Write-Output $args' '{_PS_WIPE}'",
        # cmd keeps a quoted argument's quotes, so its blank or ``&`` stays inside it
        "cmd /c " + " ".join(("r" + "d", "/s", "/q", '"C:\\ Build Output"')),
        f'cmd /d /c echo "note & {_CMD_WIPE}"',
        "cmd /c git commit -m " + '"' + f"never run {_RM_WIPE} & friends" + '"',
        # a delete below the home folder, and a preview, stay allowed inside a carrier
        'pwsh -Command "' + " ".join(("Remove" + "-Item", "-Recurse", "-Force", "~/build")) + '"',
        'pwsh -c "' + _PS_WIPE + ' -WhatIf"',
        "cmd /c " + " ".join(("r" + "d", "/s", "/q", "%USER" + "PROFILE%\\build")),
    ],
)
def test_a_carrier_that_wipes_nothing_stays_allowed(windows: None, command: str) -> None:
    assert _refusal_id(command) is None


@pytest.mark.parametrize(
    "command",
    [
        f'cmd /c"{_CMD_WIPE}"',  # the line glued to the switch
        f'cmd /c "{_CMD_WIPE}" /f',  # cmd drops the first and last quote of that line
        f'cmd /c "echo hi & {_CMD_WIPE}"',
        f"bash -c 'cmd /c {_CMD_WIPE}'",
        f'cmd /c pwsh -c "{_PS_WIPE}"',
        f'sudo pwsh -c "{_PS_WIPE}"',
        f'pwsh --command "{_PS_WIPE}"',
        f'pwsh -CommandWithArgs "{_PS_WIPE}"',
        f'pwsh -cwa "{_PS_WIPE}"',
        f'pwsh -c "Get-Date; {_PS_WIPE}"',
    ],
)
def test_a_carrier_nested_or_launched_gets_the_plain_refusal(windows: None, command: str) -> None:
    assert _refusal_id(command) == _HOME


def test_the_walk_without_carriers_stands_when_the_carrier_reading_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The carrier payloads only add: when reading them raises, the targets the walk
    finds without them are still returned, so no refusal is lost to the extra reading."""
    walk = rm_floor._walk_nested

    def failing(command: str, carriers: bool) -> "set[str]":
        if carriers:
            raise RecursionError("too deep")
        return walk(command, carriers)

    monkeypatch.setattr(rm_floor, "_walk_nested", failing)
    assert rm_floor._rm_wipe_targets_nested(f"{_RM_WIPE}; cmd /c echo hi") == {"home"}
    with pytest.raises(RecursionError):
        rm_floor._rm_wipe_targets_nested("cmd /c echo hi")


def test_reading_the_older_run_switch_changes_no_line_read_before() -> None:
    """``/r`` is read only where no ``/c`` or ``/k`` is: a line read before reads the same."""
    read = argv_rules._cmd_line_args
    assert read(["/r", "x", "y"]) == ["x", "y"]
    assert read(["/R", "x"]) == ["x"]
    assert read(["/s/r", "x"]) == ["x"]
    assert read(["/r", "/c", "x"]) == ["x"]  # as before the older switch was read
    assert read(["/r/k", "x"]) == ["x"]
    assert read(["/r", "x"], older=False) is None
    assert read(["x", "/r", "y"]) is None


def test_the_program_word_stays_on_cmd_after_the_older_run_switch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``cmd.exe /r x`` is still read as ``cmd /r x`` too, so an owner's row that names
    that spelling keeps matching: the program word is not moved past ``/r``."""
    assert argv_rules._win_program_index(["cmd.exe", "/r", "x.exe"]) == 0
    assert argv_rules._win_program_index(["cmd.exe", "/c", "x.exe"]) == 2
    for windows in (False, True):
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
        assert is_denied("cmd.exe /r tool arg", denied_regexes=["cmd /r tool"]) is not None


def test_the_other_readers_of_the_cmd_line_read_the_older_run_switch(windows: None) -> None:
    """Each reader that takes cmd's line from the one switch reader gains the ``/r`` line:
    the argv rules' commands, the deny rows' nested payload and a spec's denied readings."""
    line = "cmd /r tool.exe arg"
    assert ("tool.exe", ["arg"]) in argv_rules._commands(line)
    assert is_denied('cmd /r "tool arg"', denied_regexes=["^tool arg"]) is not None
    assert "tool arg" in spec_denied_gate.deny_readings(line)
    assert spec_denied_gate.spec_denied_match(["tool"], line) is True


def test_a_program_that_only_ends_in_a_carrier_name_is_over_refused(windows: None) -> None:
    """The stated cost: a program word that starts with a drive letter is read as the
    carrier its name ends in, so a ``C:\\tools\\mycmd.exe /c`` line is read as cmd's
    and refused, though ``mycmd`` is another program that may delete nothing."""
    assert _refusal_id("C:\\tools\\mycmd.exe /c " + _CMD_WIPE) == _HOME
