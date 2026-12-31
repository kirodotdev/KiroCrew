"""A Task Runner step whose turn says the harness is signed out fails at once.

Signing in is the only fix, so a re-prompt meets the same answer: the step ends on its
first attempt with the sign-in message, instead of three tries and "Loop detected", and
the run ends with it rather than re-planning, which is one more turn on that harness.
A transient backend error keeps its bounded retries, and a repeat of one ordinary error
is still a loop (``test_taskrunner_v2_scenarios_edge_cases.py``).
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from taskrunner_v2_scenarios_helpers import _passthrough_sandbox  # noqa: F401
from taskrunner_v2_scenarios_helpers import _llm_event, _mock_sessions

from kiro_crew.acp import client as acp_client
from kiro_crew.taskrunner import Step, StepStatus, TaskRun, TaskRunner

#: What KAS answers a prompt with when nobody is signed in to Kiro Crew.
_KAS_SIGNED_OUT = {
    "code": -32000,
    "message": "Sign in to Kiro to send a prompt.",
    "data": {"errorType": "SignInRequiredError", "retryErrorType": "CLIENT_ERROR"},
}


def _signed_out_error() -> acp_client.AcpError:
    with pytest.raises(acp_client.AcpError) as caught:
        acp_client._raise_acp_error(_KAS_SIGNED_OUT, None, backend="kas")
    return caught.value


def _runner_with(stream, tmp_path: Path) -> tuple[TaskRunner, TaskRun, Step, list[str]]:
    sessions = _mock_sessions()
    provider = MagicMock()
    provider.stream = stream
    provider.approve_tool = AsyncMock()
    provider.context_usage_pct = MagicMock(return_value=0.0)
    sessions.get_or_create = AsyncMock(return_value=(provider, True, False))
    runner = TaskRunner(sessions=sessions, auto_test=False, work_dir=tmp_path)
    run = TaskRun(spec_path=str(tmp_path / "t.md"), spec_content="s", status="running")
    step = Step(index=1, title="Signed out", description="d")
    run.tasks = [step]
    notified: list[str] = []
    runner._on_notify = AsyncMock(side_effect=lambda t, b, tid="": notified.append(t))
    return runner, run, step, notified


def _queue_row(runner: TaskRunner) -> MagicMock:
    """A task-queue row the step runs under, as ``_taskq_admit_step`` hands it over."""
    handle = MagicMock()
    handle.running_async = AsyncMock(return_value=True)
    handle.fail_async = AsyncMock()
    handle.admission.recorded_answer_async = AsyncMock(return_value=None)
    handle.admission.yield_dependency = AsyncMock(return_value=True)
    runner._task_admission = MagicMock()
    runner._taskq_admit_step = AsyncMock(return_value=handle)  # type: ignore[method-assign]
    return handle


@pytest.mark.asyncio
@pytest.mark.parametrize("queued", [False, True], ids=["no-queue", "queue"])
async def test_a_signed_out_turn_fails_the_step_and_the_run_on_its_first_attempt(
    tmp_path: Path, queued: bool
) -> None:
    calls = 0

    async def _signed_out(msg: str):
        nonlocal calls
        calls += 1
        raise _signed_out_error()
        yield  # pragma: no cover

    runner, run, step, notified = _runner_with(_signed_out, tmp_path)
    row = _queue_row(runner) if queued else None

    await runner._execute_tasks(run, "hk")

    assert calls == 1
    assert step.attempts == 1
    assert step.status == StepStatus.FAILED
    assert step.error == str(_signed_out_error())
    assert not any("Possible loop" in n for n in notified)
    assert run.status == "failed"
    assert run.error == f"Task {step.index} failed: {step.error}"
    assert run.replan_count == 0
    if row is not None:
        row.admission.yield_dependency.assert_not_awaited()
        row.fail_async.assert_awaited_once_with(step.error)


@pytest.mark.asyncio
async def test_a_transient_backend_error_still_gets_a_retry(tmp_path: Path) -> None:
    calls = 0

    async def _busy_then_done(msg: str):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise acp_client.AcpError("service unavailable", transient=True)
        yield _llm_event("text_chunk", "done")
        yield _llm_event("complete")

    runner, run, step, _ = _runner_with(_busy_then_done, tmp_path)

    assert await runner._execute_single_task(run, step)

    assert step.attempts == 2
    assert step.status == StepStatus.PASSED
