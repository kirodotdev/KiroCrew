"""On Windows a spec's ``deniedCommands`` entry also names the spellings Windows runs
the same program name by: another letter case, an ``.exe``, ``.cmd`` or ``.bat``
suffix, a full path (quoted or not) and a ``cmd /c`` line (quoted or not, its
arguments as written).

The command is read as written and with its program word read the Windows way, so
nothing an entry matched before is lost and a different program (``gitx``) stays
unmatched. An entry's program word matches in either case, its arguments exactly.
POSIX reads the command as written only. A named command is refused by the
``spec-denies`` row and gets no grant; an unnamed one keeps its grant. Every reading
of one command draws on one match budget, and a ``cmd /c`` nest past three lines is
read as unknown, so the extra readings stay few and cost no extra steps. A text
quoted whole with a space in it may be a program path or a ``cmd`` line, so a match
on its reading as one program path is unknown: that command is never refused and never
granted.
"""

from __future__ import annotations

import pytest

from kiro_crew import platform_compat
from kiro_crew.hooks import ToolCall
from kiro_crew.platform import allowed_commands, spec_denied_gate
from kiro_crew.platform.spec_denied_gate import denied_grant_applies, shell_denies_match
from kiro_crew.platform.spec_denied_grant import SpecDeniedGrant

_DENIED = ("npm publish.*", "git push.*")

#: (deniedCommands, command, named on Windows, named on POSIX); ``None`` is unknown
_ROWS = [
    pytest.param(_DENIED, "git push origin x", True, True, id="plain-git"),
    pytest.param(_DENIED, "npm publish", True, True, id="plain-npm"),
    pytest.param(_DENIED, "GIT push origin x", True, False, id="upper-git"),
    pytest.param(_DENIED, "git.exe push origin x", True, False, id="git-exe"),
    pytest.param(_DENIED, "Git.EXE push origin x", True, False, id="mixed-case-exe"),
    pytest.param(_DENIED, "C:\\Git\\cmd\\git.exe push origin x", True, False, id="full-path"),
    pytest.param(_DENIED, "npm.cmd publish", True, False, id="npm-cmd"),
    pytest.param(_DENIED, "NPM publish", True, False, id="upper-npm"),
    pytest.param(_DENIED, "cmd /c git push origin x", True, False, id="cmd-c"),
    pytest.param(_DENIED, "gitx push origin x", False, False, id="other-program"),
    pytest.param(("tööl .*",), "Tööl.EXE x", True, False, id="non-ascii-name"),
    pytest.param(
        ("curl.exe .*",),
        "C:\\Windows\\System32\\Curl.EXE https://example.com",
        True,
        False,
        id="entry-suffix-full-path",
    ),
    pytest.param(
        ("curl.exe .*",), "curl https://example.com", False, False, id="entry-suffix-only"
    ),
    pytest.param(_DENIED, "cd\\", False, False, id="empty-file-name"),
    pytest.param(
        _DENIED,
        '"C:\\Program Files\\Git\\cmd\\git.exe" push origin x',
        True,
        False,
        id="quoted-full-path",
    ),
    pytest.param(("Git push.*",), "Git push origin x", True, True, id="entry-as-written"),
    pytest.param(
        ("cmd .*",), "C:\\Windows\\System32\\CMD.EXE /c dir", True, False, id="cmd-program"
    ),
    pytest.param(_DENIED, 'cmd /c "Git.EXE push origin x"', True, False, id="cmd-quoted"),
    pytest.param(
        _DENIED, 'cmd /c "C:\\Git\\cmd\\git.exe push origin x"', True, False, id="cmd-quoted-path"
    ),
    pytest.param(
        _DENIED,
        'cmd /s /c ""C:\\Program Files\\Git\\cmd\\git.exe" push origin x"',
        True,
        False,
        id="cmd-s-quoted-program",
    ),
    pytest.param(_DENIED, 'cmd /c "npm.cmd publish"', True, False, id="cmd-quoted-npm"),
    pytest.param(
        _DENIED,
        'cmd /c "C:\\Windows\\System32\\cmd.exe" /c "git push origin x"',
        True,
        False,
        id="cmd-in-quoted-cmd",
    ),
    pytest.param(_DENIED, 'cmd /c "git status"', False, False, id="cmd-quoted-other"),
    pytest.param(_DENIED, "cmd /c 'Git.EXE push origin x'", True, False, id="cmd-single-quoted"),
    pytest.param(_DENIED, 'cmd /c " Git.EXE push origin x"', True, False, id="cmd-quoted-space"),
    pytest.param(
        _DENIED, "'C:\\Git\\cmd\\git.exe' push origin x", True, False, id="single-quoted-path"
    ),
    pytest.param(
        _DENIED,
        'cmd /c "type C:\\docs\\git push notes.txt"',
        False,
        False,
        id="cmd-quoted-path-argument",
    ),
    pytest.param(
        ("git push origin main",),
        'cmd /c "git push origin MAIN"',
        False,
        False,
        id="cmd-quoted-argument-case",
    ),
    pytest.param(("[G]it push.*",), "GIT push origin x", True, False, id="entry-class-case"),
    pytest.param(("Remove-Item .*",), "remove-item x", True, False, id="entry-cmdlet-case"),
    pytest.param((".*Remove-Item.*",), "remove-item x", True, False, id="entry-anywhere-case"),
    pytest.param(
        ("git push origin Main",), "git push origin main", False, False, id="argument-case"
    ),
    pytest.param(
        ('git -C "a  b" push.*',),
        'cmd /c git -C "a  b" push origin x',
        True,
        False,
        id="cmd-spacing-kept",
    ),
    pytest.param(
        ("git.*",),
        'cmd /c "C:\\Program Files\\Git\\cmd\\git.exe"',
        None,
        False,
        id="cmd-quoted-spaced-path",
    ),
    pytest.param(
        ("git.*",), '"C:\\Program Files\\Git\\cmd\\git.exe"', None, False, id="quoted-spaced-path"
    ),
    pytest.param(
        ("git.*",),
        'cmd /c "C:\\Program Files\\Git\\cmd\\Git.EXE"',
        None,
        False,
        id="cmd-quoted-spaced-path-case",
    ),
    pytest.param(("git.*",), 'cmd /c "dir C:\\src\\git"', None, False, id="cmd-quoted-line-tail"),
    pytest.param(("git.*",), 'cmd /c "git status"', True, False, id="cmd-quoted-line-named"),
]


@pytest.mark.parametrize("windows", [True, False], ids=["windows", "posix"])
@pytest.mark.parametrize(("denied", "command", "on_windows", "on_posix"), _ROWS)
def test_a_deny_entry_names_the_windows_spellings_of_its_program(
    denied: tuple[str, ...],
    command: str,
    on_windows: bool | None,
    on_posix: bool,
    windows: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
    named = on_windows if windows else on_posix
    assert shell_denies_match(denied, command) is named
    grant = SpecDeniedGrant(builtins=frozenset({"execute_bash"}), denied_commands=denied)
    call = ToolCall(title="Run Command", is_shell=True, command=command, spec_denied_grant=grant)
    assert denied_grant_applies(call, ("execute_bash",)) is (named is False)


def test_the_readings_of_one_command_share_one_match_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    denied, command = ("[a-z]+ push.*",), "CMD /c cmd /c git status"
    used = []
    for reading in spec_denied_gate.deny_readings(command):
        budget = allowed_commands.match_budget()
        assert (
            allowed_commands.denied_match(
                denied, reading, word_bounded=True, budget=budget, fold_first_word=True
            )
            is False
        )
        used.append(allowed_commands._MAX_MATCH_STEPS - budget[0])
    assert len(used) == 4 and sum(used) > max(used)
    monkeypatch.setattr(allowed_commands, "_MAX_MATCH_STEPS", max(used))
    assert shell_denies_match(denied, command) is None


def test_a_cmd_nest_past_three_lines_is_unknown_and_never_granted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    assert shell_denies_match(_DENIED, "cmd /c " * 3 + "git push origin x") is True
    deep = "cmd /c " * 4 + "git status"
    assert shell_denies_match(_DENIED, deep) is None
    grant = SpecDeniedGrant(builtins=frozenset({"execute_bash"}), denied_commands=_DENIED)
    call = ToolCall(title="Run Command", is_shell=True, command=deep, spec_denied_grant=grant)
    assert denied_grant_applies(call, ("execute_bash",)) is False
