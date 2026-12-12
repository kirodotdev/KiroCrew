"""A workflow step whose agent turn was cut short fails the step.

A gateway restart cancels the running turns, and the engine ends a turn at its
request cap, its output cap, on a refusal or when the tool-stall watchdog finds
a call hung. Returning their cut-off text as the
step result made the run read ``finished`` with partial answers. Both executors
(``agent_exec.build_agent_fn`` and ``agent_pool._run_step``) must raise instead:
``WorkflowStepInterrupted`` for a cancel, a plain error naming the stop otherwise.
"""

from __future__ import annotations

import re
from types import SimpleNamespace

import pytest

import kiro_crew.workflows.agent_exec as agent_exec
import kiro_crew.workflows.agent_pool as agent_pool
from kiro_crew.workflows import WorkflowStepInterrupted
from kiro_crew.workflows.runner import WorkflowRunner

_STOPPED = ["cancelled", "error: cancel unacked"]
#: Turns the engine ended at a cap, a refusal, a failed compaction or a hung
#: tool call (the tool-stall watchdog's stop): nothing outside cut them, but
#: their text is still not a finished answer.
_ENGINE_STOPPED = [
    "max_turn_requests",
    "max_tokens",
    "refusal",
    "error: compaction failed",
    "error: tool stall",
]


def _stream_ending(stop_reason: str, text: str):
    async def stream(provider, message, *, on_complete=None, **kw):
        on_complete(SimpleNamespace(stop_reason=stop_reason))
        return text

    return stream


class _Sessions:
    def __init__(self) -> None:
        self.released: list[str] = []

    async def get_or_create(self, key, **kw):
        return SimpleNamespace(key=key), True, False

    def release(self, key, *, cleanup=False):
        self.released.append(key)


@pytest.mark.asyncio
@pytest.mark.parametrize("stop_reason", _STOPPED)
async def test_per_call_step_fails_a_turn_stopped_from_outside(monkeypatch, stop_reason) -> None:
    monkeypatch.setattr(
        agent_exec, "stream_and_collect", _stream_ending(stop_reason, "fake slow chunk 0")
    )
    sessions = _Sessions()
    fn = agent_exec.build_agent_fn(sessions, run_id="wf_x")

    with pytest.raises(Exception, match="stopped before it finished"):
        await fn("slow", {})
    assert len(sessions.released) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("stop_reason", _STOPPED)
async def test_pooled_step_fails_a_turn_stopped_from_outside(monkeypatch, stop_reason) -> None:
    monkeypatch.setattr(
        agent_pool, "stream_and_collect", _stream_ending(stop_reason, "fake slow chunk 0")
    )

    with pytest.raises(Exception, match="stopped before it finished"):
        await agent_pool._run_step(object(), "slow", key="wf-pool:wf_x:0")


@pytest.mark.asyncio
@pytest.mark.parametrize("stop_reason", _ENGINE_STOPPED)
async def test_per_call_step_fails_a_turn_the_engine_stopped_early(
    monkeypatch, stop_reason
) -> None:
    monkeypatch.setattr(
        agent_exec, "stream_and_collect", _stream_ending(stop_reason, "half an answer")
    )
    sessions = _Sessions()
    fn = agent_exec.build_agent_fn(sessions, run_id="wf_x")

    with pytest.raises(Exception, match=re.escape(f"({stop_reason})")) as caught:
        await fn("long", {})
    assert not isinstance(caught.value, WorkflowStepInterrupted)
    assert len(sessions.released) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("stop_reason", _ENGINE_STOPPED)
async def test_pooled_step_fails_a_turn_the_engine_stopped_early(monkeypatch, stop_reason) -> None:
    monkeypatch.setattr(
        agent_pool, "stream_and_collect", _stream_ending(stop_reason, "half an answer")
    )

    with pytest.raises(Exception, match=re.escape(f"({stop_reason})")) as caught:
        await agent_pool._run_step(object(), "long", key="wf-pool:wf_x:0")
    assert not isinstance(caught.value, WorkflowStepInterrupted)


@pytest.mark.asyncio
@pytest.mark.parametrize("stop_reason", ["", None])
async def test_an_absent_stop_reason_keeps_its_text(monkeypatch, stop_reason) -> None:
    monkeypatch.setattr(agent_exec, "stream_and_collect", _stream_ending(stop_reason, "done"))
    monkeypatch.setattr(agent_pool, "stream_and_collect", _stream_ending(stop_reason, "done"))

    assert await agent_exec.build_agent_fn(_Sessions(), run_id="wf_x")("quick", {}) == "done"
    assert await agent_pool._run_step(object(), "quick", key="wf-pool:wf_x:0") == "done"


@pytest.mark.asyncio
@pytest.mark.parametrize("stop_reason", _ENGINE_STOPPED)
async def test_a_run_whose_step_the_engine_stopped_early_does_not_return_the_cut_text(
    monkeypatch, stop_reason
) -> None:
    monkeypatch.setattr(
        agent_exec, "stream_and_collect", _stream_ending(stop_reason, "half an answer")
    )
    runner = WorkflowRunner(agent_fn=agent_exec.build_agent_fn(_Sessions(), run_id="wf_c"))

    res = await runner.run(_SLOW_SCRIPT, run_id="wf_c", now="2026-01-01T00:00:00Z")

    assert res.result is None
    agent_done = [e for e in res.events if e.type == "agent_finished"]
    assert len(agent_done) == 1
    assert agent_done[0].data["ok"] is False
    assert stop_reason in agent_done[0].data["error"]
    assert res.events[-1].type == "run_finished"


@pytest.mark.asyncio
async def test_an_ordinary_end_turn_keeps_its_text(monkeypatch) -> None:
    monkeypatch.setattr(agent_exec, "stream_and_collect", _stream_ending("end_turn", "done"))
    monkeypatch.setattr(agent_pool, "stream_and_collect", _stream_ending("end_turn", "done"))

    assert await agent_exec.build_agent_fn(_Sessions(), run_id="wf_x")("quick", {}) == "done"
    assert await agent_pool._run_step(object(), "quick", key="wf-pool:wf_x:0") == "done"


_SLOW_SCRIPT = "\n".join(
    [
        'META = {"name": "slow"}',
        "async def workflow(ctx):",
        "    return await ctx.agent('slow')",
        "",
    ]
)


@pytest.mark.asyncio
@pytest.mark.parametrize("stop_reason", _STOPPED)
async def test_a_run_whose_step_was_stopped_ends_failed(monkeypatch, stop_reason) -> None:
    monkeypatch.setattr(
        agent_exec, "stream_and_collect", _stream_ending(stop_reason, "fake slow chunk 0")
    )
    runner = WorkflowRunner(agent_fn=agent_exec.build_agent_fn(_Sessions(), run_id="wf_r"))

    res = await runner.run(_SLOW_SCRIPT, run_id="wf_r", now="2026-01-01T00:00:00Z")

    assert res.ok is False
    assert res.result is None
    terminal = res.events[-1]
    assert terminal.type == "run_failed"
    assert terminal.data["where"] == "interrupted"
    assert "stopped before it finished" in terminal.data["error"]
    assert "run_finished" not in [e.type for e in res.events]


@pytest.mark.asyncio
async def test_a_run_whose_step_failed_on_its_own_still_finishes() -> None:
    async def agent(prompt, opts):
        raise RuntimeError("agent died")

    res = await WorkflowRunner(agent_fn=agent).run(
        _SLOW_SCRIPT, run_id="wf_o", now="2026-01-01T00:00:00Z"
    )

    assert res.ok is True
    assert res.events[-1].type == "run_finished"
