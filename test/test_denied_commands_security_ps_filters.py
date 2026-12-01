"""The Windows rm floor's PowerShell reading: filters and comma arrays.

``-Include`` / ``-Filter`` narrow a wildcard target to its matches, and a comma after a
parameter's value goes on with that parameter's array. Each test forces ``IS_WINDOWS`` on,
so it gives the same result on a Linux, macOS or Windows runner.
"""

from __future__ import annotations

import pytest
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401

from kiro_crew import platform_compat
from kiro_crew.security import is_denied

# Each test starts with the macOS libc and libproc handle caches unbuilt and puts them
# back after, as every test of the test_denied_commands_security family does (see conftest.py).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

#: Main allows every one of these (it has no PowerShell reading), and so does the floor.
_ALLOWED = (
    # a filter narrows a wildcard under home or a root to its matches
    r"Remove-Item -Path $HOME\* -Recurse -Include *.tmp",
    r"Remove-Item -Path C:\* -Recurse -Force -Filter *.tmp",
    r"Remove-Item -Recurse -Force ~\* -Include *.tmp, *.log",
    r"Remove-Item -Include *.tmp -Recurse -Force ~\*",
    r"Remove-Item -Path $HOME\* -Recurse -Include:*.tmp",
    r"Remove-Item -Path $HOME\* -Recurse -Include *.tmp -Exclude *.log",
    # after a parameter that takes an array, a comma goes on with that parameter
    r"Remove-Item -Recurse -Force ./build -Exclude *.tmp, ~",
    r"Remove-Item -Recurse -Force ./build -Exclude *.tmp ,~",
    r"Remove-Item -Recurse -Force ./build -Exclude:*.tmp, ~",
    r"Remove-Item -Recurse -Force ./build -Include *.tmp, ~",
    r"Remove-Item -Recurse -Force ./build -Filter *.tmp, C:/",
)
#: Each of these deletes home or a drive root, or all of it bar an exclusion.
_REFUSED = (
    # the folder itself is a wipe, filter or not; a wildcard needs a filter to be one
    r"Remove-Item -Recurse -Force $HOME -Include *.tmp",
    r"Remove-Item -Recurse -Force C:\ -Filter *.tmp ",
    r"Remove-Item -Recurse -Force ~ -Filter *.tmp",
    r"Remove-Item -Path $HOME\* -Recurse -Exclude *.log",
    r"Remove-Item -Path $HOME\* -Recurse",
    r"Remove-Item -Path $HOME\*, $HOME -Recurse -Include *.tmp",
    # a comma list on the positional or -Path value is all targets
    r"Remove-Item -Recurse -Force ./build, ~",
    r"Remove-Item -Recurse -Force ./build,~",
    r"Remove-Item -Recurse -Force -Path ./build, ~",
    r"Remove-Item -Recurse -Force -LiteralPath ./build, ~",
    r"Remove-Item -Recurse -Force -Path:./build, ~",
    r"Remove-Item -Recurse -Force -Path ./build ,~",
    # a space, not a comma, ends the array
    r"Remove-Item -Recurse -Force ./build -Exclude *.tmp ~",
    r"Remove-Item -Recurse -Force -Exclude *.tmp -- ~",
)


@pytest.mark.parametrize("command", _ALLOWED)
def test_a_filtered_wildcard_or_an_array_element_is_not_a_wipe(
    monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    assert is_denied(command.rstrip()) is None, command


@pytest.mark.parametrize("command", _REFUSED)
def test_the_folder_itself_and_a_positional_list_stay_refused(
    monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    assert is_denied(command.rstrip()) is not None, command
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    assert is_denied(command.rstrip()) is None, command
