"""A boolean subschema under ``properties`` is skipped, as ``items: True`` is.

``validate_against_schema`` walks every entry of ``properties`` and calls itself on
a subschema only when that subschema is an object. ``True`` and ``False`` have no
``.get``: a walk into one raises ``AttributeError`` as soon as the reply holds the
key, the error leaves ``coerce_and_validate`` and ``run_with_schema``, and the
``ctx.agent(prompt, schema=...)`` call is recorded as failed with that text.

Every check that must not raise turns a stray exception into a failed assertion
(``raised <TypeName>``). No clocks, no waits.
"""

from __future__ import annotations

from typing import Any

import pytest

from kiro_crew.workflows.runner import WorkflowRunner
from kiro_crew.workflows.schema import coerce_and_validate, validate_against_schema

NOW = "2026-12-11T00:00:00Z"


def _errors(value: Any, schema: dict) -> Any:
    try:
        return validate_against_schema(value, schema)
    except Exception as exc:  # noqa: BLE001 - the assertion reports the type
        return f"raised {type(exc).__name__}"


def _coerced(text: str, schema: dict) -> Any:
    try:
        return coerce_and_validate(text, schema)
    except Exception as exc:  # noqa: BLE001 - the assertion reports the type
        return f"raised {type(exc).__name__}"


def _script(schema: dict) -> str:
    return (
        'META = {"name": "find", "description": "find the config file"}\n'
        f"SCH = {schema!r}\n"
        "async def workflow(ctx):\n"
        "    return await ctx.agent('Find the config file.', schema=SCH)\n"
    )


async def _drive(schema: dict, replies: list[str]) -> dict:
    """Run one ``ctx.agent(schema=...)`` call; the model answers *replies* in order."""
    prompts: list[str] = []

    async def agent_fn(prompt: str, opts: dict) -> str:
        prompts.append(prompt)
        return replies[min(len(prompts), len(replies)) - 1]

    res = await WorkflowRunner(agent_fn=agent_fn).run(_script(schema), run_id="wf_bool", now=NOW)
    return {
        "turns": len(prompts),
        "result": res.result,
        "agent_errors": res.agent_errors,
        "prompts": prompts,
    }


EXTRA_TRUE = {
    "type": "object",
    "properties": {"path": {"type": "string"}, "extra": True},
    "required": ["path"],
}
EXTRA_FALSE = {
    "type": "object",
    "properties": {"path": {"type": "string"}, "extra": False},
    "required": ["path"],
}
OBJECT_ONLY = {
    "type": "object",
    "properties": {"a": {"type": "integer"}, "b": {"type": "string"}},
    "required": ["c"],
}


# These five fail on the code without the guard.


@pytest.mark.asyncio
async def test_reply_with_a_boolean_property_is_one_turn_and_returned() -> None:
    reply = '{"path": "a.toml", "extra": 1}'
    out = await _drive(EXTRA_TRUE, [reply])
    assert (out["turns"], out["result"], out["agent_errors"]) == (
        1,
        {"path": "a.toml", "extra": 1},
        {},
    ), f"step got {out['result']!r}, agent_errors={out['agent_errors']!r}"


def test_integer_float_beside_a_boolean_property_is_still_normalised() -> None:
    schema = {
        "type": "object",
        "properties": {"count": {"type": "integer"}, "extra": True},
    }
    got = _coerced('{"count": 3.0, "extra": 1.0}', schema)
    assert got == ({"count": 3, "extra": 1.0}, []), got


@pytest.mark.asyncio
async def test_object_subschema_beside_a_boolean_one_is_still_enforced() -> None:
    wrong = '{"path": 7, "extra": 1}'
    right = '{"path": "a.toml", "extra": 1}'
    assert _errors({"path": 7, "extra": 1}, EXTRA_TRUE) == [
        "$.path: expected type 'string', got int"
    ]
    out = await _drive(EXTRA_TRUE, [wrong, right])
    assert out["turns"] == 2, f"model turns: {out['turns']}, agent_errors={out['agent_errors']!r}"
    assert out["result"] == {"path": "a.toml", "extra": 1}, out["result"]
    assert "$.path: expected type 'string', got int" in out["prompts"][1]


def test_boolean_subschema_one_level_down_is_skipped() -> None:
    nested = {
        "type": "object",
        "properties": {
            "inner": {
                "type": "object",
                "properties": {"name": {"type": "string"}, "flag": True},
            }
        },
    }
    in_items = {
        "type": "array",
        "items": {"type": "object", "properties": {"id": {"type": "integer"}, "tag": True}},
    }
    assert _errors({"inner": {"name": "x", "flag": [1]}}, nested) == []
    assert _errors({"inner": {"name": 5, "flag": [1]}}, nested) == [
        "$.inner.name: expected type 'string', got int"
    ]
    assert _errors([{"id": 1, "tag": "a"}, {"id": "2", "tag": None}], in_items) == [
        "$[1].id: expected type 'integer', got str"
    ]


@pytest.mark.asyncio
async def test_false_property_is_skipped_as_false_items_is() -> None:
    props = _errors({"path": "a.toml", "extra": 1}, EXTRA_FALSE)
    items = _errors([1, "a"], {"type": "array", "items": False})
    assert (props, items) == ([], []), f"properties False: {props!r}, items False: {items!r}"
    out = await _drive(EXTRA_FALSE, ['{"path": "a.toml", "extra": 1}'])
    assert (out["turns"], out["result"], out["agent_errors"]) == (
        1,
        {"path": "a.toml", "extra": 1},
        {},
    ), f"step got {out['result']!r}, agent_errors={out['agent_errors']!r}"


# Controls: these pass on the code without the guard too.


@pytest.mark.asyncio
async def test_control_key_absent_from_the_reply() -> None:
    out = await _drive(EXTRA_TRUE, ['{"path": "a.toml"}'])
    assert (out["turns"], out["result"], out["agent_errors"]) == (1, {"path": "a.toml"}, {})


@pytest.mark.asyncio
async def test_control_items_true() -> None:
    out = await _drive({"type": "array", "items": True}, ["[1, 2]"])
    assert (out["turns"], out["result"], out["agent_errors"]) == (1, [1, 2], {})


def test_control_all_object_schema_error_list_is_unchanged() -> None:
    assert _errors({"a": "s", "b": 1}, OBJECT_ONLY) == [
        "$: missing required property 'c'",
        "$.a: expected type 'integer', got str",
        "$.b: expected type 'string', got int",
    ]
