"""A search title reads a pattern option written as one word like the two-word spelling.

``grep -rn -eTODO src`` is ``grep -rn -e TODO src`` and ``rg -n --regexp=TODO src`` is
``rg -n --regexp TODO src``. ``parse_grep_like`` (``grep``, ``git grep``) and the ``rg``
branch of ``summarize_segment`` write a word that starts with the option apart before
they read the words, so the pattern is named as the pattern and the folder as the
folder. A word that only holds the option's letter further in (``-rneTODO``,
``-fqueries.txt``) is left as it is. The TypeScript half is pinned by the shared
fixture and by the same cases in ``website/src/utils/toolCallTitle.test.ts``.
"""

from __future__ import annotations

import pytest

from kiro_crew.tool_call_title import derive_tool_call_title


def _title(command: str) -> str:
    return derive_tool_call_title(kind="execute", raw_input={"command": command}).title


@pytest.mark.parametrize(
    ("attached", "apart"),
    [
        ("grep -rn -eTODO src", "grep -rn -e TODO src"),
        ("grep -rn --regexp=TODO src", "grep -rn --regexp TODO src"),
        ("grep -rn -eTODO -eFIXME src", "grep -rn -e TODO -e FIXME src"),
        ("egrep -rn -eTODO src", "egrep -rn -e TODO src"),
        ("git grep -n -eTODO -- src", "git grep -n -e TODO -- src"),
        ("rg -n -eTODO src", "rg -n -e TODO src"),
        ("rg -n --regexp=TODO src", "rg -n --regexp TODO src"),
        ("rg -nA 2 -eTODO src", "rg -n -A 2 -e TODO src"),
    ],
)
def test_a_pattern_option_in_one_word_reads_like_the_two_word_spelling(attached, apart):
    assert _title(attached) == _title(apart) == "Search 'TODO' in src"


@pytest.mark.parametrize(
    ("command", "title"),
    [
        # The value of an option passes through whole, even when it looks like one.
        ("grep -r -e -eTODO src", "Search '-eTODO' in src"),
        ("grep -r --regexp -eTODO src", "Search '-eTODO' in src"),
        ("grep -rn -- -eTODO src", "Search '-eTODO' in src"),
        # The first letter that takes a value owns the rest of the word.
        ("grep -rnA1 -e TODO src", "Search 'TODO' in src"),
        ("grep -rnm1e TODO src", "Search 'TODO' in src"),
        ("grep -rnm1eTODO src", "Search 'src'"),
        ("rg -rneTODO src", "Search 'src'"),
        # A word that does not start with the option is not read for one: what the
        # letters before an ``e`` are is the tool's to say, not this reader's.
        ("rg -fqueries.txt -e TODO src", "Search 'TODO' in src"),
        ("rg -n -fqueries.txt src", "Search 'src'"),
        ("grep -rneTODO src", "Search 'src'"),
        ("rg -ineTODO src", "Search 'src'"),
        # An option with nothing after it is the two-word spelling, and a longer
        # option that only starts with the same letters is another option.
        ("grep -rne TODO src", "Search 'TODO' in src"),
        ("grep --regexp TODO src", "Search 'TODO' in src"),
        ("grep -rn --regexp= TODO src", "Search 'TODO' in src"),
        # An operand that holds an ``e`` is not an option.
        ("grep -rn TODO service", "Search 'TODO' in service"),
        ("rg -n TODO service", "Search 'TODO' in service"),
        ("grep -rn --exclude-dir=build TODO src", "Search 'TODO' in src"),
        ("grep -rn '--include=*.py' TODO src", "Search 'TODO' in src"),
        ("rg --files-with-matches TODO src", "Search 'TODO' in src"),
        ("rg -n '--glob=*.py' TODO src", "Search 'TODO' in src"),
    ],
)
def test_a_word_that_is_not_a_one_word_pattern_option_is_read_as_before(command, title):
    assert _title(command) == title


@pytest.mark.parametrize(
    ("command", "title"),
    [
        ("grep -rn -e-v src", "Search '-v' in src"),
        ("grep -rn --regexp=--files src", "Search '--files' in src"),
        ("rg -n -e-v src", "Search '-v' in src"),
        ("rg -n -e--files src", "Search '--files' in src"),
        ("rg -n --regexp=--files src", "Search '--files' in src"),
    ],
)
def test_an_attached_pattern_that_looks_like_an_option_is_still_the_pattern(command, title):
    # ``rg --files`` lists files; a pattern spelled ``--files`` is not that option.
    assert _title(command) == title


@pytest.mark.parametrize(
    "command", ["ls -eTODO src", "du -eTODO src", "tree -eTODO src", "ls -leTODO src"]
)
def test_a_listing_reader_without_the_pattern_option_is_left_alone(command):
    # ``ls``, ``du`` and ``tree`` have no ``-e`` option in their tables: the word is a flag.
    assert _title(command) == "List files in src"


@pytest.mark.parametrize("command", ["grep -rn -eTODO", "rg -n -eTODO", "git grep -n -eTODO"])
def test_a_search_with_only_the_pattern_names_the_pattern_alone(command):
    assert _title(command) == "Search 'TODO'"
