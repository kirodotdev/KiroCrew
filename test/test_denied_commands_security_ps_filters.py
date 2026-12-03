"""The Windows rm floor's PowerShell reading: filters and comma arrays.

A bound ``-Include`` / ``-Filter`` that is not match-all narrows its target to the
matches, a comma after a parameter's value goes on with that parameter's array. Each
test forces ``IS_WINDOWS`` on, so it gives the same result on a Linux, macOS or Windows
runner.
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
    # a filter that names something narrows a home or root target, wildcard or not
    r"Remove-Item -Path $HOME\* -Recurse -Include *.tmp",
    r"Remove-Item -Path C:\* -Recurse -Force -Filter *.tmp",
    r"Remove-Item -Recurse -Force ~\* -Include *.tmp, *.log",
    r"Remove-Item -Include *.tmp -Recurse -Force ~\*",
    r"Remove-Item -Path $HOME\* -Recurse -Include:*.TMP",
    r"Remove-Item -Path $HOME\* -Recurse -Include *.tmp -Exclude *.log",
    r"Remove-Item -Recurse -Force $HOME -Include *.tmp",
    r"Remove-Item -Recurse -Force ~ -Filter *.tmp",
    r"Remove-Item -Recurse -Force C:\ -Filter *.tmp ",
    r"Remove-Item -Path $HOME\*, $HOME -Recurse -Include *.tmp",
    r"Remove-Item -Recurse -Force C:/ -Include 'a*', 'b*'",
    # a comma inside quotes is part of one pattern, not an array separator
    r"Remove-Item -Recurse -Force ~/* -Include '*.tmp','*.log'",
    r'Remove-Item -Recurse -Force ~/* -Include "*.tmp,*.log"',
    r'Remove-Item -Recurse -Force ~/* -Include "*.tmp","*.log"',
    # an escaped quote with no comma on the line: one pattern in either shell
    r"Remove-Item -Path ~ -Recurse -Force -Include 'it''s.tmp'",
    # a doubled single quote: both shells agree on where the quoted text runs
    r"Remove-Item -Path ~ -Recurse -Force -Include 'it''s.tmp', 'b*'",
    # a folder named by a quoted comma is an ordinary folder, not home
    r'Remove-Item -Recurse -Force ","',
    r"Remove-Item -Recurse -Force ./build/','",
    r"""Remove-Item -Recurse -Force ~/* -Include "*.tmp",'*.log'""",
    r"""Remove-Item -Recurse -Force C:/ -Filter 'a,b*' """,
    r"""Remove-Item -Recurse -Force ~/* -Exclude "*.tmp" -Include 'x*', "y*" """,
    # GNU rm refuses a word it cannot read as its own options, so the f in ``-filter`` or
    # ``-fo`` is no force for a drive root; PowerShell's reading sees the narrowing filter
    r"rm -Recurse -Force C:/ -filter *.tmp",
    r"rm -recurse -force C:/ -WhatIf",
    r"rm -r -fo D:/ -wi",
    # after a parameter that takes an array, a comma goes on with that parameter
    r"Remove-Item -Recurse -Force ./build -Exclude *.tmp, ~",
    r"Remove-Item -Recurse -Force ./build -Exclude *.tmp ,~",
    r"Remove-Item -Recurse -Force ./build -Exclude:*.tmp, ~",
    r"Remove-Item -Recurse -Force ./build -Include *.tmp, ~",
    r"Remove-Item -Recurse -Force ./build -Filter *.tmp, C:/",
)
#: Each of these deletes home or a drive root, or all of it bar an exclusion.
_REFUSED = (
    # no filter, a filter that matches everything, or only -Exclude: nothing is narrowed
    r"Remove-Item -Path $HOME\* -Recurse",
    r"Remove-Item -Path $HOME\* -Recurse -Exclude *.log",
    r"Remove-Item -Recurse -Force $HOME -Exclude *.log",
    r"Remove-Item -Path ~\* -Recurse -Force -Include *",
    r"Remove-Item -Path C:\* -Recurse -Force -Filter *",
    r"Remove-Item -Path $HOME\* -Recurse -Force -Include *.*",
    r"Remove-Item -Path $HOME\* -Recurse -Force -Include **",
    r"Remove-Item -Path $HOME\* -Recurse -Force -Include ?*",
    r"Remove-Item -Path $HOME\* -Recurse -Force -Filter *?",
    r"Remove-Item -Path $HOME\* -Recurse -Force -Include:*",
    r"Remove-Item -Path $HOME\* -Recurse -Force -Include:",
    r"Remove-Item -Path $HOME\* -Recurse -Force -Include '*'",
    r'Remove-Item -Path $HOME\* -Recurse -Force -Include "*.*"',
    r"Remove-Item -Path $HOME\* -Recurse -Force -Include *.tmp, *",
    r"Remove-Item -Path $HOME\* -Recurse -Force -Include *.tmp,*",
    r"Remove-Item -Path $HOME\* -Recurse -Force -Include *.tmp -Include *",
    r"Remove-Item -Recurse -Force $HOME -Include *",
    r"Remove-Item -Recurse -Force ~ -Filter *.*",
    r"Remove-Item -Recurse -Force C:\ -Filter * ",
    r"Remove-Item -Path C:\* -Recurse -Force -Include ?.*",
    r"Remove-Item -Path C:\* -Recurse -Force -Include ???, *",
    # a real GNU force word still counts for a drive root, a filter word beside it or not
    r"rm -rf C:/ -filter *.tmp",
    r"rm -r -f C:/ -fo",
    r"rm -Rfv C:/",
    r"rm -r --force C:/ -WhatIf",
    r"rm -Recurse -Force C:/",
    # a value PowerShell resolves at run time may hold ``*``: it narrows nothing
    r"Remove-Item -Path $HOME\* -Recurse -Force -Include $pattern",
    r"Remove-Item -Path $HOME\* -Recurse -Force -Filter $env:PAT",
    r"Remove-Item -Path $HOME\* -Recurse -Force -Include:$pattern",
    r"Remove-Item -Path $HOME\* -Recurse -Force -Include *.tmp, $pattern",
    r"Remove-Item -Recurse -Force $HOME -Include ${pattern}",
    r"Remove-Item -Recurse -Force ~ -Filter (Get-Content f.txt)",
    r"Remove-Item -Path $HOME\* -Recurse -Force -Include @('*.tmp')",
    r"Remove-Item -Path $HOME\* -Recurse -Force -Include {x}",
    r"Remove-Item -Path $HOME\* -Recurse -Force -Include @{a=1}",
    r"Remove-Item -Path $HOME\* -Recurse -Force -Include `*",
    # a subexpression reaches the floor as the reader's substitution marker
    r"""Remove-Item -Recurse -Force C:/ -Filter "$('*')" """,
    r"""Remove-Item -Recurse -Force ~ -Include:"$('*')" """,
    # a comma inside quotes ends no array: the next word is the target
    r'Remove-Item -Recurse -Force -Exclude "*.tmp," C:/',
    r'Remove-Item -Recurse -Force -Exclude:"*.tmp," C:/',
    r"Remove-Item -Recurse -Force -Exclude '*.tmp,' ~",
    # an unquoted comma between quoted elements goes on with the filter's array
    r'Remove-Item -Recurse -Force ~ -Include "*.tmp", "*"',
    r"Remove-Item -Path ~ -Recurse -Force -Include '*.tmp', '*'",
    r'Remove-Item -Path C:\ -Recurse -Force -Filter "*.tmp", "*"',
    r"Remove-Item -Path ~ -Recurse -Force -Include '*.tmp','*'",
    # quoting PowerShell and the reader may split apart: no array is read, no filter narrows
    r"Remove-Item -Path ~ -Recurse -Force -Include 'it''s', '*'",
    r'Remove-Item -Path ~ -Recurse -Force -Include "a\", "*"',
    r'Remove-Item -Path ~ -Recurse -Force -Include "a`", "*"',
    r"Remove-Item -Path ~ -Recurse -Force -Include 'a*, '*'",
    # an escaped quote is read differently by bash and PowerShell: refused, even when the
    # array PowerShell would bind narrows
    r'Remove-Item -Path ~ -Recurse -Force -Include "a`"b.tmp", "c*"',
    r'Remove-Item -Path ~ -Recurse -Force -Include "a\"b.tmp", "c*"',
    r"""Remove-Item -Path C:/ -Recurse -Force -Include "*.tmp", 'it''s', "*" """,
    # mixed quoting with a bare comma still binds the match-all element
    r"""Remove-Item -Path ~ -Recurse -Force -Include "*.tmp", '*'""",
    r"""Remove-Item -Path ~ -Recurse -Force -Include '*.tmp',"*" """,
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
def test_a_narrowed_target_or_an_array_element_is_not_a_wipe(
    monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    assert is_denied(command.rstrip()) is None, command


#: Only ``?`` and dots, with no ``*``: names of a bounded length, not everything, so the rm
#: floor reads no wipe. Judged by the floor alone: on the windows-latest runner another
#: floor (``sandbox-escape-ssh-self``) refused the ``-Include "???"`` line, a verdict that
#: depends on the host and is not this floor's.
_QUESTION_MARK_FILTERS = (
    r'Remove-Item -Path "C:\*" -Recurse -Force -Include "???"',
    r'Remove-Item -Recurse -Force C:/ -Filter "???.???"',
    r"Remove-Item -Path ~\* -Recurse -Force -Include ?",
)


@pytest.mark.parametrize("command", _QUESTION_MARK_FILTERS)
def test_a_question_mark_only_filter_narrows_the_rm_floors_target(
    monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    from kiro_crew.security import rm_floor

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    assert rm_floor._rm_wipe_targets(command) == set(), command
    # The same target with a match-all filter is still a wipe.
    assert rm_floor._rm_wipe_targets(command.replace("?", "*")) != set(), command


@pytest.mark.parametrize("command", _REFUSED)
def test_an_unnarrowed_target_and_a_positional_list_stay_refused(
    monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    assert is_denied(command.rstrip()) is not None, command
