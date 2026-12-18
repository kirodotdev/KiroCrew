"""The read-only classifier matches a glob token in time linear in the token.

``fnmatch`` scans the rest of a pattern for a ``]`` at every ``[`` that never closes,
so a token made of a long run of ``[`` held the auto-approve decision for seconds.
``readonly_bash._glob_reaches`` answers such a pattern without ``fnmatch`` when the
word holds no ``[``. Cost is asserted on interpreter instruction counts, never a
clock (testing-conventions, class 5).
"""

from __future__ import annotations

import fnmatch
from itertools import product

import pytest
from denied_commands_security_helpers import _interpreter_work, _linear_work

from kiro_crew.security.readonly_bash import _glob_reaches, is_read_only_bash


@pytest.mark.parametrize(
    ("verb", "sizes"),
    [
        # ``fnmatch`` caches each compiled pattern for the process, so the cases use
        # sizes no other case shares: a cached run would hide the quadratic compile.
        pytest.param("git diff ", (700, 1400, 2100), id="git-diff"),
        pytest.param("git log ", (800, 1600, 2400), id="git-log"),
    ],
)
def test_a_run_of_unclosed_brackets_keeps_the_classifier_linear(verb, sizes):
    # The first call's one-off work is spent before anything is measured.
    is_read_only_bash(verb + "[" * (sizes[0] // 2))
    work = [_interpreter_work(lambda n=n: is_read_only_bash(verb + "[" * n)) for n in sizes]
    assert _linear_work(work), f"classifier work {work} at sizes {sizes}"
    assert is_read_only_bash(verb + "[" * 20_000)


def _reaches_by_fnmatch(head: str, word: str) -> bool:
    """What ``_glob_reaches`` answers, by ``fnmatch`` alone: the word or a long
    option's abbreviation, case-folded."""
    cuts = range(3, len(word)) if word.startswith("--") and len(word) > 3 else ()
    names = [word, *(word[:cut] for cut in cuts)]
    return any(fnmatch.fnmatchcase(name.lower(), head.lower()) for name in names)


def test_the_glob_check_answers_as_fnmatch():
    # Every pattern of up to five characters over ``-O[]!*`` (an upper-case letter,
    # since the check folds case), against long and short words; the word holding a
    # ``[`` takes the ``fnmatch`` path for an unclosed ``[``.
    for length in range(1, 6):
        for chars in product("-O[]!*", repeat=length):
            head = "".join(chars)
            for word in ("--out", "-o", "--", "--o[t"):
                assert _glob_reaches(head, word) is _reaches_by_fnmatch(head, word), (head, word)
