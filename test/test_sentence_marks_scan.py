"""Every sentence boundary in core knows the non-Latin sentence marks.

A regex that finds where a sentence ends from the ASCII ``.``, ``!`` and ``?`` alone
reads a sentence that ends at a CJK mark, a danda, the Arabic question mark or the
Urdu full stop as running on into the next one. Core builds its boundaries from
:mod:`kiro_crew.sentence_marks`, and this scan fails on a string literal under
``src/kiro_crew`` that builds one from the ASCII marks alone.

A boundary here is a character class of punctuation and whitespace holding at least
two of those marks and nothing outside ASCII, used as a lookbehind, or followed by
``+`` or by whitespace (after an optional quantifier). A class with a letter or a
digit (a URL or identifier alphabet), a negated class, which reads the inside of a
sentence, and a clause-end lookahead are not boundaries. The scan reads :mod:`ast`
string constants, so a comment or a docstring is not code.
"""

from __future__ import annotations

import ast
import functools
import re

import file_facts
import pytest
import source_corpus

#: One worker parses the tree once for the whole module.
pytestmark = pytest.mark.xdist_group("tree_scan_sentence_marks_scan")

_ASCII_SENTENCE_ENDS = frozenset(".!?")
_WHITESPACE_NEXT = re.compile(r"[?*+]?\\s")
_ESCAPED_CONTROLS = {"n": "\n", "r": "\r", "t": "\t", "f": "\f", "v": "\v"}


def _escaped_member(char: str) -> str:
    """What ``\\<char>`` adds to a class: a control character, ``\\s`` kept whole, or
    the character itself, so ``\\d`` or ``\\w`` reads as alphanumeric."""
    if char in _ESCAPED_CONTROLS:
        return _ESCAPED_CONTROLS[char]
    return "\\" + char if char in "sS" else char


def _classes(pattern: str) -> list[tuple[int, int, bool, frozenset[str]]]:
    """``(start, end, negated, members)`` for each character class in *pattern*,
    with each escaped member read as what it names."""
    classes = []
    index = 0
    while index < len(pattern):
        if pattern[index] == "\\":
            index += 2
            continue
        if pattern[index] != "[":
            index += 1
            continue
        cursor = index + 1
        negated = pattern.startswith("^", cursor)
        if negated:
            cursor += 1
        members: set[str] = set()
        first = True
        while cursor < len(pattern) and (first or pattern[cursor] != "]"):
            if pattern[cursor] == "\\" and cursor + 1 < len(pattern):
                members.add(_escaped_member(pattern[cursor + 1]))
                cursor += 2
            else:
                members.add(pattern[cursor])
                cursor += 1
            first = False
        if cursor >= len(pattern):
            break
        classes.append((index, cursor + 1, negated, frozenset(members)))
        index = cursor + 1
    return classes


def ascii_only_boundaries(pattern: str) -> list[str]:
    """The character classes in *pattern* that end a sentence at ``.!?`` alone."""
    found = []
    for start, end, negated, members in _classes(pattern):
        if negated or len(members & _ASCII_SENTENCE_ENDS) < 2:
            continue
        if not all(member.isascii() and not member.isalnum() for member in members):
            continue
        rest = pattern[end:]
        lookbehind = pattern[:start].endswith("(?<=") and rest.startswith(")")
        if lookbehind or rest.startswith("+") or _WHITESPACE_NEXT.match(rest):
            found.append(pattern[start:end])
    return found


def _docstring_constants(tree: ast.AST) -> set[int]:
    owners = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, owners) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                docstrings.add(id(first.value))
    return docstrings


@file_facts.per_text
def boundaries_in(source: str) -> list[tuple[int, str]]:
    """``(line, class)`` for each ASCII-only sentence boundary in *source*'s literals."""
    tree = ast.parse(source)
    docstrings = _docstring_constants(tree)
    found = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in docstrings
        ):
            found.extend((node.lineno, hit) for hit in ascii_only_boundaries(node.value))
    return sorted(found)


@functools.lru_cache(maxsize=1)
def _core_boundaries() -> dict[str, tuple[tuple[int, str], ...]]:
    root = source_corpus.src_root()
    found = {}
    with source_corpus.untraced():
        for path, text in source_corpus.iter_source_texts():
            relative = path.relative_to(root).as_posix()
            if "/tests/" in f"/{relative}" or relative.startswith("testing/"):
                continue
            hits = boundaries_in(text)
            if hits:
                found[relative] = tuple(hits)
    return found


def test_no_sentence_boundary_in_core_is_built_from_ascii_marks_alone():
    found = _core_boundaries()
    assert found == {}, (
        "build these from kiro_crew.sentence_marks, so a sentence that ends at a CJK mark, "
        f"a danda, the Arabic question mark or the Urdu full stop ends there too: {found}"
    )


@pytest.mark.parametrize(
    "pattern",
    [
        r"(?<=[.!?])\s+",
        r"(?<=[\.;:!\?])\s+",
        r"(?:^|[.!?]\s+|\n\s*)",
        r"(?:^|[.!?\n]\s*)",
        r"[.!?\n]+",
        r"[^.!?\n]*[.!?]?\s*$",
    ],
)
def test_the_scan_flags_each_boundary_shape(pattern):
    assert ascii_only_boundaries(pattern)


@pytest.mark.parametrize(
    "pattern",
    [
        r"(?<=[.!?。！？।॥؟۔])\s+",
        r"[^.!?\n]*?",
        r"(?=$|\n|[.,;:!?)\]]|\s+for\b)",
        r"^(?:[\\/]{2}[?.]|\\\?\?)",
        r"[...]\s",
        r"[.?]x",
    ],
)
def test_the_scan_passes_what_is_not_an_ascii_only_boundary(pattern):
    assert ascii_only_boundaries(pattern) == []


def test_a_docstring_or_a_comment_naming_the_shape_is_not_code():
    source = (
        "def split(text):\n"
        '    """Splits at (?<=[.!?])\\s+ like the rest."""\n'
        "    # (?<=[.!?])\\s+\n"
        '    return re.split(r"(?<=[.!?])\\s+", text)\n'
    )
    assert boundaries_in(source) == [(4, "[.!?]")]
