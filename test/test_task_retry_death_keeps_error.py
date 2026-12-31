"""A re-run of a retry attempt keeps the error that retry is fixing.

Attempt 1 lands, but the step's tests fail, so attempt 2's prompt carries the
test output under "Previous Attempt Failed". When attempt 2 is cut and run again
without spending an attempt (a runtime death, or a dependency wait such as a
429), the re-run is still the retry of attempt 1's failure: its prompt must
still carry the failing test output, and any "partial output before crash" it
quotes must be attempt 2's own text, not attempt 1's finished reply.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from taskrunner_helpers import _make_mock_sessions

from kiro_crew import task_executor
from kiro_crew.task_models import Project, Task, TaskStatus

TEST_OUTPUT = "FAILED test_math.py::test_add - assert add(1, 2) == 4"
FIRST_REPLY = "Wrote add() in math_utils.py."
SECOND_PARTIAL = "Fixing the off-by-one in add()."


async def _run(tmp_path: Path, monkeypatch, cut: str) -> tuple[bool, list[str], Task]:
    from kiro_crew.acp.client import AcpProcessDied
    from kiro_crew.providers.base import LLMEvent

    prompts: list[str] = []
    provider = MagicMock()

    async def _stream(msg: str):
        prompts.append(msg)
        if len(prompts) == 1:
            yield LLMEvent(kind="text_chunk", text=FIRST_REPLY)
            yield LLMEvent(kind="complete")
            return
        if len(prompts) == 2:
            if cut == "death-after-output":
                yield LLMEvent(kind="text_chunk", text=SECOND_PARTIAL)
            if cut == "dependency-wait":
                raise RuntimeError("429 Too Many Requests")
            raise AcpProcessDied("Process exited during prompt")
        yield LLMEvent(kind="text_chunk", text="Fixed.")
        yield LLMEvent(kind="complete")

    provider.stream = _stream
    provider.approve_tool = AsyncMock()
    provider.context_usage_pct = MagicMock(return_value=0.0)
    sessions = _make_mock_sessions()
    sessions.get_or_create = AsyncMock(return_value=(provider, True, False))

    verdicts = iter([(False, TEST_OUTPUT), (True, "1 passed")])

    async def _run_tests(cmd, work_dir):
        return next(verdicts)

    monkeypatch.setattr(task_executor, "run_tests", _run_tests)
    kwargs: dict = {}
    if cut == "dependency-wait":
        from kiro_crew.taskq import dependency

        signal = SimpleNamespace(
            retryable=True, dependency_scope="model", kind="rate_limit", detail="retry later"
        )
        monkeypatch.setattr(dependency, "classify_exception", lambda exc: signal)
        admission = SimpleNamespace(
            yield_dependency=AsyncMock(return_value=True),
            consume_answer_async=AsyncMock(),
            recorded_answer_async=AsyncMock(return_value=None),
        )
        kwargs["taskq"] = SimpleNamespace(task_id="row-1", admission=admission)

    run = Project(spec_path=str(tmp_path / "t.md"), spec_content="s", status="running")
    task = Task(index=1, title="Add add()", description="write add() and make its test pass")
    run.tasks = [task]
    passed = await task_executor.execute_task(
        run=run,
        task=task,
        sessions=sessions,
        ctx=None,
        agent="",
        on_tool_approval=None,
        auto_test=True,
        test_cmd=["pytest"],
        work_dir=tmp_path,
        on_notify=AsyncMock(),
        session_key="k",
        **kwargs,
    )
    return passed, prompts, task


def _failed_section(prompt: str) -> str:
    return prompt.split("## Previous Attempt Failed", 1)[-1].split("\n## ", 1)[0]


@pytest.mark.parametrize("cut", ["death-silent", "death-after-output", "dependency-wait"])
@pytest.mark.asyncio
async def test_a_rerun_of_a_retry_keeps_the_failure_it_retries(
    tmp_path: Path, monkeypatch, cut: str
) -> None:
    passed, prompts, task = await _run(tmp_path, monkeypatch, cut)

    assert passed and task.status == TaskStatus.PASSED
    assert len(prompts) == 3
    assert TEST_OUTPUT in prompts[1], "attempt 2 names the failing test"
    rerun = _failed_section(prompts[2])
    assert TEST_OUTPUT in rerun, (
        f"[{cut}] the re-run of retry attempt 2 lost the failing test output; "
        f"its 'Previous Attempt Failed' section reads:{rerun[:300]!r}"
    )
    assert FIRST_REPLY not in rerun, (
        f"[{cut}] the re-run quotes attempt 1's finished reply as attempt 2's "
        f"partial output:{rerun[:300]!r}"
    )
    if cut == "death-after-output":
        assert SECOND_PARTIAL in rerun, "attempt 2's own partial output is quoted"
