"""``fabric_runtime_wire.await_busy_reader`` keeps main's window loop.

The copy is ``transport_framing.await_under_no_progress_bound``'s ``try: while True:``
loop with three differences: main's ``window = bound_secs`` is inlined, a
``started = time.monotonic()`` line comes before the loop, and a busy-probe block
(``left = ...`` and ``if left > 0:``) sits before ``task.cancel(); return False``.
A fix on main to that loop would leave the copy behind with no test failing.
Compared as ASTs read from the source files, so it imports neither module.
"""

from __future__ import annotations

import ast
from pathlib import Path

_ACP = Path(__file__).resolve().parents[1] / "src" / "kiro_crew" / "acp"


def _function(path: Path, name: str) -> ast.AsyncFunctionDef:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == name)


def _assigns(stmt: ast.stmt, target: str) -> bool:
    return (
        isinstance(stmt, ast.Assign)
        and len(stmt.targets) == 1
        and isinstance(stmt.targets[0], ast.Name)
        and stmt.targets[0].id == target
    )


def _is_probe(stmt: ast.stmt) -> bool:
    if _assigns(stmt, "left"):
        return True
    return isinstance(stmt, ast.If) and any(
        isinstance(n, ast.Name) and n.id == "left" for n in ast.walk(stmt.test)
    )


class _DropProbe(ast.NodeTransformer):
    def generic_visit(self, node: ast.AST) -> ast.AST:
        for field in ("body", "orelse", "finalbody"):
            stmts = getattr(node, field, None)
            if isinstance(stmts, list):
                setattr(node, field, [s for s in stmts if not _is_probe(s)])
        return super().generic_visit(node)


class _InlineWindow(ast.NodeTransformer):
    def visit_Name(self, node: ast.Name) -> ast.AST:
        if node.id == "window":
            return ast.Name(id="bound_secs", ctx=node.ctx)
        return node


def _loop(fn: ast.AsyncFunctionDef, setup: str) -> ast.Try:
    """The function's last ``try:`` statement, which the *setup* assignment precedes."""
    index = max(i for i, s in enumerate(fn.body) if isinstance(s, ast.Try))
    assert index > 0 and _assigns(
        fn.body[index - 1], setup
    ), f"{fn.name}: the loop is no longer preceded by `{setup} = ...`"
    loop = fn.body[index]
    assert isinstance(loop, ast.Try)
    return loop


def test_the_busy_reader_loop_equals_mains_window_loop():
    main = _function(_ACP / "transport_framing.py", "await_under_no_progress_bound")
    copy = _function(_ACP / "fabric_runtime_wire.py", "await_busy_reader")
    expected = ast.dump(_InlineWindow().visit(_loop(main, "window")), include_attributes=False)
    got = ast.dump(_DropProbe().visit(_loop(copy, "started")), include_attributes=False)
    assert got == expected, (
        "fabric_runtime_wire.await_busy_reader no longer equals "
        "transport_framing.await_under_no_progress_bound's window loop. Main's loop "
        "changed (or the copy did): carry main's change into the copy, keeping only "
        "its `started` line and its busy-probe block."
    )
