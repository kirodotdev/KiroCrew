"""A task step whose per-chat agent process exits is recovered like any other death.

The per-chat ``AcpClient`` (claude, opencode, goose, pi ...) reports a child that exited
under a live prompt as ``ACP process exited (code=N)``. It must raise that as
``AcpProcessDied``, the type the shared runtime raises for the same death, so the task
runner's recovery arm (own budget, session reset, a resume hint so a tool that may
already have run is not restated) takes it.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from taskrunner_helpers import _make_mock_provider, _make_mock_sessions

from kiro_crew.acp.client import AcpClient, AcpError, AcpProcessDied
from kiro_crew.providers.base import LLMEvent
from kiro_crew.taskrunner import Step, StepStatus, TaskRun, TaskRunner
from kiro_crew.testing.ids import UNALLOCATABLE_PID


async def _exit_error_of_a_per_chat_client(backend: str) -> BaseException:
    """The exception the real per-chat client raises when its child exited mid-prompt."""
    client = AcpClient(acp_backend=backend)
    client.ensure_ready = AsyncMock()
    client._send_prompt = AsyncMock(return_value=1)
    client._session_id = "s1"
    process = MagicMock()
    process.pid = UNALLOCATABLE_PID
    process.returncode = 1
    reader = asyncio.StreamReader()
    reader.feed_eof()
    process.stdout = reader
    process.stderr = None
    client._process = process
    with pytest.raises(AcpError) as caught:
        async for _event in client._dispatch_events(1, 60):
            pass
    return caught.value


async def _run_step_that_exits_once(tmp_path: Path, backend: str):
    """A step that streams text, calls a tool, then meets the per-chat child's exit once."""
    exit_error = await _exit_error_of_a_per_chat_client(backend)
    sessions = _make_mock_sessions()
    prompts: list[str] = []
    provider = _make_mock_provider("pushed")

    async def _emit_then_exit_then_succeed(msg: str):
        prompts.append(msg)
        if len(prompts) == 1:
            yield LLMEvent(kind="text_chunk", text="Pushing now.")
            yield LLMEvent(kind="tool_call", title="git push origin main")
            raise exit_error
        yield LLMEvent(kind="text_chunk", text="Done.")
        yield LLMEvent(kind="complete")

    provider.stream = _emit_then_exit_then_succeed
    sessions.get_or_create = AsyncMock(return_value=(provider, True, False))
    runner = TaskRunner(sessions=sessions, auto_test=False, work_dir=tmp_path)
    run = TaskRun(spec_path=str(tmp_path / "t.md"), spec_content="s", status="running")
    step = Step(index=1, title="Push the branch", description="git push")
    run.tasks = [step]
    assert await runner._execute_single_task(run, step)
    assert step.status == StepStatus.PASSED
    return prompts, step


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["opencode", "claude"])
async def test_a_per_chat_child_exit_is_a_typed_process_death(backend: str) -> None:
    exc = await _exit_error_of_a_per_chat_client(backend)
    assert isinstance(exc, AcpProcessDied)
    assert str(exc).startswith("ACP process exited (code=1")


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["opencode", "claude"])
async def test_the_retry_after_a_per_chat_agent_exit_inspects_state_first(
    tmp_path: Path, backend: str
) -> None:
    prompts, _step = await _run_step_that_exits_once(tmp_path, backend)
    assert "## Resume (do not restart)" not in prompts[0]
    assert "## Resume (do not restart)" in prompts[1]


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["opencode", "claude"])
async def test_a_per_chat_agent_exit_is_a_recovery_not_a_logic_attempt(
    tmp_path: Path, backend: str
) -> None:
    _prompts, step = await _run_step_that_exits_once(tmp_path, backend)
    assert step.attempts == 1
