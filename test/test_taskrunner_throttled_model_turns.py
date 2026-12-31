"""A throttle in the Task Runner's planning or review turn is waited out.

The review turn answered every error with "could not verify the step", and planning with
an empty plan. Near the account's request limit the two follow each other: the review of
a finished step is throttled, the new plan it leads to is throttled too, and the run ends
as "Re-plan failed" with its work done.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import context as context_mod
from kiro_crew import task_executor
from kiro_crew.acp.client import AcpError
from kiro_crew.llm_helpers import TRANSIENT_RETRIES
from kiro_crew.providers.base import LLMEvent
from kiro_crew.sandbox import SandboxCeilingUnsealable
from kiro_crew.task_planner import decompose
from kiro_crew.taskrunner import Step, TaskRun


def _throttle() -> AcpError:
    exc = AcpError("the provider is throttling requests")
    exc.transient = exc.throttle = True
    return exc


def _refusal() -> AcpError:
    exc = AcpError("not signed in")
    exc.transient = False
    return exc


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The waits between tries, none of them slept."""
    slept: list[float] = []

    async def sleep(secs: float) -> None:
        slept.append(secs)

    monkeypatch.setattr(asyncio, "sleep", sleep)  # flake-ok: only this test runs on the loop
    monkeypatch.setattr(context_mod, "inherit_session_memory", AsyncMock(return_value=None))
    return slept


def _sessions(client: object) -> MagicMock:
    sessions = MagicMock(reset=AsyncMock())
    sessions.open_task_session = AsyncMock(return_value=(client, True, False))
    return sessions


async def _review(monkeypatch: pytest.MonkeyPatch, answers: list) -> tuple[bool, Step, MagicMock]:
    monkeypatch.setattr(task_executor, "stream_and_collect_json", AsyncMock(side_effect=answers))
    sessions = _sessions(object())
    step = Step(index=1, title="write a", description="d")
    run = TaskRun(spec_path="/t.md", spec_content="s", tasks=[step])
    return await task_executor.self_review(run, step, sessions, "agent"), step, sessions


async def _plan(answers: list, tmp_path: Path) -> tuple[list, MagicMock]:
    left = list(answers)

    async def stream(_prompt: str):
        answer = left.pop(0)
        if isinstance(answer, Exception):
            raise answer
        yield LLMEvent(kind="text_chunk", text=json.dumps(answer))
        yield LLMEvent(kind="complete")

    sessions = _sessions(MagicMock(stream=stream))
    return await decompose("Build it", sessions, work_dir=str(tmp_path)), sessions


@pytest.mark.asyncio
async def test_a_throttled_review_is_asked_again_on_a_fresh_session(
    monkeypatch: pytest.MonkeyPatch, waits: list[float]
) -> None:
    ok, step, sessions = await _review(monkeypatch, [_throttle(), _throttle(), {"ok": True}])
    assert ok is True and step.error == ""
    assert len(waits) == 2 and 0 < waits[0] < waits[1]
    assert sessions.open_task_session.await_count == sessions.reset.await_count == 3


@pytest.mark.asyncio
async def test_a_review_that_stays_throttled_still_fails_closed(
    monkeypatch: pytest.MonkeyPatch, waits: list[float]
) -> None:
    ok, step, _ = await _review(monkeypatch, [_throttle()] * (TRANSIENT_RETRIES + 1))
    assert ok is False
    assert step.error.startswith("Self-review could not verify the step")
    assert len(waits) == TRANSIENT_RETRIES


@pytest.mark.asyncio
async def test_a_throttled_review_sends_one_request_per_try(
    monkeypatch: pytest.MonkeyPatch, waits: list[float]
) -> None:
    """The collector's own retry would multiply this one."""
    sent: list[str] = []

    async def stream(prompt: str):
        sent.append(prompt)
        raise _throttle()
        yield

    step = Step(index=1, title="write a", description="d")
    run = TaskRun(spec_path="/t.md", spec_content="s", tasks=[step])
    client = MagicMock(stream=stream, context_usage_pct=MagicMock(return_value=0.0))
    assert await task_executor.self_review(run, step, _sessions(client), "agent") is False
    assert len(sent) == TRANSIENT_RETRIES + 1 and len(waits) == TRANSIENT_RETRIES


@pytest.mark.asyncio
async def test_a_sandbox_refusal_is_not_taken_for_a_throttle(
    waits: list[float], tmp_path: Path
) -> None:
    refusal = SandboxCeilingUnsealable("cannot seal /home/x/throttle-service/.git/config")
    with pytest.raises(SandboxCeilingUnsealable):
        await _plan([refusal], tmp_path)
    assert waits == []


@pytest.mark.asyncio
async def test_a_throttled_plan_is_asked_for_again(waits: list[float], tmp_path: Path) -> None:
    tasks, sessions = await _plan([_throttle(), {"steps": [{"title": "A"}]}], tmp_path)
    assert [t.title for t in tasks] == ["A"]
    assert len(waits) == 1
    assert sessions.reset.await_count == 2


@pytest.mark.asyncio
async def test_a_plan_that_stays_throttled_is_no_plan(waits: list[float], tmp_path: Path) -> None:
    tasks, _ = await _plan([_throttle()] * (TRANSIENT_RETRIES + 1), tmp_path)
    assert tasks == [] and len(waits) == TRANSIENT_RETRIES


@pytest.mark.asyncio
async def test_an_error_that_waiting_does_not_cure_is_not_retried(
    monkeypatch: pytest.MonkeyPatch, waits: list[float], tmp_path: Path
) -> None:
    ok, _step, _ = await _review(monkeypatch, [_refusal()])
    tasks, _ = await _plan([_refusal()], tmp_path)
    assert ok is False and tasks == [] and waits == []
