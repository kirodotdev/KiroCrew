"""Where ``tool_permission`` answers the wire: a source pin with no behavioural equivalent.

Kept as a pin: no behaviour test can see a FUTURE answer path that bypasses the
ladder. The surfaces' own suites pin that their modules hold none.
"""

from __future__ import annotations

import ast
from pathlib import Path

from kiro_crew import llm_helpers, tool_permission


def _wire_calls(path) -> list[tuple[str, str]]:
    """``(enclosing class.function, called name)`` for every answer-shaped call in *path*."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: list[tuple[str, str]] = []

    def visit(node: ast.AST, scope: str) -> None:
        for child in ast.iter_child_nodes(node):
            inner = scope
            if isinstance(child, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                inner = f"{scope}.{child.name}" if scope else child.name
            if isinstance(child, ast.Call):
                func = child.func
                name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
                # Any ``.allow(`` / ``.refuse(`` is the port's answer unless it asks a
                # stage, so an alias such as ``w = ask.wire`` cannot hide one.
                on_wire = isinstance(func, ast.Attribute) and (
                    ast.unparse(func.value) not in _STAGE_RECEIVERS
                )
                if name in _ANSWER_CALLS or (on_wire and name in _WIRE_ANSWERS):
                    found.append((scope, name))
            visit(child, inner)

    visit(tree, "")
    return found


_ANSWER_CALLS = frozenset({"approve_tool", "reject_tool", "_steer_host_deny"})
_WIRE_ANSWERS = frozenset({"allow", "refuse"})
# The ladder's stages that also expose ``refuse``: a floor and the interject.
_STAGE_RECEIVERS = frozenset({"floor", "policy.interject"})
_SRC = Path(__file__).resolve().parents[1] / "src" / "kiro_crew"


def test_the_ladder_answers_the_wire_in_exactly_one_adapter():
    assert sorted(_wire_calls(_SRC / "tool_permission.py")) == [
        ("AcpWire.allow", "approve_tool"),
        ("AcpWire.refuse", "_steer_host_deny"),
        ("AcpWire.refuse", "reject_tool"),
        ("_allow", "allow"),
        ("_refuse", "refuse"),
    ]
    assert tool_permission._steer_host_deny is llm_helpers._steer_host_deny
