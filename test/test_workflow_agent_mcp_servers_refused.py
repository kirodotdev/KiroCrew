"""A refused ``mcp_servers`` on ``ctx.agent`` leaves nothing behind.

With the runtime fabric on, a bad value is refused before the call starts: no
``agent_started`` without its ``agent_finished``, and no in-flight row. Off, the
keyword does not exist (main's ``TypeError``), before anything is recorded too.
"""

from __future__ import annotations

import pytest

from kiro_crew.testing.wait import finished
from kiro_crew.workflows import runner as runner_mod
from kiro_crew.workflows.runner import WorkflowRunner

NOW = "2026-10-28T00:00:00Z"


async def _run(monkeypatch, value: str):
    contexts: list = []
    original = runner_mod._RunContext.agent

    async def spy(self, *args, **kwargs):
        contexts.append(self)
        return await original(self, *args, **kwargs)

    monkeypatch.setattr(runner_mod._RunContext, "agent", spy)
    script = (
        'META = {"name": "f"}\nasync def workflow(ctx):\n'
        f"    return await ctx.agent('x', mcp_servers={value})\n"
    )

    async def agent_fn(prompt: str, opts: dict):
        return "ok"

    runner = WorkflowRunner(agent_fn=agent_fn, concurrency=4, audit=lambda *a, **k: None)
    res = await finished(runner.run(script, run_id="wf_m", now=NOW), "runner.run(script)")
    return res, contexts


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["'abc'", "[1]", "['']"])
async def test_on_a_refused_mcp_servers_leaves_no_started_call(
    monkeypatch, runtime_fabric_on, value
):
    res, contexts = await _run(monkeypatch, value)
    assert not res.ok
    assert "mcp_servers" in str(res.error)
    types = [e.type for e in res.events]
    assert types.count("agent_started") == types.count("agent_finished") == 0
    assert contexts and contexts[0]._in_flight == {}


@pytest.mark.asyncio
async def test_off_mcp_servers_is_mains_unexpected_keyword(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    res, contexts = await _run(monkeypatch, "['a']")
    assert not res.ok
    assert "unexpected keyword argument 'mcp_servers'" in str(res.error)
    assert "agent_started" not in [e.type for e in res.events]
    assert contexts and contexts[0]._in_flight == {}
