"""An agent call the run may skip is fenced by the plan preview, whatever its spelling.

``and`` / ``or``, a chained comparison and an ``assert`` message all skip a later part
at run time, just as a conditional expression does.

The graph pairs a phase's planned boxes with the steps that ran, by position, up to the
phase's first ``unknown`` node (``planModel.ts`` ``mergeNodes``). A call the run may
skip must therefore sit past such a fence, or every later box pairs with the step
after it. Each case runs its script through the real ``WorkflowRunner`` with a stub
agent and pairs the real ``plan_from_source`` boxes with the run's ``agent_started``
labels the way the graph does. Counts boxes; no clocks, no randomness.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from kiro_crew.workflows import preview
from kiro_crew.workflows.preview import plan_from_source
from kiro_crew.workflows.runner import WorkflowRunner
from kiro_crew.workflows.validate import validate


async def _agent(prompt: Any, _opts: dict) -> str:
    # A prompt that says "falsy" answers "", so an ``and`` after it skips its call.
    return "" if "falsy" in str(prompt) else "done"


def _ran(source: str) -> list[str]:
    runner = WorkflowRunner(agent_fn=_agent, audit=lambda *a, **k: None)
    res = asyncio.run(runner.run(source, run_id="wf_short_circuit", now="2026-01-01T00:00:00Z"))
    assert res.ok, res.error
    return [e.data["label"] for e in res.events if e.type == "agent_started"]


def _mispaired(nodes: list[dict], ran: list[str]) -> list[str]:
    """Every box the graph would pair wrongly: ordinal pairing up to the first fence."""
    fence = next((i for i, n in enumerate(nodes) if n["kind"] == "unknown"), len(nodes))
    wrong = []
    for i, node in enumerate(nodes[:fence]):
        if i >= len(ran):
            wrong.append(f"box {i} {node['label']!r} left 'planned' on a finished run")
        elif ran[i] != node["label"]:
            wrong.append(f"box {i} {node['label']!r} paired with the run's {ran[i]!r}")
    return wrong


def _script(lines: str) -> str:
    return (
        'META = {"name": "short-circuit"}\n\n'
        "async def workflow(ctx):\n"
        '    ctx.phase("Build")\n'
        f"{lines}"
        '    return await ctx.agent("package")\n'
    )


def _build_nodes(source: str) -> list[dict]:
    plan = plan_from_source(source)
    assert plan is not None
    return next(p["nodes"] for p in plan["phases"] if p["title"] == "Build")


CASES = {
    # The run skips "fix" in each of these.
    "or_skips_fix": '    ok = await ctx.agent("check")\n    fixed = ok or await ctx.agent("fix")\n',
    "and_skips_fix": (
        '    ok = await ctx.agent("check falsy", label="check")\n'
        '    fixed = ok and await ctx.agent("fix")\n'
    ),
    "inline_or_skips_fix": '    fixed = await ctx.agent("check") or await ctx.agent("fix")\n',
    "and_nested_in_or_skips_fix": (
        '    ok = await ctx.agent("check")\n    fixed = ok or (ok and await ctx.agent("fix"))\n'
    ),
    "chained_comparison_skips_fix": (
        '    ok = await ctx.agent("check falsy", label="check")\n'
        '    fixed = "" < ok < await ctx.agent("fix")\n'
    ),
    "assert_message_skips_fix": (
        '    ok = await ctx.agent("check")\n    assert ok, await ctx.agent("fix")\n'
    ),
    # The run takes "fix" here: the fence must not cost the boxes before it.
    "or_runs_fix": (
        '    ok = await ctx.agent("check falsy", label="check")\n'
        '    fixed = ok or await ctx.agent("fix")\n'
    ),
    # Controls.
    "conditional_expression": (
        '    ok = await ctx.agent("check")\n    fixed = ok if ok else await ctx.agent("fix")\n'
    ),
    "call_on_the_left_with_a_plain_default": (
        '    fixed = await ctx.agent("check") or "nothing to fix"\n'
    ),
}


@pytest.mark.parametrize("case", list(CASES))
def test_no_box_pairs_past_a_call_the_run_may_skip(case: str) -> None:
    source = _script(CASES[case])
    checked = validate(source)
    assert checked.ok, checked.errors
    nodes = _build_nodes(source)
    ran = _ran(source)
    wrong = _mispaired(nodes, ran)
    assert wrong == [], f"{len(wrong)} wrong box(es): {wrong}; plan={nodes}; run={ran}"


def test_the_first_operand_always_runs_so_its_box_stays_before_the_fence() -> None:
    nodes = _build_nodes(_script(CASES["inline_or_skips_fix"]))
    assert [(n["kind"], n["label"], n["certain"]) for n in nodes] == [
        ("agent", "check", True),
        ("unknown", "if", False),
        ("agent", "fix", False),
        ("agent", "package", True),
    ]


def test_an_operand_that_starts_no_work_draws_no_fence() -> None:
    nodes = _build_nodes(_script('    where = ctx.args.get("where") or "here"\n'))
    assert [(n["kind"], n["label"]) for n in nodes] == [("agent", "package")]


def test_nested_and_or_is_walked_once_per_level(monkeypatch: pytest.MonkeyPatch) -> None:
    # Each nesting level adds a fixed amount of walking; re-walking a level's subtree to
    # decide its fence would make the walk grow with depth times size.
    walked = 0
    real = preview._Planner._visit_expr

    def counting(self: Any, node: Any, *, certain: bool) -> None:
        nonlocal walked
        walked += 1
        real(self, node, certain=certain)

    monkeypatch.setattr(preview._Planner, "_visit_expr", counting)

    def walks(depth: int) -> int:
        nonlocal walked
        walked = 0
        expr = 'await ctx.agent("fix")'
        for _ in range(depth):
            expr = f"(ok or {expr})"
        assert plan_from_source(_script(f"    fixed = {expr}\n")) is not None
        return walked

    assert walks(80) < 3 * walks(40)
