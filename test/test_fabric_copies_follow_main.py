"""The fabric modules' copies of main's bodies stay equal to main's functions.

``chat_share_fabric`` and ``chat_runtime_sharing_fabric`` carry six of main's bodies
unchanged, copied only so they bind the fabric's names. A fix on main to one of
them would leave the copy behind with no test failing. Compared as ASTs, with
docstrings dropped, main's switch seam dropped (a leading ``if runtime_fabric_on():``
that hands the call to the fabric), and ``runtime_ownership.table()`` read as
``RUNTIME_OWNERSHIP`` (the one rewrite the copies carry).

Every other fabric function written from a main function (a partial copy, an
override, a twin that replaces main's call on the switch-on path) is bound to that
main function by its switch-off projection's digest, the one Guard 4 reads
(``scripts/rf_switch_guards.py``), pinned in ``runtime_fabric_twin_sources.tsv``.
The switch guards prove only that the off side equals main, so a merge of main that
edits such a function stays green there while the twin keeps main's old lines; this
pin goes red until the twin is re-read and the new digest pinned.
"""

from __future__ import annotations

import ast
import functools
import importlib
import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parents[1]

#: (main module, fabric module, dotted name in both).
_COPIES = [
    ("kiro_crew.providers.chat_share", "kiro_crew.providers.chat_share_fabric", name)
    for name in (
        "ChatSharePlacement._accept",
        "ChatSharePlacement._admit_joiner",
        "ChatSharePlacement._keep_unmounted_scratch",
        "ChatSharePlacement.replace_dead",
        "_settle_release",
    )
] + [
    (
        "kiro_crew.acp.chat_runtime_sharing",
        "kiro_crew.acp.chat_runtime_sharing_fabric",
        "per_session_fields",
    )
]


class _Normalise(ast.NodeTransformer):
    def visit_Call(self, node: ast.Call) -> ast.AST:
        func = node.func
        if (
            isinstance(func, ast.Attribute)
            and func.attr == "table"
            and isinstance(func.value, ast.Name)
            and func.value.id == "runtime_ownership"
            and not node.args
            and not node.keywords
        ):
            return ast.Name(id="RUNTIME_OWNERSHIP", ctx=ast.Load())
        return self.generic_visit(node)


def _is_seam(stmt: ast.stmt) -> bool:
    if not isinstance(stmt, ast.If) or stmt.orelse:
        return False
    test = stmt.test
    return (
        isinstance(test, ast.Call)
        and isinstance(test.func, ast.Name)
        and test.func.id == "runtime_fabric_on"
    )


def _body(module: str, dotted: str) -> str:
    path = Path(importlib.import_module(module).__file__ or "")
    scope: list[ast.stmt] = ast.parse(path.read_text(encoding="utf-8")).body
    node: ast.AST | None = None
    for part in dotted.split("."):
        node = next(
            n
            for n in scope
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and n.name == part
        )
        scope = node.body
    assert isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    body = list(node.body)
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
        body = body[1:]  # the docstring
    if body and _is_seam(body[0]):
        body = body[1:]  # main's one-line switch seam
    node.body = body
    node.decorator_list = []
    return ast.dump(_Normalise().visit(node), include_attributes=False)


@pytest.mark.parametrize(("main", "fabric", "name"), _COPIES, ids=[c[2] for c in _COPIES])
def test_the_fabric_copy_equals_mains_function(main, fabric, name):
    assert _body(fabric, name) == _body(main, name), (
        f"{fabric}.{name} no longer equals {main}.{name}. Main's function changed (or the "
        "copy did): carry main's change into the fabric's copy, keeping only its "
        "runtime_ownership.table() reads."
    )


# ── the main functions a fabric twin was written from ──────────────────────────

_TWIN_SOURCES = Path(__file__).with_name("runtime_fabric_twin_sources.tsv")


def _twin_rows() -> list[tuple[str, str, str]]:
    lines = _TWIN_SOURCES.read_text(encoding="utf-8").splitlines()[1:]
    return [(main, digest, twins) for main, digest, twins in (ln.split("\t") for ln in lines)]


@functools.cache
def _guards() -> ModuleType:
    loaded = sys.modules.get("rf_switch_guards")
    if loaded is not None:
        return loaded
    spec = importlib.util.spec_from_file_location(
        "rf_switch_guards", REPO / "scripts" / "rf_switch_guards.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["rf_switch_guards"] = module
    spec.loader.exec_module(module)
    return module


@functools.cache
def _switch_copies() -> dict[str, frozenset[str]]:
    return dict(getattr(_guards().load_data(), "SWITCH_COPIES", {}))


def _off_digest(module: str, qual: str, rev: str | None) -> str:
    """Guard 4's digest of ``module:qual`` with the switch folded off: from this tree,
    or from git at *rev*."""
    g = _guards()
    copies = _switch_copies()
    found = g._source_at(REPO if rev is None else None, rev, module)
    if found is None and rev is not None:
        pytest.skip(f"{module} is not readable at {rev} in this clone: the pin is not judged")
    assert found is not None, f"{module} is gone: drop or move its row in {_TWIN_SOURCES.name}"
    text = g.project(found[0], module, qual, frozenset(copies.get(module, ())), found[1])
    return str(g.digest_of(text))


_ROWS = _twin_rows()


@pytest.mark.parametrize(("main", "digest", "twins"), _ROWS, ids=[r[0] for r in _ROWS])
def test_a_twins_main_function_is_the_one_it_was_written_from(main, digest, twins):
    """In CI's merge into main the PR head's own function is judged (the merge's second
    parent, ``pr_head``), so main's later edit turns this red at the branch's next merge
    of main, where the twin is re-read. Every other shape judges the tree: a branch's
    own merge of main, whose second parent is main, a merge-queue squash and a plain
    commit."""
    from runtime_fabric_main_parent import pr_head, static_pin

    g = _guards()
    for twin in twins.split(","):
        twin_module, twin_qual = twin.split(":", 1)
        path = REPO / "src" / Path(*twin_module.split(".")).with_suffix(".py")
        tree = ast.parse(path.read_text(encoding="utf-8"))
        assert g.find_function(tree, twin_qual) is not None, f"{twin} is gone: update its row"
    module, qual = main.split(":", 1)
    rev = pr_head()
    ours = _off_digest(module, qual, rev)
    pin = digest if rev is not None else static_pin(ours, digest, f"{main} off digest")
    assert ours == pin, (
        f"{main} changed since {twins} was written from it (off digest {ours}, pinned "
        f"{digest}). Read main's change, carry it into each twin (or note why it does not "
        f"apply), then pin {ours} in test/{_TWIN_SOURCES.name}."
    )
