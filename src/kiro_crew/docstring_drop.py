"""Load ``kiro_crew`` modules without their docstrings, in the gateway process.

The gateway imports about 4,900 modules and keeps every one of them for its
whole life. Their docstrings are part of the code objects, and nothing in the
gateway reads them, so :func:`install` puts a finder on ``sys.meta_path``, before
the path finder, that hands each ``kiro_crew`` source module to a loader which
replaces its docstrings with ``None`` (functions), ``""`` (modules) or
:data:`CLASS_TEXT` (classes) after the code is read. The ``.pyc`` files on disk are
not changed, so every other process, the CLI included, still sees the full text.

A module that reads ``__doc__`` while it runs is listed in :data:`KEEP` and
loads as it is. ``test_docstring_drop`` checks that the CLI help, the gateway
help and every ``kirocrew-core`` tool descriptor are the same with and without
the finder, and that each :data:`KEEP` module still has its docstring.

Only CPython 3.12 is handled, the version Kiro Crew ships and tests: there a
function's docstring is always ``co_consts[0]``. On any other version, or for a
module that does not load from a ``.py`` file, :func:`install` changes nothing.
"""

from __future__ import annotations

import dis
import importlib.machinery
import sys
import types
from typing import Any

from kiro_crew import packed_modules

#: Modules that pass their own docstring to ``argparse`` as the help text.
KEEP = frozenset(
    {
        "kiro_crew.eval.bench.member_v2",
        "kiro_crew.remote_session.worker",
    }
)

#: What a class docstring becomes. Not empty: ``dataclasses`` writes the signature of a
#: class with no text into it, which costs more than making the class.
CLASS_TEXT = "-"

_SUPPORTED = sys.implementation.name == "cpython" and sys.version_info[:2] == (3, 12)
_CO_NEWLOCALS = 0x2
_LOAD_CONST = dis.opmap["LOAD_CONST"]
_STORE_NAME = dis.opmap["STORE_NAME"]
_EXTENDED_ARG = dis.opmap["EXTENDED_ARG"]
#: Every opcode whose argument indexes ``co_consts`` (LOAD_CONST, RETURN_CONST, ...).
_READS_CONST = frozenset(dis.hasconst)


def _const_loads(co: types.CodeType, index: int) -> int:
    """How many instructions of *co* read ``co_consts[index]`` (*index* < 256)."""
    raw = co.co_code
    n = 0
    for op in _READS_CONST:
        pattern = bytes((op, index))
        i = raw.find(pattern)
        while i != -1:
            if i % 2 == 0 and (i == 0 or raw[i - 2] != _EXTENDED_ARG):
                n += 1
            i = raw.find(pattern, i + 1)
    return n


def _body_docstring(co: types.CodeType) -> int | None:
    """Index in ``co_consts`` of a module or class body's docstring, if it has one.

    The compiler stores it with ``LOAD_CONST <doc>`` then ``STORE_NAME __doc__``
    before any other statement of the body runs.
    """
    try:
        doc_name = co.co_names.index("__doc__")
    except ValueError:
        return None
    if doc_name > 255:
        return None
    raw = co.co_code
    i = raw.find(bytes((_STORE_NAME, doc_name)))
    while i != -1 and i % 2:
        i = raw.find(bytes((_STORE_NAME, doc_name)), i + 1)
    if i < 2 or raw[i - 2] != _LOAD_CONST or (i >= 4 and raw[i - 4] == _EXTENDED_ARG):
        return None
    k = raw[i - 1]
    if not isinstance(co.co_consts[k], str):
        return None
    # A docstring that is loaded anywhere else is also a value, so keep it.
    return k if _const_loads(co, k) == 1 else None


def strip(co: types.CodeType) -> types.CodeType:
    """*co* and every code object inside it, with the docstrings dropped."""
    consts = list(co.co_consts)
    changed = False
    for i, c in enumerate(consts):
        if isinstance(c, types.CodeType):
            inner = strip(c)
            if inner is not c:
                consts[i] = inner
                changed = True
    if co.co_flags & _CO_NEWLOCALS:
        # A function: co_consts[0] is its docstring or None, and is never loaded
        # as a value while it is a docstring.
        if consts and isinstance(consts[0], str) and _const_loads(co, 0) == 0:
            consts[0] = None
            changed = True
    else:
        k = _body_docstring(co)
        if k is not None:
            consts[k] = "" if co.co_name == "<module>" else CLASS_TEXT
            changed = True
    return co.replace(co_consts=tuple(consts)) if changed else co


class _Loader(importlib.machinery.SourceFileLoader):
    def get_code(self, fullname: str) -> types.CodeType | None:
        return _without_docstrings(fullname, super().get_code(fullname))


class _PackedLoader(packed_modules.PackedLoader):
    """The same for a module that lies in a desktop build's archive."""

    def get_code(self, fullname: str) -> types.CodeType | None:
        return _without_docstrings(fullname, super().get_code(fullname))


def _without_docstrings(fullname: str, code: types.CodeType | None) -> types.CodeType | None:
    return code if code is None or fullname in KEEP else strip(code)


class _Finder:
    """Finds ``kiro_crew`` modules as the path finder does, with :class:`_Loader`."""

    @classmethod
    def find_spec(cls, name: str, path=None, target=None):  # noqa: ANN001, ANN206
        if not name.startswith("kiro_crew."):
            return None
        spec = importlib.machinery.PathFinder.find_spec(name, path, target)
        if spec is None:
            return None
        loader = spec.loader
        if type(loader) is importlib.machinery.SourceFileLoader:
            spec.loader = _Loader(loader.name, loader.path)
        elif type(loader) is packed_modules.PackedLoader:
            spec.loader = _PackedLoader(loader.name, loader.path, loader.archive, loader.row)
        return spec

    @classmethod
    def invalidate_caches(cls) -> None:
        return None


def insert_finder(finder: Any, before: Any = importlib.machinery.PathFinder) -> None:
    """Put *finder* right before *before* on ``sys.meta_path``: a hook another tool put in
    front of the path finder (a tracing agent's) still sees every module first."""
    at = sys.meta_path.index(before) if before in sys.meta_path else 0
    sys.meta_path.insert(at, finder)


def install() -> None:
    """Load every ``kiro_crew`` module imported from now on without docstrings."""
    if _SUPPORTED and _Finder not in sys.meta_path:
        insert_finder(_Finder)
