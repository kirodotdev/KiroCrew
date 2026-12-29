"""The plan preview fences a module-level helper that can reach ``ctx``.

The spec (workflows.md, "Plan preview and the graph view") says a call into a
helper the script defines contributes exactly one ``unknown`` node. That holds
for a module-level helper handed ``ctx`` or reading the injected global ``ctx``,
as it does for one defined inside ``workflow(ctx)``: without the fence
``planModel.ts`` pairs ordinally and draws the helper's agent call in the
planned slot of the NEXT step. A helper that cannot reach ``ctx`` draws nothing.

Counts plan nodes; no clocks.
"""

from __future__ import annotations

import pytest

from kiro_crew.workflows import preview
from kiro_crew.workflows.context import build_safe_globals
from kiro_crew.workflows.preview import plan_from_source
from kiro_crew.workflows.validate import validate

HELPER = (
    "async def review(ctx, area):\n"
    '    return await ctx.agent("Review " + area, label="review")\n'
)


def _script(call: str) -> str:
    return (
        'META = {"name": "h"}\n\n'
        + HELPER
        + "\nasync def workflow(ctx):\n"
        + '    ctx.phase("Work")\n'
        + f"    r = {call}\n"
        + '    return await ctx.agent("Summarise", label="summary")\n'
    )


@pytest.mark.parametrize(
    "call",
    [
        'await review(ctx, "api")',
        'await review(area="api", ctx=ctx)',
        "await review(*[ctx, 'a'])",
        "await review(**{'ctx': ctx, 'area': 'a'})",
    ],
)
def test_module_level_helper_handed_ctx_is_marked(call: str) -> None:
    source = _script(call)
    assert validate(source).ok, validate(source).errors
    nodes = plan_from_source(source)["phases"][0]["nodes"]
    assert nodes == [
        {"kind": "unknown", "label": "helper", "certain": False},
        {"kind": "agent", "label": "summary", "certain": True},
    ], f"plan drew {nodes} for a run whose first agent is the helper's 'review'"


def test_same_plan_as_a_nested_helper() -> None:
    nested = (
        'META = {"name": "h"}\n\n'
        "async def workflow(ctx):\n"
        + "".join("    " + line + "\n" for line in HELPER.splitlines())
        + '    ctx.phase("Work")\n'
        + '    r = await review(ctx, "api")\n'
        + '    return await ctx.agent("Summarise", label="summary")\n'
    )
    assert plan_from_source(_script('await review(ctx, "api")')) == plan_from_source(nested)


def test_pure_module_helper_without_ctx_still_draws_nothing() -> None:
    # Sibling: a module-level helper that is not handed ctx cannot start work
    # (it cannot close over the entrypoint's ctx), so the plan stays exact.
    source = (
        'META = {"name": "p"}\n\n'
        "def _key(x):\n    return str(x)\n\n"
        "async def workflow(ctx):\n"
        '    ctx.phase("Work")\n'
        "    k = _key(1)\n"
        '    return await ctx.agent("Summarise", label="summary")\n'
    )
    assert plan_from_source(source)["phases"][0]["nodes"] == [
        {"kind": "agent", "label": "summary", "certain": True}
    ]


GLOBAL_READER = (
    "async def review(area):\n"
    '    return await ctx.agent("Review " + area, label="review")\n\n'
    "async def outer(area):\n"
    "    return await review(area)\n"
)


@pytest.mark.parametrize("call", ['await review("api")', 'await outer("api")'])
def test_module_helper_reading_the_injected_ctx_is_marked(call: str) -> None:
    source = (
        'META = {"name": "g"}\n\n'
        + GLOBAL_READER
        + "\nasync def workflow(ctx):\n"
        + '    ctx.phase("Work")\n'
        + f"    r = {call}\n"
        + '    return await ctx.agent("Summarise", label="summary")\n'
    )
    assert validate(source).ok, validate(source).errors
    assert plan_from_source(source)["phases"][0]["nodes"] == [
        {"kind": "unknown", "label": "helper", "certain": False},
        {"kind": "agent", "label": "summary", "certain": True},
    ]


def test_a_value_read_off_ctx_is_not_the_context() -> None:
    source = (
        'META = {"name": "v"}\n\n'
        "def _key(values):\n    return str(values)\n\n"
        "async def workflow(ctx):\n"
        '    ctx.phase("Work")\n'
        '    k = _key({"n": ctx.args})\n'
        '    return await ctx.agent("Summarise", label="summary")\n'
    )
    assert plan_from_source(source)["phases"][0]["nodes"] == [
        {"kind": "agent", "label": "summary", "certain": True}
    ]


def test_the_injected_global_name_matches_the_runner() -> None:
    assert preview._INJECTED_CTX in build_safe_globals(object())
