"""A list title names the folder listed, never the value of an option.

``ls``, ``eza`` / ``exa``, ``tree``, ``du`` and ``git ls-files`` each have options that take
the next word as their value (``ls --sort size``, ``eza -L 2``, ``tree --timefmt %F``,
``du -t 1M``, ``git ls-files -x '*.pyc'``). ``summarize_segment`` and ``classify_git`` skip
those values, alone or at the end of a bundle of short options (``eza -TL 2``), so the
folder is read as the folder. An option that takes a value only when attached
(``ls --hyperlink``, ``du --time``, ``git ls-files --abbrev``) leaves the next word a path.
So do ``eza --icons`` and ``eza --colour`` before a path (their value is optional, and the
eza releases that take the next word as that value only when it is ``always``, ``auto`` or
``never`` list the path) and ``ls -T``, which takes no value on BSD and macOS
(``ls -lT src``).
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
        "ls --sort size src",
        "ls --time ctime src",
        "ls --hide '*.pyc' src",
        "ls --ignore '*.pyc' src",
        "ls --width 80 src",
        "ls --tabsize 4 src",
        "ls --indicator-style slash src",
        "ls -l --sort size src",
        "eza -L 2 src",
        "eza -T -L 2 src",
        "eza --tree --level 2 src",
        "eza -TL 2 src",
        "eza -s size src",
        "eza -l -t modified src",
        "eza -w 80 src",
        "eza --width 80 src",
        "eza --color-scale-mode fixed src",
        "eza --colour-scale-mode fixed src",
        "exa -T -L 2 src",
        "tree --timefmt %F src",
        "tree -H base src",
        "tree -T title src",
        "tree --gitfile .gitignore src",
        "tree --infofile .info src",
        "tree --hintro intro.html src",
        "tree --houtro outro.html src",
        "tree --scheme https src",
        "tree --authority host src",
        "tree --compress 3 src",
        "tree -aT title src",
        "du -t 1M src",
        "du --threshold 1M src",
        "du -X excl.txt src",
        "du --exclude-from excl.txt src",
        "du -I '*.o' src",
        "du -sht 1M src",
        "git ls-files -x '*.pyc' src",
        "git ls-files -X .gitignore src",
        "git ls-files --exclude-per-directory .gitignore src",
        "git ls-files --with-tree HEAD src",
        "git ls-files --format '%(path)' src",
        "git ls-files -ox '*.log' src",
        "git ls-files -o -x '*.pyc' -x '*.log' src",
        "git ls-files -x '*.pyc' -- src",
        "git -C repo ls-files -x '*.pyc' src",
    ],
)
def test_an_option_value_is_not_the_folder_listed(command):
    assert _title(command) == "List files in src"


@pytest.mark.parametrize(
    "command",
    ["eza -L 2", "du -t 1M", "du --files0-from names.txt", "git ls-files -x '*.pyc'"],
)
def test_a_command_with_only_an_option_value_names_no_folder(command):
    assert _title(command) == "List files"


@pytest.mark.parametrize(
    ("command", "title"),
    [
        ("ls src", "List files in src"),
        ("ls -lt src", "List files in src"),
        ("ls -I '*.pyc' src", "List files in src"),
        ("ls --sort=size src", "List files in src"),
        ("ls --hyperlink never", "List files in never"),
        ("ls --classify never", "List files in never"),
        ("ls -lT src", "List files in src"),
        ("ls -T src", "List files in src"),
        ("eza -lT src", "List files in src"),
        ("eza -L2 src", "List files in src"),
        ("eza --icons src", "List files in src"),
        ("eza --colour src", "List files in src"),
        ("tree -L 2 src", "List files in src"),
        ("tree -t src", "List files in src"),
        ("du -sh src", "List files in src"),
        ("du -x src", "List files in src"),
        ("du --time ctime", "List files in ctime"),
        ("git ls-files", "List files"),
        ("git ls-files --exclude '*.pyc' src", "List files in src"),
        ("git ls-files -x'*.pyc' src", "List files in src"),
        ("git ls-files -xo src", "List files in src"),
        ("git ls-files --abbrev 7 src", "List files in 7"),
        ("git ls-files -- -dir", "List files in -dir"),
    ],
)
def test_a_command_with_no_such_value_reads_as_before(command, title):
    assert _title(command) == title
