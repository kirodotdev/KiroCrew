"""A ``find`` title never names what the command EXCLUDES as the thing it searched for.

``parse_find_query_and_path`` (the Python half of ``parseFindQueryAndPath``)
reads the value of a ``-name`` / ``-iname`` / ``-path`` / ``-regex`` test as the
search query. A test that is negated (``! -path x``, ``-not -name x``), pruned in
the skip idiom (``-path x -prune -o ...``) or inside such a ``( ... )`` group picks
what the command skips, so it is never the query. A find left with only such
tests lists files.

The cases go through ``derive_tool_call_title``, as the channel renderers call
it, and through the channel driver's ``_card_title`` for a kiro-cli
``Running: <cmd>`` frame. The TypeScript half is pinned by the shared fixture
and by the same cases in ``website/src/utils/toolCallTitle.test.ts``.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kiro_crew.messaging.driver import _card_title
from kiro_crew.tool_call_title import derive_tool_call_title

EXCLUSION_FIRST = [
    # (command, the title it must read)
    ("find . -not -path '*/node_modules/*' -name '*.ts'", "Search '*.ts' in ."),
    ("find src -path '*/__pycache__' -prune -o -name '*.py' -print", "Search '*.py' in src"),
    (
        "find . -type d -name node_modules -prune -o -type f -name '*.json' -print",
        "Search '*.json' in .",
    ),
    (
        "find . '(' -path ./dist -o -path ./build ')' -prune -o -name '*.js' -print",
        "Search '*.js' in .",
    ),
    ("find . -not '(' -path ./a -o -path ./b ')' -name '*.md'", "Search '*.md' in ."),
    ("find . -path ./x -prune -o -name y -print | head", "Search 'y' in ."),
    ("find . -path ./build -prune -or -name '*.c' -print", "Search '*.c' in ."),
    # -prune ends the AND-term, wherever the name test sits in it.
    ("find . -name node_modules -type d -prune -o -name '*.js' -print", "Search '*.js' in ."),
    ("find . -path ./x -a -prune -o -name y -print", "Search 'y' in ."),
    ("find . -name .git -prune -false -o -name '*.js'", "Search '*.js' in ."),
    # A group whose last term prunes prunes the term it sits in.
    ("find . '(' -path ./a -prune ')' -o -name y -print", "Search 'y' in ."),
    ("find . '(' -type d -path ./a -prune ')' -o -name y", "Search 'y' in ."),
    ("find . '(' -path ./a -prune -o -path ./b -prune ')' -o -name y -print", "Search 'y' in ."),
    ("find . '(' -path ./a -prune -o -name b ')' -o -name y", "Search 'b' in ."),
    # Only exclusions: the call lists everything else, so say that, not a query.
    ("find . -type f ! -path './.git/*'", "List files in ."),
    ("find . ! -name '*.pyc'", "List files in ."),
    ("find . -path ./node_modules -prune -o -print", "List files in ."),
    ("find . -maxdepth 1 -not -name '.*'", "List files in ."),
]

UNCHANGED = [
    ("find . -name '*.py'", "Search '*.py' in ."),
    ("find . -name '*.py' -not -path './venv/*'", "Search '*.py' in ."),
    ("find . -name '*.py' -o -name '*.pyi'", "Search '*.py' in ."),
    ("find . -not -newer x -name y", "Search 'y' in ."),
    ("find src -type f", "List files in src"),
    ("find . -iname readme.md", "Search 'readme.md' in ."),
    # A bare -prune with no -o still prints its matches: that IS the search.
    ("find . -name a -prune", "Search 'a' in ."),
    # A second negation cancels the first.
    ("find . ! ! -name '*.py'", "Search '*.py' in ."),
    ("find . ! '(' ! -name '*.py' ')'", "Search '*.py' in ."),
]

# Commands the parser cannot read keep the raw command as their title.
RAW = [
    # The tokenizer refuses a backslash-escaped paren.
    "find . \\( -path ./a -o -path ./b \\) -prune -o -name x -print",
    "find . -not -path './keep/*' -name '*.pyc' -delete",
    "find . -path ./vendor -prune -o -name '*.tmp' -exec rm {} \\;",
]


@pytest.mark.parametrize(("command", "want"), EXCLUSION_FIRST + UNCHANGED)
def test_find_title_names_what_the_command_searched_for(command, want):
    got = derive_tool_call_title(kind="execute", raw_input={"command": command}).title
    assert got == want


@pytest.mark.parametrize("command", RAW)
def test_a_find_the_parser_cannot_template_keeps_the_raw_command(command):
    derived = derive_tool_call_title(kind="execute", raw_input={"command": command})
    assert (derived.title, derived.kind, derived.derived) == (command, "execute", False)


@pytest.mark.parametrize(
    ("command", "kind"),
    [
        # The one kind that moves: an exclusion-only find lists files (read),
        # the kind a plain ``find . -type f`` already has.
        ("find . -type f ! -path './.git/*'", "read"),
        ("find src -type f", "read"),
        # A positive name test next to an exclusion is still a search.
        ("find . -not -path '*/node_modules/*' -name '*.ts'", "search"),
        # -exec and -delete stay the raw command whatever the exclusions say.
        ("find . -not -path './keep/*' -name '*.pyc' -delete", "execute"),
        ("find . -path ./vendor -prune -o -name '*.tmp' -exec rm {} \\;", "execute"),
        ("find . ! -name '*.pyc' -delete", "execute"),
    ],
)
def test_an_exclusion_moves_no_find_to_or_from_execute(command, kind):
    assert derive_tool_call_title(kind="execute", raw_input={"command": command}).kind == kind


def test_the_channel_card_of_a_kiro_cli_find_names_the_searched_pattern():
    command = "find . -not -path '*/node_modules/*' -name '*.ts'"
    event = SimpleNamespace(
        title=f"Running: {command}",
        tool_input='{"command": "' + command.replace('"', '\\"') + '"}',
        is_shell=True,
    )
    title, _raw = _card_title(event, "execute", "execute_bash", "")
    assert "node_modules" not in title
    assert title == "Search '*.ts' in ."
