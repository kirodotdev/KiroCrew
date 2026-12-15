"""The tool gate's two path tiers: main's lines off, the anchored copy on.

``gate_tiers._rule_sensitive_path`` and ``gate_tiers._tier_param_paths`` read the
Runtime Fabric switch first and, on, hand the call to ``hooks_fabric``, whose copy
also judges a KAS built-in's relative path against the session's folder. With
``hooks.<name>`` read as ``<name>`` and the anchor argument dropped, each copy is
the tier's own body after its switch read, so the two cannot drift apart.
"""

from __future__ import annotations

import ast
import inspect
import textwrap

import pytest

from kiro_crew import hooks_fabric
from kiro_crew.hook_runtime import gate_tiers


class _AsMain(ast.NodeTransformer):
    def visit_Attribute(self, node: ast.Attribute) -> ast.AST:
        self.generic_visit(node)
        if isinstance(node.value, ast.Name) and node.value.id == "hooks":
            return ast.copy_location(ast.Name(id=node.attr, ctx=node.ctx), node)
        return node

    def visit_Call(self, node: ast.Call) -> ast.AST:
        self.generic_visit(node)
        if isinstance(node.func, ast.Name) and node.func.id == "sensitive_path_refusal":
            node.args = [a for a in node.args if not isinstance(a, ast.Starred)]
        return node


def _body(func: object) -> list[ast.stmt]:
    fn = ast.parse(textwrap.dedent(inspect.getsource(func))).body[0]  # type: ignore[arg-type]
    assert isinstance(fn, ast.FunctionDef)
    return fn.body[1:] if isinstance(fn.body[0], ast.Expr) else fn.body


def _dump(body: list[ast.stmt]) -> str:
    return "\n".join(ast.dump(stmt) for stmt in body)


@pytest.mark.parametrize(
    ("tier", "copy"),
    [
        (gate_tiers._rule_sensitive_path, hooks_fabric.rule_sensitive_path),
        (gate_tiers._tier_param_paths, hooks_fabric.tier_param_paths),
    ],
    ids=["rule_sensitive_path", "tier_param_paths"],
)
def test_the_on_copy_is_the_tiers_own_lines_plus_the_anchor(tier, copy):
    seam, switched, *mains = _body(tier)
    assert isinstance(seam, ast.ImportFrom) and seam.module == "kiro_crew.edition_locks"
    assert isinstance(switched, ast.If)
    own = [s for s in _body(copy) if not isinstance(s, ast.ImportFrom)]
    assert _dump([_AsMain().visit(s) for s in own]) == _dump(mains)
