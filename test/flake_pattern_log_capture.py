"""The K25 unscoped-log-capture detector of ``test_flake_pattern_ratchet.py``.

An assertion that pytest's whole ``caplog`` capture is empty, or holds exactly or at
most N records, with nothing narrowing it but a level: ``assert caplog.records == []``,
``assert not caplog.text``, ``assert not [r for r in caplog.records if r.levelno >=
logging.WARNING]``, ``assert len(caplog.records) == 1``. The capture handler sits on
the root logger, so it receives what EVERY logger in the worker propagates during the
test; ``caplog.at_level(level, logger=...)`` sets levels and narrows nothing. A record
another test caused then fails a test that has nothing to do with it: a task an
earlier test left with its exception unretrieved is logged at ERROR, as "Task
exception was never retrieved", during whichever test is running when the collector
reclaims it. A filter that reads anything about a record besides its level (its
logger name, its message) scopes the assertion and does not match, nor does a
membership check on ``caplog.text`` or a read through a helper. Known misses: a
capture read through a helper or an alias, and a positional read such as
``caplog.records[0]``. A deliberate worker-wide assertion carries
``# flake-ok: <reason>``. The detector takes the ratchet's parsed module
(``asserts``); the ratchet owns counting and runs the cases kept here.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable

K25_TRIGGERS = ("caplog",)

_CAPTURE_FIELDS = frozenset({"records", "text", "messages", "record_tuples"})
_LEVEL_FIELDS = frozenset({"levelno", "levelname"})
_LEVEL_NAMES = frozenset(
    {"NOTSET", "DEBUG", "INFO", "WARN", "WARNING", "ERROR", "CRITICAL", "FATAL"}
)


def _is_capture(node: ast.AST) -> bool:
    """``caplog.records`` (``text``, ``messages``, ``record_tuples``) or
    ``caplog.get_records(...)``: the whole capture, unfiltered."""
    if isinstance(node, ast.Call):
        node = node.func
        if not (isinstance(node, ast.Attribute) and node.attr == "get_records"):
            return False
    elif not (isinstance(node, ast.Attribute) and node.attr in _CAPTURE_FIELDS):
        return False
    return isinstance(node.value, ast.Name) and node.value.id == "caplog"


def _reads_only_the_level(expr: ast.AST, records: frozenset[str]) -> bool:
    """*expr* reads nothing about a record named in *records* but its level."""
    for node in ast.walk(expr):
        if isinstance(node, (ast.Call, ast.Subscript)):
            return False
        if isinstance(node, ast.Attribute):
            owner = node.value
            if isinstance(owner, ast.Name) and owner.id in records:
                if node.attr not in _LEVEL_FIELDS:
                    return False
            elif not (isinstance(owner, ast.Name) and owner.id == "logging"):
                return False
        elif isinstance(node, ast.Name):
            if node.id not in records and node.id not in _LEVEL_NAMES and node.id != "logging":
                return False
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if node.value not in _LEVEL_NAMES:
                return False
    return True


def _unscoped(node: ast.AST, *, predicate: bool = False) -> bool:
    """*node* is the whole capture, or one comprehension over it whose filter (and,
    with *predicate*, whose element) reads only a record's level."""
    if _is_capture(node):
        return True
    if not isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
        return False
    if len(node.generators) != 1 or not _is_capture(node.generators[0].iter):
        return False
    comp = node.generators[0]
    records = frozenset(n.id for n in ast.walk(comp.target) if isinstance(n, ast.Name))
    checks = [*comp.ifs, node.elt] if predicate else list(comp.ifs)
    return all(_reads_only_the_level(check, records) for check in checks)


def _empty(node: ast.AST) -> bool:
    if isinstance(node, (ast.List, ast.Tuple)) and not node.elts:
        return True
    return isinstance(node, ast.Constant) and node.value == "" and isinstance(node.value, str)


def _counted(node: ast.AST) -> bool:
    """``len(<unscoped>)`` or ``sum(<level-only> for r in <capture>)``."""
    if not (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in ("len", "sum")
        and len(node.args) == 1
        and not node.keywords
    ):
        return False
    arg = node.args[0]
    predicate = (
        node.func.id == "sum"
        and isinstance(arg, ast.GeneratorExp)
        and not isinstance(arg.elt, ast.Constant)
    )
    return _unscoped(arg, predicate=predicate)


def _claims_a_worker_wide_count(test: ast.AST) -> bool:
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        inner = test.operand
        if _unscoped(inner):
            return True
        return (
            isinstance(inner, ast.Call)
            and isinstance(inner.func, ast.Name)
            and inner.func.id == "any"
            and len(inner.args) == 1
            and _unscoped(inner.args[0], predicate=True)
        )
    if not (isinstance(test, ast.Compare) and len(test.ops) == 1):
        return False
    op, left, right = test.ops[0], test.left, test.comparators[0]
    if isinstance(op, ast.Eq) and (
        (_empty(right) and _unscoped(left)) or (_empty(left) and _unscoped(right))
    ):
        return True
    # An exact count, or an upper bound on one: a stray record breaks both. A lower
    # bound (``>= 1``) is not counted, because a stray record cannot make it fail.
    if isinstance(op, (ast.Eq, ast.Lt, ast.LtE)) and _counted(left):
        return True
    return isinstance(op, (ast.Eq, ast.Gt, ast.GtE)) and _counted(right)


def k25_unscoped_log_capture(module) -> Iterable[ast.AST]:
    for node in module.asserts:
        if _claims_a_worker_wide_count(node.test):
            yield node


K25_CASES: tuple[tuple[str, ...], str] = (
    (
        "def test_x(caplog):\n    assert caplog.records == []\n",
        "def test_x(caplog):\n    assert not caplog.records\n",
        "def test_x(caplog):\n    assert caplog.text == ''\n",
        "def test_x(caplog):\n    assert [] == caplog.messages\n",
        "def test_x(caplog):\n"
        "    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []\n",
        "def test_x(caplog):\n    assert not [r for r in caplog.records if r.levelname == 'ERROR']\n",
        "def test_x(caplog):\n    assert not any(r.levelno >= WARNING for r in caplog.records)\n",
        "def test_x(caplog):\n    assert len(caplog.records) == 1\n",
        "def test_x(caplog):\n"
        "    assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == 1\n",
        "def test_x(caplog):\n"
        "    assert sum(1 for r in caplog.records if r.levelno >= logging.ERROR) == 0\n",
        "def test_x(caplog):\n    assert len(caplog.get_records('call')) <= 2\n",
    ),
    # Scoped by logger name or by message, a membership check, a lower bound, a
    # read through a helper, and a positional read (a known miss).
    "def test_x(caplog):\n"
    "    assert [r for r in caplog.records if r.name == 'kiro_crew.run'] == []\n"
    "    assert not [r for r in caplog.records if 'boom' in r.getMessage()]\n"
    "    assert not any(r.levelno >= ERROR and r.name == LOGGER for r in caplog.records)\n"
    "    assert sum('boom' in r.message for r in caplog.records) == 1\n"
    "    assert [t for t in caplog.record_tuples if t[0] == 'kiro_crew.run'] == []\n"
    "    assert 'boom' not in caplog.text\n"
    "    assert len(caplog.records) >= 1\n"
    "    assert caplog.records\n"
    "    assert _run_log(caplog) == []\n"
    "    assert caplog.records[0].levelno == logging.WARNING\n",
)
