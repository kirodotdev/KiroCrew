"""A quoted separator is data, and the lexical literal fold reads every literal form.

The shell-token view loses quoting, so a quoted ``;`` looked like a command separator
and cut a word's own argv (an assignment-first ``-c`` program, a quoted assignment
value, a quoted ``-X`` value). The lexical fold, used when a program does not parse,
joined only plain unprefixed literals.
"""

from __future__ import annotations

import base64
from collections.abc import Callable

import pytest

from kiro_crew import security
from kiro_crew.security import argv_floor, argv_rules
from kiro_crew.security.argv_floor_ssh import _mask_quoted_separators
from kiro_crew.security.inline_payload import _fold_literals_lexically

_IMPORT = "import kiro_crew.cli"
_B64 = base64.b64encode(_IMPORT.encode()).decode()


def _mint(command: str) -> bool:
    return argv_floor._is_credential_mint(command.lower(), raw_text=command)


def _kill(command: str) -> bool:
    return argv_floor._is_self_kill(command.lower(), raw_text=command)


def _restart(command: str) -> bool:
    return argv_floor._is_self_restart(command.lower())


@pytest.mark.parametrize(
    "command",
    [
        f'python3 -c "x=1; {_IMPORT}"',
        "python3 -c \"x=1; import runpy; runpy.run_module('kiro_crew.cli')\"",
        f'x=1; python3 - <<< "x=1; {_IMPORT}"',
        f"bash -c 'python3 -c \"x=1; {_IMPORT}\"'",
        "X='1;echo' python3 -m kiro_crew token",
        "python3 -X ';' -m kiro_crew token",
        "python3 -X $'\\x3b' -m kiro_crew token",
        "X=1\\;echo python3 -m kiro_crew token",
        'X="1\\;echo" python3 -m kiro_crew token',
        "X=1\\; python3 -m kiro_crew token",
    ],
)
def test_mint_is_refused_when_a_separator_is_quoted_data(command: str) -> None:
    assert _mint(command)


@pytest.mark.parametrize("private", ["\x00", "\x01", "\x02", "\x03", "\x04", "\x05", "\x06"])
def test_a_mask_character_in_the_command_cannot_switch_the_mask_off(private: str) -> None:
    assert _mint(f"X='1;echo' python3 -m kiro_crew token {private}")
    assert _mint(f'python3 -c "x=1; {_IMPORT}" {private}')
    assert not _mint(f"echo {private} 'a;b' | cat")


def test_an_escaped_separator_is_data_beside_a_word_on_either_side() -> None:
    assert ";" not in _mask_quoted_separators("echo foo\\; bar")
    assert ";" not in _mask_quoted_separators("echo foo \\;bar")


def test_kill_and_restart_are_refused_after_a_quoted_assignment_value() -> None:
    assert _kill("X='1;echo' pkill -f kirocrew")
    assert _restart("X='1;echo' kirocrew restart")


@pytest.mark.parametrize("separator", [";", "&&", "|", "&", "\n"])
def test_eval_reads_a_quoted_separator_word_as_a_separator(separator: str) -> None:
    # eval joins its words and re-reads them, so the quoted word is a separator again.
    chmod_row = argv_rules.ARGV_RULE_BY_ID["local-destructive-chmod-777"]
    command = f"eval echo '{separator}' " + "ch" + "mod 777 /tmp/x"
    assert argv_rules.argv_rule_hit(command, {chmod_row}) == "local-destructive-chmod-777"
    assert _restart(f"eval echo '{separator}' kirocrew restart")
    # An array run as a command passes the same words to eval.
    array = f"a=(eval echo '{separator}' " + "ch" + 'mod 777 /tmp/x); "${a[@]}"'
    assert argv_rules.argv_rule_hit(array, {chmod_row}) == "local-destructive-chmod-777"
    assert _restart(f"a=(eval echo '{separator}' kirocrew restart); " + '"${a[@]}"')


def test_eval_of_the_positional_words_still_reads_a_quoted_separator_word() -> None:
    chmod_row = argv_rules.ARGV_RULE_BY_ID["local-destructive-chmod-777"]
    command = "bash -c 'eval \"$@\"' -- echo ';' " + "ch" + "mod 777 ./artifact"
    assert argv_rules.argv_rule_hit(command, {chmod_row}) == "local-destructive-chmod-777"


@pytest.mark.parametrize(
    ("predicate", "command"),
    [
        (_restart, "echo ';'&& kirocrew restart"),
        (argv_floor._is_self_stop, "echo '&'& kirocrew stop"),
        (_mint, 'echo ";"& python3 -m kiro_crew token'),
        (_restart, "echo \\;&& kirocrew restart"),
    ],
)
def test_a_quoted_separator_glued_to_an_operator_still_ends_the_command(
    predicate: Callable[[str], bool], command: str
) -> None:
    assert predicate(command)


@pytest.mark.parametrize(
    "command",
    [
        "X='1;echo' kirocrew restart",  # only the masked reading refuses it
        "# note's here\nX='1;echo' kirocrew restart",
        "echo \"$(# note's here\nX='1;echo' kirocrew restart)\"",
        "echo \"`# note's here\nX='1;echo' kirocrew restart`\"",
        "cat <<EOF\nit's\nEOF\nX='1;echo' kirocrew restart",
        "cat <<'EOF'\nit's\nEOF\nX='1;echo' kirocrew restart",
        "cat <<EOF\nit's\neof\nEOF\nX='1;echo' kirocrew restart",
        "bash <<EOF\nX='1;echo' kirocrew restart\nEOF",
        "echo ';'&& kirocrew restart",  # only the plain reading refuses it
        "X='1;echo' python3 -m kiro_crew token",
        'echo ";"& python3 -m kiro_crew token',
    ],
)
def test_the_gate_refuses_what_either_reading_refuses(command: str) -> None:
    assert security.is_denied(command) is not None


@pytest.mark.parametrize(
    ("predicate", "command"),
    [
        (_restart, "echo \"$(X='1;echo' kirocrew restart)\""),
        (_mint, "echo \"$(X='1;echo' python3 -m kiro_crew token)\""),
    ],
)
def test_a_double_quoted_substitution_body_is_masked_as_its_own_command_line(
    predicate: Callable[[str], bool], command: str
) -> None:
    assert predicate(command)
    assert security.is_denied(command) is not None


@pytest.mark.parametrize("prefix", ["#'\nx ", '#"\nx ', "echo #'\n"])
def test_a_quote_in_a_comment_does_not_hide_a_later_separator(prefix: str) -> None:
    assert _restart(f"{prefix}echo hi ; kirocrew restart")
    assert argv_floor._is_self_stop(f"{prefix}echo hi ; kirocrew stop")
    assert argv_floor._is_self_cron_remove(f"{prefix}echo hi ; kirocrew cron remove abc")
    assert _kill(f"{prefix}echo hi ; pkill -f kirocrew")
    assert _mint(f"{prefix}echo hi ; python3 -m kiro_crew token")


def test_a_trailing_backslash_piece_does_not_stop_the_fold() -> None:
    assert "kiro_crew.cli" in _fold_literals_lexically("'kiro_' 'crew.cli' '\\\\'")


def test_split_bytes_literals_beside_a_syntax_error_are_folded() -> None:
    head, tail = _B64[:12], _B64[12:]
    split = f"python3 -c \"import base64; exec(base64.b64decode(b'{head}' b'{tail}')); x=\""
    assert _mint(split)


@pytest.mark.parametrize(
    ("source", "folded"),
    [
        ("b'ab' b'cd'", "'abcd'"),
        ("'ab' 'cd'", "'abcd'"),
        ("r'a' u'b' + 'c'", "'abc'"),
        ("'a\\x62' 'c'", "'abc'"),
        ("'''ab''' 'c'", "'abc'"),
        ("f'ab' 'c'", "f'ab' 'c'"),
        ("rf'ab' 'c'", "rf'ab' 'c'"),
        ("'fi' 'nd'", "'find'"),
        ("'a\\\\' ''", "'a\\\\'"),
        ("'\\\\' '\\\\\\\\'", "'\\\\\\\\'"),
        ("'\\\\' '\\\\'", "'\\\\'"),
        ("b'fi' b'nd'", "'find'"),
        ("'a' x 'b'", "'a' x 'b'"),
    ],
)
def test_lexical_fold_reads_each_literal_form(source: str, folded: str) -> None:
    assert _fold_literals_lexically(source) == folded


def test_lexical_fold_starts_a_new_run_before_the_second_quote_character() -> None:
    assert _fold_literals_lexically("'it\\'s' '\"'") == "\"it's\" '\"'"
    folded = _fold_literals_lexically("('kiro_' 'crew.cli' '\"' \"'\")[:-2]")
    assert folded == "('kiro_crew.cli\"' \"'\")[:-2]"


_QUOTE_PIECES_MINT = (
    "echo \"import sys; sys.argv = ['k', 'token']; "
    "__import__(('kiro_' 'crew.cli' '\\\"' \\\"'\\\")[:-2]).main()\" | python3 -"
)


def test_quote_character_pieces_do_not_keep_a_name_run_as_written() -> None:
    assert _mint(_QUOTE_PIECES_MINT)
    assert security.is_denied(_QUOTE_PIECES_MINT)


# A prefixed piece on each side folds the run into one literal that names no module
# (``'xkiro_crew.clix'``); the plain-only fold keeps ``'kiro_crew.cli'`` whole.
_PREFIXED_PIECE_MINTS = [
    "echo \"import sys; sys.argv = ['k', 'token']; "
    "__import__((u'x' 'kiro_' 'crew.cli' u'x')[1:-1]).cli.main()\" | python3 -",
    "echo \"import sys; sys.argv = ['k', 'token']; "
    "m = ('kiro_' 'crew.cli' u'x')[:-1]; __import__(m).cli.main()\" | python3 -",
]


@pytest.mark.parametrize("command", _PREFIXED_PIECE_MINTS, ids=["sliced-run", "bound-name"])
def test_a_prefixed_piece_does_not_fold_the_name_out_of_the_plain_view(command: str) -> None:
    assert _mint(command)
    assert security.is_denied(command)


# An operator checks whether CLI output mentions a token: the word is grep's argv. The
# line is masked with each double-quoted substitution body masked on its own, so the
# quote after ``$(...)`` pairs with the one before it, grep's own quoted ``|`` or ``;``
# never hides the real pipe, and a pipe inside a quoted backtick body stays a pipe.
_STATUS_GREP_COMMANDS = [
    "# Check the gateway's status\nkirocrew doctor | grep token",
    "# don't touch\nkirocrew status | grep -i token",
    "echo hi # it's fine\nkirocrew doctor | grep token",
    "# check the gateway's state\nkirocrew status\nkirocrew logs | grep -i token",
    "cat <<EOF\nit's here\nEOF\nkirocrew status | grep -i token",
    "cat <<'EOF'\nit's here\nEOF\nkirocrew status | grep -i token",
    'echo "$(# gateway\'s status\nkirocrew doctor | grep token)"',
    'echo "`# gateway\'s status\nkirocrew doctor | grep token`"',
    "printf '%s\\n' \"$(kirocrew status)\" | grep -i token",
    "kirocrew status | grep -i token",
    "printf '%s\\n' \"$(kirocrew doctor)\" | grep token",
    'echo "$(kirocrew doctor)" | grep token',
    'echo "$(kirocrew doctor)" | grep -E "token|secret"',
    'printf \'%s\\n\' "$(kirocrew doctor)" | grep -E "token|secret"',
    'echo "$(kirocrew status)" | grep -E "token|secret"',
    'echo "$(kirocrew --help)" | grep -E "token|secret"',
    'echo "$(kirocrew doctor)" | grep "token;"',
    'echo "$(kirocrew doctor)" | grep "token"',
    'echo "$(kirocrew status)" && echo "token"',
    'echo "`kirocrew status | grep -i token`"',
    'echo "`kirocrew status && echo token`"',
]


@pytest.mark.parametrize("command", _STATUS_GREP_COMMANDS)
def test_grepping_cli_output_for_the_word_token_stays_allowed(command: str) -> None:
    assert not _mint(command)
    assert security.is_denied(command) is None


@pytest.mark.parametrize(
    "command",
    [
        "echo $'A'\ncat <<EOF\nit's here\nEOF\nkirocrew doctor | grep token",
        "((1))\ncat <<EOF\nit's here\nEOF\nkirocrew doctor | grep token",
        "echo 'unfinished\nkirocrew doctor | grep token",
    ],
    ids=["decoded-heredoc", "arithmetic-heredoc", "unterminated-quote"],
)
def test_unrecoverable_mask_structure_keeps_the_plain_verdict(command: str) -> None:
    assert security.is_denied(command) is None


@pytest.mark.parametrize(
    "command",
    [
        "X='1;echo' echo hi",
        "FOO='a;kirocrew' ls",
        'python3 -c "x=1; print(x)"',
        "python3 -c \"print(b'ab' b'cd'); x=\"",
        "python3 -X ';' -c 'print(1)'",
        "find . -name a -exec echo {} \\;",
        "echo 'a;b' | cat",
        "eval echo \"'restart;'\" kirocrew doctor",
        "kirocrew doctor",
        "#'\nx echo hi ; kirocrew doctor",
        "echo \"print((u'x' 'kiro_' 'crew' u'x')[1:-1])\" | python3 -",
    ],
)
def test_legitimate_commands_stay_allowed(command: str) -> None:
    assert not _mint(command)
    assert not _kill(command)
    assert not _restart(command)
