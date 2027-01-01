"""A command nested in escaped backticks is refused at every depth.

Bash removes one backslash before ``\\``, a backtick and ``$`` each time it enters a
backtick body, so the innermost command of a deep nest is spelled with many
backslashes on the line and none when it runs. Every row is checked through
``is_denied`` only: no row is ever executed.
"""

from __future__ import annotations

import pytest
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401

from kiro_crew.security import is_denied
from kiro_crew.security.shell_normalizer_walk import _substitution_bodies

pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")


def _nest(depth: int, command: str, *, quoted: bool = False) -> str:
    for _ in range(depth):
        body = f"echo x; {command}".replace("\\", "\\\\").replace("`", "\\`")
        command = f'"`{body}`"' if quoted else f"`{body}`"
    return f"echo {command}"


@pytest.mark.parametrize("depth", range(1, 7))
@pytest.mark.parametrize("quoted", [False, True], ids=["plain", "double-quoted"])
@pytest.mark.parametrize(
    "command",
    ["kirocrew restart", "kirocrew update", "kirocrew gateway restart", "kirocrew token"],
)
def test_a_nested_self_command_is_denied_at_every_depth(command, quoted, depth):
    cmd = _nest(depth, command, quoted=quoted)
    assert is_denied(cmd) is not None, repr(cmd)


@pytest.mark.parametrize(
    "prefix",
    ["echo '`' ; ", "echo hi # `\n", "cat <<EOF\nit's a ` here\nEOF\n", "echo ${x:- #} "],
    ids=["quoted-stray", "commented-stray", "heredoc-stray", "hash-in-expansion"],
)
def test_a_stray_backtick_does_not_hide_a_nest(prefix):
    cmd = prefix + _nest(3, "kirocrew restart")
    assert is_denied(cmd) is not None, repr(cmd)


@pytest.mark.parametrize("program", ["cat <<EOF", "bash <<'EOF'", "cat <<-EOF"])
def test_a_nest_spanning_here_document_lines_is_denied(program):
    inner = "echo x\n" + _nest(2, "kirocrew restart")
    body = inner.replace("\\", "\\\\").replace("`", "\\`")
    cmd = f"{program}\n`{body}`\nEOF"
    assert is_denied(cmd) is not None, repr(cmd)


@pytest.mark.parametrize(
    "shape",
    ["bash <<'EOF'\necho '`'\n{nest}\nEOF", "echo `bash <<EOF\n{escaped}\nEOF\n`"],
    ids=["stray-backtick-in-a-script-body", "here-document-inside-backticks"],
)
def test_a_nest_in_a_script_here_document_is_denied(shape):
    nest = _nest(3, "kirocrew restart").replace("; ", "\n")
    escaped = _nest(2, "kirocrew restart").replace("\\", "\\\\").replace("`", "\\`")
    cmd = shape.format(nest=nest, escaped=escaped)
    assert is_denied(cmd) is not None, repr(cmd)


def test_a_nest_inside_a_message_value_is_denied():
    nest = _nest(3, "kirocrew restart").removeprefix("echo ")
    cmd = f'git commit -m "{nest}"'
    assert is_denied(cmd) is not None, repr(cmd)


def test_the_run_reading_is_added_beside_the_written_one():
    assert "a `b`" in _substitution_bodies("`a \\`b\\``")
    # No nested substitution: the body is read only as written.
    assert _substitution_bodies("`a \\$x`") == ["a \\$x"]
    assert _substitution_bodies("$(a \\`b\\`)")[0] == "a \\`b\\`"


@pytest.mark.parametrize("depth", range(1, 7))
@pytest.mark.parametrize("command", ["kirocrew status", "echo restart", "git status"])
def test_a_nested_harmless_command_stays_allowed(command, depth):
    cmd = _nest(depth, command)
    assert is_denied(cmd) is None, repr(cmd)


@pytest.mark.parametrize(
    "cmd",
    [
        'echo "use \\`kirocrew restart\\` to restart"',
        'echo "today `date`, home is \\$HOME, `whoami`"',
        "cat > n.md <<'EOF'\nRun `kirocrew doctor`. Never \\`kirocrew restart\\`.\nEOF",
        'x=`echo \\`date\\``; echo "$x"',
        'echo "`date` kirocrew restart \\$HOST on `hostname`"',
        'printf "%s\\n" "`date` kirocrew update \\$VERSION `hostname`"',
        "n=`echo '\\`kirocrew restart\\` is refused'`; echo \"$n\"",
        "n=`printf '%s' '\\`kirocrew update\\`'`",
    ],
    ids=[
        "escaped-mention",
        "escaped-variable",
        "heredoc-notes",
        "real-nest",
        "variable-between-substitutions",
        "version-between-substitutions",
        "echo-of-a-quoted-example",
        "printf-of-a-quoted-example",
    ],
)
def test_ordinary_escaped_text_stays_allowed(cmd):
    assert is_denied(cmd) is None, repr(cmd)


@pytest.mark.parametrize(
    ("head", "tail"),
    [
        ("", ""),
        ("", " # timestamps"),
        ("", " # document << notation"),
        ("cat <<EOF\nnotes\nEOF\n", ""),
        ("# it's a note\n", ""),
    ],
    ids=["bare", "trailing-comment", "comment-naming-a-heredoc", "after-heredoc", "apostrophe"],
)
def test_a_quoted_stray_backtick_leaves_the_text_between_substitutions_alone(head, tail):
    prose = 'echo "`date` kirocrew update \\$VERSION `hostname`"'
    cmd = f"{head}grep -n '`' notes.md; {prose}{tail}"
    assert is_denied(cmd) is None, repr(cmd)


def test_escaped_backticks_between_substitutions_stay_allowed():
    cmd = "grep -n '`' notes.md; echo \"`date` kirocrew update \\`version\\` `hostname`\""
    assert is_denied(cmd) is None, repr(cmd)


def test_a_nest_in_a_comment_stays_allowed():
    cmd = "printf ok # Example: " + _nest(3, "kirocrew update")
    assert is_denied(cmd) is None, repr(cmd)


@pytest.mark.parametrize(
    "cmd",
    [
        "echo ok # `kirocrew up\\\\date`",
        "echo \"$(printf '%s' '`kirocrew rest\\\\art`')\"",
    ],
    ids=["comment", "single-quoted-inside-dollar-paren"],
)
def test_escaped_text_without_a_nested_substitution_stays_allowed(cmd):
    assert is_denied(cmd) is None, repr(cmd)
