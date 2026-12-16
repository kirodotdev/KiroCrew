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


_PROBE = """
import sys
from types import SimpleNamespace
import kiro_crew.hooks  # binds the tiers' late names, as the gate does
from kiro_crew.hook_runtime import gate_tiers
call = SimpleNamespace(raw_params={}, names_fetch_url=lambda _t: False)
facts = SimpleNamespace(call=call, exempt_command=None, exempt_identity=None, judged_normalized=None)
assert gate_tiers._rule_sensitive_path(facts, "/tmp/x") is None
assert gate_tiers._tier_param_paths(facts, None) is None
print("kiro_crew.hooks_fabric" in sys.modules)
"""


def test_off_the_two_tiers_load_no_fabric_module(tmp_path):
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


def test_on_the_two_tiers_return_what_the_fabric_copy_returns(monkeypatch):
    from kiro_crew import edition_locks

    monkeypatch.setattr(edition_locks, "runtime_fabric_on", lambda document=None: True)
    sentinel = object()
    monkeypatch.setattr(
        hooks_fabric, "rule_sensitive_path", lambda facts, target: (sentinel, target)
    )
    monkeypatch.setattr(hooks_fabric, "tier_param_paths", lambda facts, tier: (sentinel, tier))
    assert edition_locks.runtime_fabric_gate() is hooks_fabric
    assert gate_tiers._rule_sensitive_path(None, "t") == (sentinel, "t")  # type: ignore[arg-type]
    assert gate_tiers._tier_param_paths(None, "tier") == (sentinel, "tier")  # type: ignore[arg-type]
