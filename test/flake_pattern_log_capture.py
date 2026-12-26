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
membership check on ``caplog.text`` or a read through a helper.

A COUNT is held to more: an exact count or an upper bound (``len(...) == 3``,
``sum(...) <= 1``) of records must be narrowed by the record's logger name
(``r.name``, ``t[0]`` of a record tuple). A level or a message filter alone does not
do: another component that logs at that level, or the same text from the same code
an earlier test left running, adds one and the count is off by one. A count of
``caplog.messages`` cannot name a logger, so it is counted too. The filter may sit in
a list bound to a name first, ``warnings = [r for r in caplog.records if ...]`` then
``assert len(warnings) == 3``; the binding is followed within one function. Known
misses: a capture read through a helper or an alias, a name bound more than once in a
function (the last binding before the assertion is not tracked; any binding over the
capture is read), and a positional read such as ``caplog.records[0]``. A deliberate
worker-wide assertion carries ``# flake-ok: <reason>``. The detector takes the
ratchet's parsed module (``asserts``, ``writes``, ``enclosing_function``); the
ratchet owns counting and runs the cases kept here.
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


def _reads_the_logger(expr: ast.AST, records: frozenset[str], first: frozenset[str]) -> bool:
    """*expr* reads a record's logger name: ``r.name``, ``t[0]`` of a record tuple, or
    the first name a record tuple was unpacked into."""
    for node in ast.walk(expr):
        if isinstance(node, ast.Attribute) and node.attr == "name":
            if isinstance(node.value, ast.Name) and node.value.id in records:
                return True
        if (
            isinstance(node, ast.Subscript)
            and isinstance(node.value, ast.Name)
            and node.value.id in records
            and isinstance(node.slice, ast.Constant)
            and node.slice.value == 0
        ):
            return True
        if isinstance(node, ast.Name) and node.id in first:
            return True
    return False


def _comprehension(node: ast.AST) -> tuple[ast.comprehension, frozenset[str]] | None:
    """The one generator of a comprehension over the whole capture, with its names."""
    if not isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
        return None
    if len(node.generators) != 1 or not _is_capture(node.generators[0].iter):
        return None
    comp = node.generators[0]
    return comp, frozenset(n.id for n in ast.walk(comp.target) if isinstance(n, ast.Name))


def _count_unscoped(node: ast.AST, *, predicate: bool = False) -> bool:
    """*node* is the whole capture, or one comprehension over it that never reads a
    record's logger name: a count of it is off by one when anything else logs."""
    if _is_capture(node):
        return True
    found = _comprehension(node)
    if found is None:
        return False
    comp, records = found
    first: frozenset[str] = frozenset()
    if isinstance(comp.target, ast.Tuple) and comp.target.elts:
        head = comp.target.elts[0]
        if isinstance(head, ast.Name):
            first = frozenset({head.id})
    checks = [*comp.ifs, node.elt] if predicate else list(comp.ifs)
    return not any(_reads_the_logger(check, records, first) for check in checks)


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


def _bound(node: ast.AST, bindings: dict[str, list[ast.AST]]) -> list[ast.AST]:
    """*node*, or what a plain name in the same function was bound to over the capture."""
    if isinstance(node, ast.Name) and node.id in bindings:
        return bindings[node.id]
    return [node]


def _counted(node: ast.AST, bindings: dict[str, list[ast.AST]], *, zero: bool) -> bool:
    """``len(<capture or a comprehension over it>)`` or ``sum(<...> for r in <capture>)``.

    A count compared with ``0`` is an emptiness claim and keeps that rule (a level-only
    filter); any other count must read the logger name.
    """
    if not (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in ("len", "sum")
        and len(node.args) == 1
        and not node.keywords
    ):
        return False
    for arg in _bound(node.args[0], bindings):
        predicate = (
            node.func.id == "sum"
            and isinstance(arg, ast.GeneratorExp)
            and not isinstance(arg.elt, ast.Constant)
        )
        if zero and _unscoped(arg, predicate=predicate):
            return True
        if not zero and _count_unscoped(arg, predicate=predicate):
            return True
    return False


def _is_zero(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and node.value == 0 and not isinstance(node.value, bool)


def _claims_a_worker_wide_count(test: ast.AST, bindings: dict[str, list[ast.AST]]) -> bool:
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        inner = test.operand
        if any(_unscoped(n) for n in _bound(inner, bindings)):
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
        (_empty(right) and any(_unscoped(n) for n in _bound(left, bindings)))
        or (_empty(left) and any(_unscoped(n) for n in _bound(right, bindings)))
    ):
        return True
    # An exact count, or an upper bound on one: a stray record breaks both. A lower
    # bound (``>= 1``) is not counted, because a stray record cannot make it fail.
    if isinstance(op, (ast.Eq, ast.Lt, ast.LtE)) and _counted(left, bindings, zero=_is_zero(right)):
        return True
    return isinstance(op, (ast.Eq, ast.Gt, ast.GtE)) and _counted(
        right, bindings, zero=_is_zero(left)
    )


def _bindings_by_function(module) -> dict[ast.AST | None, dict[str, list[ast.AST]]]:
    """function -> name -> the comprehensions over the capture bound to that name."""
    found: dict[ast.AST | None, dict[str, list[ast.AST]]] = {}
    for node in module.writes:
        if not (isinstance(node, ast.Assign) and len(node.targets) == 1):
            continue
        target = node.targets[0]
        if isinstance(target, ast.Name) and _comprehension(node.value) is not None:
            scope = module.enclosing_function(node)
            found.setdefault(scope, {}).setdefault(target.id, []).append(node.value)
    return found


def k25_unscoped_log_capture(module) -> Iterable[ast.AST]:
    bindings = _bindings_by_function(module)
    for node in module.asserts:
        in_scope = bindings.get(module.enclosing_function(node), {})
        if _claims_a_worker_wide_count(node.test, in_scope):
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
        # A count narrowed by level or message only, inline or bound to a name first.
        "def test_x(caplog):\n"
        "    assert len([r for r in caplog.records if 'boom' in r.getMessage()]) == 1\n",
        "def test_x(caplog):\n    assert sum('boom' in r.message for r in caplog.records) == 1\n",
        "def test_x(caplog):\n    assert len([m for m in caplog.messages if 'boom' in m]) == 1\n",
        "def test_x(caplog):\n"
        "    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]\n"
        "    assert len(warnings) == 3\n",
        "def test_x(caplog):\n"
        "    late = [r for r in caplog.records if 'given up' in r.getMessage()]\n"
        "    assert len(late) == 1\n",
        "def test_x(caplog):\n"
        "    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]\n"
        "    assert not errors\n",
    ),
    # Scoped by logger name (a count) or by message (an emptiness claim), a membership
    # check, a lower bound, a read through a helper, and a positional read (a known
    # miss); a name bound in another function is not followed.
    "def test_x(caplog):\n"
    "    assert [r for r in caplog.records if r.name == 'kiro_crew.run'] == []\n"
    "    assert not [r for r in caplog.records if 'boom' in r.getMessage()]\n"
    "    assert not any(r.levelno >= ERROR and r.name == LOGGER for r in caplog.records)\n"
    "    assert sum(r.name == LOGGER for r in caplog.records) == 1\n"
    "    assert len([r for r in caplog.records if r.name == LOG and 'boom' in r.msg]) == 1\n"
    "    assert len([m for n, _l, m in caplog.record_tuples if n == LOGGER]) == 2\n"
    "    assert len([r for r in caplog.records if 'boom' in r.getMessage()]) == 0\n"
    "    mine = [r for r in caplog.records if r.name == LOGGER]\n"
    "    assert len(mine) == 2\n"
    "    quiet = [r for r in caplog.records if 'boom' in r.getMessage()]\n"
    "    assert not quiet\n"
    "    assert [t for t in caplog.record_tuples if t[0] == 'kiro_crew.run'] == []\n"
    "    assert 'boom' not in caplog.text\n"
    "    assert len(caplog.records) >= 1\n"
    "    assert caplog.records\n"
    "    assert _run_log(caplog) == []\n"
    "    assert caplog.records[0].levelno == logging.WARNING\n"
    "def test_y(caplog):\n"
    "    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]\n"
    "    assert warnings\n"
    "def test_z(caplog):\n"
    "    assert len(warnings) == 3\n",
)
