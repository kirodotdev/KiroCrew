"""The tool gate's two path tiers: main's function off, main's plus the anchor on.

The ``sensitive-path`` rule and the ``param-paths`` tier of ``hooks.GATE_TIERS`` read
the Runtime Fabric switch first and, on, hand the call to ``hooks_fabric``, which runs
main's tier and then judges a KAS built-in's path again against the session's folder.
The fabric repeats only main's exemption condition, pinned here to main's own.
"""

from __future__ import annotations

import ast
import inspect
import textwrap
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from kiro_crew import hooks, hooks_fabric
from kiro_crew.hook_runtime import gate_tiers


def _exemption_of_main() -> str:
    """The condition main's ``_rule_sensitive_path`` judges a target under."""
    fn = ast.parse(textwrap.dedent(inspect.getsource(gate_tiers._rule_sensitive_path))).body[0]
    ret = fn.body[-1]  # type: ignore[attr-defined]
    assert isinstance(ret, ast.Return) and isinstance(ret.value, ast.IfExp)
    return ast.dump(ret.value.test)


def _exemption_of_fabric() -> str:
    """The fabric's skip condition, negated back into main's form."""
    fn = ast.parse(textwrap.dedent(inspect.getsource(hooks_fabric.rule_sensitive_path))).body[0]
    skip = next(
        s
        for s in fn.body  # type: ignore[attr-defined]
        if isinstance(s, ast.If)
        and isinstance(s.test, ast.BoolOp)
        and isinstance(s.test.values[0], ast.Compare)
    )
    first, second = skip.test.values  # type: ignore[attr-defined]
    assert isinstance(first, ast.Compare) and isinstance(first.ops[0], ast.In)
    as_main = ast.BoolOp(
        op=ast.And(),
        values=[
            ast.Compare(left=first.left, ops=[ast.NotIn()], comparators=first.comparators),
            ast.UnaryOp(op=ast.Not(), operand=second),
        ],
    )
    return ast.dump(as_main)


def test_the_fabric_skips_exactly_the_targets_main_exempts() -> None:
    """The anchored check keeps main's exemptions: the one condition it repeats."""
    assert _exemption_of_fabric() == _exemption_of_main()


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
