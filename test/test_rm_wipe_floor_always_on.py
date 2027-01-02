"""Recursive force deletion of the root or the home directory itself is always refused.

Every built-in denied-command row ships off, and the two ``local-destructive-rm-rf-*``
rows can be turned off, but the rm floor behind them (``rm_floor``) refuses ``rm -rf /``
and ``rm -rf ~`` in any spelling with no row turned on, and no waiver reaches it.
"""

from __future__ import annotations

import pytest

from kiro_crew import security
from kiro_crew.security import rm_floor
from kiro_crew.security.deny_waiver import deny_key_description, deny_key_is_self_guard

_ROOT = rm_floor.RM_UNGATED_FLOOR_IDS["root"]
_HOME = rm_floor.RM_UNGATED_FLOOR_IDS["home"]


def _first_line(command: str, **kwargs: object) -> "str | None":
    refusal = security.is_denied(command, denied_regexes=[], **kwargs)
    return None if refusal is None else refusal.splitlines()[0]


@pytest.mark.parametrize(
    ("command", "floor_id"),
    [
        ("rm -rf /", _ROOT),
        ("rm -fr /", _ROOT),
        ("rm -r -f /", _ROOT),
        ("rm --recursive --force /", _ROOT),
        ("rm -rf /*", _ROOT),
        ("rm -rf / --no-preserve-root", _ROOT),
        ("/bin/rm -rf /", _ROOT),
        ('bash -c "rm -rf /"', _ROOT),
        ("sudo rm -rf /", _ROOT),
        ("sudo -u root rm -rf /", _ROOT),
        ("env FOO=1 rm -rf /", _ROOT),
        ("timeout 5 rm -rf /", _ROOT),
        ("nohup rm -rf /", _ROOT),
        ("rm -rf ~", _HOME),
        ("rm -rf $HOME", _HOME),
        ("sudo rm -rf ~", _HOME),
        # A launcher option that still runs the command is read past.
        ("sudo -k rm -rf ~", _HOME),
        ("sudo -n rm -rf ~", _HOME),
        ("sudo -s rm -rf /", _ROOT),
        ("command -p rm -rf /", _ROOT),
        ("env -i rm -rf /", _ROOT),
        ("env - rm -rf /", _ROOT),
        ("env - rm -rf ~", _HOME),
        ("env -a x rm -rf ~", _HOME),
        ("env -i -a x rm -rf /", _ROOT),
        ("env -S'-i rm -rf /'", _ROOT),
        ("env -P /bin rm -rf ~", _HOME),
        # ``env -S`` reads ``\_`` and ``\t`` as blanks between words.
        ("env -S 'rm\\_-rf\\_${HOME}'", _HOME),
        ("env -S 'rm\\t-rf\\t/'", _ROOT),
        ("doas rm -rf /", _ROOT),
        # A redirection after the launcher is dropped before the program is read.
        ("sudo 2>/dev/null rm -rf /", _ROOT),
        ("sudo >/dev/null rm -rf ~", _HOME),
        ("env > x rm -rf ~", _HOME),
        ("timeout 5 2>/dev/null rm -rf /", _ROOT),
        ("sudo -u root 2>/dev/null rm -rf ~", _HOME),
        # A quoted ``'>'`` is a file name, not a redirection: ``~`` is still a target.
        ("env rm -rf '>' ~", _HOME),
        ("sudo -u '>' rm -rf ~", _HOME),
        # An unset parameter in the launched program word expands to nothing.
        ("sudo ${x}rm -rf ~", _HOME),
        ("env $x rm -rf /", _ROOT),
        # A launcher the cleared program word exposes is walked too.
        ("env ${x}env rm -rf ~", _HOME),
        ("sudo ${x}env rm -rf ~", _HOME),
        # dash ends the command at ``&``, so the launcher that runs nothing is cut off.
        ("sh -c \"sudo -l x &>/dev/null sh -c 'rm -rf ~'\"", _HOME),
        ("sudo -l x &>/dev/null sh <<EOF\nrm -rf ~\nEOF", _HOME),
        # A long option is read as getopt_long reads its unique abbreviation.
        ("env --u X rm -rf ~", _HOME),
        ("timeout --s KILL 5 rm -rf ~", _HOME),
        ("sudo --us root rm -rf /", _ROOT),
        ("env --u X sh <<EOF\nrm -rf ~\nEOF", _HOME),
        ("env --spl='rm -rf /'", _ROOT),
        # Bundled short options are read letter by letter, as getopt does.
        ("sudo -iu root rm -rf /", _ROOT),
        ("sudo -nu root rm -rf ~", _HOME),
        ("sudo -Hu me rm -rf ~", _HOME),
        ("nice -n5 rm -rf /", _ROOT),
        ("env -iu FOO rm -rf ~", _HOME),
        ("sudo -iu root sh <<'EOF'\nrm -rf /\nEOF", _ROOT),
        # The outer shell runs a substitution even when the launcher runs nothing.
        ('sudo -l bash -c "$(rm -rf /)"', _ROOT),
        # ``env -S`` runs its value split into words, glued or bundled too.
        ("env -S'rm -rf ${HOME}'", _HOME),
        ("env -iS 'rm -rf /'", _ROOT),
        ("env -uX -S'sudo -iu root rm -rf /'", _ROOT),
        # A shell folds a backslash-newline before it reads the word.
        ("r\\\nm -rf ~", _HOME),
        # ``-p`` takes the next word as its prompt, so this ``-l`` lists nothing.
        ("sudo -p -l rm -rf /", _ROOT),
    ],
)
def test_wiping_the_root_or_home_is_refused_with_no_row_on(command: str, floor_id: str) -> None:
    line = _first_line(command)
    assert line is not None
    assert line.endswith(floor_id)


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf /opt/build",
        "rm -rf /tmp/x",
        "rm -rf ~/proj/build",
        "rm -rf ./build",
        "sudo rm -rf /opt/x",
        "timeout 5 rm -rf /tmp/x",
        "rm -r /",
        "rm -f /",
        "echo rm -rf /",
        "sudo ls /",
        # These name or list a program, or edit files, and run nothing.
        "command -v rm -rf /",
        "command -V rm -rf /",
        "sudo -l rm -rf /",
        "sudo --list rm -rf ~",
        "sudo --li rm -rf /",
        "sudo -e rm -rf /",
        "sudo -u root -l rm -rf /",
        "env sudo -l rm -rf /",
        "command -p -v rm -rf /",
        "sudo -nl rm -rf /",
        "command -pv rm -rf /",
        "sudo -l bash -c 'rm -rf /'",
        # A quoted ``'>'`` is a prompt here, not a redirection: ``echo`` runs.
        "sudo -p '>' echo harmless rm -rf ~",
        "sudo -l sh <<'EOF'\nrm -rf /\nEOF",
    ],
)
def test_other_deletes_stay_with_the_rows(command: str) -> None:
    assert _first_line(command) is None


def test_a_waiver_does_not_reach_the_floor() -> None:
    assert deny_key_is_self_guard(_ROOT)
    assert deny_key_is_self_guard(_HOME)
    line = _first_line("rm -rf /", waived=frozenset({_ROOT, "rm -rf /.*"}))
    assert line is not None and line.endswith(_ROOT)


@pytest.mark.parametrize(
    ("command", "floor_id"), [("rm -rf /", _ROOT), ("rm -fr /", _ROOT), ("rm -rf ~", _HOME)]
)
def test_an_enabled_row_gives_way_to_the_floor(command: str, floor_id: str) -> None:
    # A row turned on would offer a waiver the floor then refuses, so the floor
    # reports first and its self-guard key offers no card.
    rows = [security._RULES_BY_ID[f"local-destructive-rm-rf-{k}"].pattern for k in ("root", "home")]
    refusal = security.is_denied(command, denied_regexes=rows)
    assert refusal is not None
    assert refusal.splitlines()[0].endswith(floor_id)


def test_an_enabled_row_still_refuses_a_path_under_the_root() -> None:
    row = security._RULES_BY_ID["local-destructive-rm-rf-root"].pattern
    refusal = security.is_denied("rm -rf /opt/build", denied_regexes=[row])
    assert refusal is not None and refusal.splitlines()[0].endswith(row)


def test_the_floor_ids_are_not_catalog_rows() -> None:
    ids = {rule.id for rule in security.BUILTIN_DENIED_RULES}
    assert not set(rm_floor.RM_UNGATED_FLOOR_IDS.values()) & ids
    assert "no opt-out" in deny_key_description(_ROOT)


def test_dropping_many_redirections_looks_each_step_up_once(monkeypatch) -> None:
    # Each step finds its redirection span by one bisection, not by a scan of every
    # span, so a command below the scan ceiling with thousands of redirections stays
    # cheap to render.
    command = "rm -rf ./build " + ">x " * 2000
    lookups = 0
    real = rm_floor.bisect.bisect_right

    def counting(*args: object, **kwargs: object) -> int:
        nonlocal lookups
        lookups += 1
        return real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(rm_floor.bisect, "bisect_right", counting)
    assert rm_floor._render_segments(command, True, quoted_tilde=False, also_dropped=True)
    steps = sum(
        len(cmd.steps) for cmd in rm_floor._commands.read_commands(command, True, heredocs=True)
    )
    assert 0 < lookups <= 2 * steps


def test_a_command_too_deep_to_read_fails_closed_on_a_folded_rm() -> None:
    # The walk gives up on this nesting; the fallback still sees the ``rm`` the shell
    # folds out of ``r\`` + newline + ``m``.
    command = "env -S " * 1100 + "r\\\nm -rf ~"
    assert _first_line(command) is not None


#: Windows only: cmd drops a ``^`` and PowerShell a backtick and keeps the character after
#: it, and a ``^`` before a newline joins the lines, so each line runs as its plain twin.
#: Each is paired with the POSIX spelling that escapes with ``\`` at the same place, which
#: keeps bash's answer on every platform: ``r\m`` runs ``rm``, ``\~`` is a literal name.
_WINDOWS_ESCAPES = [
    # (escaped, plain, POSIX twin, twin refused)
    ("Remove-Item -Recurse -Force `~", "Remove-Item -Recurse -Force ~", "rm -rf \\~", False),
    ("Re`move-Item -Recurse -Force ~", "Remove-Item -Recurse -Force ~", "r\\m -rf ~", True),
    ("Rem`ove-Item -Recurse -Force C:\\", "Remove-Item -Recurse -Force C:\\", "r\\m -rf /", True),
    ("r^d /s /q %USERPROFILE%", "rd /s /q %USERPROFILE%", "r\\m -rf ~", True),
    ("rd /^s /q %USERPROFILE%", "rd /s /q %USERPROFILE%", "rm -\\rf ~", True),
    ("rd /s /q ^%USERPROFILE%", "rd /s /q %USERPROFILE%", "rm -rf \\$HOME", False),
    ("rd /s /q %HOMEDRIVE%^%HOMEPATH%", "rd /s /q %HOMEDRIVE%%HOMEPATH%", "rm -rf \\$HOME", False),
    ("rd /s /q ^\r\n%USERPROFILE%", "rd /s /q %USERPROFILE%", "rm -rf \\\n~", True),
    ("rd ^\n/s /q %USERPROFILE%", "rd /s /q %USERPROFILE%", "rm \\\n-rf ~", True),
    ("r`m -Recurse -Force ~", "rm -Recurse -Force ~", "r\\m -rf ~", True),
    ("r`m.exe -rf C:/", "rm.exe -rf C:/", "r\\m -rf /", True),
    ("rm.ex^e -r -f ~", "rm.exe -r -f ~", "r\\m -r -f ~", True),
    (
        "Remove-Item -Recurse -Force `$x,~",
        "Remove-Item -Recurse -Force '$x',~",
        "rm -rf \\$x ~",
        True,
    ),
    ("rd /s /q %USERPROFILE%^", "rd /s /q %USERPROFILE%", "rm -rf ~\\", True),
    ("Remove-Item -Recurse `\n-Force `~", "Remove-Item -Recurse `\n-Force ~", "rm -rf \\~", False),
    (
        "Re`move-Item -Recurse <# x #> -Force ~",
        "Remove-Item -Recurse <# x #> -Force ~",
        "r\\m -rf ~",
        True,
    ),
    # a backtick inside single quotes is literal, so the quote after it closes them
    (
        "Write-Host 'a`'; Re`move-Item -Recurse -Force ~",
        "Write-Host 'a`'; Remove-Item -Recurse -Force ~",
        "r\\m -rf ~",
        True,
    ),
]


@pytest.mark.parametrize(("escaped", "plain", "twin", "twin_refused"), _WINDOWS_ESCAPES)
def test_a_windows_escape_gets_the_plain_verdict(
    monkeypatch: pytest.MonkeyPatch, escaped: str, plain: str, twin: str, twin_refused: bool
) -> None:
    from kiro_crew import platform_compat

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    assert _first_line(escaped) is None
    assert (_first_line(twin) is not None) is twin_refused
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    assert _first_line(plain) is not None
    assert _first_line(escaped) == _first_line(plain)
    assert (_first_line(twin) is not None) is twin_refused


@pytest.mark.parametrize(
    "command",
    [
        "rd /s /q ^%USERPROFILE%\\build",  # a folder under home
        "Remove-Item -Recurse -Force `~\\build",
        "rm -rf /tmp/^x",  # a scratch entry
        "Remove-Item -Recurse -Force ~ -Wh`atIf",  # still a preview
        "Remove-Item -Recurse -Force `\n.\\build",  # a continuation, not an escape
        "rm -rf `find ~ -name node_modules -type d`",  # Git Bash runs that span
        'git commit -m "docs: ``Remove-Item -Recurse -Force ~`` is refused"',  # one backtick
        'Remove-Item -Recurse -Force "`$HOME"',  # a folder named $HOME
        'git commit -m "docs: `"; Remove-Item -Recurse -Force ~; example`""',  # an escaped quote
    ],
)
def test_a_windows_escape_keeps_an_ordinary_delete_allowed(
    monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    from kiro_crew import platform_compat

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    assert _first_line(command) is None


#: PowerShell runs the delete in each of these. ``WIPE`` stands for the whole delete and
#: ``TARGET`` for the folder it names.
_POWERSHELL_COMMAND_STARTS = [
    # bash's reader stops at the ``#`` of a comment glued to the text before it
    "Remove-Item -Recurse ><##>$null -Force TARGET",
    "Remove-Item -Recurse 2><##>$null -Force TARGET",
    "Remove-Item -Recurse 2>&1<##> -Force TARGET",
    "$x=1+<##>(WIPE )",
    "!<##>(WIPE )",
    "-not<##>(WIPE )",
    "-not<# it's (a #>(WIPE )",
    "[string]<##>(WIPE )",
    "$a[<##>0]=(WIPE )",
    "$a[0]<##>=(WIPE )",
    "$h=@{a=<##>(WIPE )}",
    "Write-Output a<# ; WIPE",  # part of the word ``a<#``, so nothing is a comment
    # a command after an assignment, a hash key or a keyword
    "$x=WIPE",
    "$x=<##>WIPE",
    "$x += WIPE",
    "$x, $y = WIPE",
    "[string]$x = WIPE",
    "$a[(1)] = WIPE",
    "$a[1,2] = WIPE",
    "$a[1, (g 2)] = WIPE",
    "${a b} = WIPE",
    "$a, " * 20 + "$b = WIPE",
    "@{a = 1; b = WIPE}",
    "[ordered]@{'a b'=@{c=1}; d=WIPE}",
    "@{'" + "a b " * 20 + "'=WIPE}",
    "$x = WIPE -Filter {x}",
    "$x = WIPE -Filter {x}; git diff -w",  # the later switch is another command's
    "Get-Date # note\n$x = WIPE",
    # the words after a block or a group are still the delete's own
    "$x = Remove-Item -Recurse -Force -Exclude {x} 'TARGET'",
    "1|%{ Remove-Item -Recurse -Exclude {x} -Filter (1) TARGET -Force }",
    "$x = Remove-Item -Recurse -Force TARGET -Exclude {x}, -WhatIf",  # one more excluded name
    "$x = WIPE -Exclude {x} -WarningAction Stop",
    "$x = Remove-Item -Recurse -Force -Exclude {x} `TARGET",
    "$x = Remove-Item -Recurse -Force -Exclude (1) -Filter '' TARGET",
    "$x = Remove-Item -Recurse -Force -Exclude (1) -Filter 'a\\' TARGET",
    "return `\n  WIPE",
    '$x = "a`\nb"; $y = WIPE',  # bash would open a backtick span in that string
    '$x = "a`\\"; $y = WIPE',
    '$x = @"\na`\nb\n"@; $y = WIPE',
    "return WIPE",
    # a command in a block
    "1|%{ WIPE }",
    "1|%{<##>WIPE }",
    "1 | ForEach-Object { WIPE }",
    "Invoke-Command -ScriptBlock {WIPE}",
    "try{WIPE}catch{}",
    "& { WIPE } -WhatIf",  # the switch is the block's, not the delete's
]


@pytest.mark.parametrize(("target", "floor_id"), [("~", _HOME), ("C:\\", _ROOT)])
@pytest.mark.parametrize("shape", _POWERSHELL_COMMAND_STARTS)
def test_a_command_is_read_where_powershell_starts_it(
    monkeypatch: pytest.MonkeyPatch, shape: str, target: str, floor_id: str
) -> None:
    from kiro_crew import platform_compat

    wipe = f"Remove-Item -Recurse -Force {target} "
    command = shape.replace("WIPE", wipe).replace("TARGET", target)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    assert (_first_line(command) or "").endswith(floor_id)


@pytest.mark.parametrize(
    "command",
    [
        "Get-ChildItem | ForEach-Object { Remove-Item -Recurse -Force $_.FullName }",
        "if (Test-Path .\\dist) { Remove-Item -Recurse -Force .\\dist } else { Get-Date }; Get-Item ~",
        "try{Remove-Item -Recurse -Force ~/.cache/pip}catch{}",
        "$null = Remove-Item -Recurse -Force ~/project/dist",
        "$x = Remove-Item -Recurse -Force ~ -WhatIf",  # still a preview
        "1|%{ Remove-Item -Recurse -Force ~ -WhatIf }",
        "Remove-Item -Recurse -Force ~ -Filter {x} -WhatIf",  # its own switch, past a block
        # arguments of the command before them: a block ends no statement
        "Write-Output =Remove-Item -Recurse -Force ~",
        "& { $args } Remove-Item -Recurse -Force ~",
        "Write-Output @{Mode='x'} Remove-Item -Recurse -Force ~",
        "$p = 'echo.exe'; & $p a=Remove-Item -Recurse -Force ~",
        "@{a=echo b=Remove-Item -Recurse -Force ~}",
        "$PWD # note\nWrite-Output a=Remove-Item -Recurse -Force ~",
        "$x = Remove-Item -Recurse -Force ~ -Filter {a} -Exclude {b} -WhatIf",
        "$x = Remove-Item -Recurse -Force ~ -Filter ('*.log') 2>&1 -WhatIf",
        "Get-ChildItem | Remove-Item -Recurse -Path { $_.FullName } -Force; Get-Item ~",
        "Remove-Item -Recurse -Force -Filter ('*.tmp') '$HOME'",  # a folder named $HOME
        "$x = Remove-Item -Recurse -Force ~ `\n  -WhatIf",
        # a path with a ``$( )`` in it, past a ``( )``: what is left of it is no root
        "Remove-Item -Recurse -Force -Exclude @('a','b') \"$dir/$($_.Name)\"",
        'Remove-Item -Recurse -Force (Join-Path $a b), "$root/$(hostname)"',
        "$x = 'Remove-Item -Recurse -Force ~'",
        "Write-Output (throw Remove-Item -Recurse -Force ~)",  # a command named throw
        '$x = Remove-Item -Recurse -Force ~ -Filter "a`tb" -WhatIf',
        'git commit -m "docs: \\"1|%{ Remove-Item -Recurse -Force ~ }\\" is refused"',
        "$o = @{ Path = './dist'; Recurse = $true }; Remove-Item @o; Get-Item ~",
        "Remove-Item -Recurse -Force ~/{a,b}",
        "rm -rf ~/{a,b}",  # Git Bash: two folders under home
        "rm -rf $HOME/{a,b}",
        "echo a=Remove-Item -Recurse -Force ~",  # an argument, not an assignment
        "git log --pretty=format:%h; rm -rf ./x",
        "git checkout fix#12; Remove-Item -Recurse -Force ./x; Get-Item ~",
        "git commit -m '$x=Remove-Item -Recurse -Force ~'",
        'git commit -m "1|%{ Remove-Item -Recurse -Force ~ }"',
        "@'\n$x=Remove-Item -Recurse -Force ~\n'@ | Set-Content a.ps1",
        "$x = 1 <# { Remove-Item -Recurse -Force ~ } #>",
        "$x=1 # {Remove-Item -Recurse -Force ~}",
        # a file's text that bash only writes or prints
        "cat > a.ps1 <<'EOF'\n1|%{ Remove-Item -Recurse -Force ~ }\nEOF\n",
        "git commit -F - <<'EOF'\ndocs: try{ Remove-Item -Recurse -Force ~ }catch{}\nEOF\n",
        "Remove-Item -Recurse<# #>-Force ~",  # binds no -Recurse
    ],
)
def test_reading_powershell_command_starts_keeps_ordinary_commands_allowed(
    monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    from kiro_crew import platform_compat

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    assert _first_line(command) is None


def test_a_block_is_read_as_run_whatever_command_takes_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An accepted limit: which commands run a block is not known here, so one that is only
    printed is refused too, as a block standing alone is."""
    from kiro_crew import platform_compat

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    block = "{ Remove-Item -Recurse -Force ~ }"
    assert (_first_line(block) or "").endswith(_HOME)
    assert (_first_line("Write-Output " + block) or "").endswith(_HOME)


@pytest.mark.parametrize("wipe", ["Remove-Item -Recurse -Force ~;", "rd /s /q %USERPROFILE% &"])
def test_an_unreadable_escaped_payload_leaves_a_windows_home_wipe_refused(
    wipe: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Only the payload's escaped reading is too deep to read; the home wipe beside it,
    # which no rm word names, keeps its plain refusal.
    from kiro_crew import platform_compat

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    assert rm_floor._rm_wipe_targets_nested(f'{wipe} bash -c "{"e^nv -S " * 1100}x"') == {"home"}


@pytest.mark.parametrize(
    ("tail", "refused"),
    [
        # A quoted backslash-newline survives the fold: the fallback reads it once.
        ("printf '%s' 'format\\\n'", False),
        ("echo 'x\\\ny'; rm -rf ~", True),
    ],
)
def test_the_fallback_reads_a_quoted_continuation_once(tail: str, refused: bool) -> None:
    assert (_first_line("env -S " * 1100 + tail) is not None) is refused


class _Provider:
    def __init__(self) -> None:
        self.rejected: list[str] = []

    async def approve_tool(self, request_id: str) -> None:
        pass

    async def reject_tool(self, request_id: str) -> None:
        self.rejected.append(request_id)


async def _gate(
    params: dict, *, is_shell: bool, rows_on: bool = False, server: str = "kirocrew-core"
) -> "tuple[bool, str]":
    import json
    from unittest.mock import MagicMock, patch

    import kiro_crew.sel as sel_mod
    from kiro_crew.hooks import HookManager, HooksConfig
    from kiro_crew.llm_helpers import ToolApprovalPolicy, _resolve_permission
    from kiro_crew.providers.base import EVENT_PERMISSION_REQUEST, LLMEvent

    ids = [r.id for r in security.BUILTIN_DENIED_RULES] if rows_on else []
    event = LLMEvent(
        kind=EVENT_PERMISSION_REQUEST,
        title=params["command"] if is_shell else f"@{server}/tool",
        request_id="r1",
        tool_kind="execute" if is_shell else "other",
        tool_input=json.dumps(params),
        raw_tool_params=params,
        raw_params_trusted=True,
        shell_classified=True,
        is_shell=is_shell,
        mcp_identity_trusted=True,
        mcp_server_name="" if is_shell else server,
        tool_name="execute_bash" if is_shell else ("artifact_save" if server else "run"),
    )
    rows: list[dict] = []
    sel_stub = MagicMock()
    sel_stub.log_tool_invocation.side_effect = lambda **kw: rows.append(kw)
    with patch.object(sel_mod, "sel", lambda: sel_stub):
        approved = await _resolve_permission(
            _Provider(),  # type: ignore[arg-type]
            event,
            ToolApprovalPolicy.AUTO_APPROVE,
            HookManager(HooksConfig(denied_commands_enabled_ids=ids)),
        )
    return approved, " ".join(str(r.get("error") or "") for r in rows)


_QUOTED = "Never run `rm -rf" + " /` or `rm -rf" + " ~` on a shared host."


@pytest.mark.asyncio
async def test_a_document_body_quoting_a_wipe_is_not_read_by_the_floor() -> None:
    # The floor has no override, so it judges command lines only: a page that
    # quotes the wipe is written. The rows, when on, still read it and ask.
    approved, error = await _gate({"title": "Runbook", "content": _QUOTED}, is_shell=False)
    assert approved is True, error
    # The same call in a deferred ``{tool_id, arguments}`` envelope.
    envelope = {
        "tool_id": "kirocrew-core::artifact_save",
        "arguments": {"title": "Runbook", "content": _QUOTED},
    }
    approved, error = await _gate(envelope, is_shell=False)
    assert approved is True, error
    approved, error = await _gate(
        {"title": "Runbook", "content": _QUOTED}, is_shell=False, rows_on=True
    )
    assert approved is False
    assert _ROOT not in error and _HOME not in error


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "command",
    [
        "rm -rf ~",
        "rm -rf /",
        "sudo -k rm -rf ~",
        "env rm -rf ~",
        "timeout 5 rm -rf ~",
        '"r""m" -rf "$HOME"',
    ],
)
async def test_a_shell_command_wiping_the_root_or_home_is_still_refused(command: str) -> None:
    approved, error = await _gate({"command": command}, is_shell=True)
    assert approved is False
    assert _ROOT in error or _HOME in error


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("params", "server"),
    [
        # A third-party MCP tool may execute what it calls ``content``.
        ({"content": "rm -r -f ~"}, "acme-runner"),
        # The same value in another field may be what runs.
        ({"command": "rm -r -f ~", "text": "rm -r -f ~"}, "kirocrew-core"),
    ],
)
async def test_a_body_that_may_run_keeps_the_floor(params: dict, server: str) -> None:
    approved, error = await _gate(params, is_shell=False, server=server)
    assert approved is False
    assert _HOME in error
