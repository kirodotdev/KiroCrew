"""Every hand-written image-destination walk reads a ``<...>`` wrap as one token.

A function that finds a markdown image opener (a ``"!["`` literal or
``IMAGE_MD_RE``) and tests characters against both parentheses decides where
``![alt](<...>)`` ends. The composer writes a path whose parentheses may not
balance inside that wrap, so such a walk must find the wrap's end through
``outbound_files.angle_destination_close``. ``chat_title._strip_markdown_images``
was a second walk of this kind that counted the wrap's parentheses.

The scan reads function bodies without their docstrings. It cannot see a walk
split across functions, or one that finds the opener through another name.
"""

from __future__ import annotations

import ast
import functools

import file_facts
import pytest
import source_corpus

pytestmark = pytest.mark.xdist_group(name="tree_scan_test_image_destination_walker_sites")

_WRAP_READERS = frozenset({"angle_destination_close", "_angle_destination_after"})


def _docstrings(func: ast.AST) -> set[int]:
    found = set()
    for node in ast.walk(func):
        body = getattr(node, "body", None)
        if isinstance(body, list) and body and isinstance(body[0], ast.Expr):
            if isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
                found.add(id(body[0].value))
    return found


def _tests_character_against(func: ast.AST, paren: str) -> bool:
    for node in ast.walk(func):
        if not isinstance(node, ast.Compare):
            continue
        operands = [node.left, *node.comparators]
        for at, op in enumerate(node.ops):
            left, right = operands[at], operands[at + 1]
            if isinstance(op, (ast.Eq, ast.NotEq)):
                if any(
                    isinstance(side, ast.Constant) and side.value == paren for side in (left, right)
                ):
                    return True
            elif isinstance(op, (ast.In, ast.NotIn)):
                if (
                    isinstance(right, ast.Constant)
                    and isinstance(right.value, str)
                    and paren in right.value
                ):
                    return True
    return False


def _finds_an_image_opener(func: ast.AST) -> bool:
    docstrings = _docstrings(func)
    for node in ast.walk(func):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if id(node) not in docstrings and "![" in node.value:
                return True
        elif isinstance(node, ast.Name) and node.id == "IMAGE_MD_RE":
            return True
        elif isinstance(node, ast.Attribute) and node.attr == "IMAGE_MD_RE":
            return True
    return False


def _reads_the_wrap(func: ast.AST) -> bool:
    for node in ast.walk(func):
        if isinstance(node, ast.Call):
            target = node.func
            name = target.attr if isinstance(target, ast.Attribute) else getattr(target, "id", "")
            if name in _WRAP_READERS:
                return True
    return False


@file_facts.per_text
def _walkers(source: str) -> list[tuple[str, bool]]:
    """``(qualified name, reads the wrap)`` for each image-destination walk in *source*."""
    found = []
    try:
        pending: list[tuple[ast.AST, str]] = [(ast.parse(source), "")]
    except SyntaxError:
        return []
    while pending:
        node, prefix = pending.pop()
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                name = f"{prefix}{child.name}"
                pending.append((child, f"{name}."))
                if (
                    not isinstance(child, ast.ClassDef)
                    and _tests_character_against(child, "(")
                    and _tests_character_against(child, ")")
                    and _finds_an_image_opener(child)
                ):
                    found.append((name, _reads_the_wrap(child)))
            else:
                pending.append((child, prefix))
    return found


@functools.lru_cache(maxsize=1)
def _scan() -> dict[str, bool]:
    root = source_corpus.src_root()
    found: dict[str, bool] = {}
    with source_corpus.untraced():
        for path, text in source_corpus.iter_source_texts():
            relative = path.relative_to(root)
            if relative.parts[0] == "_vendor" or "tests" in relative.parts:
                continue
            for name, reads in _walkers(text):
                found[f"{relative.as_posix()}::{name}"] = reads
    return found


def test_every_image_destination_walk_reads_the_angle_wrap() -> None:
    walkers = _scan()
    assert walkers, "the scan found no image-destination walk, so it read none"
    counting = sorted(name for name, reads in walkers.items() if not reads)
    assert not counting, f"read `<...>` through angle_destination_close: {counting}"


def test_the_scan_finds_a_walk_by_its_opener_and_its_parentheses() -> None:
    planted = (
        "def counts(text):\n"
        "    i = text.find('![image](')\n"
        "    depth = 1\n"
        "    for ch in text[i:]:\n"
        "        depth += ch == '('\n"
        "        depth -= ch == ')'\n"
        "def reads(text):\n"
        "    i = text.find('![image](')\n"
        "    close = angle_destination_close(text, i + 9)\n"
        "    return text[close:].index(')') if ch in '()' else ch == ')'\n"
        "def no_opener(text):\n"
        "    return [ch for ch in text if ch == '(' or ch == ')']\n"
        "def opener_in_its_docstring_only(text):\n"
        "    '''Strips ![a](b) markup.'''\n"
        "    return [ch for ch in text if ch not in '()']\n"
        "def no_parentheses(text):\n"
        "    return text.find('![')\n"
    )
    assert sorted(_walkers(planted)) == [("counts", False), ("reads", True)]
