"""The plan preview files each ``ctx.agent`` box under the phase the run files it.

The runner files a call under ``phase or`` the current phase. The graph pairs a plan
phase with the run phase of the same title, then pairs boxes by position up to the
first ``unknown`` node, so a box filed under the wrong phase shifts every later box
of that phase. Each script below runs through the real ``WorkflowRunner`` and the
real ``plan_from_source``; the pairable boxes of every plan phase must be the first
calls the run made in that phase, in order.

Stub agents; no clocks.
"""

from __future__ import annotations

import pytest

from kiro_crew.workflows.preview import plan_from_source
from kiro_crew.workflows.runner import WorkflowRunner

NOW = "2026-06-18T00:00:00Z"

SCRIPTS = {
    "parallel_thunks_name_a_phase": [
        'ctx.phase("Build")',
        "await ctx.parallel([",
        '    lambda: ctx.agent("lint", phase="Checks"),',
        '    lambda: ctx.agent("test", phase="Checks"),',
        "])",
        'await ctx.agent("package")',
    ],
    "parallel_coroutines_name_a_phase": [
        'ctx.phase("Build")',
        "await ctx.parallel([",
        '    ctx.agent("lint", phase="Checks"),',
        '    ctx.agent("test", phase="Checks"),',
        "])",
        'await ctx.agent("package")',
    ],
    "empty_phase_keyword_keeps_current_phase": [
        'ctx.phase("Build")',
        'await ctx.agent("one", phase="")',
        'await ctx.agent("two")',
    ],
    "computed_phase_keyword_is_fenced": [
        'ctx.phase("Build")',
        'where = "Run" + "time"',
        'await ctx.agent("early")',
        'await ctx.agent("late", phase=where)',
        'await ctx.agent("after")',
    ],
    "loop_parallel_names_a_phase": [
        'ctx.phase("Build")',
        'await ctx.agent("first")',
        "for item in []:",
        '    await ctx.parallel([lambda: ctx.agent("lint", phase="Checks")])',
        'ctx.phase("Checks")',
        'await ctx.agent("test")',
    ],
    "loop_call_names_a_phase": [
        'ctx.phase("Build")',
        'await ctx.agent("first")',
        "for item in []:",
        '    await ctx.agent("lint", phase="Checks")',
        'ctx.phase("Checks")',
        'await ctx.agent("test")',
    ],
    "control_plain_call_names_a_phase": [
        'ctx.phase("Build")',
        'await ctx.agent("side", phase="Other")',
        'await ctx.agent("back")',
    ],
    "control_none_phase_keyword_keeps_current_phase": [
        'ctx.phase("Build")',
        'await ctx.agent("one", phase=None)',
        'await ctx.agent("two")',
    ],
    "control_parallel_without_phase": [
        'ctx.phase("Build")',
        'await ctx.parallel([lambda: ctx.agent("lint"), lambda: ctx.agent("test")])',
        'await ctx.agent("package")',
    ],
}


def _source(lines: list[str]) -> str:
    indented = "".join("    " + line + "\n" for line in lines)
    return 'META = {"name": "p"}\n\nasync def workflow(ctx):\n' + indented


async def _echo(prompt, opts):
    return prompt


async def _ran_by_phase(source: str) -> dict[str, list[str]]:
    res = await WorkflowRunner(agent_fn=_echo, audit=lambda *a, **k: None).run(
        source, run_id="wf_phase_kw", now=NOW
    )
    assert res.ok, res.error
    ran: dict[str, list[str]] = {}
    for event in res.events:
        if event.type == "agent_started":
            ran.setdefault(event.data["phase"], []).append(event.data["label"])
    return ran


def _pairable(plan: dict) -> dict[str, list[str]]:
    """Each plan phase's box labels up to its first ``unknown`` node."""
    out: dict[str, list[str]] = {}
    for phase in plan["phases"]:
        labels: list[str] = []
        for node in phase["nodes"]:
            if node["kind"] == "unknown":
                break
            labels.append(node["label"])
        out[phase["title"]] = labels
    return out


@pytest.mark.asyncio
@pytest.mark.parametrize("lines", SCRIPTS.values(), ids=SCRIPTS.keys())
async def test_plan_files_each_agent_under_the_phase_the_run_does(lines: list[str]) -> None:
    source = _source(lines)
    plan = plan_from_source(source)
    assert plan is not None
    ran = await _ran_by_phase(source)
    wrong = [
        (title, labels, ran.get(title, []))
        for title, labels in _pairable(plan).items()
        if ran.get(title, [])[: len(labels)] != labels
    ]
    assert not wrong, f"plan boxes paired with other work (title, planned, ran): {wrong}"
    planned = sum(len(labels) for labels in _pairable(plan).values())
    assert planned >= 1, "the plan must still pair the calls it can name"


def test_a_computed_phase_keyword_draws_the_phase_fence() -> None:
    plan = plan_from_source(_source(SCRIPTS["computed_phase_keyword_is_fenced"]))
    assert plan is not None
    (build,) = plan["phases"]
    assert build["title"] == "Build"
    assert build["nodes"] == [
        {"kind": "agent", "label": "early", "certain": True},
        {"kind": "unknown", "label": "phase", "certain": False},
        {"kind": "agent", "label": "late", "certain": False},
        {"kind": "agent", "label": "after", "certain": True},
    ]
