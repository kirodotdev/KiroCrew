"""A re-run of a Task Runner step that gave up on a shared runtime's deaths gets its recoveries.

A step whose runtime is shared (its own sub-agents ride it) is not charged for
that runtime's deaths: each one advances the shared-death streak instead of the
step's ``recoveries``, and the step gives up once the further-along of the two
passes ``MAX_RECOVERIES``. ``recoveries`` starts at 0 on every ``execute_task``
call. The streak is keyed by the step's session key, which a re-run of the
failed run reuses (``taskrunner:<run id>:task<N>``), so unless it is cleared
where its own counter is, the re-run inherits the given-up streak and gives up
on its first death with a count that names deaths of the earlier run.

The test counts prompts sent and reads the step's error; it never reads a clock.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from taskrunner_helpers import _make_mock_sessions

from kiro_crew import runtime_death, task_executor
from kiro_crew.task_models import MAX_RECOVERIES, Project, Task, TaskStatus


class _Runtime:
    """A weak-referenceable stand-in for the step's AcpRuntime."""


@pytest.mark.asyncio
async def test_a_rerun_after_shared_deaths_gives_up_only_on_its_own_deaths(
    tmp_path: Path, monkeypatch
) -> None:
    from kiro_crew.acp.client import AcpProcessDied
    from kiro_crew.providers.base import LLMEvent

    monkeypatch.setattr(runtime_death, "_shared_streaks", {})
    runtime = _Runtime()
    prompts: list[str] = []
    deaths_left = {"n": MAX_RECOVERIES + 1}

    async def _stream(msg: str):
        prompts.append(msg)
        if deaths_left["n"] > 0:
            deaths_left["n"] -= 1
            # The step's runtime dies while it multiplexes the step and its
            # sub-agent: announced once, as the ACP layer does in _mark_dead.
            runtime_death.announce(
                runtime,
                reason="process exited (code=137)",
                expected=False,
                leases=1,
                acp_sessions=2,
            )
            raise AcpProcessDied("Process exited during prompt")
        yield LLMEvent(kind="text_chunk", text="Done.")
        yield LLMEvent(kind="complete")

    provider = MagicMock()
    provider._runtime = runtime
    provider.stream = _stream
    provider.approve_tool = AsyncMock()
    provider.context_usage_pct = MagicMock(return_value=0.0)
    sessions = _make_mock_sessions()
    sessions.get_or_create = AsyncMock(return_value=(provider, True, False))

    run = Project(spec_path=str(tmp_path / "t.md"), spec_content="s", status="running")
    task = Task(index=1, title="Build it", description="build the thing")
    run.tasks = [task]

    async def _execute() -> bool:
        return await task_executor.execute_task(
            run=run,
            task=task,
            sessions=sessions,
            ctx=None,
            agent="",
            on_tool_approval=None,
            auto_test=False,
            test_cmd=None,
            work_dir=tmp_path,
            on_notify=AsyncMock(),
            session_key="taskrunner:run-1:task1",
        )

    # The first run: three shared deaths in a row, so the step gives up.
    assert await _execute() is False
    assert len(prompts) == MAX_RECOVERIES + 1
    assert "giving up" in task.error

    # The person re-runs the failed run (taskrunner resets the step to pending
    # and executes it again under the same session key). Its runtime dies once
    # more while shared, then the step lands.
    task.status, task.error, task.result, task.attempts = TaskStatus.PENDING, "", "", 0
    prompts.clear()
    deaths_left["n"] = 1
    passed = await _execute()

    assert passed is True and len(prompts) == 2, (
        f"the re-run sent {len(prompts)} prompt(s) and ended {task.status}: "
        f"{task.error!r} -- one death of this run spent the whole recovery budget"
    )
