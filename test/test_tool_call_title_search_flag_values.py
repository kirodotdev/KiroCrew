"""A search title never shows a flag's value as the query or the path.

``parse_grep_like`` and the ``rg`` branch of ``summarize_segment`` skip the value
of every option in their value-flag tables, so ``grep -rn --include '*.py' TODO
src`` reads ``Search 'TODO' in src`` and ``rg --sort path TODO src`` the same.
The TypeScript half is pinned by the shared fixture and by the same cases in
``website/src/utils/toolCallTitle.test.ts``.
"""

from __future__ import annotations

import pytest

from kiro_crew.tool_call_title import derive_tool_call_title


def _title(command: str) -> str:
    return derive_tool_call_title(kind="execute", raw_input={"command": command}).title


@pytest.mark.parametrize(
    "command",
    [
        "grep -rn --include '*.py' TODO src",
        "grep -rn --exclude-dir node_modules TODO src",
        "grep -rn --exclude '*.min.js' TODO src",
        "grep -d skip TODO src",
        "grep -D skip TODO src",
        "grep --binary-files without-match TODO src",
        "rg -M 200 TODO src",
        "rg --max-columns 150 TODO src",
        "rg --sort path TODO src",
        "rg --sortr modified TODO src",
        "rg -T js TODO src",
        "rg -j 4 TODO src",
        "rg --color never TODO src",
        "rg -d 2 TODO src",
        "rg -r X TODO src",
        "rg -E latin1 TODO src",
        "rg --max-filesize 1M TODO src",
        "rg --type-clear py TODO src",
        "rg --dfa-size-limit 1G TODO src",
        "rg --regex-size-limit 1G TODO src",
        "rg --field-match-separator : TODO src",
        "rg --field-context-separator :: TODO src",
        "rg --hyperlink-format default TODO src",
        "rg --maxdepth 2 TODO src",
        "git grep --max-depth 1 TODO src",
        "git grep --threads 4 TODO src",
    ],
)
def test_a_value_taking_flag_does_not_become_the_query(command):
    assert _title(command) == "Search 'TODO' in src"


@pytest.mark.parametrize(
    ("command", "title"),
    [
        ("grep -rn TODO src", "Search 'TODO' in src"),
        # An unquoted glob is refused by the tokenizer: the raw command stays.
        ("grep -rn --include=*.py TODO src", "grep -rn --include=*.py TODO src"),
        ("grep -rn --include='*.py' TODO src", "Search 'TODO' in src"),
        ("grep -A 3 TODO src", "Search 'TODO' in src"),
        ("git grep -n TODO src", "Search 'TODO' in src"),
        ("rg -n TODO src", "Search 'TODO' in src"),
        ("rg -t py TODO src", "Search 'TODO' in src"),
        ("rg -e TODO src", "Search 'TODO' in src"),
        ("rg --files src", "List files in src"),
        ("rg --pre cat TODO src", "rg --pre cat TODO src"),
    ],
)
def test_searches_without_such_a_flag_keep_their_title(command, title):
    assert _title(command) == title


@pytest.mark.parametrize(
    "command",
    ["rg --pre ./bin/pre TODO src", "rg --pre cat TODO src"],
)
def test_a_preprocessor_option_keeps_the_raw_command(command):
    # ``--pre`` runs a program on every file, so the title stays the command.
    assert _title(command) == command


@pytest.mark.parametrize(
    "command",
    [
        "grep --label x",
        "rg --sort path",
        "rg -T js",
        "git grep --max-depth 1",
        "grep -d skip",
    ],
)
def test_a_search_with_only_a_valued_flag_keeps_the_raw_command(command):
    # With the flag's value skipped there is no pattern left to name, so the
    # title is the command itself rather than the value shown as a query.
    derived = derive_tool_call_title(kind="execute", raw_input={"command": command})
    assert (derived.title, derived.kind, derived.derived) == (command, "execute", False)
