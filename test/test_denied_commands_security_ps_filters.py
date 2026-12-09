"""The Windows rm floor's PowerShell reading: filters and comma arrays.

A filter exempts nothing: a recursive delete of a root or home is refused whatever
``-Include`` / ``-Exclude`` / ``-Filter`` it carries. A word after a trailing comma is the
next element of an array, read as a path whatever it looks like, so ``C:/*, -WhatIf`` is
no preview. Each test forces ``IS_WINDOWS`` on, so it gives the same result on a Linux,
macOS or Windows runner.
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
    # a filter value is not a target: the delete is judged on its own targets
    r"Remove-Item -Recurse -Force ./build -Include *.tmp",
    r"Remove-Item -Recurse -Force ./build -Exclude ~",
    r"Remove-Item -Recurse -Force ./build -Filter C:/",
    # a folder named by a quoted comma is an ordinary folder, not home
    r'Remove-Item -Recurse -Force ","',
    r"Remove-Item -Recurse -Force ./build/','",
    # a real PowerShell preview deletes nothing
    r"rm -recurse -force C:/ -WhatIf",
    r"rm -r -fo D:/ -wi",
    r"Remove-Item -Recurse -Force C:/* -WhatIf",
)
#: Each of these deletes home or a drive root, or most of it.
_REFUSED = (
    # a filter on a root or home target exempts nothing, refused by design
    r"Remove-Item -Path $HOME\* -Recurse -Include *.tmp",
    r"Remove-Item -Path C:\* -Recurse -Force -Filter *.tmp",
    r"Remove-Item -Recurse -Force ~\* -Include *.tmp, *.log",
    r"Remove-Item -Include *.tmp -Recurse -Force ~\*",
    r"Remove-Item -Path $HOME\* -Recurse -Include:*.TMP",
    r"Remove-Item -Recurse -Force $HOME -Include *.tmp",
    r"Remove-Item -Recurse -Force ~ -Filter *.tmp",
    r"Remove-Item -Recurse -Force C:\ -Filter *.tmp ",
    r"Remove-Item -Recurse -Force C:/ -Include 'a*', 'b*'",
    r"Remove-Item -Recurse -Force ~/* -Include '*.tmp','*.log'",
    r'Remove-Item -Recurse -Force ~/* -Include "*.tmp,*.log"',
    r'Remove-Item -Path "C:\*" -Recurse -Force -Include "???"',
    r"Remove-Item -Path ~/* -Recurse -Include:*.*",
    r"Remove-Item -Path C:\* -Recurse -Force -Include *.?",
    r"Remove-Item -Path $HOME\* -Recurse -Exclude *.log",
    r"Remove-Item -Recurse -Force $HOME -Exclude *.log",
    r"Remove-Item -Path ~\* -Recurse -Force -Include *",
    r"Remove-Item -Path $HOME\* -Recurse -Force -Include $pattern",
    r"""Remove-Item -Recurse -Force C:/ -Filter "$('*')" """,
    r"rm -Recurse -Force C:/ -filter *.tmp",
    # a real GNU force word still counts for a drive root, a filter word beside it or not
    r"rm -rf C:/ -filter *.tmp",
    r"rm -r -f C:/ -fo",
    r"rm -Rfv C:/",
    r"rm -r --force C:/ -WhatIf",
    r"rm -Recurse -Force C:/",
    # after a trailing comma the next word is another path, never a preview switch
    r"Remove-Item -Recurse -Force C:/*, -WhatIf",
    r"Remove-Item -Recurse -Force C:/* , -WhatIf",
    r"Remove-Item -Recurse -Force C:/* ,-WhatIf",
    r"Remove-Item -Recurse -Force ~, -wi",
    r"Remove-Item -Recurse -Force ~, -WhatI",
    r"Remove-Item -Recurse -Force -Path C:/*, -WhatIf",
    r"Remove-Item -Recurse -Force -LiteralPath ~, -WhatIf",
    r"Remove-Item -Recurse -Force -Path:C:/*, -WhatIf",
    r'Remove-Item -Recurse -Force "C:/*," -WhatIf',  # a quoted comma too: fail closed
    r"ri -Recurse -Force C:/*, -WhatIf",
    r"rm -Recurse -Force ~, -WhatIf",
    r"del -Recurse -Force C:/*, -WhatIf",
    r"erase -Recurse -Force ~, -wi",
    r"rd -Recurse -Force C:/*, -WhatIf",
    r"rmdir -Recurse -Force ~, -WhatIf",
    # a dash word that ends in a comma goes on into the next word too
    r'Remove-Item -Recurse -Force "-old",C:/, -WhatIf',
    r'Remove-Item -Recurse -Force "-old",~, -wi',
    r"Remove-Item -Recurse -Force -Force, ~, -WhatIf",
    # a word after an -Exclude array's trailing comma is read as a target, fail closed
    r"Remove-Item -Recurse -Force ./build -Exclude *.tmp, ~",
    r"Remove-Item -Recurse -Force ./build -Exclude:*.tmp, ~",
    r"Remove-Item -Recurse -Force -Exclude '*.tmp,' ~",
    r'Remove-Item -Recurse -Force -Exclude "*.tmp," C:/',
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
def test_a_delete_with_no_root_or_home_target_is_not_a_wipe(
    monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    assert is_denied(command.rstrip()) is None, command


@pytest.mark.parametrize("command", _REFUSED)
def test_a_filtered_or_comma_listed_root_or_home_delete_is_refused(
    monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    assert is_denied(command.rstrip()) is not None, command
