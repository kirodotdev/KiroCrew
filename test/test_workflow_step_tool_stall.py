"""A workflow step whose turn the tool-stall watchdog ended does not pass.

The ACP watchdog ends a turn whose tool call went silent (a shell blocked on
input, a dead shell child, an opaque call past its window) with an
``EVENT_COMPLETE`` whose stop reason is ``error: tool stall``. When its evidence
is not a per-call silence timer, ``stream_and_collect`` sends no continuation and
returns the text collected so far. That text is what the model wrote BEFORE the
stalled call ("Running the tests now."), not the step's answer. Every executor
path must fail the step, as the task runner does (``subagent.md`` Stop reason
table: "attempt fails"), instead of recording that text as the step's result.

Runs the real ``stream_and_collect`` against a fake provider.
"""

from __future__ import annotations

import pytest

import kiro_crew.workflows.agent_exec as agent_exec
import kiro_crew.workflows.agent_pool as agent_pool
from kiro_crew.acp.liveness import VERDICT_DEAD, VERDICT_STUCK_INPUT, VERDICT_UNKNOWN
from kiro_crew.acp.types import AcpEvent
from kiro_crew.agent_sdk.drivers.acp_vocab import (
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    STOP_RECOVERY_MAX_RETRIES,
)
from kiro_crew.timed_out_call import EVIDENCE_SILENCE_TIMER
from kiro_crew.workflows.runner import WorkflowRunner

_BEFORE_THE_CALL = "Running the test suite now."


def _watchdog_text(verdict: str, evidence: str) -> str:
    """The completion text the watchdog writes for a stall it ended."""
    return f"verdict={verdict}; idle_secs=300; processes_terminated=0; {evidence}"


#: A stall end of each oracle verdict that carries no silence timer, so no
#: continuation is sent.
_STALL_EVIDENCE = [
    _watchdog_text(VERDICT_STUCK_INPUT, "stdin read blocked"),
    _watchdog_text(VERDICT_DEAD, "shell child exited"),
    _watchdog_text(VERDICT_UNKNOWN, "opaque call past window"),
]


class _StallingProvider:
    """Streams a lead-in line, starts a shell call, then the watchdog's stall end."""

    def __init__(self, key: str, evidence: str) -> None:
        self.key = key
        self.evidence = evidence
        self.prompts: list[str] = []

    async def stream(self, message: str, **_kw):
        self.prompts.append(message)
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text=_BEFORE_THE_CALL)
        yield AcpEvent(
            kind=EVENT_TOOL_CALL, tool_call_id="t1", title="npm test", tool_kind="execute"
        )
        yield AcpEvent(
            kind=EVENT_COMPLETE,
            stop_reason="error: tool stall",
            title="npm test",
            text=self.evidence,
        )


class _Sessions:
    def __init__(self, evidence: str) -> None:
        self.evidence = evidence
        self.providers: list[_StallingProvider] = []
        self.released: list[str] = []

    async def get_or_create(self, key, **_kw):
        provider = _StallingProvider(key, self.evidence)
        self.providers.append(provider)
        return provider, True, False

    def release(self, key, *, cleanup=False):
        self.released.append(key)

    async def destroy(self, key):
        return None


@pytest.fixture
def usage_rows(monkeypatch):
    rows: list[str] = []

    async def _no_row(**kw):
        rows.append(kw["slot_key"])

    async def _no_wait(*_a, **_kw):
        return None

    monkeypatch.setattr(agent_exec, "persist_step_usage_row", _no_row)
    monkeypatch.setattr(agent_exec, "wait_for_declared_mcp", _no_wait)
    return rows


_SCRIPT = "\n".join(
    [
        'META = {"name": "tests"}',
        "async def workflow(ctx):",
        "    return await ctx.agent('run the tests and report the failures')",
        "",
    ]
)


@pytest.mark.asyncio
@pytest.mark.parametrize("evidence", _STALL_EVIDENCE)
async def test_per_call_step_fails_a_turn_the_tool_stall_watchdog_ended(
    evidence, usage_rows
) -> None:
    sessions = _Sessions(evidence)
    fn = agent_exec.build_agent_fn(sessions, run_id="wf_s")

    with pytest.raises(RuntimeError, match=r"\(error: tool stall\)"):
        await fn("run the tests and report the failures", {})
    # One prompt: no continuation was sent, so the stall end is the turn's end.
    assert [len(p.prompts) for p in sessions.providers] == [1]
    assert len(sessions.released) == 1
    # The stalled turn was billed: its usage row is still written, once.
    assert usage_rows == ["wf:wf_s:0"]


@pytest.mark.asyncio
@pytest.mark.parametrize("evidence", _STALL_EVIDENCE)
async def test_pooled_step_fails_a_turn_the_tool_stall_watchdog_ended(evidence) -> None:
    provider = _StallingProvider("wf-pool:wf_s:0", evidence)

    with pytest.raises(RuntimeError, match=r"\(error: tool stall\)"):
        await agent_pool._run_step(provider, "run the tests", key="wf-pool:wf_s:0")


@pytest.mark.asyncio
async def test_a_step_whose_silence_timer_continuations_all_stalled_fails(usage_rows) -> None:
    """A per-call silence timer is continued in place; once that budget is spent
    the stall end is the turn's end, and the step must fail on it too."""
    sessions = _Sessions(
        _watchdog_text(VERDICT_UNKNOWN, f"{EVIDENCE_SILENCE_TIMER}=opaque: no frame for this call")
    )
    fn = agent_exec.build_agent_fn(sessions, run_id="wf_t")

    with pytest.raises(RuntimeError, match=r"\(error: tool stall\)"):
        await fn("run the tests and report the failures", {})
    # The first prompt plus every continuation the budget allows.
    assert len(sessions.providers[0].prompts) == 1 + STOP_RECOVERY_MAX_RETRIES


@pytest.mark.asyncio
@pytest.mark.parametrize("evidence", _STALL_EVIDENCE)
async def test_a_run_whose_step_stalled_does_not_return_the_lead_in(evidence, usage_rows) -> None:
    runner = WorkflowRunner(agent_fn=agent_exec.build_agent_fn(_Sessions(evidence), run_id="wf_r"))

    res = await runner.run(_SCRIPT, run_id="wf_r", now="2026-01-01T00:00:00Z")

    agent_done = [e for e in res.events if e.type == "agent_finished"]
    assert len(agent_done) == 1
    assert agent_done[0].data["ok"] is False, agent_done[0].data
    assert "error: tool stall" in agent_done[0].data["error"]
    assert (
        res.result is None
    ), f"the run's result is the text before the stalled call: {res.result!r}"
