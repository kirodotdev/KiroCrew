"""A plan or review chat the task runner opens keeps the name it opens with.

``POST /api/taskrunner/{task_id}/to-chat`` names the chat it opens ``Plan: <task id>``
for a planned run or ``Review: <spec>`` for a finished one, writes the run summary
into it and starts a turn on it. The name is pinned as a reload restores a saved
title, so the end of that first turn does not hand it to the auto-titler: no naming
prompt goes out, and the chat is not renamed after the summary. A chat that opened
with no name is still named at the end of its first turn.

Each test drives the real handler, or the same turn for a chat nobody named, into
the real ``_run_chat`` with a client faked at ``stream``, then awaits the real
end-of-turn titling that turn started, with the naming call faked at
``run_bg_oneliner``.
"""

from __future__ import annotations

import asyncio
import json
import pathlib
from typing import Any, Callable
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_runner_coverage_helpers import _complete, _quiet_sel, _runner_state, _set_stream
from handlers_taskrunner_coverage_helpers import _request
from test_gateway_prompt_pictures import _context_builder

from kiro_crew.acp.types import EVENT_TEXT_CHUNK
from kiro_crew.dashboard import chat_runner, chat_title
from kiro_crew.dashboard.handlers import taskrunner as handlers
from kiro_crew.dashboard.handlers.taskrunner import api_taskrunner_to_chat
from kiro_crew.providers.base import LLMEvent
from kiro_crew.task_planner import plan_to_chat_context
from kiro_crew.taskrunner import Step, StepStatus, TaskRun
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

#: What the faked naming call answers: one word, so the titler's reveal has no steps.
_MODEL_TITLE = "Squares"


class _KeptTasks(set):
    """``state._background_tasks`` that also keeps every task added to it.

    A task leaves the set when it finishes, so the end-of-turn titling can be gone
    before the test looks for it; this list still holds it.
    """

    def __init__(self) -> None:
        super().__init__()
        self.added: list[asyncio.Task[Any]] = []

    def add(self, task: asyncio.Task[Any]) -> None:
        self.added.append(task)
        super().add(task)


def _turn_state(tmp_path: pathlib.Path) -> Any:
    """A dashboard state whose faked client answers one turn with a short reply."""
    state, client = _runner_state(tmp_path, context_builder=_context_builder(tmp_path))
    state.notify = MagicMock()
    state._background_tasks = _KeptTasks()
    _set_stream(client, [LLMEvent(kind=EVENT_TEXT_CHUNK, text="Done."), _complete()])
    return state


async def _end_of_turn_titling(state: Any, turn: asyncio.Task[Any]) -> None:
    """Let *turn* finish, then the titling its end started."""
    await asyncio.wait_for(turn, FALLBACK_TIMEOUT_SECS)
    [titling] = [
        task
        for task in state._background_tasks.added
        if task.get_coro().__name__ == "title_then_refresh"
    ]
    await asyncio.wait_for(titling, FALLBACK_TIMEOUT_SECS)


def _planned_run() -> TaskRun:
    return TaskRun(
        spec_path="__inline__:crop",
        spec_content="",
        status="planned",
        task_id="t1",
        original_input="Crop the picture to a square.",
        tasks=[Step(index=1, title="crop", description="", status=StepStatus.PENDING)],
    )


def _finished_run() -> TaskRun:
    return TaskRun(
        spec_path="/specs/crop.md",
        spec_content="Crop the picture to a square.",
        status="completed",
        task_id="t1",
        tasks=[Step(index=1, title="crop", description="", status=StepStatus.PASSED)],
    )


async def _to_chat(state: Any, run: TaskRun) -> Any:
    """POST to-chat for *run*, then let its turn and that turn's titling finish."""
    runner = MagicMock()
    runner._runs = {run.task_id: run}
    runner.plan_to_chat_context = MagicMock(
        side_effect=lambda task_id: plan_to_chat_context(runner._runs[task_id])
    )
    state.task_runner = runner
    with _quiet_sel(), patch.object(handlers, "_sel", return_value=MagicMock()):
        resp = await api_taskrunner_to_chat(_request(state, match_info={"task_id": run.task_id}))
        assert resp.status == 200
        slot = state.get_slot(json.loads(bytes(resp.body))["slot"])
        await _end_of_turn_titling(state, slot.task)
    return slot


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.parametrize(
    ("make_run", "name"),
    [(_planned_run, "Plan: t1"), (_finished_run, "Review: crop")],
    ids=["plan", "review"],
)
@pytest.mark.asyncio
async def test_a_plan_or_review_chat_keeps_its_name_through_its_first_turn(
    tmp_path: pathlib.Path, make_run: Callable[[], TaskRun], name: str
) -> None:
    state = _turn_state(tmp_path)
    naming = AsyncMock(return_value=_MODEL_TITLE)

    with patch.object(chat_title, "run_bg_oneliner", naming):
        slot = await _to_chat(state, make_run())

    assert slot.title == name
    naming.assert_not_awaited()


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.asyncio
async def test_a_chat_that_opened_with_no_name_is_named_at_the_end_of_its_first_turn(
    tmp_path: pathlib.Path,
) -> None:
    """Control: the same turn in a chat nobody named sends the naming prompt and takes
    the model's name, so the test above would see a rename."""
    state = _turn_state(tmp_path)
    naming = AsyncMock(return_value=_MODEL_TITLE)
    slot = state.get_or_create_slot()
    text = "Crop the picture to a square."
    slot.append("user", text, "msg msg-u")

    with _quiet_sel(), patch.object(chat_title, "run_bg_oneliner", naming):
        slot.task = asyncio.create_task(chat_runner._run_chat(state, slot, text))
        await _end_of_turn_titling(state, slot.task)

    assert slot.title == _MODEL_TITLE
    naming.assert_awaited_once()
    assert naming.await_args.kwargs["crew_log_kind"] == "title"
