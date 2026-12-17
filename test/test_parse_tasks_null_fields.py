"""A model's plan reply with a null ``description`` or ``title`` field.

``parse_tasks`` reads the decomposition reply, and a model that has nothing to add to a step
often writes ``"description": null``. The step then carries the title as its description, the
same as when the key is absent, and a step with a null title is left out, the same as one
with no title.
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


def test_a_null_title_leaves_the_step_out_and_keeps_the_others_numbered() -> None:
    tasks = parse_tasks(
        _reply(
            {"title": "First", "description": "do first"},
            {"title": None, "description": "orphan"},
            {"title": "Third", "description": "do third", "depends_on": [1]},
        )
    )
    assert [(t.index, t.title) for t in tasks] == [(1, "First"), (3, "Third")]
    assert tasks[1].depends_on == [1]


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
