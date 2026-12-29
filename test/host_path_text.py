"""Ask whether an argv mentions a word anywhere except inside the test's own directories.

An argv a test asserts on carries paths the test did not name: its temp
directory and the checkout the suite runs from (where its virtualenv lives).
Those can contain any word, so a substring check on the raw argv fails on a
correct tree whenever one of them happens to hold the word it looks for.

``mentions`` is that raw check with one exception: an occurrence lying wholly
inside one of those two roots, within a single argv element, is ignored. A
root is only found inside one element, never across the space that joins two,
and an occurrence that only starts or ends inside a root still counts. So the
check rejects everything the raw check rejects except a word written inside
the temp or checkout path. A root that is, contains or sits inside a system
directory, or that is or sits inside an interpreter directory, is never used.
The checkout may contain the interpreter (its own virtualenv), so that one
containment is allowed. With no usable root the check is exactly the raw one.

shortcut: an interpreter path that holds a trap word outside both roots is
read by the raw check, so such a host fails these tests exactly as on main;
widen the roots only if a CI runner's interpreter path ever holds one.
"""

from __future__ import annotations

import re
import sys
import tempfile
from collections.abc import Iterable
from pathlib import Path

_CHECKOUT_ROOT = Path(__file__).resolve().parents[1]
_BEFORE = r"(?:^|(?<=[\s=:;,\"']))"
_AFTER = r"(?=[/\\:;,\s\"']|$)"
_SYSTEM_DIRS = ("/bin", "/sbin", "/usr", "/usr/bin", "/usr/sbin", "/usr/local", "/usr/local/bin")


def _both(path: Path) -> set[Path]:
    return {path, path.resolve()}


def _usable(root: Path) -> bool:
    """False for a root that is, contains or sits inside a system directory, or
    is or sits inside an interpreter directory.

    The checkout may contain the interpreter (its own virtualenv), so only that
    containment is allowed.
    """
    if len(str(root)) <= 1 or not root.is_absolute():
        return False
    for system_dir in _SYSTEM_DIRS:
        for d in _both(Path(system_dir)):
            if root.is_relative_to(d) or d.is_relative_to(root):
                return False
    for interpreter_dir in (Path(sys.prefix), Path(sys.executable).parent):
        if any(root.is_relative_to(d) for d in _both(interpreter_dir)):
            return False
    return True


def _test_roots() -> list[str]:
    temp = Path(tempfile.gettempdir())
    roots = {temp, temp.resolve(), _CHECKOUT_ROOT}
    return sorted(str(root) for root in roots if _usable(root))


def _joined_with_root_spans(argv: Iterable[object]) -> tuple[str, list[tuple[int, int]]]:
    """Join ``argv`` with spaces; return the text and the root spans found per element."""
    roots = _test_roots()
    elements = [str(arg) for arg in argv]
    spans = []
    offset = 0
    for element in elements:
        for root in roots:
            for match in re.finditer(_BEFORE + re.escape(root) + _AFTER, element):
                spans.append((offset + match.start(), offset + match.end()))
        offset += len(element) + 1
    return " ".join(elements), spans


def mentions(argv: Iterable[object], word: str) -> bool:
    """True when ``word`` occurs in the joined argv other than wholly inside a test root."""
    text, spans = _joined_with_root_spans(argv)
    start = text.find(word)
    while start != -1:
        end = start + len(word)
        if not any(lo <= start and end <= hi for lo, hi in spans):
            return True
        start = text.find(word, start + 1)
    return False


#: A root spelling holding spaces and every trap word, for the tests that prove a
#: root is never matched across the space joining two argv elements.
SPLIT_ROOT = "/opt/npm_auth_repair import kiro_crew.dep_sync FORGED-SLUG x"


def split_root_elements() -> list[str]:
    """Two argv elements whose joined text spells ``SPLIT_ROOT`` across their boundary."""
    head, tail = SPLIT_ROOT.split(" ", 1)
    return ["--with=" + head, tail]


def use_split_root(monkeypatch, where: str) -> None:
    """Make ``SPLIT_ROOT`` the temp root (``where="temp"``) or the checkout root."""
    if where == "temp":
        monkeypatch.setattr(tempfile, "tempdir", SPLIT_ROOT)
    else:
        monkeypatch.setattr(sys.modules[__name__], "_CHECKOUT_ROOT", Path(SPLIT_ROOT))
