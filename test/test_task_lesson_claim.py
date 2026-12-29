"""The lesson of a failed task gives back only a permit it holds."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from kiro_crew.taskrunner_parts import run_reporting
from kiro_crew.testing.wait import finished


@pytest.mark.asyncio
async def test_a_run_stopped_while_its_lesson_waits_leaves_the_running_turn_its_permit():
    permit = asyncio.BoundedSemaphore(1)
    await permit.acquire()  # the running turn's
    waiting = asyncio.Event()

    async def claim(_key: str, **_kwargs: object) -> None:
        waiting.set()
        await permit.acquire()

    sessions = SimpleNamespace(
        get_or_create=claim,
        release=lambda _key: permit.release(),
        recycle_background=AsyncMock(),
    )
    runner = SimpleNamespace(_sessions=sessions, _ctx=None)
    lesson = asyncio.ensure_future(run_reporting._call_llm_for_lesson(runner, "p"))
    await finished(waiting.wait(), "the lesson's claim")
    lesson.cancel()
    with pytest.raises(asyncio.CancelledError):
        await finished(lesson, "the stopped lesson")

    assert permit.locked()
    sessions.recycle_background.assert_not_awaited()
