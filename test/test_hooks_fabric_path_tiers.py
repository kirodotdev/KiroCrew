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
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import hooks, hooks_fabric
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
    own = [s for s in _body(copy) if not isinstance(s, ast.ImportFrom)]
    assert _dump([_AsMain().visit(s) for s in own]) == _dump(_body(tier))


def _rows() -> tuple[Any, Any]:
    """The two GATE_TIERS rows the fabric anchors: the sensitive-path rule, param-paths."""
    rule = next(r for t in hooks.GATE_TIERS for r in t.rules if r.name == "sensitive-path")
    tier = next(t for t in hooks.GATE_TIERS if t.name == "param-paths")
    return rule.check, tier.judge


def _facts(path: str) -> SimpleNamespace:
    call = SimpleNamespace(raw_params={"path": path}, names_fetch_url=lambda _t: False)
    return SimpleNamespace(
        call=call, exempt_command=None, exempt_identity=None, judged_normalized=None
    )


def test_off_each_row_is_mains_function_with_the_same_arguments(monkeypatch) -> None:
    from kiro_crew import edition_locks

    monkeypatch.setattr(edition_locks, "runtime_fabric_on", lambda document=None: False)
    rule, tier = _rows()
    secret = str(Path.home() / ".ssh" / "id_rsa")
    assert rule(_facts(secret), secret) == hooks._rule_sensitive_path(_facts(secret), secret)
    assert rule(_facts(secret), secret)
    assert tier(_facts(secret), None) == hooks._tier_param_paths(_facts(secret), None)
    assert tier(_facts(secret), None) is not None
    assert rule(_facts("/tmp/x"), "/tmp/x") is None and tier(_facts("/tmp/x"), None) is None


_PROBE = """
import os, sys
from kiro_crew.hooks import HookManager, ToolCall
secret = os.path.expanduser("~/.ssh/id_rsa")
gate = HookManager()
gate.judge(ToolCall(title="Editing " + secret))
verdict = gate.judge(ToolCall(title="Editing notes", raw_params={"path": secret}))
assert verdict.tier == "param-paths", verdict
print("kiro_crew.hooks_fabric" in sys.modules)
"""


def test_off_a_judge_call_loads_no_fabric_module(tmp_path):
    import os
    import subprocess
    import sys

    from kiro_crew.edition_locks import RUNTIME_FABRIC_ENV
    from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

    env = {**os.environ, RUNTIME_FABRIC_ENV: "0", "KIROCREW_HOME": str(tmp_path)}
    out = subprocess.run(
        [sys.executable, "-c", _PROBE],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=True,
    )
    assert out.stdout.strip() == "False"


def test_on_each_row_returns_what_the_fabric_copy_returns(monkeypatch):
    from kiro_crew import edition_locks

    monkeypatch.setattr(edition_locks, "runtime_fabric_on", lambda document=None: True)
    sentinel = object()
    monkeypatch.setattr(
        hooks_fabric, "rule_sensitive_path", lambda facts, target: (sentinel, target)
    )
    monkeypatch.setattr(hooks_fabric, "tier_param_paths", lambda facts, tier: (sentinel, tier))
    rule, tier = _rows()
    assert rule(_facts("/tmp/x"), "t") == (sentinel, "t")
    assert tier(_facts("/tmp/x"), "tier") == (sentinel, "tier")
