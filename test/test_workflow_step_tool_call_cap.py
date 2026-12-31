"""A workflow step whose turn hits the per-step tool-call cap fails the step.

``_MAX_TURNS_PER_STEP`` (200) makes ``stream_and_collect`` stop reading the turn at
the 201st tool call and return the text collected so far, with no ``EVENT_COMPLETE``.
That text is the opening of an unfinished turn, like a turn the engine ended at its
own ``max_turn_requests`` cap, so the step must fail with the stop named instead of
resolving to it as the step's answer. Both executors (``build_agent_fn`` and
``agent_pool._run_step``) run with the real ``stream_and_collect``.

The test counts what reaches the run: the tool calls read, the ``agent_finished``
``ok`` flag and the result the script gets. No clock is read.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import kiro_crew.workflows.agent_exec as agent_exec
import kiro_crew.workflows.agent_pool as agent_pool
from kiro_crew.agent_sdk.drivers.acp_vocab import (
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
)
from kiro_crew.providers import LLMEvent
from kiro_crew.workflows.runner import WorkflowRunner

_CAP = agent_exec._MAX_TURNS_PER_STEP
_OPENING = "I'll start by reading every module. "
_ANSWER = "FINAL ANSWER"


def _turn(tool_calls: int) -> list[LLMEvent]:
    events = [LLMEvent(kind=EVENT_TEXT_CHUNK, text=_OPENING)]
    for i in range(tool_calls):
        events.append(LLMEvent(kind=EVENT_TOOL_CALL, tool_call_id=f"t{i}", title=f"read f{i}.py"))
    events.append(LLMEvent(kind=EVENT_TEXT_CHUNK, text=_ANSWER))
    events.append(LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"))
    return events


class _Provider:
    def __init__(self, events: list[LLMEvent]) -> None:
        self._events = events
        self.tool_calls_read = 0

    async def stream(self, message: str):
        for event in self._events:
            if event.kind == EVENT_TOOL_CALL:
                self.tool_calls_read += 1
            yield event

    async def cancel(self) -> None:
        pass


class _Sessions:
    def __init__(self, provider: _Provider) -> None:
        self.provider = provider
        self.released: list[str] = []

    async def get_or_create(self, key, **kw):
        return self.provider, False, False

    def release(self, key, *, cleanup=False):
        self.released.append(key)


async def _acquire(sessions, key, **kw):
    return await sessions.get_or_create(key)


@pytest.fixture
def quiet_stream():
    """No SEL rows, hook fires, usage rows or identity writes leave the test."""
    turn_stream = "kiro_crew.llm_helpers_parts.turn_stream"
    usage_row = AsyncMock()
    with (
        patch("kiro_crew.llm_helpers._sel", return_value=MagicMock()),
        patch(f"{turn_stream}.fire_tool_hooks", AsyncMock()),
        patch(f"{turn_stream}.get_global_hook_store", MagicMock()),
        patch.object(agent_exec, "persist_step_usage_row", usage_row),
        patch("kiro_crew.messaging.identity.publish_turn_identity", AsyncMock()),
        patch.object(agent_exec, "acquire_step_session", _acquire),
    ):
        yield usage_row


_SCRIPT = "\n".join(
    [
        'META = {"name": "long-step"}',
        "async def workflow(ctx):",
        "    return await ctx.agent('refactor every module')",
        "",
    ]
)


async def _run(tool_calls: int):
    provider = _Provider(_turn(tool_calls))
    sessions = _Sessions(provider)
    runner = WorkflowRunner(agent_fn=agent_exec.build_agent_fn(sessions, run_id="wf_cap"))
    res = await runner.run(_SCRIPT, run_id="wf_cap", now="2026-01-01T00:00:00Z")
    finished = [e for e in res.events if e.type == "agent_finished"]
    return provider, sessions, res, finished


@pytest.mark.asyncio
@pytest.mark.parametrize("over", [1, 50])
async def test_a_step_cut_at_the_tool_call_cap_is_not_recorded_as_its_answer(
    quiet_stream, over
) -> None:
    provider, sessions, res, finished = await _run(_CAP + over)

    # The cap really cut the turn: its tail, and its answer, were never read.
    assert provider.tool_calls_read == _CAP + 1
    assert len(finished) == 1
    assert finished[0].data["ok"] is False, (
        f"a step cut at tool call {_CAP + 1} of {_CAP + over} was recorded ok, "
        f"and the script got {res.result!r} as its answer"
    )
    assert res.result is None
    assert "incomplete (max_turn_requests)" in finished[0].data["error"]
    # The cut turn still spent what it spent: its usage row is written.
    assert quiet_stream.await_count == 1
    assert len(sessions.released) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_calls", [0, 1, _CAP])
async def test_a_step_within_the_cap_keeps_its_answer(quiet_stream, tool_calls) -> None:
    provider, _sessions, res, finished = await _run(tool_calls)

    assert [e.data["ok"] for e in finished] == [True]
    # Text after a tool call starts a new paragraph.
    gap = "\n\n" if tool_calls else ""
    assert res.result == _OPENING + gap + _ANSWER


@pytest.mark.asyncio
async def test_the_pooled_executor_fails_a_step_cut_at_the_cap(quiet_stream) -> None:
    provider = _Provider(_turn(_CAP + 1))

    with pytest.raises(RuntimeError, match=r"incomplete \(max_turn_requests\)"):
        await agent_pool._run_step(provider, "refactor", key="wf-pool:wf_cap:0")
    assert provider.tool_calls_read == _CAP + 1


@pytest.mark.asyncio
async def test_the_pooled_executor_keeps_a_step_at_the_cap(quiet_stream) -> None:
    provider = _Provider(_turn(_CAP))

    assert await agent_pool._run_step(provider, "refactor", key="wf-pool:wf_cap:0") == (
        _OPENING + "\n\n" + _ANSWER
    )
