"""The fabric modules' copies of main's bodies stay equal to main's functions.

``chat_share_fabric`` and ``chat_runtime_sharing_fabric`` carry eleven of main's bodies
unchanged, copied only so they bind the fabric's names. A fix on main to one of
them would leave the copy behind with no test failing. Compared as ASTs, with
docstrings dropped, main's switch seam dropped (a leading ``if runtime_fabric_on():``
that hands the call to the fabric) and ``runtime_ownership.table()`` read as
``RUNTIME_OWNERSHIP`` (the one rewrite the copies carry).

Every other fabric function written from a main function (a partial copy, an
override, a twin that replaces main's call on the switch-on path) is bound to it by
the digest of main's own function at the main commit the twin was last reconciled
with, in ``runtime_fabric_twin_sources.tsv`` (a long function by the span the twin
copied). A twin written from a function of this branch's own is bound by that
function's switch-off digest in ``runtime_fabric_twin_own_sources.tsv``. The switch
guards prove only that the off side equals main, so main's edit of such a function
stays green there while the twin keeps main's old lines; this pin goes red until the
twin is re-read and the row re-pinned (``scripts/rf_switch_guards.py pin-twins``).
The contract: docs/system-specs/modules/platform-context.md#runtime-fabric-switch.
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
        "ChatSharePlacement._read_backend_settings",
        "ChatSharePlacement._read_confirmation",
        "ChatSharePlacement.replace_dead",
        "ChatSharePlacement.spawn_agent_env",
        "ChatSharePlacement.spawn_codex_external_sandbox",
        "ChatSharePlacement.spawn_forward_ssh",
        "ChatSharePlacement.spawn_kas_telemetry",
        "ChatSharePlacement.tree_kind",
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
        "runtime_ownership.table() reads. "
        f"({_script('rf_switch_guards_merge').SPEC})"
    )


# ── the functions a fabric twin was written from ───────────────────────────────


def _script(name: str) -> ModuleType:
    """A guard script by path, under the name its siblings load it by."""
    loaded = sys.modules.get(name)
    if loaded is not None:
        return loaded
    spec = importlib.util.spec_from_file_location(name, REPO / "scripts" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _guards() -> ModuleType:
    return _script("rf_switch_guards")


def _twins() -> ModuleType:
    return _script("rf_switch_guards_twins")


@functools.cache
def _shape():
    """How this clone judges the rows (``rf_switch_guards_twins.shape``), read once."""
    g = _guards()
    return _twins().shape(g._gm, REPO, g.load_data().MAIN_BASE)


@functools.cache
def _copies() -> dict[str, frozenset[str]]:
    return {m: frozenset(v) for m, v in getattr(_guards().load_data(), "SWITCH_COPIES", {}).items()}


_ROWS = _twins().read_table(REPO, own=False) + _twins().read_table(REPO, own=True)


@pytest.mark.parametrize("row", _ROWS, ids=[("own:" if r.own else "") + r.source for r in _ROWS])
def test_a_twins_source_is_the_function_it_was_written_from(row):
    """A main row reads main's own function at the main the tree holds (the first parent
    of CI's merge, the main a merge of main brought in), so main's edit is red at every
    shape and the branch's own edit never is. An own row reads the tree. Once this PR
    has landed, a row is judged only when the change edits its function, and must be
    re-pinned in that change (``rf_switch_guards_twins``)."""
    g, gt = _guards(), _twins()
    gone = gt.twins_gone(g, REPO, row)
    table = gt.OWN_TABLE if row.own else gt.MAIN_TABLE
    assert not gone, f"{', '.join(gone)} is gone: update its row in {table} ({g._gm.SPEC})"
    verdict = gt.judge(g, g._gm, REPO, row, _shape(), _copies().get(row.module, frozenset()))
    if verdict.skip:
        pytest.skip(verdict.why)
    assert verdict.ok, verdict.why
