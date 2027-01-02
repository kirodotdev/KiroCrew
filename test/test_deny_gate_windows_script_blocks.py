"""On Windows a script block whose braces touch its words is judged like the spaced block.

PowerShell runs ``&{x}`` as it runs ``& { x }``. On Windows the gate judges the command with
such braces spaced, and refuses when that reading refuses, so braces in quotes, comments and
here-strings get the verdict of their spaced spelling; elsewhere, for a brace the view leaves as
written and for a command only a POSIX ``sh`` runs, the command is judged as written.
"""

from __future__ import annotations

import logging

import pytest
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401

import kiro_crew.sel as sel_mod
from kiro_crew import security
from kiro_crew.log_redaction import install_log_redaction, uninstall_log_redaction
from kiro_crew.security import deny_gate, deny_gate_windows, diagnostics, redact_and_truncate
from kiro_crew.security.deny_waiver import deny_reason_key

# Built by concatenation so this file never carries a denied command line itself.
_REFUSED = ["git " + "push origin main", "kirocrew " + "stop", "kirocrew " + "token"]
# (glued form, its spaced spelling); CMD stands for the command.
_FORMS = [
    ("&{CMD}", "& { CMD }"),
    ("&{CMD }", "& { CMD }"),
    ("if ($true) {CMD}", "if ($true) { CMD }"),
    ("try {CMD} catch {}", "try { CMD } catch {}"),
    ("1 | %{CMD}", "1 | % { CMD }"),
    ("Invoke-Command -ScriptBlock {CMD}", "Invoke-Command -ScriptBlock { CMD }"),
    ('Write-Output "$(&{CMD})"', 'Write-Output "$(& { CMD })"'),
    ("# it's\n&{CMD}", "# it's\n& { CMD }"),
    ("<# it's #> &{CMD}", "<# it's #> & { CMD }"),
    ("$s = @'\nit's\n'@\n&{CMD}", "$s = @'\nit's\n'@\n& { CMD }"),
    ("echo a@'b'; &{CMD}", "echo a@'b'; & { CMD }"),
    ("$a=<# it's #> &{CMD}", "$a=<# it's #> & { CMD }"),
    ("$s = @'\f\nit's\n'@\n&{CMD}", "$s = @'\f\nit's\n'@\n& { CMD }"),
    ("echo a`\n# it's\n&{CMD}", "echo a`\n# it's\n& { CMD }"),
    ("echo a ` #it's\n&{CMD}", "echo a ` #it's\n& { CMD }"),
    ("$s = @'\rit's\n'@\n&{CMD}", "$s = @'\rit's\n'@\n& { CMD }"),
    ("echo “it's”; &{CMD}", "echo “it's”; & { CMD }"),
    ("Write-Output “$(&{CMD})”", "Write-Output “$(& { CMD })”"),
    ("Write-Output “it's $(&{CMD})”", "Write-Output “it's $(& { CMD })”"),
    ("$s = @‘\nit's\n’@\n&{CMD}", "$s = @‘\nit's\n’@\n& { CMD }"),
    ('Write-Output @"\n$(&{CMD})\n"@', 'Write-Output @"\n$(& { CMD })\n"@'),
    ("Write-Output @“\n$(&{CMD})\n”@", "Write-Output @“\n$(& { CMD })\n”@"),
    ('$s = @"\nit\'s "\n”@\n&{CMD}', '$s = @"\nit\'s "\n”@\n& { CMD }'),
    ('$s = @"\rx\r"@\r&{CMD}', '$s = @"\rx\r"@\r& { CMD }'),
    ("Write-Output @(1,# it's\n2); &{CMD}", "Write-Output @(1,# it's\n2); & { CMD }"),
    ("$a=#it's\n&{CMD}", "$a=#it's\n& { CMD }"),
    ("$a=1+#'\n&{CMD}", "$a=1+#'\n& { CMD }"),
    ('Write-Output @"\nx`\n"@; &{CMD}', 'Write-Output @"\nx`\n"@; & { CMD }'),
    ("'${'; &{CMD}", "'${'; & { CMD }"),
    ("echo a,#'\n&{CMD}", "echo a,#'\n& { CMD }"),
    ("echo a,#'\n.{CMD}", "echo a,#'\n. { CMD }"),
    ("echo x&{CMD}", "echo x& { CMD }"),
    ("Invoke-Command -ArgumentList $${CMD}", "Invoke-Command -ArgumentList $$ { CMD }"),
]
# Braces the view leaves as written, or that PowerShell never reads as a block: judged as written.
_AS_WRITTEN = [
    "echo `{CMD}",
    "find . -name CMD -exec ls {} +",
    "echo ${env:CMD}",
]
# (glued text, its spaced spelling) with the braces in quotes, a comment or a here-string.
_QUOTED_FORMS = [
    ("echo '&{CMD}'", "echo '& { CMD }'"),
    ('Write-Output "&{CMD}"', 'Write-Output "& { CMD }"'),
    ("echo x #{CMD}", "echo x # { CMD }"),
    ("$s = @'\n&{CMD}\n'@", "$s = @'\n& { CMD }\n'@"),
    ("$a=<# &{CMD} #>1", "$a=<# & { CMD } #>1"),
    ("Write-Output “&{CMD}”", "Write-Output “& { CMD }”"),
    ("echo ‘&{CMD}’", "echo ‘& { CMD }’"),
    ("echo ‘&{CMD}'", "echo ‘& { CMD }'"),
    ("echo ‘it’’s &{CMD}’", "echo ‘it’’s & { CMD }’"),
    ("$s = @“\n&{CMD}\n”@", "$s = @“\n& { CMD }\n”@"),
    ('$s = @"\n&{CMD}\n"@', '$s = @"\n& { CMD }\n"@'),
]
# Ordinary commands whose braces are no script block, built as _REFUSED is.
_ORDINARY = [
    "docker ps --format '{{.Names}}'",
    "curl.exe -w '%{http_code}' https://example.invalid",
    "git stash show 'stash@{0}'",
    "'{0}' -f $x",
    "Get-ChildItem | ForEach-Object {$_.Name}",
    "rm" + " -rf ${HOME}/build/x",
    "git log --format='%H {%s}'",
    "$h = @{a=1; b=2}",
    "jq '.items[] | {name: .name}' f.json",
    "awk '{print $1}' f.txt",
    "git rev-parse HEAD@{1}",
    "echo ${env:PATH}",
    "if ($x) {git " + "push origin feat}",
    "git log --format=%H#{x}",
    "curl.exe https://example.invalid/#{a}",
    "rm" + " -rf {dist,build}/*",
    "rm" + " -rf $HOME/{build,dist}",
    "rm" + " -rf ${HOME}/{build,dist}",
    "bash -c '" + "rm" + " -rf $HOME/{build,dist}'",
    "rm" + " -rf ${OUT:-build}/*",
    "Remove-Item -Recurse -Force $HOME\\{a}",
    "rm" + " -rf $HOME/*{.log,.tmp}",
    "rm" + " -rf ~/*{.tmp,.bak}",
    "rm" + " -rf $HOME{/a,/b}",
]
_CASES = (
    [(True, glued, spaced) for glued, spaced in _FORMS]
    + [(False, glued, None) for glued, _ in _FORMS]
    + [(True, text, None) for text in _AS_WRITTEN]
)


def _head(verdict: "str | None") -> str:
    return (verdict or "").split("\n", 1)[0]


@pytest.fixture
def audit_rows(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, object, object]]:
    """Each row the deny gate writes: ``event_type``, ``operation``, ``read_as``, ``command``."""
    rows: list[tuple[str, str, object, object]] = []

    class _RecordingLog:
        def log(self, event: sel_mod.SecurityEvent, **_kwargs: object) -> None:
            meta = event.metadata
            rows.append(
                (event.event_type, event.operation, meta.get("read_as"), meta.get("command"))
            )

    monkeypatch.setattr(deny_gate, "sel", lambda: _RecordingLog())
    return rows


@pytest.mark.parametrize("command", [*_REFUSED, "dir"])
@pytest.mark.parametrize("windows, text, spaced", _CASES)
def test_a_script_block_with_touching_braces_is_judged_like_the_spaced_block(
    windows: bool, text: str, spaced: "str | None", command: str, _floor_monkeypatch
) -> None:
    _floor_monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", windows)
    verdict = security.is_denied(text.replace("CMD", command))
    if spaced is None:
        assert verdict == security.is_denied.__wrapped__.__wrapped__.__wrapped__(
            text.replace("CMD", command)
        )
    else:
        as_spaced = security.is_denied.__wrapped__.__wrapped__.__wrapped__(
            spaced.replace("CMD", command)
        )
        assert _head(verdict) == _head(as_spaced)
        assert (verdict is None) == (command == "dir")


@pytest.mark.parametrize("command", [*_REFUSED, "dir"])
@pytest.mark.parametrize("glued, spaced", _QUOTED_FORMS)
def test_braces_in_quotes_or_comments_get_the_verdict_of_their_spaced_spelling(
    glued: str, spaced: str, command: str, _floor_monkeypatch
) -> None:
    _floor_monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", True)
    verdict = security.is_denied(glued.replace("CMD", command))
    as_spaced = security.is_denied.__wrapped__.__wrapped__.__wrapped__(
        spaced.replace("CMD", command)
    )
    assert _head(verdict) == _head(as_spaced)


@pytest.mark.parametrize("text", _ORDINARY)
def test_an_ordinary_brace_command_keeps_its_verdict_on_windows(
    text: str, _floor_monkeypatch
) -> None:
    _floor_monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", True)
    assert security.is_denied(text) == security.is_denied.__wrapped__.__wrapped__.__wrapped__(text)


@pytest.mark.parametrize(
    "text, view",
    [
        ("&{x <#${#>y}", "& { x <#${#>y }"),
        ("$${x}", "$$ { x }"),
        ("${env:PATH}", "${env:PATH}"),
        ("rm" + " -rf ${HOME}/b", "rm" + " -rf ${HOME}/b"),
        ("${a b}", "${a b }"),
        ("&{}", "&{}"),
        ("`{x}", "`{x }"),
        ("try {x}catch {}", "try { x }catch {}"),
        ("rm" + " -rf $HOME/{a,b}", "rm" + " -rf $HOME/{ a,b }"),
        ("{a,b}/*", "{ a,b }/*"),
        ("rm" + " -rf $HOME/*{a,b}", "rm" + " -rf $HOME/*{ a,b }"),
        ("$HOME{/a}", "$HOME{ /a }"),
    ],
)
def test_the_view_spaces_each_brace_it_does_not_keep_as_written(text: str, view: str) -> None:
    assert deny_gate_windows.script_block_view(text) == view


def test_a_script_block_refusal_is_audited_once_under_the_command_as_submitted(
    audit_rows: list[tuple[str, str, object, object]], _floor_monkeypatch
) -> None:
    _floor_monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", True)
    glued = "&{" + _REFUSED[0] + "}"
    reason = security.would_deny(glued)
    assert reason is not None and audit_rows == []
    assert security.is_denied(glued) == reason
    view = deny_gate_windows.script_block_view(glued)
    assert view == "& { " + _REFUSED[0] + " }"
    assert [row[:3] for row in audit_rows] == [("deny_event", glued, "script_block_view")]
    audit_rows.clear()
    assert security.is_denied(glued, waived=frozenset({deny_reason_key(reason)})) is None
    assert [row[:2] for row in audit_rows] == [("deny_exception", glued)]


@pytest.mark.parametrize("waive", [False, True], ids=["refused", "waived"])
def test_the_audit_rows_of_a_reading_carry_no_text_from_it(
    waive: bool, monkeypatch: pytest.MonkeyPatch, _floor_monkeypatch
) -> None:
    _floor_monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", True)
    owner_rule = [r"curl\s"]
    command = "curl " + '"https://alice:s3cr{etPw9}x@example.com/a"'
    reason = security.would_deny(command, denied_regexes=owner_rule)
    assert reason is not None
    waived = frozenset({deny_reason_key(reason)}) if waive else frozenset()
    rows: list[dict[str, str]] = []

    class _RecordingLog:
        def log(self, event: sel_mod.SecurityEvent, **_kwargs: object) -> None:
            rows.append(dict(event.metadata))

    monkeypatch.setattr(deny_gate, "sel", lambda: _RecordingLog())
    verdict = security.is_denied(command, denied_regexes=owner_rule, waived=waived)
    assert (verdict is None) == waive
    assert rows and all(row.get("read_as") == "script_block_view" for row in rows)
    assert not any("etpw9" in str(value).lower() for row in rows for value in row.values())


def test_the_warnings_of_a_failed_audit_carry_no_text_from_the_reading(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, _floor_monkeypatch
) -> None:
    _floor_monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", True)
    # Each judgement of the reading, the muted first one too, reaches the grep's exception audit.
    command = "grep 'rm" + " -rf' /x; curl " + '"https://alice:s3cr{etPw9}x@example.com/a"'
    # The redactor finds the password as submitted; once it has run, log records use it too.
    assert "etpw9" not in redact_and_truncate(command, 500).lower()

    class _FailingLog:
        def __init__(self) -> None:
            raise OSError("no security event log")

    monkeypatch.setattr(deny_gate, "sel", lambda: _FailingLog())
    install_log_redaction([])
    try:
        with caplog.at_level(logging.WARNING, logger=security.logger.name):
            assert security.is_denied(command, denied_regexes=["rm" + " -rf /.*"]) is not None
    finally:
        uninstall_log_redaction()
    messages = [record.getMessage() for record in caplog.records]
    assert any("SEL audit failed for deny_exception" in message for message in messages)
    assert not any("etpw9" in message.lower() for message in messages)


def test_a_waiver_both_readings_meet_is_audited_once(
    audit_rows: list[tuple[str, str, object, object]], _floor_monkeypatch
) -> None:
    _floor_monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", True)
    both = "&{" + _REFUSED[0] + "}; " + _REFUSED[0]
    reason = security.would_deny(both)
    assert reason is not None
    assert security.is_denied(both, waived=frozenset({deny_reason_key(reason)})) is None
    assert [row[:2] for row in audit_rows] == [("deny_exception", both)]


def test_a_push_both_readings_allow_is_audited_once_under_the_command_as_submitted(
    audit_rows: list[tuple[str, str, object, object]], _floor_monkeypatch
) -> None:
    _floor_monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", True)
    owner_rule = [r"rm\s+-rf"]
    command = "git " + "push origin feat; if ($true) {rm" + " -rf build}"
    reason = security.would_deny(command, denied_regexes=owner_rule)
    assert reason is not None
    waived = frozenset({deny_reason_key(reason)})
    assert security.is_denied(command, denied_regexes=owner_rule, waived=waived) is None
    assert [row[3] for row in audit_rows if row[0] == "push_allowed"] == [command]


@pytest.mark.parametrize(
    "glued", ["&{" + "git " + "push origin feat" + "}", "# &{" + "git " + "push origin feat" + "}"]
)
def test_the_reading_writes_no_push_allowed_row_of_its_own(
    glued: str, audit_rows: list[tuple[str, str, object, object]], _floor_monkeypatch
) -> None:
    _floor_monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", True)
    assert security.is_denied(glued) is None
    pushes = [row for row in audit_rows if row[0] == "push_allowed"]
    audit_rows.clear()
    assert security.is_denied.__wrapped__.__wrapped__.__wrapped__(glued) is None
    assert pushes == [row for row in audit_rows if row[0] == "push_allowed"]


@pytest.mark.parametrize(
    "glued",
    [
        "&{" + _REFUSED[1] + "}",
        "&{python -c \"import kiro_crew; print('" + chr(0xD800) + "')\"}",
    ],
    ids=["floor", "uncheckable-character"],
)
def test_a_refusal_through_the_reading_has_a_diagnostic_over_the_command_as_submitted(
    glued: str, _floor_monkeypatch
) -> None:
    _floor_monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", True)
    assert deny_gate_windows.script_block_view(glued) != glued
    verdict = security.is_denied(glued)
    assert verdict is not None
    last = verdict.splitlines()[-1]
    assert last.startswith(diagnostics.REFUSAL_DIAGNOSTIC_PREFIX)
    assert f" span=0..{len(glued)} shape=len={len(glued)}," in last


def test_a_command_only_a_posix_shell_runs_is_judged_as_written(_floor_monkeypatch) -> None:
    _floor_monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", True)
    glued = "&{" + _REFUSED[1] + "}"
    as_written = security.is_denied.__wrapped__.__wrapped__.__wrapped__(
        glued, posix_shell=True, posix_shell_only=True
    )
    assert security.is_denied(glued) is not None
    assert security.is_denied(glued, posix_shell=True, posix_shell_only=True) == as_written
    assert security.is_denied(glued, posix_shell=True) is not None
