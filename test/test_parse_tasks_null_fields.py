"""A model's plan reply with a null ``description`` or ``title`` field.

``parse_tasks`` reads the decomposition reply, and a model that has nothing to add to a step
often writes ``"description": null``. The step then carries the title as its description, the
same as when the key is absent, and a step with a null title is named from its description,
or by its position, so the steps that depend on it keep their prerequisite.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from kiro_crew.task_executor import build_task_prompt, task_trigger_text
from kiro_crew.task_models import Project
from kiro_crew.task_planner import parse_tasks, plan_to_chat_context


def _reply(*steps: dict) -> str:
    return json.dumps({"steps": list(steps)})


def test_a_null_description_reads_as_the_title() -> None:
    tasks = parse_tasks(_reply({"title": "Write the parser", "description": None}))
    assert [t.description for t in tasks] == ["Write the parser"]


def test_a_null_description_matches_an_absent_one() -> None:
    null = parse_tasks(_reply({"title": "Write the parser", "description": None}))
    absent = parse_tasks(_reply({"title": "Write the parser"}))
    assert [(t.title, t.description) for t in null] == [(t.title, t.description) for t in absent]


def test_a_null_description_never_reaches_the_prompt_text_as_none() -> None:
    task = parse_tasks(_reply({"title": "Write the parser", "description": None}))[0]
    assert "None" not in task_trigger_text(task)
    run = Project(task_id="plan-1", name="p", spec_path="", spec_content="a spec", tasks=[task])
    assert "None" not in plan_to_chat_context(run)


def test_a_null_description_does_not_put_none_in_the_workers_prompt(tmp_path: Path) -> None:
    task = parse_tasks(_reply({"title": "Write the parser", "description": None}))[0]
    run = Project(task_id="plan-1", name="p", spec_path="", spec_content="a spec", tasks=[task])
    prompt = asyncio.run(build_task_prompt(run, task, 1, tmp_path))
    assert "**Write the parser**\n\nWrite the parser\n" in prompt
    assert "\n\nNone\n" not in prompt


def test_a_null_title_is_named_from_the_description_and_the_step_stays() -> None:
    tasks = parse_tasks(
        _reply(
            {"title": "Prepare", "description": "set up"},
            {"title": None, "description": "Generate inputs"},
            {"title": "Use inputs", "description": "run", "depends_on": [2]},
            {"title": None, "description": 7},
        )
    )
    assert [(t.index, t.title) for t in tasks] == [
        (1, "Prepare"),
        (2, "Generate inputs"),
        (3, "Use inputs"),
        (4, "7"),
    ]
    assert 2 in tasks[2].depends_on


def test_a_null_title_with_no_description_is_named_by_its_position() -> None:
    tasks = parse_tasks(
        _reply(
            {"title": "First", "description": "do first"},
            {"title": None},
            {"title": None, "description": None},
            {"title": None, "description": ""},
        )
    )
    assert [(t.index, t.title, t.description) for t in tasks[1:]] == [
        (2, "Step 2", "Step 2"),
        (3, "Step 3", "Step 3"),
        (4, "Step 4", ""),
    ]


def test_a_null_title_takes_one_line_of_a_multiline_description() -> None:
    tasks = parse_tasks(
        _reply(
            {"title": None, "description": "Generate inputs\nCheck the output"},
            {"title": None, "description": "\n  \n  Second step  \nmore"},
            {"title": None, "description": " \n\t\n"},
        )
    )
    assert [(t.title, t.description) for t in tasks] == [
        ("Generate inputs", "Generate inputs\nCheck the output"),
        ("Second step", "\n  \n  Second step  \nmore"),
        ("Step 3", " \n\t\n"),
    ]
    assert all("\n" not in t.title for t in tasks)


def test_a_given_description_and_a_number_are_kept_as_before() -> None:
    tasks = parse_tasks(
        _reply(
            {"title": "A", "description": "words"},
            {"title": "B", "description": 5},
            {"title": 7, "description": "numbered title"},
            {"title": "D", "description": ""},
            {"title": "", "description": "blank title"},
        )
    )
    assert [(t.title, t.description) for t in tasks] == [
        ("A", "words"),
        ("B", "5"),
        ("7", "numbered title"),
        ("D", ""),
        ("", "blank title"),
    ]
