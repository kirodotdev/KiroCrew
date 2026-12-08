"""A fenced ``schema=`` reply whose string field holds a Markdown code block.

``parse_json`` strips a leading ```json fence by splitting at the FIRST later
```, so a reply like

    ```json
    {"title": "Fix", "body": "Run:\\n```bash\\nmake test\\n```"}
    ```

is cut inside the ``body`` string and refused as "not valid JSON". The step is
re-asked (a whole agent turn each time) and, when the model fences again,
``ctx.agent`` returns ``None``. The spec says a fenced ```json block is one of
the two shapes the parser tolerates.

Counts produce() calls and checks the value the workflow gets; no clocks.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew.workflows.runner import WorkflowRunner
from kiro_crew.workflows.schema import coerce_and_validate, run_with_schema

NOW = "2026-06-18T00:00:00Z"

PR_SCHEMA = {
    "type": "object",
    "properties": {"title": {"type": "string"}, "body": {"type": "string"}},
    "required": ["title", "body"],
}

ANSWER = {"title": "Fix flaky test", "body": "Steps:\n```bash\nmake test\n```\nThen push."}


@pytest.mark.parametrize("indent", [None, 2])
def test_fenced_reply_with_inner_code_block_is_accepted(indent: int | None) -> None:
    reply = "```json\n" + json.dumps(ANSWER, indent=indent) + "\n```"
    value, errors = coerce_and_validate(reply, PR_SCHEMA)
    assert errors == [], f"a valid fenced reply was refused: {errors}"
    assert value == ANSWER


def test_fenced_array_with_inner_code_block_is_accepted() -> None:
    reply = "```json\n" + json.dumps([ANSWER, ANSWER]) + "\n```"
    value, errors = coerce_and_validate(reply, {"type": "array", "items": PR_SCHEMA})
    assert errors == [] and value == [ANSWER, ANSWER]


@pytest.mark.parametrize(
    "answer",
    [
        {"meta": {"k": 1}, "title": "t", "body": ANSWER["body"]},
        {"items": [{"t": "a"}], "title": "t", "body": ANSWER["body"]},
    ],
    ids=["nested-object-first", "nested-array-first"],
)
def test_nested_value_before_the_code_block_does_not_win(answer: dict) -> None:
    # The cut text still holds the nested value whole, so prose recovery on it
    # would return that inner value instead of the reply.
    reply = "```json\n" + json.dumps(answer) + "\n```"
    value, errors = coerce_and_validate(reply, PR_SCHEMA)
    assert (value, errors) == (answer, [])


@pytest.mark.parametrize("opening", ["```", "```JSON", "```js"])
def test_other_fence_tags_take_the_same_path(opening: str) -> None:
    reply = opening + "\n" + json.dumps(ANSWER) + "\n```"
    assert coerce_and_validate(reply, PR_SCHEMA) == (ANSWER, [])


def test_inner_code_block_with_prose_after_the_closing_fence() -> None:
    reply = "```json\n" + json.dumps(ANSWER) + "\n```\nHope that helps."
    assert coerce_and_validate(reply, PR_SCHEMA) == (ANSWER, [])


def test_two_values_in_one_fence_stay_ambiguous() -> None:
    reply = '```json\n{"title": "a", "body": "x"}\n{"title": "b", "body": "y"}\n```\nDone.'
    value, errors = coerce_and_validate(reply, PR_SCHEMA)
    assert value is None and errors


@pytest.mark.asyncio
async def test_inner_fence_costs_no_reask() -> None:
    calls = {"n": 0}

    async def produce(prompt: str) -> str:
        calls["n"] += 1
        return "```json\n" + json.dumps(ANSWER) + "\n```"

    out = await run_with_schema(produce, "write the PR", PR_SCHEMA)
    assert (out, calls["n"]) == (
        ANSWER,
        1,
    ), f"produce() was called {calls['n']} times and the step got {out!r}"


@pytest.mark.asyncio
async def test_workflow_step_gets_the_value_through_runner() -> None:
    async def agent_fn(prompt: str, opts: dict):
        return "```json\n" + json.dumps(ANSWER) + "\n```"

    script = (
        'META = {"name": "s"}\n'
        "async def workflow(ctx):\n"
        "    SCH = {'type': 'object', 'properties': {'title': {'type': 'string'},"
        " 'body': {'type': 'string'}}, 'required': ['title', 'body']}\n"
        "    return await ctx.agent('write the PR', schema=SCH)\n"
    )
    res = await WorkflowRunner(agent_fn=agent_fn).run(script, run_id="wf_fence", now=NOW)
    assert res.ok, res.error
    assert res.result == ANSWER, f"workflow got {res.result!r}, agent_errors={res.agent_errors!r}"


def test_fenced_reply_still_strips_fence_and_ignores_trailing_prose() -> None:
    # Sibling shapes that already worked keep working.
    reply = '```json\n{"title": "a", "body": "b"}\n```\nHope that helps.'
    assert coerce_and_validate(reply, PR_SCHEMA) == ({"title": "a", "body": "b"}, [])
    assert coerce_and_validate("```\n{}\n```", PR_SCHEMA)[0] is None
