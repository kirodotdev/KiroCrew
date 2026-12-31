"""A search title names the pattern and the path, never the value of an option.

``ag``, ``ack`` and ``pt`` each have options that take the next word as their value
(``ag --depth 2``, ``ack --type python``, ``pt -A 3``). ``summarize_segment`` skips those
values, alone or at the end of a bundle of short options (``ag -im 5``), so the pattern is
read as the pattern and the word after it as the path. Each tool has its own table: a
letter that takes a value in one tool is a bare flag in another (``pt -o``, ``ack -t``).
``ag`` and ``ack`` take the next word of ``-A``, ``-B`` and ``-C`` only when it is a
number, so those options are not in a table of options that always take the next word.
``-g`` and ``ag --filename-pattern`` search file names for their value, so the word after
``--filename-pattern`` or after a bundle that ends in ``g`` (``ag -ig readme``) is still
read as what is searched for.
The TypeScript half is pinned by the shared fixture in ``test/fixtures/tool_call_titles.json``.
"""

from __future__ import annotations

import pytest

from kiro_crew.tool_call_title import derive_tool_call_title


def _title(command: str) -> str:
    return derive_tool_call_title(kind="execute", raw_input={"command": command}).title


@pytest.mark.parametrize(
    "command",
    [
        "ag --ackmate-dir-filter '!vendor' TODO src",
        "ag --color-line-number '1;33' TODO src",
        "ag --color-match '30;43' TODO src",
        "ag --color-path '1;32' TODO src",
        "ag --depth 2 TODO src",
        "ag --ignore '*.min.js' TODO src",
        "ag -m 5 TODO src",
        "ag --max-count 5 TODO src",
        "ag -p .gitignore TODO src",
        "ag -W 80 TODO src",
        "ag --width 80 TODO src",
        "ag --workers 4 TODO src",
        "ack --type-add 'web=.html,.css' TODO src",
        "ack --type-set 'web=.html,.css' TODO src",
        "ack --type-del web TODO src",
        "ack --and FIXME TODO src",
        "ack --or FIXME TODO src",
        "ack --not FIXME TODO src",
        "ack --color-match '30;43' TODO src",
        "ack --color-filename '1;32' TODO src",
        "ack --color-colno '1;33' TODO src",
        "ack --color-lineno '1;33' TODO src",
        "ack --ignore-directory is:build TODO src",
        "ack --noignore-directory is:build TODO src",
        "ack --noignore-dir is:build TODO src",
        "ack -m 5 TODO src",
        "ack --max-count 5 TODO src",
        "ack --output '$1' TODO src",
        "ack --range-start 10 TODO src",
        "ack --range-end 20 TODO src",
        "ack -t python TODO src",
        "ack --type python TODO src",
        "ack -T python TODO src",
        "ack --ackrc my.ackrc TODO src",
        "pt --color-line-number '1;33' TODO src",
        "pt --color-path '1;32' TODO src",
        "pt --color-match '30;43' TODO src",
        "pt -A 3 TODO src",
        "pt --after 3 TODO src",
        "pt -B 3 TODO src",
        "pt --before 3 TODO src",
        "pt -C 3 TODO src",
        "pt --context 3 TODO src",
        "pt -o utf-8 TODO src",
        "pt --output-encode utf-8 TODO src",
        "pt --ignore '*.min.js' TODO src",
        "pt --vcs-ignore .gitignore TODO src",
        "pt --file-search-regexp '[.]py$' TODO src",
        "pt --depth 2 TODO src",
        "ag -im 5 TODO src",
        "ack -it python TODO src",
        "pt -iA 3 TODO src",
        "ag -iG '[.]py$' TODO src",
        "ag --depth 2 -i TODO src",
        "ag -m 5 -- TODO src",
    ],
)
def test_an_option_value_is_not_the_pattern_searched_for(command):
    assert _title(command) == "Search 'TODO' in src"


def test_a_file_list_option_value_is_not_the_pattern():
    assert _title("ack --files-from list.txt TODO") == "Search 'TODO'"


@pytest.mark.parametrize(
    ("command", "title"),
    [
        ("ag TODO src", "Search 'TODO' in src"),
        ("ag -G '\\.py$' TODO src", "Search 'TODO' in src"),
        ("ag --ignore-dir node_modules TODO src", "Search 'TODO' in src"),
        ("ag -C TODO src", "Search 'TODO' in src"),
        ("ag --context TODO src", "Search 'TODO' in src"),
        ("ack -C TODO src", "Search 'TODO' in src"),
        ("ack --match TODO src", "Search 'TODO' in src"),
        ("pt TODO src", "Search 'TODO' in src"),
        ("pt -e 'TO.O' src", "Search 'TO.O' in src"),
    ],
)
def test_a_command_with_no_such_value_reads_as_before(command, title):
    assert _title(command) == title


@pytest.mark.parametrize(
    ("command", "title"),
    [
        ("ag --filename-pattern '[.]py$' src", "Search '[.]py$' in src"),
        ("ag -ig readme src", "Search 'readme' in src"),
        ("ag -lg readme", "Search 'readme'"),
        ("ack -ig readme src", "Search 'readme' in src"),
        ("pt -ig readme src", "Search 'readme' in src"),
    ],
)
def test_a_file_name_search_still_names_what_it_searches_for(command, title):
    assert _title(command) == title


@pytest.mark.parametrize(
    "command",
    ["ag -o TODO src", "ack -o TODO src", "ag -t TODO src"],
)
def test_a_row_of_one_tool_is_not_a_row_of_another(command):
    assert _title(command) == "Search 'TODO' in src"
