"""A task step's mid-stream ``/compact`` ends within the prompt bound the channels use.

When a step's context overflows, the task runner sends the harness ``/compact`` and
waits for that prompt turn. A harness that keeps streaming without ending the turn
must not hold the step until the provider's own multi-hour prompt deadline: the
runner gives up at ``COMPACT_PROMPT_TIMEOUT_SECS``, as every chat channel does, and
falls back to the session reset it already uses for a failed compaction.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from taskrunner_helpers import _make_mock_sessions

from kiro_crew.messaging import commands as messaging_commands
from kiro_crew.providers.base import LLMEvent
from kiro_crew.taskrunner import Step, TaskRun, TaskRunner
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


def _overflowing_provider(compact) -> MagicMock:
    calls = 0
    provider = MagicMock()

    async def _stream(_msg: str):
        nonlocal calls
        calls += 1
        if calls == 1:
            yield LLMEvent(
                kind="permission_request",
                title="read",
                text="",
                request_id="req-1",
                tool_kind="tool",
            )
        else:
            yield LLMEvent(kind="text_chunk", text="recovered")
            yield LLMEvent(kind="complete")

    provider.stream = _stream
    provider.approve_tool = AsyncMock()
    provider.reject_tool = AsyncMock()
    provider.context_usage_pct = MagicMock(side_effect=[92.0, 30.0, 30.0])
    provider.compact = compact
    provider.wait_for_compaction = AsyncMock(return_value={"type": "completed"})
    return provider


@pytest.mark.asyncio
async def test_a_compact_turn_that_never_ends_falls_back_to_a_reset(
    tmp_path: Path, monkeypatch
) -> None:
    # The bound's size is not under test: the compact never ends, so any bound
    # expires, and a zero one keeps the run short without a timing race.
    monkeypatch.setattr(messaging_commands, "COMPACT_PROMPT_TIMEOUT_SECS", 0)
    never = asyncio.Event()

    async def _compact_never_ends(*_a, **_k) -> None:
        await never.wait()

    sessions = _make_mock_sessions()
    provider = _overflowing_provider(_compact_never_ends)
    sessions.get_or_create = AsyncMock(return_value=(provider, True, False))
    runner = TaskRunner(sessions=sessions, auto_test=False, work_dir=tmp_path)
    run = TaskRun(spec_path=str(tmp_path / "t.md"), spec_content="s", status="running")
    step = Step(index=1, title="Stalled compact", description="desc")
    run.tasks = [step]

    try:
        success = await asyncio.wait_for(
            runner._execute_single_task(run, step), timeout=FALLBACK_TIMEOUT_SECS
        )
    except asyncio.TimeoutError:
        pytest.fail("the step was still waiting on a /compact turn that never ends")
    finally:
        never.set()

    assert success
    sessions.reset.assert_awaited()
    # The timed-out turn took the failure arm, not the completed-compaction wait.
    provider.wait_for_compaction.assert_not_awaited()
    assert "recovered" in (step.result or "")
