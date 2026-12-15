"""A JSON reply nested past the parser's stack limit reads as an unparsable reply.

``parse_json`` (behind ``ctx.agent(schema=)``) and ``parse_tasks`` each try ``json.loads``
first and fall back to the prose scanner when it raises ``JSONDecodeError``. A reply nested
past the parser's stack limit raises ``RecursionError`` from ``json.loads`` instead. Each
function catches both, so such a reply gets the answer of every other unparsable reply: a
re-ask and an empty task list.

The natural cases build the nesting themselves. The forced cases make ``json.loads`` raise
``RecursionError`` for a small valid reply, so the path runs on every interpreter whatever
depth its parser allows.
"""

from __future__ import annotations

import json
import logging
import sys
from types import SimpleNamespace
from typing import Any, Callable

import pytest

from kiro_crew.task_planner import parse_tasks
from kiro_crew.workflows import schema as workflow_schema
from kiro_crew.workflows.runner import WorkflowRunner
from kiro_crew.workflows.schema import coerce_and_validate

NOW = "2026-12-11T00:00:00Z"

# Past the parser's stack limit on every interpreter this repository runs, and a small
# string (two bytes a level).
DEPTH = max(20_000, sys.getrecursionlimit() * 20)

GOOD = {"verdict": "ok"}
SCHEMA = {
    "type": "object",
    "properties": {"verdict": {"type": "string"}},
    "required": ["verdict"],
}
SCRIPT = (
    'META = {"name": "deep-reply"}\n'
    "SCH = {'type': 'object', 'properties': {'verdict': {'type': 'string'}},"
    " 'required': ['verdict']}\n"
    "async def workflow(ctx):\n"
    "    return await ctx.agent('give a verdict', schema=SCH)\n"
)

SHAPES = {
    "bare-array": "[" * DEPTH,
    "closed-array": "[" * DEPTH + "]" * DEPTH,
    "bare-object": '{"a":' * DEPTH,
    "closed-object": '{"a":' * DEPTH + "1" + "}" * DEPTH,
    "fenced-array": "```json\n" + "[" * DEPTH + "\n```",
}
SHAPE_IDS = list(SHAPES)


def _plain(deep: str) -> str:
    """Text of the same size that is not JSON."""
    return "x" * len(deep)


def _outcome(call: Callable[[str], Any], text: str) -> tuple[str, Any]:
    """What a call did, so a stray exception reads as a failed assertion."""
    try:
        return ("returned", call(text))
    except Exception as exc:  # noqa: BLE001 - the exception type is the finding
        return ("raised", type(exc).__name__)


def _raise_recursion(*_args: Any, **_kwargs: Any) -> Any:
    raise RecursionError("maximum recursion depth exceeded")


def _strict_parse_overflows() -> SimpleNamespace:
    """A ``json`` stand-in whose ``loads`` overflows the stack, the rest as the stdlib."""
    return SimpleNamespace(
        loads=_raise_recursion, dumps=json.dumps, JSONDecodeError=json.JSONDecodeError
    )


async def _drive(replies: list[str]) -> dict[str, Any]:
    """Run a one-call workflow whose model answers *replies* in turn (the last repeats)."""
    prompts: list[str] = []

    async def agent_fn(prompt: str, opts: dict) -> str:
        prompts.append(prompt)
        return replies[min(len(prompts), len(replies)) - 1]

    res = await WorkflowRunner(agent_fn=agent_fn).run(SCRIPT, run_id="wf_deep", now=NOW)
    return {
        "turns": len(prompts),
        "result": res.result,
        "agent_errors": dict(res.agent_errors),
    }


# -- workflows: ctx.agent(schema=) ------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", SHAPE_IDS)
async def test_a_deep_reply_is_re_asked_like_any_unparsable_reply(shape: str) -> None:
    run = await _drive([SHAPES[shape], json.dumps(GOOD)])
    assert run == {"turns": 2, "result": GOOD, "agent_errors": {}}


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", SHAPE_IDS)
async def test_every_deep_reply_gives_up_as_plain_text_does(shape: str) -> None:
    deep = await _drive([SHAPES[shape]])
    plain = await _drive([_plain(SHAPES[shape])])
    asks = workflow_schema.DEFAULT_SCHEMA_RETRIES + 1
    assert plain["turns"] == asks, "the plain-text run is the baseline: one ask and its re-asks"
    assert deep == plain


@pytest.mark.parametrize("shape", SHAPE_IDS)
def test_coerce_and_validate_answers_a_deep_reply_as_plain_text(shape: str) -> None:
    deep = _outcome(lambda text: coerce_and_validate(text, SCHEMA), SHAPES[shape])
    plain = _outcome(lambda text: coerce_and_validate(text, SCHEMA), _plain(SHAPES[shape]))
    assert plain == ("returned", (None, ["model output is not valid JSON"]))
    assert deep == plain


# -- task_planner: parse_tasks ----------------------------------------------------------


def _error_lines(caplog: pytest.LogCaptureFixture, text: str) -> tuple[Any, list[str]]:
    caplog.clear()
    with caplog.at_level(logging.ERROR, logger="kiro_crew.task_planner"):
        out = _outcome(parse_tasks, text)
    return out, [r.getMessage() for r in caplog.records]


@pytest.mark.parametrize("shape", [s for s in SHAPE_IDS if s != "fenced-array"])
def test_parse_tasks_answers_a_deep_reply_as_plain_text(
    caplog: pytest.LogCaptureFixture, shape: str
) -> None:
    deep = SHAPES[shape]
    out_plain, lines_plain = _error_lines(caplog, _plain(deep))
    out_deep, lines_deep = _error_lines(caplog, deep)
    assert out_plain == ("returned", [])
    assert out_deep == out_plain
    assert lines_plain == [f"Failed to parse tasks JSON ({len(deep)} chars): {'x' * 500}"]
    assert lines_deep == [f"Failed to parse tasks JSON ({len(deep)} chars): {deep[:500]}"]


def test_parse_tasks_answers_a_fenced_deep_reply_as_plain_text() -> None:
    assert _outcome(parse_tasks, SHAPES["fenced-array"]) == ("returned", [])


# -- the strict parse forced to overflow ------------------------------------------------


def test_forced_overflow_in_parse_json_recovers_the_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with monkeypatch.context() as patched:
        patched.setattr(workflow_schema, "json", _strict_parse_overflows())
        got = _outcome(lambda text: coerce_and_validate(text, SCHEMA), json.dumps(GOOD))
    assert got == ("returned", (GOOD, []))


def test_forced_overflow_in_parse_tasks_recovers_the_tasks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import kiro_crew.task_planner as planner

    reply = json.dumps({"steps": [{"title": "Write it"}]})
    with monkeypatch.context() as patched:
        patched.setattr(planner, "json", _strict_parse_overflows())
        got = _outcome(parse_tasks, reply)
    assert got[0] == "returned"
    assert [task.title for task in got[1]] == ["Write it"]


# -- controls: these pass without the change --------------------------------------------


@pytest.mark.asyncio
async def test_control_a_valid_reply_at_each_entry_point() -> None:
    assert await _drive([json.dumps(GOOD)]) == {"turns": 1, "result": GOOD, "agent_errors": {}}
    assert coerce_and_validate(json.dumps(GOOD), SCHEMA) == (GOOD, [])
    assert [t.title for t in parse_tasks('{"steps": [{"title": "Write it"}]}')] == ["Write it"]


@pytest.mark.asyncio
async def test_control_plain_text_at_each_entry_point() -> None:
    plain = await _drive(["not json at all"])
    assert plain["turns"] == workflow_schema.DEFAULT_SCHEMA_RETRIES + 1
    assert plain["agent_errors"] == {0: "no schema-valid result after bounded re-asks"}
    assert coerce_and_validate("not json at all", SCHEMA) == (
        None,
        ["model output is not valid JSON"],
    )
    assert parse_tasks("not json at all") == []


@pytest.mark.asyncio
async def test_control_prose_then_a_deep_array_at_each_entry_point() -> None:
    reply = "Here is the answer: " + "[" * DEPTH
    plain = await _drive(["Here is the answer: not json"])
    assert await _drive([reply]) == plain
    assert coerce_and_validate(reply, SCHEMA) == (None, ["model output is not valid JSON"])
    assert parse_tasks(reply) == []
