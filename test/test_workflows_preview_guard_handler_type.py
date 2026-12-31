"""A match guard and an except type are walked by the plan preview like an ``if`` test.

``case _ if <guard>`` and ``except <type>`` are expressions the run evaluates only
when the branch is reached, so an agent call written there is drawn as an uncertain
box behind the statement's fence, as the test of an ``if`` is.
"""

from __future__ import annotations

import pytest

from kiro_crew.workflows.preview import plan_from_source
from kiro_crew.workflows.validate import validate

MATCH_GUARD = (
    "    x = 1\n    match x:\n        case _ if await ctx.agent({call}):\n            pass\n"
)
EXCEPT_TYPE = "    try:\n        pass\n    except (await ctx.agent({call})):\n        pass\n"
EXCEPT_STAR_TYPE = "    try:\n        pass\n    except* (await ctx.agent({call})):\n        pass\n"
IF_TEST = "    if await ctx.agent({call}):\n        pass\n"


def _nodes(body: str) -> list[dict[str, object]]:
    source = 'META = {"name": "g"}\n\nasync def workflow(ctx):\n' + body
    assert validate(source).ok, validate(source).errors
    return plan_from_source(source)["phases"][0]["nodes"]


@pytest.mark.parametrize(
    ("template", "fence"),
    [(MATCH_GUARD, "match"), (EXCEPT_TYPE, "try"), (EXCEPT_STAR_TYPE, "try"), (IF_TEST, "if")],
    ids=["match-guard", "except-type", "except-star-type", "if-test-control"],
)
def test_agent_call_in_a_guard_or_handler_type_is_drawn_uncertain(
    template: str, fence: str
) -> None:
    nodes = _nodes(template.format(call='"g"'))
    assert nodes == [
        {"kind": "unknown", "label": fence, "certain": False},
        {"kind": "agent", "label": "g", "certain": False},
    ]


@pytest.mark.parametrize(
    "body",
    [
        "    x = 1\n    match x:\n        case _ if x > 0:\n            pass\n",
        "    try:\n        pass\n    except (ValueError, KeyError):\n        pass\n",
        "    try:\n        pass\n    except Exception:\n        pass\n",
        "    try:\n        pass\n    except:\n        pass\n",
    ],
    ids=["plain-guard", "tuple-type", "name-type", "bare-except"],
)
def test_guard_or_handler_type_without_an_agent_call_adds_nothing(body: str) -> None:
    nodes = _nodes(body)
    assert [n["kind"] for n in nodes] == ["unknown"]
    assert all(n["certain"] is False for n in nodes)
