"""A search title reads the words after ``--`` of an ``rg`` command as operands, and an
option's value as a value.

From ``--`` on, ``rg`` reads every word as a pattern or a path, so
``rg -n -- --no-verify src`` searches ``src`` for ``--no-verify`` and
``rg -- --files src`` searches for ``--files`` instead of listing files. The ``rg``
branch of ``summarize_segment`` cuts its words at the first ``--`` that is not an
option's value, reads options from the words before it and keeps the words after it
whole, as the ``grep`` branch already does. ``--files`` that is the value of ``-e`` is the
pattern, not the option that lists files. The TypeScript half is pinned by the shared
fixture in ``test/fixtures/tool_call_titles.json``.
"""

from __future__ import annotations

import pytest

from kiro_crew.tool_call_title import derive_tool_call_title


def _title(command: str) -> str:
    return derive_tool_call_title(kind="execute", raw_input={"command": command}).title


@pytest.mark.parametrize(
    ("command", "title"),
    [
        ("rg -n -- --no-verify src", "Search '--no-verify' in src"),
        ("rg -- -n src", "Search '-n' in src"),
        ("rg -n -- --no-verify", "Search '--no-verify'"),
        ("rg TODO -- -dir", "Search 'TODO' in -dir"),
        ("rg TODO -- -e", "Search 'TODO' in -e"),
        ("rg -- --files src", "Search '--files' in src"),
        ("rg -e TODO -- --files", "Search 'TODO' in --files"),
        ("rg -e --files src", "Search '--files' in src"),
        ("rg -n -g --files src", "Search 'src'"),
        ("rg -g -e TODO src", "Search 'TODO' in src"),
        ("rg -g -e -eTODO src", "Search 'TODO' in src"),
        ("rg -ne -- src", "Search '--' in src"),
        ("rg -n -- TODO src", "Search 'TODO' in src"),
        ("rga -n -- --no-verify src", "Search '--no-verify' in src"),
    ],
)
def test_the_words_after_a_double_dash_and_an_option_value_are_not_options(command, title):
    assert _title(command) == title


@pytest.mark.parametrize(
    ("command", "title"),
    [
        ("rg --files src", "List files in src"),
        ("rg --files -g '*.py' src", "List files in src"),
        ("rg -e -- src", "Search '--' in src"),
        ("rg -e TODO -e FIXME src", "Search 'TODO' in src"),
        ("rg -n -e --no-verify src", "Search '--no-verify' in src"),
        ("grep -rn -- --no-verify src", "Search '--no-verify' in src"),
    ],
)
def test_a_command_without_a_cut_reads_as_before(command, title):
    assert _title(command) == title
