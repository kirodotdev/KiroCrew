"""A task runner summary sent to a chat never attaches a picture its text names.

``POST /api/taskrunner/{task_id}/to-chat`` writes the runner's plan or review
summary into a chat and starts a turn with it. The summary is the task runner's
text, which quotes the run's input, spec and step results, so it goes out as
context, not as the owner's words: the prompt builder upgrades a readable picture
path into an image block only inside the person's own text
(:mod:`kiro_crew.prompt_segments`), and the picture stays a path. The row the
handler writes carries the injected mark, so a regenerate of its answer re-runs it
as context too. The person's next message in that chat, naming the same picture,
still attaches it.

Each test drives the real handler into the real ``_run_chat`` with a client faked
at ``stream``, and runs the real prompt builder over the text the turn sent.
"""

from __future__ import annotations

import asyncio
import pathlib
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_runner_coverage_helpers import _quiet_sel
from handlers_taskrunner_coverage_helpers import _request
from test_gateway_prompt_pictures import _blocks, _chat, _picture, _sent, _sent_as_text

from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.handlers import taskrunner as handlers
from kiro_crew.dashboard.handlers.taskrunner import api_taskrunner_to_chat
from kiro_crew.task_planner import plan_to_chat_context
from kiro_crew.taskrunner import Step, StepStatus, TaskRun
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

#: The row meta key, spelled out: the transcript keeps it for a regenerate.
_MARK = "textInjected"


def _planned_run(shot: pathlib.Path) -> TaskRun:
    return TaskRun(
        spec_path="__inline__:crop",
        spec_content="",
        status="planned",
        task_id="t1",
        original_input=f"Crop the picture at {shot.as_posix()} to a square.",
        tasks=[Step(index=1, title="crop", description="", status=StepStatus.PENDING)],
    )


def _finished_run(shot: pathlib.Path) -> TaskRun:
    return TaskRun(
        spec_path="__inline__:crop",
        spec_content=f"Crop the picture at {shot.as_posix()} to a square.",
        status="completed",
        task_id="t1",
        tasks=[Step(index=1, title="crop", description="", status=StepStatus.PASSED)],
    )


def _summary_row(slot: Any) -> dict:
    [row] = [m for m in slot.messages if m.get("role") == "user"]
    return row


async def _to_chat(tmp_path: pathlib.Path, run: TaskRun) -> tuple[Any, Any, Any]:
    """POST to-chat for *run* and let the turn it starts finish."""
    state, client, slot = _chat(tmp_path)
    runner = MagicMock()
    runner._runs = {run.task_id: run}
    runner.plan_to_chat_context = MagicMock(
        side_effect=lambda task_id: plan_to_chat_context(runner._runs[task_id])
    )
    state.task_runner = runner
    with (
        _quiet_sel(),
        patch.object(handlers, "_sel", return_value=MagicMock()),
        patch.object(state, "get_or_create_slot", return_value=slot),
        patch.object(chat_runner, "_start_next_queued_turn", new=AsyncMock(return_value=True)),
    ):
        resp = await api_taskrunner_to_chat(_request(state, match_info={"task_id": run.task_id}))
        assert resp.status == 200
        assert slot.task is not None
        await asyncio.wait_for(slot.task, FALLBACK_TIMEOUT_SECS)
    return state, client, slot


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.parametrize("finished", [False, True], ids=["plan", "review"])
@pytest.mark.asyncio
async def test_a_task_runner_summary_names_its_picture_as_a_path(tmp_path, finished):
    shot = _picture(tmp_path)
    run = _finished_run(shot) if finished else _planned_run(shot)

    _, client, slot = await _to_chat(tmp_path, run)

    [prompt] = _sent(client)
    _sent_as_text(prompt, shot)
    # The row keeps the mark, so a regenerate of its answer re-runs it as context.
    row = _summary_row(slot)
    assert shot.as_posix() in row["content"]
    assert (row.get("meta") or {}).get(_MARK) is True


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.parametrize("finished", [False, True], ids=["plan", "review"])
@pytest.mark.asyncio
async def test_the_persons_next_message_in_that_chat_still_attaches_its_picture(tmp_path, finished):
    """Control: in the chat the summary opened, the person's own words naming the
    same picture still attach it."""
    shot = _picture(tmp_path)
    run = _finished_run(shot) if finished else _planned_run(shot)
    state, client, slot = await _to_chat(tmp_path, run)

    with (
        _quiet_sel(),
        patch.object(chat_runner, "_start_next_queued_turn", new=AsyncMock(return_value=True)),
    ):
        await chat_runner._run_chat(state, slot, f"Crop the picture at {shot.as_posix()}.")

    _summary, own = _sent(client)
    assert _blocks(own) == ["text", "image"]
