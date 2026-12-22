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
from kiro_crew.security import is_denied, rm_floor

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
    r"C:\Program Files\PowerShell\7\pwsh.exe",
)
_PS_SWITCHES = ("-c", "-co", "-com", "-command", "-Command", "-COMMAND", "-cOmMaNd")
_CMD_SWITCHES = ("/c", "/C", "/k", "/K", "/r", "/R")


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
        # a delete below the home folder, and a preview, stay allowed inside a carrier
        'pwsh -Command "' + " ".join(("Remove" + "-Item", "-Recurse", "-Force", "~/build")) + '"',
        'pwsh -c "' + _PS_WIPE + ' -WhatIf"',
        "cmd /c " + " ".join(("r" + "d", "/s", "/q", "%USER" + "PROFILE%\\build")),
    ],
)
def test_a_carrier_that_wipes_nothing_stays_allowed(windows: None, command: str) -> None:
    assert _refusal_id(command) is None


def test_a_script_argument_after_a_command_switch_is_over_refused(windows: None) -> None:
    """The stated cost: the reader takes the words after any ``-Command`` prefix as the
    script, so a ``-File`` script handed ``-c`` and these words as its own arguments is
    refused, though PowerShell passes them to the script and deletes nothing itself."""
    assert _refusal_id(f"pwsh -File build.ps1 -c {_PS_WIPE}") == _HOME
