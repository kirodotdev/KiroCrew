"""The ``static_scan`` mark, applied to the tests ``static-scan-tests.txt`` names.

A static scan reads the repository's own files (source, tests, docs, workflows) as
text or AST and asserts something about that text. The checkout is the same on every
platform, so its verdict is too, and running it on a Windows shard buys nothing but
minutes. The Windows backend shards in ``ci.yml`` deselect the mark; Linux and the
macOS lanes run every one.

The list is a file of node ids rather than a decorator on each test so that one place
says what leaves Windows, and so that ``test/test_static_scan_marks.py`` can hold every
entry to the definition: a listed test asks for no fixture that touches the host and
names no process, temporary path, environment or platform in its own body.

``test/conftest.py`` re-exports :func:`pytest_itemcollected`, which is how pytest
finds it.
"""

from __future__ import annotations

import functools
import pathlib

import pytest

LIST = pathlib.Path(__file__).resolve().with_name("static-scan-tests.txt")


def parse(text: str) -> frozenset[str]:
    """The node ids in a list file's text: one per line, ``#`` comments and blanks skipped."""
    names = (line.split("#", 1)[0].strip() for line in text.splitlines())
    return frozenset(name for name in names if name)


@functools.cache
def listed() -> frozenset[str]:
    """The node ids the repository's list names."""
    return parse(LIST.read_text(encoding="utf-8"))


def base_nodeid(nodeid: str) -> str:
    """*nodeid* without its parameter id: ``a.py::t[x-1]`` -> ``a.py::t``."""
    return nodeid.split("[", 1)[0]


def pytest_itemcollected(item: pytest.Item) -> None:
    """Mark a collected test ``static_scan`` when the list names it, every parameter of it."""
    if base_nodeid(item.nodeid) in listed():
        item.add_marker(pytest.mark.static_scan)
