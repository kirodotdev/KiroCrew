"""An agent call behind ``and`` / ``or`` may not run, so the preview must fence it.

The module docstring of ``workflows/preview.py`` and the spec (workflows.md, "Plan
preview and the graph view") say a construct that may not run contributes one
``unknown`` node, and ``planModel.ts`` stops ordinal pairing at that fence. A
conditional expression is fenced; the same choice written ``ok or await
ctx.agent(...)`` is not, so on a run that skips the call every later box in the
phase pairs with the wrong step and the last one stays "planned" on a finished run.

Each case runs the script through the real ``WorkflowRunner`` with a stub agent and
checks the plan against the run's ``agent_started`` events. Counts boxes; no clocks.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from kiro_crew.workflows.preview import plan_from_source
from kiro_crew.workflows.runner import WorkflowRunner
from kiro_crew.workflows.validate import validate


async def _answer(prompt: Any, _opts: dict) -> str:
    # "check" answers falsy when its prompt says so, so ``and`` skips the next call.
    return "" if "falsy" in str(prompt) else "done"


def _run_labels(source: str) -> list[str]:
    res = asyncio.run(
        WorkflowRunner(agent_fn=_answer, audit=lambda *a, **k: None).run(
            source, run_id="wf_preview_boolop", now="2026-12-01T00:00:00Z"
        )
    )
    assert res.ok, res.error
    return [e.data["label"] for e in res.events if e.type == "agent_started"]


def _paired_wrong(nodes: list[dict], actual: list[str]) -> list[str]:
    """planModel.ts mergeNodes: pair up to the first unknown node, by position.

    website/src/test/workflowPlanModel.test.ts pins the same rule on the TypeScript side.
    """
    fence = next((i for i, n in enumerate(nodes) if n["kind"] == "unknown"), len(nodes))
    prefix = [n["label"] for n in nodes[:fence]]
    wrong = []
    for i, label in enumerate(prefix):
        if i >= len(actual):
            wrong.append(f"box {i} {label!r} drawn planned on a finished run; it never ran")
        elif actual[i] != label:
            wrong.append(f"box {i} {label!r} paired with the run's {actual[i]!r}")
    return wrong


def _script(line: str) -> str:
    return (
        'META = {"name": "p"}\n\nasync def workflow(ctx):\n'
        '    ctx.phase("Build")\n'
        f"{line}"
        '    return await ctx.agent("package")\n'
    )


CASES = {
    # Failing on the pin: the guarded call is skipped by this run.
    "or_skips_fix": (
        '    ok = await ctx.agent("check")\n' '    fixed = ok or await ctx.agent("fix")\n'
    ),
    "and_skips_fix": (
        '    ok = await ctx.agent("check falsy", label="check")\n'
        '    fixed = ok and await ctx.agent("fix")\n'
    ),
    "or_inline_call_skips_fix": (
        '    fixed = await ctx.agent("check") or await ctx.agent("fix")\n'
    ),
    "nested_and_inside_or_skips_fix": (
        '    ok = await ctx.agent("check")\n' '    fixed = ok or (ok and await ctx.agent("fix"))\n'
    ),
    # Already right on the pin.
    "conditional_expression_is_fenced": (
        '    ok = await ctx.agent("check")\n' '    fixed = ok if ok else await ctx.agent("fix")\n'
    ),
    "agent_on_the_left_with_a_plain_default": (
        '    fixed = await ctx.agent("check") or "nothing to fix"\n'
    ),
}


@pytest.mark.parametrize("case", list(CASES))
def test_plan_never_pairs_a_box_past_a_call_that_may_be_skipped(case: str) -> None:
    source = _script(CASES[case])
    checked = validate(source)
    assert checked.ok, checked.errors
    plan = plan_from_source(source)
    assert plan is not None
    nodes = next(p["nodes"] for p in plan["phases"] if p["title"] == "Build")
    actual = _run_labels(source)
    wrong = _paired_wrong(nodes, actual)
    assert wrong == [], f"{len(wrong)} wrong box(es): {wrong}; plan={nodes}; run={actual}"


def test_a_plain_default_after_or_draws_no_fence() -> None:
    # ``args.get("x") or "default"`` starts no work, so it must not stop the pairing.
    source = _script('    where = ctx.args.get("where") or "here"\n')
    nodes = plan_from_source(source)["phases"][0]["nodes"]
    assert [n["kind"] for n in nodes] == ["agent"]


def test_the_left_operand_always_runs_so_it_stays_a_paired_box() -> None:
    # The first operand of ``and`` / ``or`` is always evaluated: its call must still be
    # drawn and paired, so the fence goes after it, not before.
    nodes = plan_from_source(_script(CASES["or_inline_call_skips_fix"]))["phases"][0]["nodes"]
    assert nodes[0] == {"kind": "agent", "label": "check", "certain": True}
