"""A planned run sent to chat shows its steps' non-ASCII text as written.

The plan's ``## Tasks JSON`` block is part of the message the chat shows the
person (``POST /api/taskrunner/{id}/to-chat``) and the text the dashboard puts in
the composer (``GET .../plan-context``). Escaped, every accented letter, CJK
character, em dash or emoji in a step reads as ``\\uXXXX`` there, beside the same
step written plainly in ``## Execution Plan``.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew.task_models import Project, Task
from kiro_crew.task_planner import plan_to_chat_context

_TITLES = ["Café menu — prices", "添加健康检查端点", "Ship it 🚀"]


def _plan(*descriptions: str) -> Project:
    run = Project(spec_path="s.md", spec_content="s", status="planned", task_id="plan_unicode")
    run.tasks = [
        Task(index=i, title=title, description=description)
        for i, (title, description) in enumerate(zip(_TITLES, descriptions), 1)
    ]
    return run


def _unicode_plan() -> Project:
    return _plan(*(f"{title}: résumé, 日本語, naïve" for title in _TITLES))


def _json_block(run: Project) -> str:
    text = plan_to_chat_context(run)
    start = text.index("```json") + len("```json")
    return text[start : text.index("```", start)]


@pytest.mark.parametrize("title", _TITLES)
def test_the_tasks_json_block_shows_non_ascii_step_text_as_written(title: str) -> None:
    block = _json_block(_unicode_plan())

    assert f'"title": "{title}"' in block
    assert f'"description": "{title}: résumé, 日本語, naïve"' in block


def test_the_tasks_json_block_still_round_trips() -> None:
    run = _unicode_plan()

    items = json.loads(_json_block(run))

    assert [(i["title"], i["description"]) for i in items] == [
        (t.title, t.description) for t in run.tasks
    ]


def test_control_characters_in_step_text_stay_escaped() -> None:
    run = _plan("bell\x07 tab\t café", "b", "c")

    block = _json_block(run)

    assert "\x07" not in block and "\t" not in block
    assert '"description": "bell\\u0007 tab\\t café"' in block
    assert json.loads(block)[0]["description"] == "bell\x07 tab\t café"
