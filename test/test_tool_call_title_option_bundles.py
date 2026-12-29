"""A list or search title reads a bundle of short options as the options written apart.

``du -hd 1 src`` is ``du -h -d 1 src``: the bundle's last letter takes the next word
as its value. ``first_non_flag_operand`` (``ls``, ``eza``, ``exa``, ``tree``, ``du``),
``parse_grep_like`` (``grep``, ``git grep``) and the ``rg`` branch of
``summarize_segment`` split such a bundle before they read the words, so the value is
never named as the folder or the pattern. The TypeScript half is pinned by the shared
fixture and by the same cases in ``website/src/utils/toolCallTitle.test.ts``.
"""

from __future__ import annotations

import pytest

from kiro_crew.tool_call_title import derive_tool_call_title


def _title(command: str) -> str:
    return derive_tool_call_title(kind="execute", raw_input={"command": command}).title


@pytest.mark.parametrize(
    ("bundled", "apart", "title"),
    [
        ("du -hd 1 src", "du -h -d 1 src", "List files in src"),
        ("du -sB M src", "du -s -B M src", "List files in src"),
        ("tree -aL 2 src", "tree -a -L 2 src", "List files in src"),
        ("tree -aI node_modules src", "tree -a -I node_modules src", "List files in src"),
        ("ls -lI '*.pyc' src", "ls -l -I '*.pyc' src", "List files in src"),
        ("ls -lw 80 src", "ls -l -w 80 src", "List files in src"),
        ("eza -lI '*.pyc' src", "eza -l -I '*.pyc' src", "List files in src"),
        ("grep -rnA 3 TODO src", "grep -rn -A 3 TODO src", "Search 'TODO' in src"),
        ("grep -rnm 5 TODO src", "grep -rn -m 5 TODO src", "Search 'TODO' in src"),
        ("grep -rniC 2 TODO src", "grep -rni -C 2 TODO src", "Search 'TODO' in src"),
        ("git grep -nA 3 TODO -- src", "git grep -n -A 3 TODO -- src", "Search 'TODO' in src"),
        ("rg -nC 3 TODO src", "rg -n -C 3 TODO src", "Search 'TODO' in src"),
        ("rg -inA 2 TODO src", "rg -in -A 2 TODO src", "Search 'TODO' in src"),
        ("rg -it py TODO src", "rg -i -t py TODO src", "Search 'TODO' in src"),
        ("rg -ig '*.py' TODO src", "rg -i -g '*.py' TODO src", "Search 'TODO' in src"),
        # ``-r`` is rg's replace option, not grep's recursion: it takes ``TODO``.
        ("rg -nr TODO src", "rg -n -r TODO src", "Search 'src'"),
    ],
)
def test_a_bundle_that_ends_in_a_value_option_reads_like_the_options_apart(bundled, apart, title):
    assert (_title(bundled), _title(apart)) == (title, title)


@pytest.mark.parametrize(
    "command",
    ["grep -rne TODO src", "git grep -ne TODO -- src", "rg -ne TODO src", "rg -ine TODO src"],
)
def test_a_bundle_that_ends_in_the_pattern_option_names_the_pattern(command):
    assert _title(command) == "Search 'TODO' in src"


@pytest.mark.parametrize(
    "command",
    # ``-tmd`` is ``-t md`` and ``-trust`` is ``-t rust``: the first letter that takes a
    # value owns the rest of the word, so the last letter is not an option at all.
    ["rg -tmd TODO src", "rg -trust TODO src", "grep -dread TODO src", "grep -rnA3 TODO src"],
)
def test_a_letter_with_its_value_attached_takes_no_next_word(command):
    assert _title(command) == "Search 'TODO' in src"


@pytest.mark.parametrize(
    ("command", "title"),
    [
        # A long option that ends in a value letter is not a bundle.
        ("rg --count TODO src", "Search 'TODO' in src"),
        ("rg --no-config TODO src", "Search 'TODO' in src"),
        # Neither is an operand that ends in one.
        ("du -sh build", "List files in build"),
        ("ls -la view", "List files in view"),
        ("grep -rn TODO build", "Search 'TODO' in build"),
        ("rg -n TODO build", "Search 'TODO' in build"),
        # Only ASCII letters and digits are option letters.
        ("du -éd 1 src", "List files in 1"),
        # A bundle whose letters take no value is unchanged.
        ("ls -la src", "List files in src"),
        ("grep -rnE TODO src", "Search 'TODO' in src"),
    ],
)
def test_a_word_that_is_not_such_a_bundle_is_read_as_before(command, title):
    assert _title(command) == title


@pytest.mark.parametrize(
    ("command", "title"),
    [
        ("grep -rn -- -rnA src", "Search '-rnA' in src"),
        ("ls -- -lI src", "List files in -lI"),
    ],
)
def test_a_word_after_a_double_dash_is_an_operand(command, title):
    assert _title(command) == title


@pytest.mark.parametrize(
    ("command", "title"),
    [
        ("grep -r -e '-rnA' src", "Search '-rnA' in src"),
        ("grep -r --regexp '-rnA' src", "Search '-rnA' in src"),
        ("grep -rne '-rnA' src", "Search '-rnA' in src"),
        ("rg -e '-nC' src", "Search '-nC' in src"),
        ("ls -I '-lw' src", "List files in src"),
    ],
)
def test_the_value_of_an_option_is_read_whole_even_when_it_looks_like_a_bundle(command, title):
    assert _title(command) == title


@pytest.mark.parametrize("command", ["grep -rnA 3", "git grep -nA 3", "rg -nC 3"])
def test_a_search_left_with_only_the_bundle_and_its_value_keeps_the_raw_command(command):
    # With the value read as the option's there is no pattern left to name.
    derived = derive_tool_call_title(kind="execute", raw_input={"command": command})
    assert (derived.title, derived.kind, derived.derived) == (command, "execute", False)
