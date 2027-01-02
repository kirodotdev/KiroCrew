"""Where a plan reply starts to count its steps.

The planning prompt asks for steps numbered from 1. Models often answer
``depends_on`` counted from 0 all the same. Read as a count from 1, such a reply
loses the first dependency and moves every other one back by one step, so steps
that must run in order run two at a time.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.task_planner import decompose, group_parallel_tasks, parse_tasks


def _plan(*deps: list, numbers: list | None = None) -> list[list[int]]:
    """The dependencies ``parse_tasks`` reads from a reply with these ``depends_on`` lists."""
    steps = [{"title": f"s{i}", "depends_on": d} for i, d in enumerate(deps)]
    for step, number in zip(steps, numbers or []):
        step["step"] = number
    return [t.depends_on for t in parse_tasks(json.dumps({"steps": steps}))]


@pytest.mark.parametrize("numbers", [None, [1, 2, 3, 4], [0, 1, 2, 3]])
def test_a_chain_counted_from_zero_runs_one_step_at_a_time(numbers: list[int] | None) -> None:
    assert _plan([], [0], [1], [2], numbers=numbers) == [[], [1], [2], [3]]


@pytest.mark.parametrize("numbers", [None, [1, 2, 3, 4], [0, 1, 2, 3]])
def test_a_chain_counted_from_one_keeps_its_order(numbers: list[int] | None) -> None:
    assert _plan([], [1], [2], [3], numbers=numbers) == [[], [1], [2], [3]]


def test_a_fan_out_counted_from_zero_keeps_its_groups() -> None:
    reply = [
        {"title": t, "depends_on": d}
        for t, d in (("a", []), ("b", [0]), ("c", [0]), ("d", [1, 2]), ("e", [3]))
    ]
    groups = group_parallel_tasks(parse_tasks(json.dumps({"steps": reply})))
    assert [[t.title for t in g] for g in groups] == [["a"], ["b", "c"], ["d"], ["e"]]


def test_zero_for_no_dependency_does_not_move_a_count_from_one() -> None:
    """``[0]`` on step 1 beside ``[1]`` on step 2: a step 2 that waits for itself is no plan."""
    assert _plan([0], [1], [2]) == [[], [1], [2]]
    fetch_then_parse = _plan([0], [], [1], [], [3], numbers=[1, 2, 3, 4, 5])
    assert fetch_then_parse == _plan([], [], [1], [], [3], numbers=[1, 2, 3, 4, 5])


def test_the_step_numbers_decide_when_the_dependencies_do_not() -> None:
    """``[2]`` on the fourth step names the third one from 0 and the second one from 1."""
    assert _plan([], [], [1], [2], numbers=[0, 1, 2, 3]) == [[], [], [1, 2], [3]]
    assert _plan([], [], [1.0], [2.0], numbers=[0.0, 1.0, 2.0, 3.0]) == [[], [], [1, 2], [3]]
    assert _plan([], [], [1], [2], numbers=[1, 2, 3, 4]) == [[], [], [1, 2], [1, 2]]
    assert _plan([], [], [1], [2]) == [[], [], [1, 2], [1, 2]]


def test_a_missing_first_number_leaves_the_others_to_decide() -> None:
    steps: list[dict] = [{"title": t, "depends_on": d} for t, d in zip("abcd", ([], [], [1], [2]))]
    for number, step in enumerate(steps[1:], 1):
        step["step"] = number
    parsed = parse_tasks(json.dumps({"steps": steps}))
    assert [t.depends_on for t in parsed] == [[], [], [1, 2], [3]]


def test_an_entry_that_is_no_step_does_not_decide_the_count() -> None:
    steps = [{"title": "a"}, {"title": "b", "depends_on": [0]}, {"depends_on": [2]}]
    assert [t.depends_on for t in parse_tasks(json.dumps({"steps": steps}))] == [[], [1]]


@pytest.mark.parametrize("value", [False, True, -0.5, 0.5])
def test_a_boolean_or_a_fraction_names_no_step(value: object) -> None:
    assert _plan([], [0], [value]) == [[], [1], []]
    assert _plan([], [value], [2]) == [[], [], [1, 2]]


def test_values_that_name_no_step_are_still_dropped() -> None:
    text = '{"steps": [{"title": "a"}, {"title": "b", "depends_on": [0, 7, -1, NaN, "x", null]}]}'
    assert [t.depends_on for t in parse_tasks(text)] == [[], [1]]


@pytest.mark.asyncio
async def test_the_prompt_says_where_the_count_starts(tmp_path: Path) -> None:
    prompts: list[str] = []

    async def stream(prompt: str):
        prompts.append(prompt)
        return
        yield

    client = MagicMock(stream=stream)
    sessions = MagicMock(reset=AsyncMock())
    sessions.open_task_session = AsyncMock(return_value=(client, True, False))
    await decompose("Build it", sessions, work_dir=str(tmp_path))
    prompt = prompts[0]
    assert "Number the steps from 1" in prompt
    example = prompt.split("Example:\n", 1)[1].split("\n\n", 1)[0]
    steps = json.loads(example)["steps"]
    assert [s["step"] for s in steps] == [1, 2, 3]
    assert [t.depends_on for t in parse_tasks(example)] == [s["depends_on"] for s in steps]
