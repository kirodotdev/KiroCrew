"""A ``find`` title names a folder only when the command gives a start path first.

Start paths stand before the expression. ``find -name '*.py'`` has none and searches the
current folder, so the word after a test (``-name``, ``-type``, ``-maxdepth``) is that test's
value and never a folder. Options that may precede a start path leave it in place: the
symbolic-link options (``-H``, ``-L``, ``-P``), the debug and optimisation options (``-D tree``,
``-O3``), the BSD and macOS options ``-E``, ``-X``, ``-d``, ``-s`` and ``-x`` alone or bundled
(``-Ex``), ``-f``, which names a start path with the word after it, alone or last in such a
bundle (``-Ef``), and a ``--`` after the options. A command that starts with ``!``, ``(`` or a
test has none.
The TypeScript half is pinned by the shared fixture in ``test/fixtures/tool_call_titles.json``.
"""

from __future__ import annotations

import pytest

from kiro_crew.tool_call_title import derive_tool_call_title


def _title(command: str) -> str:
    return derive_tool_call_title(kind="execute", raw_input={"command": command}).title


@pytest.mark.parametrize(
    ("command", "title"),
    [
        ("find -name '*.py'", "Search '*.py'"),
        ("find -type f -name '*.py'", "Search '*.py'"),
        ("find -maxdepth 2 -name '*.py'", "Search '*.py'"),
        ("find -iname readme.md", "Search 'readme.md'"),
        ("find -L -name '*.py'", "Search '*.py'"),
        ("find ! -type d -name x", "Search 'x'"),
        ("find '(' -name '*.py' -o -name '*.js' ')'", "Search '*.py'"),
        ("find -f", "List files"),
        ("find -L", "List files"),
        ("find -- -name x", "Search 'x'"),
        ("find -printf '%p' -name x", "Search 'x'"),
        ("find -type d", "List files"),
        ("find -mindepth 1 -maxdepth 2 -type f", "List files"),
    ],
)
def test_a_command_without_a_start_path_names_no_folder(command, title):
    assert _title(command) == title


@pytest.mark.parametrize(
    ("command", "title"),
    [
        ("find -L src -name '*.py'", "Search '*.py' in src"),
        ("find -H -L . -type f", "List files in ."),
        ("find -O3 src -name x", "Search 'x' in src"),
        ("find -D tree src -name x", "Search 'x' in src"),
        ("find -E . -regex '.*\\.py'", "Search '.*\\.py' in ."),
        ("find -x . -name x", "Search 'x' in ."),
        ("find -Ex . -name x", "Search 'x' in ."),
        ("find -s . -type f", "List files in ."),
        ("find -f src -name x", "Search 'x' in src"),
        ("find -Ef src -name x", "Search 'x' in src"),
        ("find -- src -name x", "Search 'x' in src"),
        ("find -L -- src -type f", "List files in src"),
    ],
)
def test_options_before_a_start_path_keep_the_folder(command, title):
    assert _title(command) == title


@pytest.mark.parametrize(
    ("command", "title"),
    [
        ("find . -name '*.py'", "Search '*.py' in ."),
        ("find src -type f", "List files in src"),
        ("find src tests -name x", "Search 'x' in src"),
        ("find . -name '*.pyc' -delete", "find . -name '*.pyc' -delete"),
        ("find . -not -path './keep/*' -name '*.ts'", "Search '*.ts' in ."),
    ],
)
def test_a_command_with_a_start_path_reads_as_before(command, title):
    assert _title(command) == title
