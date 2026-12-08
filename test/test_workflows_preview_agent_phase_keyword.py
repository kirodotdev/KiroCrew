"""The plan preview files an agent call under the phase the RUN files it under.

The runner emits ``agent_started`` with ``phase = phase or self._current_phase``
(``runner.py`` ``agent``). ``planModel.ts`` pairs a plan phase with the run's phase
of the same title and then pairs boxes by position, so a box the preview files under
the wrong phase is paired with the wrong step, and on a finished run a planned box
stays "planned" beside the step that took its slot.

Each case runs the script through the real ``WorkflowRunner`` (a stub agent answers
at once) and checks the plan against the run's own ``agent_started`` events. Counts
boxes; no clocks.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from kiro_crew.workflows.preview import plan_from_source
from kiro_crew.workflows.runner import WorkflowRunner
from kiro_crew.workflows.validate import validate


async def _answer(_prompt: Any, _opts: dict) -> str:
    return "done"


def _run_phases(source: str) -> dict[str, list[str]]:
    """Agent labels per phase, as the run's ``agent_started`` events file them."""
    res = asyncio.run(
        WorkflowRunner(agent_fn=_answer, audit=lambda *a, **k: None).run(
            source, run_id="wf_preview_phase", now="2026-12-01T00:00:00Z"
        )
    )
    assert res.ok, res.error
    out: dict[str, list[str]] = {}
    for event in res.events:
        if event.type == "agent_started":
            out.setdefault(event.data["phase"], []).append(event.data["label"])
    return out


def _disagreements(plan: dict, ran: dict[str, list[str]]) -> list[str]:
    """Where the graph's ordinal pairing (planModel.ts mergeNodes) goes wrong on a finished run."""
    wrong: list[str] = []
    fenced_anywhere = False
    planned_titles = set()
    for phase in plan["phases"]:
        title = phase["title"]
        planned_titles.add(title)
        nodes = phase["nodes"]
        fence = next((i for i, n in enumerate(nodes) if n["kind"] == "unknown"), len(nodes))
        fenced_anywhere = fenced_anywhere or fence < len(nodes)
        prefix = [n["label"] for n in nodes[:fence]]
        actual = ran.get(title, [])
        for i, label in enumerate(prefix):
            if i >= len(actual):
                wrong.append(f"{title!r} box {i} {label!r} is drawn planned but never ran there")
            elif actual[i] != label:
                wrong.append(f"{title!r} box {i} {label!r} is paired with the run's {actual[i]!r}")
        if fence == len(nodes) and len(actual) > len(prefix):
            wrong.append(f"{title!r} ran {actual[len(prefix):]} the plan did not draw there")
    for title, labels in ran.items():
        if title not in planned_titles and labels and not fenced_anywhere:
            wrong.append(f"{title!r} ran {labels} with no plan row and no fence")
    return wrong


def _script(body: str) -> str:
    return 'META = {"name": "p"}\n\nasync def workflow(ctx):\n' + body


CASES = {
    # A phase= the plan must read the way the runner reads it.
    "parallel_thunks_name_a_phase": (
        '    ctx.phase("Build")\n'
        "    await ctx.parallel([\n"
        '        lambda: ctx.agent("lint", phase="Checks"),\n'
        '        lambda: ctx.agent("test", phase="Checks"),\n'
        "    ])\n"
        '    return await ctx.agent("package")\n'
    ),
    "parallel_coroutines_name_a_phase": (
        '    ctx.phase("Build")\n'
        '    await ctx.parallel([ctx.agent("lint", phase="Checks"), ctx.agent("test", phase="Checks")])\n'
        '    return await ctx.agent("package")\n'
    ),
    "empty_phase_keyword_keeps_current_phase": (
        '    ctx.phase("Build")\n'
        '    await ctx.agent("lint", phase="")\n'
        '    return await ctx.agent("package")\n'
    ),
    "computed_phase_keyword": (
        '    ctx.phase("Build")\n'
        '    where = "Checks"\n'
        '    await ctx.agent("lint", phase=where)\n'
        '    return await ctx.agent("package")\n'
    ),
    "expanded_phase_keyword": (
        '    ctx.phase("Build")\n'
        '    opts = {"phase": "Checks"}\n'
        '    await ctx.agent("lint", **opts)\n'
        '    return await ctx.agent("package")\n'
    ),
    # Controls: placements that must stay where they are.
    "literal_phase_keyword": (
        '    ctx.phase("Build")\n'
        '    await ctx.agent("lint", phase="Checks")\n'
        '    return await ctx.agent("package")\n'
    ),
    "none_phase_keyword": (
        '    ctx.phase("Build")\n'
        '    await ctx.agent("lint", phase=None)\n'
        '    return await ctx.agent("package")\n'
    ),
    "parallel_without_phase_keyword": (
        '    ctx.phase("Build")\n'
        '    await ctx.parallel([lambda: ctx.agent("lint"), lambda: ctx.agent("test")])\n'
        '    return await ctx.agent("package")\n'
    ),
}


@pytest.mark.parametrize("case", list(CASES))
def test_plan_files_each_agent_under_the_phase_the_run_does(case: str) -> None:
    source = _script(CASES[case])
    checked = validate(source)
    assert checked.ok, checked.errors
    plan = plan_from_source(source)
    assert plan is not None
    ran = _run_phases(source)
    wrong = _disagreements(plan, ran)
    assert wrong == [], f"{len(wrong)} wrong box(es): {wrong}; plan={plan['phases']}; run={ran}"
