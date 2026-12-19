"""The Runtime Fabric's noted copy of main's two app readers stays main's lines.

``declared_agents_fabric`` reads an app through ``_noted_declared_agents`` and
``_noted_app_agent_names`` so that main's ``manager_lookup._declared_agents`` and
``_app_agent_names`` carry no fabric line. With every ``note(...)`` statement taken
out, every ``manager.<name>`` read as ``<name>`` and the ``note`` argument dropped,
each copy is the main reader's body, so an edit to one without the other is red here.
"""

from __future__ import annotations

import ast
import inspect
import textwrap

from kiro_crew.apps import declared_agents_fabric, manager_lookup


def _is_note(stmt: ast.stmt) -> bool:
    return (
        isinstance(stmt, ast.Expr)
        and isinstance(stmt.value, ast.Call)
        and isinstance(stmt.value.func, ast.Name)
        and stmt.value.func.id == "note"
    )


def _without_notes(body: list[ast.stmt]) -> list[ast.stmt]:
    """*body* with every ``note(...)`` statement out, and a loop left empty by it."""
    kept = []
    for stmt in body:
        if _is_note(stmt):
            continue
        for field in ("body", "orelse"):
            inner = getattr(stmt, field, None)
            if isinstance(inner, list) and inner:
                setattr(stmt, field, _without_notes(inner))
        if isinstance(stmt, ast.For) and not stmt.body:
            continue
        kept.append(stmt)
    return kept


class _AsMain(ast.NodeTransformer):
    def visit_Attribute(self, node: ast.Attribute) -> ast.AST:
        self.generic_visit(node)
        if isinstance(node.value, ast.Name) and node.value.id == "manager":
            return ast.copy_location(ast.Name(id=node.attr, ctx=node.ctx), node)
        return node

    def visit_Call(self, node: ast.Call) -> ast.AST:
        self.generic_visit(node)
        if isinstance(node.func, ast.Name) and node.func.id.startswith("_noted_"):
            node.func.id = node.func.id[len("_noted") :]
            node.args = [a for a in node.args if not (isinstance(a, ast.Name) and a.id == "note")]
        return node


def _body(func: object, *, strip_notes: bool) -> str:
    tree = ast.parse(textwrap.dedent(inspect.getsource(func)))  # type: ignore[arg-type]
    fn = tree.body[0]
    assert isinstance(fn, ast.FunctionDef)
    body = fn.body[1:] if isinstance(fn.body[0], ast.Expr) else fn.body  # the docstring
    if strip_notes:
        body = [_AsMain().visit(stmt) for stmt in _without_notes(body)]
    return "\n".join(ast.dump(stmt) for stmt in body)


def test_the_noted_declared_agents_is_mains_reader_plus_notes():
    assert _body(declared_agents_fabric._noted_declared_agents, strip_notes=True) == _body(
        manager_lookup._declared_agents, strip_notes=False
    )


def test_the_noted_agent_names_is_mains_reader_plus_notes():
    assert _body(declared_agents_fabric._noted_app_agent_names, strip_notes=True) == _body(
        manager_lookup._app_agent_names, strip_notes=False
    )
