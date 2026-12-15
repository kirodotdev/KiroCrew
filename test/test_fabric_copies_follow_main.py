"""The fabric modules' copies of main's bodies stay equal to main's functions.

``chat_share_fabric`` and ``chat_runtime_sharing_fabric`` carry six of main's bodies
unchanged, copied only so they bind the fabric's names. A fix on main to one of
them would leave the copy behind with no test failing. Compared as ASTs, with
docstrings dropped, main's switch seam dropped (a leading ``if runtime_fabric_on():``
that hands the call to the fabric), and ``runtime_ownership.table()`` read as
``RUNTIME_OWNERSHIP`` (the one rewrite the copies carry).
"""

from __future__ import annotations

import ast
import importlib
from pathlib import Path

import pytest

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
