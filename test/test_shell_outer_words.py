"""The second reading of a shell line: each word the shell fills in stays in its command."""

from __future__ import annotations

import pytest

from kiro_crew.security.shell_outer_words import SPAN, outer_readings


@pytest.mark.parametrize(
    ("line", "readings"),
    [
        ("git status", []),
        ("git -C $(pwd) status", ["git -C _ status"]),
        ("git -C `pwd` status", ["git -C _ status"]),
        ("diff <(sort a) <(sort b)", ["diff _ _"]),
        ("tee >(wc -l) a", ["tee _ a"]),
        ("head -c $((2 * 5)) a", ["head -c _ a"]),
        ("ls a/$(pwd)/b ${X:-$(pwd)}", ["ls a/_/b ${X:-_}"]),
        # A span inside another one: the outer line, then the line inside it.
        ("ls $(dirname $(pwd)) a", ["ls _ a", "dirname _"]),
        ("ls `dirname \\`pwd\\` x` a", ["ls _ a", "dirname _ x"]),
        # The reader keeps a double-quoted span in its command: only its inside is read.
        ('ls "$(pwd)" a', []),
        ('ls "$(dirname $(pwd) x)" a', ["dirname _ x"]),
        ('ls "`dirname $(pwd) x`" $(pwd) a', ['ls "`dirname $(pwd) x`" _ a', "dirname _ x"]),
        # No span: single quotes, a backslash, a comment.
        ("echo '$(pwd)' \\$(", []),
        ("ls # it's $(pwd)", []),
        ("ls # it's\nls $(pwd) a", ["ls # it's\nls _ a"]),
        # A quote or a paren in a here-document opens and closes nothing.
        ("cat <<'E'\nit's\nE\nls $(pwd) a", ["cat <<'E'\nit's\nE\nls _ a"]),
        ("ls \"$(cat <<'E'\nit's :)\nE\n)\" $(pwd) a", ["ls \"$(cat <<'E'\nit's :)\nE\n)\" _ a"]),
        ("cat <<E\n$(ls $(pwd) a)\nE", ["ls _ a"]),
    ],
)
def test_each_span_is_one_word(line, readings):
    assert outer_readings(line) == [r.replace("_", SPAN) for r in readings]


@pytest.mark.parametrize("line", ["ls $(pwd", "ls `pwd a", 'ls "$(pwd" a', "ls $(dirname `pwd)"])
def test_a_span_that_nothing_closes_is_not_read(line):
    assert outer_readings(line) is None


def test_spans_that_nest_too_deep_are_not_read():
    assert outer_readings("ls " + "$(ls " * 8 + ")" * 8) is not None
    assert outer_readings("ls " + "$(ls " * 9 + ")" * 9) is None
