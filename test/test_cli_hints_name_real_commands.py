"""Every ``kirocrew <command>`` a message tells a person to run is a real command.

A hint like "Start it with `kirocrew start`" reads as an instruction, so a name
the CLI does not register sends the reader to argparse's invalid-choice error at
the moment they are already stuck. The scan reads every string literal under
``src/kiro_crew`` that is not a docstring and checks the command named after a
backtick, or after ``run``, ``try``, ``use`` or ``with:``, against
``cli_help.COMMAND_GROUPS``. ``test_cli_help.py`` holds that table equal to the
commands the parser offers. ``mcp-*`` names are the agent backend's servers,
registered and hidden.
"""

from __future__ import annotations

import ast
import re

import pytest
import source_corpus

from kiro_crew.cli_help import COMMAND_GROUPS

#: ``kirocrew <name>`` where the text tells someone to run it.
_HINT = re.compile(r"(?:`|\bwith: |\b(?:[Rr]un|[Tt]ry|[Uu]se):? )kirocrew ([a-z][a-z0-9-]*)")

_KNOWN = frozenset(name for _, rows in COMMAND_GROUPS for name, _ in rows)

#: The source of a string whose value hints at a command that is not registered: what
#: tells someone to run it, ``kirocrew`` and another name. The string may be written in
#: pieces, so quotes, a prefix, a parenthesis or a line break may stand at either space,
#: a piece that ends after ``kirocrew`` does not show the name, and one that ends after a
#: registered name may not show all of it.
#: shortcut: a hint spelled with an escape (``kirocrew\x20``), split inside a word or with
#: a comment between two pieces is missed; widen this pattern if a message is written so.
_CANDIDATE = re.compile(
    r"""(?:`|(?:with:|[Rr]un:?|[Tt]ry:?|[Uu]se:?)[ "'\\])[\s"'\\()rbfuRBFU]*kirocrew"""
    r"""(?: ?["'\\]| (?!mcp-|(?:%s)(?![a-z0-9-]|["'][\s\\()rbfuRBFU]*["']))[a-z])"""
    % "|".join(sorted(_KNOWN))
)

_DEFS = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)


def _scan(source: str) -> list[tuple[int, str]]:
    docstrings: set[int] = set()
    strings: list[ast.Constant] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, _DEFS):
            body = node.body
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)
            ):
                docstrings.add(id(body[0].value))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            strings.append(node)
    found = []
    for node in strings:
        if id(node) not in docstrings:
            found.extend((node.lineno, m.group(1)) for m in _HINT.finditer(node.value))
    return sorted(found)


def _unknown(name: str) -> bool:
    return name not in _KNOWN and not name.startswith("mcp-")


def test_every_hinted_command_is_registered():
    unknown = [
        f"{path.relative_to(source_corpus.src_root()).as_posix()}:{line}: kirocrew {name}"
        for path, source in source_corpus.texts_with("kirocrew", _CANDIDATE)
        for line, name in _scan(source)
        if _unknown(name)
    ]
    assert unknown == []


def test_the_scan_sees_each_hint_shape_and_skips_docstrings():
    source = '''
"""Module docstring naming `kirocrew nosuch` is not a hint."""

def f():
    """Neither is `kirocrew nosuch2` here."""
    a = "Start it with `kirocrew start`."
    b = f"run: kirocrew bogus {1}"
    c = "start it with: kirocrew gateway"
    d = "SELinux hosts with kirocrew under $HOME"
    return a, b, c, d
'''
    named = [name for _, name in _scan(source)]
    assert named == ["start", "bogus", "gateway"]
    assert [n for n in named if _unknown(n)] == ["start", "bogus"]


@pytest.mark.parametrize(
    "literal",
    [
        "'Start it with `kirocrew bogus`.'",
        "'start it with: kirocrew bogus'",
        "'Run kirocrew bogus first.'",
        "'use: kirocrew gateways'",
        "f'run: kirocrew bogus {1}'",
        "'Run `kirocrew' ' bogus` first.'",
        "('Run `kirocrew '\n    'bogus` first.')",
        "('Please try '\n    rf'kirocrew bogus')",
        "'Run ' 'kirocrew' ' bogus'",
        "'Run kirocrew gateway' 's first.'",
        "('Run kirocrew gateway'\n    f'-bogus {1}')",
    ],
)
def test_the_candidate_filter_keeps_every_hint_at_an_unknown_command(literal):
    source = f"x = {literal}\n"
    assert [_unknown(name) for _, name in _scan(source)] == [True]
    assert _CANDIDATE.search(source)


@pytest.mark.parametrize(
    "literal",
    [
        "'Run `kirocrew gateway`.'",
        "'use: kirocrew mcp-core'",
        "['Run kirocrew gateway', 'then wait']",
        "'kirocrew under $HOME'",
        "'Run `kiro-crew start` in ~/.kirocrew/.'",
    ],
)
def test_the_candidate_filter_leaves_the_rest(literal):
    assert not _CANDIDATE.search(f"x = {literal}\n")
