"""On Windows a string handed to ``iex`` or ``[scriptblock]::Create`` is judged as the command it holds.

PowerShell runs the string as a command line. The gate reads a literal one where PowerShell
starts a command and refuses it when it refuses the command typed bare. A runner named in an
argument, a string or a comment stays data, and off Windows (where ``iex`` is Elixir's shell) or
for a command only a POSIX ``sh`` runs, the command is judged as written.
"""

from __future__ import annotations

import pytest
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401

import kiro_crew.sel as sel_mod
from kiro_crew import security
from kiro_crew.security import deny_gate, deny_gate_windows
from kiro_crew.security.deny_waiver import deny_reason_key

# Built by concatenation so this file never carries a denied command line itself.
_PUSH = "git " + "push origin main"
_REFUSED = [
    _PUSH,
    "kirocrew " + "stop",
    "kirocrew " + "token",
    "Remove-Item" + " -Recurse -Force C:\\",
]
# Each way a literal string reaches a runner in command position; CMD stands for the command.
_RUN = [
    "iex 'CMD'",
    'iex "CMD"',
    "IEX\t'CMD'",
    "iex('CMD')",
    "iex (('CMD'))",
    "iex \u2018CMD\u2019",
    "iex @'\nCMD\n'@",
    'iex @"\nCMD\n"@',
    "iex `\n'CMD'",
    "Running: iex 'CMD'",
    "Invoke-Expression 'CMD'",
    "Invoke-Expression -Command 'CMD'",
    "Invoke-Expression -Command:'CMD'",
    "iex -c 'CMD'",
    "iex -Verbose 'CMD'",
    "iex -Verb 'CMD'",
    "iex -ErrorA Stop 'CMD'",
    "iex -ea 'Stop' 'CMD'",
    "iex -ea 'Stop' -Command 'CMD'",
    "iex -ErrorAction 'Stop' -Verbose 'CMD'",
    'iex -ev "a`" @\'\n"; ' * 12 + 'iex "CMD"',
    "iex -Verbose 'CMD' -ea Stop",
    "iex -ErrorAction Stop -Command 'CMD'",
    "Invoke-Expression -ea:SilentlyContinue -ov out 'CMD'",
    "Microsoft.PowerShell.Utility\\Invoke-Expression 'CMD'",
    "& iex 'CMD'",
    "cd x; iex 'CMD'",
    "cd x && iex 'CMD'",
    "cd x\niex 'CMD'",
    "echo a | iex 'CMD'",
    "(iex 'CMD')",
    "$r = iex 'CMD'",
    "$env:X += iex 'CMD'",
    "[int]$x = iex 'CMD'",
    "$x.y = iex 'CMD'",
    "$h['k'] = iex 'CMD'",
    "$h['" + "k" * 200 + "'] = iex 'CMD'",
    "${x} = iex 'CMD'",
    "$a, $b = iex 'CMD'",
    "@{a=iex 'CMD'}",
    "throw iex 'CMD'",
    "if ($true) {}# it's\niex 'CMD'",
    "(Get-Date)# it's\niex 'CMD'",
    "Get-Date\r# it's\r\niex 'CMD'",
    "cmd.exe --% a\riex 'CMD'",
    '"$(a.exe" --% ")"; iex \'CMD\'',
    "echo @\"\nx`\r\n\"@\niex 'CMD'",
    "$x = @\"\n\"@\niex 'CMD'",
    "$x = @\"\r\n\"@\r\niex 'CMD'",
    "$x = @'\n'@\niex 'CMD'",
    'iex "a $(@"\n"@)"; iex \'CMD\'',
    "iex @'\n'@\niex 'CMD'; echo @'\nx\n'@",
    "foo --% a,\niex 'CMD'",
    "echo 'a'--% b'c\niex 'CMD'",
    "echo (1)--% b'c\niex 'CMD'",
    "echo 'a'[0]--% b'c\niex 'CMD'",
    "echo 'a'--% b'c\n. iex 'CMD'",
    "echo 'a'--% b'c\nReturn iex 'CMD'",
    "echo 'a'--% b'c\n<#x#>iex 'CMD'",
    "exit iex 'CMD'",
    "echo a |--% b'c\niex 'CMD'",
    "echo a'b'--% ; iex 'CMD'",
    "& --% b'c\niex 'CMD'",
    "cmd /c dir C: --% b'c\niex 'CMD'",
    "echo --%'' b'c\niex 'CMD'",
    "echo `--% b'c\niex 'CMD'",
    "echo --'%' b'c\n$x = iex 'CMD'",
    "echo '--%' b'c\niex 'CMD'",
    "echo --%, b'c\niex 'CMD'",
    '"$(foo --% ")"; iex \'CMD\'',
    "(foo --% it's\n); iex 'CMD'",
    "foo --% a | Write-Output '\n' ; iex 'CMD'",
    "Write-Output a--%'\n' ; iex 'CMD'",
    "echo a, --% ; iex 'CMD'",
    "echo a > --% ; iex 'CMD'",
    "echo -x: --% ; iex 'CMD'",
    "echo \"$$(\"; iex 'CMD'",
    "$x = @'\r'@\riex 'CMD'",
    "$x = @\"\rit's\r\"@\riex 'CMD'",
    "iex\u00a0'CMD'",
    "iex\u2003'CMD'",
    "iex\u3000-Command\u2028'CMD'",
    "$x\u2003= iex 'CMD'",
    "echo a\u2003# it's\niex 'CMD'",
    "& \u2018iex\u2019 'CMD'",
    "foo --% it's\niex 'CMD'",
    "foo --% \"\niex 'CMD'",
    "foo --% <# a\niex 'CMD'",
    "foo --% a `\niex 'CMD'",
    "echo a # b,\niex 'CMD'",
    "cmd --% a\niex 'CMD'",
    "return iex 'CMD'",
    "if ($true) {iex 'CMD'}",
    "Write-Output \"$(iex 'CMD')\"",
    "iex 'iex ''CMD'''",
    "iex 'cd x; CMD'",
    "iex '&{CMD}'",
    "iex 'echo \"'; iex 'CMD'",
    "echo a@'b'; iex 'CMD'",
    "& 'iex' 'CMD'",
    '& "Invoke-Expression" "CMD"',
    "cmd.exe --% a\niex 'CMD'",
    "cmd.exe --% a | iex 'CMD'",
    'iex "$("CMD")"',
    'iex "$( # it\'s "\n)CMD"',
    'iex "$(";")CMD"',
    "iex \"$('CMD')\"",
    'iex @"\n$("a")\nCMD\n"@',
    "iex 'cat <<EOF'; iex 'CMD'",
    "iex ('' + 'CMD')",
    "\"$(& ([scriptblock]::Create('a')); iex 'CMD')\"",
    "echo \"it's\"; iex 'CMD'",
    "# it's\niex 'CMD'",
    "<# it's #> iex 'CMD'",
    "echo it`'s; iex 'CMD'",
    "[scriptblock]::Create('CMD').Invoke()",
    '[ScriptBlock]::Create("CMD").Invoke()',
    "& ([scriptblock]::Create('CMD'))",
    ".([scriptblock]::Create('CMD'))",
    "Invoke-Command -ScriptBlock ([scriptblock]::Create('CMD'))",
    "[System.Management.Automation.ScriptBlock]::Create('CMD').Invoke()",
]
# A runner that is a word of another command, of a string or of a comment runs nothing.
_MENTION = [
    'rg iex "CMD"',
    "rg -n iex 'CMD' docs",
    "rg Invoke-Expression 'CMD'",
    "Select-String iex 'CMD'",
    "Get-Help iex 'CMD'",
    "rg \"iex 'CMD'\"",
    "rg 'iex \"CMD\"'",
    "rg [scriptblock]::Create('CMD')",
    "rg \"[scriptblock]::Create('CMD')\"",
    "git commit -m \"iex 'CMD' is read\"",
    "ls # ; iex 'CMD'",
    "myiex 'CMD'",
    "rg --type=iex 'CMD'",
    "Write-Output `\r\niex 'CMD'",
    "Write-Output ${prefix}iex 'CMD'",
    "Write-Output first,\niex 'CMD'",
    "Write-Output first, # c\r\n  iex 'CMD'",
    "cmd --% /c echo ; iex 'CMD'",
    "cmd.exe a; echo --% ; iex 'CMD'",
    "(cmd.exe a); echo --% ; iex 'CMD'",
    "foo --% \"a | b\" ; iex 'CMD'",
    "git log --format=--%s --grep='; iex \"CMD\";'",
    "Write-Output x--%y,\niex 'CMD'",
    "Write-Output first, #\niex 'CMD'",
    "Write-Output first, # --%\niex 'CMD'",
    "Write-Output '--%',\r\niex 'CMD'",
    "cmd.exe /c echo --% a ; iex 'CMD'",
    "cmd.exe /c echo \"a\" --% ; iex 'CMD'",
    "rg.exe ('a') --% ; iex 'CMD'",
    "& 'C:\\Program Files\\x.exe' -a --% ; iex 'CMD'",
]
_ORDINARY = [
    "iex 'Get-ChildItem'",
    "iex 'git " + "push origin feature/x'",
    "iex '$(Get-Date)'",
    'iex "$(Get-Date)"',
    "iex $c",
    "$c = 'Get-Date'; iex $c",
    "& ([scriptblock]::Create('Get-Date'))",
    "[scriptblock]::Create($x)",
    "iex -S mix",
    "iex.bat -S mix",
    "iex",
    "iex '",
    "iex @'\nx",
]


def _head(verdict: "str | None") -> str:
    return (verdict or "").split("\n", 1)[0]


@pytest.fixture
def windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", True)


@pytest.mark.parametrize("command", _REFUSED)
@pytest.mark.parametrize("form", _RUN)
def test_a_run_string_gets_the_verdict_of_the_command_it_holds(
    windows: None, form: str, command: str
) -> None:
    bare = security.is_denied(command)
    assert bare is not None
    assert _head(security.is_denied(form.replace("CMD", command))) == _head(bare)
    assert security.is_denied(form.replace("CMD", "Get-Date")) is None


@pytest.mark.parametrize("text", [form.replace("CMD", _PUSH) for form in _MENTION] + _ORDINARY)
def test_a_mention_and_an_ordinary_string_stay_allowed(windows: None, text: str) -> None:
    assert security.is_denied(text) is None


@pytest.mark.parametrize("on_windows", [False, True])
def test_only_powershell_reads_the_string(
    monkeypatch: pytest.MonkeyPatch, on_windows: bool
) -> None:
    monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", on_windows)
    for text in (f"iex '{_PUSH}'", f"iex -e '{_PUSH}'"):
        assert security.is_denied(text, posix_shell_only=True) is None
        if not on_windows:
            assert security.is_denied(text) is None


@pytest.mark.parametrize(
    "text, rule",
    [
        ("iex 'Get-Date'; iex 'Get-Location'", r"^eval\b"),
        ("; ".join(f"iex 'Write-Output \"({i})\" $HOME'" for i in range(40)), r"^eval\b"),
        ("iex ('Get-Process' + 'Mitigation')", r"^Get-Process$"),
        ("iex ('Get-Process' + $more)", r"^Get-Process$"),
        ("iex 'Get-Process'.Replace('Process', 'Date')", r"^Get-Process$"),
        ("iex -ErrorAction 'Stop' -Verbose 'Get-Date'", r"^Stop$"),
        ("iex 'Write-Output ''`u{0041}'''", r"^Write-Output 'A'$"),
        ("iex @'\nGet-Content \"O\u2019Brien.txt\"\n'@", r"^Get-Content \"O'Brien\.txt\"$"),
    ],
)
def test_an_owner_rule_judges_the_command_that_runs(windows: None, text: str, rule: str) -> None:
    """Not a part of it, and no word the gate itself added."""
    assert security.is_denied(text, denied_regexes=[rule]) is None


def test_the_strings_are_read_as_powershell_reads_them() -> None:
    read = deny_gate_windows._run_strings
    assert read('iex \'a \'\'b\'\'\'; iex "c `"d`" ""e"""') == ["a 'b'", 'c "d" "e"']
    assert read("iex @'\nit's\n'@") == ["it's"]
    assert read("iex \"$(@'\nit's \"\n'@)b\"; iex 'c'") == ["$(@'\nit's \"\n'@)b", "c"]
    assert read('iex "`$x`tb"') == ["$x\tb"]
    assert read("echo --`u{25} b'c\niex 'd'") == ["d"]
    assert read("echo {a}--% b'c\niex 'd'") == ["d"]
    assert read('echo "${v"}"; iex "c"') == ["c"]
    assert read('iex "a ${v"}"; iex "c"') == ['a ${v"}', "c"]
    assert read("echo \"${v$(iex 1; iex 'c')}\"") == []
    assert read('iex ("a`r" + "b`v$$(")') == ["a\rb $$("]
    assert read('iex @"\r\na`r\r\n"@') == ["a\r"]
    assert read("iex \u2018it\u2019\u2019s \u201cb\u201d\u2019") == ["it\u2019s \u201cb\u201d"]
    assert read('iex \u201ca\u201d\u201d `\u201c $("\u2019")\u201d') == ["a\u201d \u201c \u2019"]
    assert read("iex 'iex ''a'''") == ["iex 'a'", "a"]


def test_the_refusal_records_the_command_as_submitted(
    windows: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows: "list[tuple[str, str, object]]" = []

    class _RecordingLog:
        def log(self, event: sel_mod.SecurityEvent, **_kwargs: object) -> None:
            rows.append((event.event_type, event.operation, event.metadata.get("read_as")))

    monkeypatch.setattr(deny_gate, "sel", lambda: _RecordingLog())
    for text in (f"iex '{_PUSH}'", f"iex '&{{{_PUSH}}}'", f"iex '{_PUSH}'; {_PUSH}"):
        reason = security.is_denied(text)
        assert reason is not None
        assert rows == [("deny_event", text, "run_strings_view")]
        rows.clear()
        # An owner's pass for the rule is audited once, whatever number of readings refuse.
        assert security.is_denied(text, waived=frozenset({deny_reason_key(reason)})) is None
        assert [row[:2] for row in rows] == [("deny_exception", text)]
        rows.clear()


def test_a_unicode_escape_is_read_as_each_powershell_reads_it() -> None:
    """PowerShell 7 decodes it, and Windows PowerShell leaves its text."""
    views = deny_gate_windows.run_strings_views
    assert views('iex "Write-Output `u{0041}`u{24}x"') == [
        "Write-Output u{0041}u{24}x",
        "Write-Output A$x",
    ]
    assert views('iex "`u{22}a`u{d800}`u{110000}"') == [
        "u{22}au{d800}u{110000}",
        '"au{d800}u{110000}',
    ]
    assert views("iex 'iex \"`u{41}\"'") == ['iex "`u{41}"', "u{41}", "A"]


@pytest.mark.parametrize("last", ["'", "@'\n"])
def test_an_open_plain_string_costs_an_expanding_one_no_read(last: str) -> None:
    text = 'iex "$(' * 8 + 'iex ("$(iex "payload")" + ' + last
    assert deny_gate_windows._run_strings(text) == ["payload"]


def test_a_unicode_escape_a_join_puts_together_is_read_too() -> None:
    text = "iex ('iex \"`' + 'u{41}\"')"
    views = deny_gate_windows.run_strings_views(text)
    assert views == ['iex "`u{41}"', "u{41}", "A"]


def test_a_push_in_a_run_string_is_audited_once_when_allowed(
    windows: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As the push typed bare is, and only when every reading allows the call."""
    rows: "list[tuple[str, object]]" = []

    class _RecordingLog:
        def log(self, event: sel_mod.SecurityEvent, **_kwargs: object) -> None:
            rows.append((event.event_type, event.metadata.get("command")))

    monkeypatch.setattr(deny_gate, "sel", lambda: _RecordingLog())
    push = "git " + "push origin feature/x"
    for text in (push, f"iex '{push}'", f"{push}; iex '{push}'", f"iex 'iex ''{push}'''"):
        rows.clear()
        assert security.is_denied(text) is None
        assert rows == [("push_allowed", text)]
        assert security.would_deny(text) is None
        assert len(rows) == 1
    owner = [r"rm\s+-rf"]
    text = f"iex '{push}; rm" + " -rf build'"
    rows.clear()
    reason = security.is_denied(text, denied_regexes=owner)
    assert reason is not None
    assert [row[0] for row in rows] == ["deny_event"]
    rows.clear()
    waived = frozenset({deny_reason_key(reason)})
    assert security.is_denied(text, denied_regexes=owner, waived=waived) is None
    assert sorted(row[0] for row in rows) == ["deny_exception", "push_allowed"]
    rows.clear()
    assert security.is_denied(f"iex '{push}'; iex '{_PUSH}'") is not None
    assert [row[0] for row in rows] == ["deny_event"]


def test_a_long_run_of_strings_is_read_once() -> None:
    text = "; ".join(f"iex 'a{i}'" for i in range(1500))
    views = deny_gate_windows.run_strings_views(text)
    alone = deny_gate_windows._READ_ALONE
    assert views[:alone] == [f"a{i}" for i in range(alone)]
    assert [len(view.splitlines()) for view in views[alone:]] == [1500 - alone]


def test_long_strings_nested_in_strings_are_refused_as_nested_too_deep(windows: None) -> None:
    """Each level is a whole judgement of the text inside it, so their sum is capped."""
    text = "x" * 9_000
    assert security.is_denied(f"iex 'echo {text}'") is None
    nested = f"echo {text}"
    for _ in range(6):
        nested = f'iex "$({nested})"'
    assert len(deny_gate_windows.run_strings_views(nested)) == 1
    assert "flatten" in (security.is_denied(nested) or "")


def test_a_string_both_scans_find_is_read_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """Counted in reads, not timed: a read per scan would double with every level."""
    real, read = deny_gate_windows._direct_run_strings, [0]

    def counting(text: str, depth: int, seven: bool) -> "list[str]":
        read[0] += 1
        return real(text, depth, seven)

    monkeypatch.setattr(deny_gate_windows, "_direct_run_strings", counting)
    text = "Get-Date"
    for _ in range(8):
        text = "iex '" + text.replace("'", "''") + "'; echo '--%'"
    assert "Get-Date" in deny_gate_windows._run_strings(text)
    assert read[0] <= 64


def test_open_strings_and_deep_ones_cost_no_second_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """Counted in characters walked, not timed: a read per runner would be quadratic."""
    real, walked = deny_gate_windows._string_end, [0]

    def counting(text: str, at: int, closer: str) -> int:
        end = real(text, at, closer)
        walked[0] += (len(text) if end < 0 else end) - at
        return end

    monkeypatch.setattr(deny_gate_windows, "_string_end", counting)
    for unit in (
        'iex "$( # "\n)"; ',
        '& --% ; iex "$(',
        'iex "$(',
        "iex \"$( `'",
        "iex \"$(@'\n",
        'iex @"\n',
    ):
        text = unit * (16_000 // len(unit))
        nested = text.replace('iex "$(', 'iex "\\$(') + "x" + ')".x' * text.count('iex "$(')
        for command in (text, nested):
            walked[0] = 0
            deny_gate_windows._run_strings(command)
            assert walked[0] <= 64 * len(command), unit


@pytest.mark.parametrize(
    "argument",
    [
        "$c",
        "@params",
        "$c[0].Text",
        "(Get-Content x.ps1)",
        "('Get-Date ' + $x)",
        "($x + ' -Full')",
        '("Get-Date " + $x)',
        "('Get-{0}' -f $x)",
        "'Get-X'.Replace('X', 'Date')",
        "(@'\nGet-Date\n'@ + $x)",
        '"Get-Date $x"',
    ],
)
def test_many_flat_calls_are_not_nested_too_deep(windows: None, argument: str) -> None:
    """After a ``--%`` the reader cannot place, each call costs what was read of its argument."""
    calls = "Write-Output '--%'\n" + f"iex {argument}\n" * 40
    assert security.is_denied(calls) is None
    bare = _head(security.is_denied(_PUSH))
    assert _head(security.is_denied(calls + f"iex '{_PUSH}'")) == bare


@pytest.mark.parametrize("line", ["iex @'label'\n", "iex ('a'\"b\")\n", "iex @params\n"])
def test_many_lines_of_text_are_not_nested_too_deep(windows: None, line: str) -> None:
    """A mark the reader stops at, and reads no further, costs nothing."""
    text = "Write-Output '--%'\nWrite-Output @\"\n" + line * 40 + '"@\n'
    assert security.is_denied(text) is None


@pytest.mark.parametrize("unit", ["iex @'\n", 'iex @"\n'])
def test_many_open_strings_stay_refused(windows: None, unit: str) -> None:
    assert "flatten" in (security.is_denied("& --% ;" + unit * 2_500) or "")


@pytest.mark.parametrize("before", ["", "iex 'echo \"'; "])
def test_a_string_past_the_ones_read_alone_is_still_judged(windows: None, before: str) -> None:
    many = "; ".join(f"iex 'a{i}'" for i in range(40))
    for text in (f"{many}; {before}iex '{_PUSH}'", f"{many}; {before}iex '{_PUSH} # it''s'"):
        assert security.is_denied(text) is not None
