"""Every runtime death of a step reaches the conversation the run was started from.

``dashboard/task_run_notices.reaches_origin`` sends a step's runtime death
(``Error: Task N: process died``) to the run's chat as well as the bell, so the person
or Bot that started the run from that chat learns the step's agent died. The executor
sends that notice for each death it recovers from (``Recovering (k/MAX)…``). These tests
count, through the gateway sink's own gate, the notices the chat gets per death.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from taskrunner_helpers import _make_mock_sessions

from kiro_crew.dashboard import task_run_notices as origin
from kiro_crew.providers.base import LLMEvent
from kiro_crew.task_models import MAX_RECOVERIES
from kiro_crew.taskrunner import Step, StepStatus, TaskRun, TaskRunner

_CHAT = "dashboard:main"


def _runner_dying(tmp_path: Path, deaths: int) -> tuple[TaskRunner, list[tuple[str, str]]]:
    """A runner whose step's runtime dies *deaths* times, then answers."""
    from kiro_crew.acp.client import AcpProcessDied

    calls = {"n": 0}
    provider = MagicMock()

    async def _stream(msg: str):
        calls["n"] += 1
        if calls["n"] <= deaths:
            raise AcpProcessDied("Process exited")
        yield LLMEvent(kind="text_chunk", text="done")
        yield LLMEvent(kind="complete")

    provider.stream = _stream
    provider.approve_tool = AsyncMock()
    provider.context_usage_pct = MagicMock(return_value=0.0)
    sessions = _make_mock_sessions()
    sessions.get_or_create = AsyncMock(return_value=(provider, True, False))

    to_chat: list[tuple[str, str]] = []

    async def _sink(title: str, body: str, task_id: str = "", *, session_key: str = "") -> None:
        # The gateway sink's gate (service_boot._task_notify): only these reach the chat.
        if session_key and origin.reaches_origin(title):
            to_chat.append((title, body))

    runner = TaskRunner(sessions=sessions, auto_test=False, on_notify=_sink, work_dir=tmp_path)
    return runner, to_chat


def _run(runner: TaskRunner, tmp_path: Path) -> tuple[TaskRun, Step]:
    run = TaskRun(spec_path=str(tmp_path / "t.md"), spec_content="s", status="running")
    run.task_id = "task_dies"
    run.name = "Nightly build"
    step = Step(index=1, title="Build", description="desc")
    run.tasks = [step]
    runner._register_run_origin(run.task_id, _CHAT)
    return run, step


@pytest.mark.asyncio
@pytest.mark.parametrize("deaths", [1, MAX_RECOVERIES])
async def test_each_recovered_death_reaches_the_chat(tmp_path: Path, deaths: int) -> None:
    runner, to_chat = _runner_dying(tmp_path, deaths)
    run, step = _run(runner, tmp_path)

    assert await runner._execute_single_task(run, step) is True
    assert step.status == StepStatus.PASSED
    assert len(to_chat) == deaths
    assert all("Recovering" in body for _, body in to_chat)


@pytest.mark.asyncio
async def test_the_death_that_ends_the_step_reaches_the_chat_too(tmp_path: Path) -> None:
    """The step gives up at death MAX_RECOVERIES + 1; the chat must hear that death.

    On the pin the chat gets MAX_RECOVERIES notices, the last one saying
    "Recovering (2/2)…", and nothing about the death that failed the step.
    """
    deaths = MAX_RECOVERIES + 1
    runner, to_chat = _runner_dying(tmp_path, deaths)
    run, step = _run(runner, tmp_path)

    assert await runner._execute_single_task(run, step) is False
    assert step.status == StepStatus.FAILED
    assert len(to_chat) == deaths, f"{len(to_chat)} of {deaths} deaths reached the chat: {to_chat}"
    title, body = to_chat[-1]
    assert title.endswith("Task 1: process died")
    assert "Recovering" not in body and step.error in body
