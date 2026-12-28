"""An fd title names the pattern and the folder, never the value of an option.

``fd`` has options that take the next word as their value (``fd -d 2``, ``fd -S +1k``,
``fd --changed-within 2d``, ``fd -c never``). ``parse_fd_query_and_path`` skips those values,
alone or at the end of a bundle of short options (``fd -Hd 2``), so the pattern is read as
the pattern and the folder as the folder. ``--hyperlink`` and ``--strip-cwd-prefix`` take a
value only when attached with ``=``, so the word after them is the pattern or a path.
The TypeScript half is pinned by the shared fixture in
``test/fixtures/tool_call_titles.json``.
"""

from __future__ import annotations

import pytest

from kiro_crew.tool_call_title import derive_tool_call_title


def _title(command: str) -> str:
    return derive_tool_call_title(kind="execute", raw_input={"command": command}).title


@pytest.mark.parametrize(
    "command",
    [
        "fd -d 2 config src",
        "fd --max-depth 2 config src",
        "fd --maxdepth 2 config src",
        "fd --min-depth 1 config src",
        "fd --mindepth 1 config src",
        "fd --exact-depth 2 config src",
        "fd -S +1k config src",
        "fd --size +1k config src",
        "fd --changed-within 2d config src",
        "fd --change-newer-than 2d config src",
        "fd --newer 2d config src",
        "fd --changed-after 2d config src",
        "fd --changed-before 2d config src",
        "fd --change-older-than 2d config src",
        "fd --older 2d config src",
        "fd -o root config src",
        "fd --owner root config src",
        "fd --format '{}' config src",
        "fd --batch-size 10 config src",
        "fd --ignore-file .ignore config src",
        "fd -c never config src",
        "fd --color never config src",
        "fd --ignore-contain CACHEDIR.TAG config src",
        "fd -j 4 config src",
        "fd --threads 4 config src",
        "fd --max-results 5 config src",
        "fd -C repo config src",
        "fd --base-directory repo config src",
        "fd --path-separator / config src",
        "fd --and test config src",
        "fd --max-buffer-time 100 config src",
        "fd -Hd 2 config src",
        "fd -He py config src",
        "fd -HS +1k config src",
        "fd -Io root config src",
    ],
)
def test_an_option_value_is_not_the_pattern_searched_for(command):
    assert _title(command) == "Search 'config' in src"


@pytest.mark.parametrize(
    ("command", "title"),
    [
        ("fd config src", "Search 'config' in src"),
        ("fd -e py config src", "Search 'config' in src"),
        ("fd -t f config src", "Search 'config' in src"),
        ("fd -d2 config src", "Search 'config' in src"),
        ("fd --max-depth=2 config src", "Search 'config' in src"),
        ("fd --hyperlink config src", "Search 'config' in src"),
        ("fd --strip-cwd-prefix config src", "Search 'config' in src"),
        ("fd -td config src", "Search 'config' in src"),
        ("fd -e pyc -x rm", "fd -e pyc -x rm"),
        ("fd -g '*.py' src", "Search '*.py' in src"),
    ],
)
def test_a_command_with_no_such_value_reads_as_before(command, title):
    assert _title(command) == title
