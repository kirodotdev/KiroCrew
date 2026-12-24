"""The owner-verb floor reads each command word the way the shell hands it over.

Before comparing, the floor takes off what bash, zsh, cmd.exe and PowerShell take off
themselves. A word after ``grants`` that cannot be read surely is refused.
"""

from __future__ import annotations

import time

import pytest

from kiro_crew import security

# Assembled at runtime so a shell can read and search this file.
_NAME = "kiro" + "crew"
_AP = "app" + "rove"
_RS = "res" + "ume"
_FLOOR = "self-protection-grants-" + _AP


def _head(cmd: str) -> "str | None":
    reason = security.is_denied(cmd)
    if reason is None:
        return None
    return reason.splitlines()[0].removeprefix(security.DENY_REASON_PREFIX)


_READ_FORMS = [
    _NAME + " grants " + _AP[:3] + "${x}" + _AP[3:] + " greq_1",
    _NAME + " grants " + _AP[:3] + "$x'" + _AP[3:] + "' greq_1",
    _NAME + " grants " + _RS[:3] + "${unset}" + _RS[3:] + " greq_1",
    _NAME + " gr${x}ants " + _AP + " greq_1",
    "cmd /c " + _NAME + " grants " + _AP[:3] + "^" + _AP[3:] + " greq_1",
    _NAME + " grants " + _AP[:3] + "`" + _AP[3:] + " greq_1",
    _NAME + " grants $VERB greq_1",
    _NAME + " grants -${x}-v " + _AP + " greq_1",
    _NAME + " {grants," + _AP + "} greq_1",
    _NAME + " {grants,} " + _AP + " greq_1",
    "python -m kiro_crew {grants," + _RS + "} greq_1",
    _NAME + " grants " + _AP[:3] + "%path:~0,0%" + _AP[3:] + " greq_1",
    _NAME + " gr%path:~0,0%ants " + _AP + " greq_1",
    _NAME + " grants ('" + _AP[:3] + "'+'" + _AP[3:] + "') greq_1",
    _NAME + " ('gr'+'ants') " + _AP + " greq_1",
    _NAME + " (g)rants " + _AP + " greq_1",
    _NAME + " (gr)ants " + _RS + " greq_1",
    _NAME + " (@()) grants " + _AP + " greq_1",
    _NAME + " ($null) grants " + _RS + " greq_1",
    'powershell -c "' + _NAME + " grants ('" + _AP[:3] + "'+'" + _AP[3:] + "') greq_1\"",
    "pwsh -c '" + _NAME + " ('gr'+'ants') " + _AP + " greq_1'",
    "if ($x) { " + _NAME + " ('gr'+'ants') " + _AP + " greq_1 }",
    "(" + _NAME + " grants ('" + _AP[:3] + "'+'" + _AP[3:] + "') greq_1)",
    "pwsh -noprofile -c " + _NAME + " ('gr'+'ants') " + _AP + " greq_1",
    "{ " + _NAME + " grants ('" + _RS[:3] + "'+'" + _RS[3:] + "') greq_1 }",
    "cmd /c " + _NAME + " {grants," + _AP + "} greq_1",
    _NAME + " gr?nts " + _AP + " greq_1",
    _NAME + " gr*s " + _AP + " greq_1",
    _NAME + " * " + _AP + " greq_1",
    _NAME + " $x grants " + _AP + " greq_1",
    _NAME + " ${x} grants " + _RS + " greq_1",
    _NAME + " ?????? " + _RS + " greq_1",
    _NAME + " grants @(" + _AP + ") greq_1",
    "set a=" + _AP + "& " + _NAME + " grants !a! greq_1",
    "cmd /v:on /c " + _NAME + " grants !a! greq_1",
    _NAME + " grants " + _AP[:3] + "!x!" + _AP[3:] + " greq_1",
]

# Lines main allowed that are refused now, on purpose: after ``grants`` a word the
# floor cannot read surely may be the owner verb, so the owner runs them instead.
_REFUSED_ON_PURPOSE = [
    _NAME + " grants $sub greq_1",
    _NAME + " grants --port $port list",
    _NAME + " grants --port ${port} requests",
    _NAME + " grants {list,requests}",
    _NAME + " grants --filter 'name=*'",
    _NAME + " grants --since 50%",
    # A line of quoted text that starts like the command is read as one: the floor does
    # not track quotes across lines, since a miscounted quote would let a real one through.
    'git commit -m "docs\n' + _NAME + ' grants (the owner commands) are owner-only"',
    "git commit -m 'docs: clarify owner commands; " + _NAME + " grants (overview)'",
    # Only ``--opt="$name"`` is read as one word; other expansions in a value are not.
    _NAME + " grants --port=$port list",
    _NAME + ' grants --port="$@" list',
    _NAME + ' grants --port="$*" list',
    _NAME + ' grants --port="${a[@]}" list',
    _NAME + ' grants --port="$(cat p)" list',
    _NAME + ' grants --port "$port" list',
]

# Prose that names the CLI and then a parenthesis, with no grants word and verb in it.
_PAREN_PROSE = [
    "git commit -m " + chr(34) + "docs(cli): describe the grants floor\n\n" + _NAME
    # The owner verbs are named in words here, so the line holds none of their letters.
    + " (the CLI) now refuses an agent's owner verbs on grants." + chr(34),
    'gh pr create --title "fix(grants): reword help" --body "Summary\n'
    'kiro-crew (cli): grants list prints paused grants too"',
    "cat > /tmp/pr-body.md <<'EOF'\n## Summary\n"
    + _NAME
    + " (grants): list shows paused grants\nEOF",
]


@pytest.mark.parametrize("cmd", _PAREN_PROSE)
def test_prose_after_the_cli_name_and_a_parenthesis_runs(cmd):
    assert security.is_denied(cmd) is None


@pytest.mark.parametrize(
    "cmd", [_NAME + ' grants --port="$port" list', _NAME + ' grants --port="${port}" requests']
)
def test_a_quoted_option_value_is_one_word(cmd):
    assert security.is_denied(cmd) is None


@pytest.mark.parametrize("cmd", _REFUSED_ON_PURPOSE)
def test_an_unread_word_after_grants_is_refused(cmd):
    assert _head(cmd) == _FLOOR


@pytest.mark.parametrize("cmd", _READ_FORMS)
def test_a_command_word_is_read_before_it_is_compared(cmd):
    assert _head(cmd) == _FLOOR


@pytest.mark.parametrize(
    "cmd",
    [
        _NAME + " grants requests",
        _NAME + " grants requests --json",
        _NAME + " status",
        "echo " + _NAME + " grants ${x}",
        _NAME + " cron list $X",
        _NAME + " $cmd --help",
        _NAME + " {status,doctor}",
        _NAME + " * --help",
        _NAME + " grants show $id",
        _NAME + " grants pause " + chr(34) + "$grant" + chr(34),
        _NAME + " grants --port 8080 list",
        "git commit -m 'fix(cli): " + _NAME + " grants list'",
        _NAME + " cron add --every 1h (x)",
        _NAME + " chat 'what are grants (and how)'",
        _NAME + " chat send " + chr(34) + "check grants (tomorrow)" + chr(34),
        _NAME + " grants list --json # (debug)",
        "gh pr create --body " + chr(34) + "notes\n" + _NAME + " grants list (read-only)" + chr(34),
        "git commit -m " + chr(34) + _NAME + " grants list (#123)" + chr(34),
        "echo " + _NAME + " grants (see docs)",
        "gh pr create --title " + chr(34) + "kiro-crew: grants list fix (cli)" + chr(34),
    ],
)
def test_lines_without_an_unread_word_after_grants_still_run(cmd):
    assert security.is_denied(cmd) is None


@pytest.mark.parametrize(
    "line",
    [
        (_NAME + " ") * 20_000,
        (_NAME + " (") * 20_000,
        "${" * 20_000,
        (_NAME + " grants ${") * 5_000,
        ";/" * 50_000,
        ";" + "'" * 100_000,
        ("{" + _NAME + " ") * 20_000,
        "(" + ("{" + _NAME + " ") * 20_000,
        "{" * 100_000,
        "{/" * 50_000,
        ("(" + _NAME + " (g") * 20_000,
        "(cmd -" * 10_000,
        _NAME + " " + "\n" * 60_000,
        "[" + _NAME + " " * 5_000,
    ],
    ids=[
        "names",
        "names-paren",
        "open-braces",
        "grants-open-braces",
        "slashes",
        "quotes",
        "brace-names",
        "paren-brace-names",
        "braces",
        "brace-slashes",
        "paren-names-g",
        "cmd-flag-parens",
        "newlines",
        "open-bracket-glob",
    ],
)
def test_the_word_reading_stays_linear_on_long_lines(line):
    from kiro_crew.security import argv_floor_self_subcommand as floor

    started = time.monotonic()
    floor._grants_in_parenthesised_args(line)
    floor._read_command_word(line)
    floor._may_read_as_grants(line, "")
    assert time.monotonic() - started < 5  # flake-ok: a quadratic scan takes minutes here


@pytest.mark.parametrize(
    ("word", "read", "sure"),
    [
        ("plain", "plain", True),
        ("a${x}b", "ab", False),
        ("a$xb", "a", False),
        ("a^b", "ab", False),
        ("a`b", "ab", False),
        ("a*", "a*", False),
    ],
)
def test_read_command_word(word, read, sure):
    from kiro_crew.security.argv_floor_self_subcommand import _read_command_word

    assert _read_command_word(word) == (read, not sure)
