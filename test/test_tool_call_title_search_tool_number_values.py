"""A search title does not name a context length as the pattern.

``ag`` and ``ack`` take the next word of ``-A``, ``-B`` and ``-C`` (and ``ack -p``) as that
option's value only when the word is a number: ``ag -C 3 TODO src`` shows three lines of
context and searches ``TODO``, while ``ag -C TODO src`` takes nothing and searches ``TODO``
too. ``summarize_segment`` drops such a number, alone or at the end of a bundle of short
options (``ack -iC 3``), so the pattern is read as the pattern and the word after it as the
path. A letter that owns the rest of its word (``ag -GA 3``) is not a bundle that ends in
``A``, the word after an option that always takes a value is that value even when it reads
``-C`` (``ag -G -C 3`` searches ``3``), and the words after ``--`` are operands.
The long spellings of ``ag`` (``--after``, ``--before``, ``--context``) take a value only
when it is attached (``--context=3``), so ``ag --context 3 TODO src`` searches ``3``.
``pt`` takes the next word of ``-A``, ``-B`` and ``-C`` always, through its own value table.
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
        "ag -A 3 TODO src",
        "ag -B 3 TODO src",
        "ag -C 3 TODO src",
        "ack -A 3 TODO src",
        "ack --after-context 3 TODO src",
        "ack -B 3 TODO src",
        "ack --before-context 3 TODO src",
        "ack -C 3 TODO src",
        "ack --context 3 TODO src",
        "ack -p 2 TODO src",
        "ack --proximate 2 TODO src",
        "ag -iA 3 TODO src",
        "ack -iC 3 TODO src",
        "ag -A 3 -B 2 TODO src",
        "ag -m 5 -C 3 TODO src",
        "ag -G '[.]py$' -C 3 TODO src",
        "ack -t python -A 3 TODO src",
    ],
)
def test_a_context_length_is_not_the_pattern_searched_for(command):
    assert _title(command) == "Search 'TODO' in src"


def test_a_context_length_before_the_only_operand_is_not_the_pattern():
    assert _title("ag -C 2019 src") == "Search 'src'"


def test_a_context_length_with_no_pattern_leaves_the_raw_command():
    assert _title("ag -A 3") == "ag -A 3"


@pytest.mark.parametrize(
    ("command", "title"),
    [
        ("ag -C TODO src", "Search 'TODO' in src"),
        ("ag -A TODO src", "Search 'TODO' in src"),
        ("ack -C TODO src", "Search 'TODO' in src"),
        ("ack -p TODO src", "Search 'TODO' in src"),
        ("ag --context 3 TODO src", "Search '3' in TODO"),
        ("ag --after 3 TODO src", "Search '3' in TODO"),
        ("pt -A 3 TODO src", "Search 'TODO' in src"),
        ("ag -A3 TODO src", "Search 'TODO' in src"),
        ("ag -GA 3 TODO", "Search '3' in TODO"),
        ("ag -G -C 3 TODO", "Search '3' in TODO"),
        ("ag -iG -C 3 TODO", "Search '3' in TODO"),
        ("ack --type -C 3 TODO", "Search '3' in TODO"),
        ("ag -C -im 5 TODO src", "Search 'TODO' in src"),
        ("ag -- -A 3", "Search '3'"),
        ("ag -ig readme src", "Search 'readme' in src"),
    ],
)
def test_a_command_with_no_such_number_reads_as_before(command, title):
    assert _title(command) == title
