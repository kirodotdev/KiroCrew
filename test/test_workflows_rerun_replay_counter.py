"""The ``replay`` attribute of the workflow run counter.

``kirocrew.workflow.runs`` carries ``replay`` for a restart-subtree that reuses
cached agent results. A rerun from call 0 reuses none: every call goes to the
model again, and the counter reports ``replay`` False for it. A rerun from call 1
or later replays a prefix and reports True. The runner is driven here both
through ``WorkflowService.rerun_subtree`` and directly, with a stubbed model, and
the attributes it hands the counter are recorded.
"""

from __future__ import annotations

import pytest

import kiro_crew.workflows.runner as runner_mod
import kiro_crew.workflows.service as service_mod
from kiro_crew.metrics.events import WORKFLOW_RUNS
from kiro_crew.testing.wait import async_wait_until
from kiro_crew.workflows.runner import WorkflowRunner
from kiro_crew.workflows.service import WorkflowService

pytestmark = pytest.mark.asyncio

SOURCE = (
    'META = {"name": "two-steps", "description": "d", "phases": []}\n'
    "async def workflow(ctx):\n"
    '    a = await ctx.agent("first step", label="first")\n'
    '    b = await ctx.agent("second step after " + str(a), label="second")\n'
    '    return {"a": a, "b": b}\n'
)

EDITED_SOURCE = SOURCE.replace("first step", "first step, edited")


class _Sessions:
    """The few session-manager calls a stubbed run makes."""

    async def get_or_create(self, key, **kw):
        return object(), True, False

    def release(self, key, *, cleanup=False):
        return None

    async def destroy(self, key):
        return None


@pytest.fixture
def counted(monkeypatch) -> list[dict]:
    """Every attribute set the runner gives the run counter, in order."""
    seen: list[dict] = []

    def spy(name, attrs):
        if name == WORKFLOW_RUNS:
            seen.append(dict(attrs))

    monkeypatch.setattr(runner_mod, "emit_counter", spy)
    return seen


@pytest.fixture
def live_calls(monkeypatch) -> list[str]:
    """The prompts that reach the stubbed model, in order."""
    prompts: list[str] = []

    def fake_build_agent_fn(sessions, **kw):
        async def agent(prompt, opts):
            prompts.append(prompt)
            return "ok:" + prompt[:6]

        return agent

    monkeypatch.setattr(service_mod, "build_agent_fn", fake_build_agent_fn)
    return prompts


async def _terminal(svc: WorkflowService, run_id: str):
    def done():
        handle = svc.registry.get(run_id)
        return handle if handle is not None and handle.status != "running" else None

    return await async_wait_until(done, describe=lambda: f"run {run_id} did not end")


async def _first_run(svc: WorkflowService) -> str:
    started = await svc.start(SOURCE, name="", args={}, author="s", session_key="s")
    handle = await _terminal(svc, started["run_id"])
    assert handle.status == "finished"
    return handle.run_id


def _service() -> WorkflowService:
    return WorkflowService(sessions=_Sessions(), persist=False, pool_agents=False)


async def _rerun(svc: WorkflowService, run_id: str, **kw):
    out = await svc.rerun_subtree(run_id, caller_session="s", owner=True, **kw)
    handle = await _terminal(svc, out["run_id"])
    assert handle.status == "finished"
    return out, handle


async def test_plain_rerun_from_call_zero_counts_no_replay(counted, live_calls) -> None:
    """A rerun from call 0 sends both calls to the model again and counts replay False."""
    svc = _service()
    run_id = await _first_run(svc)
    before = len(live_calls)

    out, _handle = await _rerun(svc, run_id, from_index=0)

    assert out["replayed_before"] == 0
    assert len(live_calls) - before == 2
    assert len(counted) == 2
    assert counted[-1]["replay"] is False


async def test_control_first_run_counts_no_replay(counted, live_calls) -> None:
    """Control: a first run counts replay False."""
    await _first_run(_service())

    assert counted == [{"authored": False, "replay": False}]


async def test_control_rerun_from_call_one_counts_replay(counted, live_calls) -> None:
    """Control: a rerun from call 1 replays one call and counts replay True."""
    svc = _service()
    run_id = await _first_run(svc)
    before = len(live_calls)

    out, handle = await _rerun(svc, run_id, from_index=1)

    assert out["replayed_before"] == 1
    assert len(live_calls) - before == 1
    assert len(handle.agent_results) - (len(live_calls) - before) == 1
    assert len(counted) == 2
    assert counted[-1] == {"authored": False, "replay": True}


async def test_control_rerun_from_call_two_counts_replay(counted, live_calls) -> None:
    """Control: a rerun from call 2 replays both calls and counts replay True."""
    svc = _service()
    run_id = await _first_run(svc)
    before = len(live_calls)

    out, _handle = await _rerun(svc, run_id, from_index=2)

    assert out["replayed_before"] == 2
    assert len(live_calls) - before == 0
    assert len(counted) == 2
    assert counted[-1] == {"authored": False, "replay": True}


async def test_control_edited_rerun_counts_no_replay(counted, live_calls) -> None:
    """Control: a rerun of an edited script counts replay False."""
    svc = _service()
    run_id = await _first_run(svc)

    await _rerun(svc, run_id, source=EDITED_SOURCE)

    assert len(counted) == 2
    assert counted[-1] == {"authored": False, "replay": False}


async def _direct_counter(counted: list[dict], **kw) -> dict:
    async def agent(prompt, opts):
        return "ok:" + prompt[:6]

    before = len(counted)
    result = await WorkflowRunner(agent_fn=agent).run(
        SOURCE, run_id="wf_replay_counter", now="2026-06-18T00:00:00Z", **kw
    )
    assert result.ok
    assert len(counted) == before + 1
    return counted[-1]


async def test_runner_counts_cached_results_with_no_prefix_as_no_replay(counted) -> None:
    """Cached results with replay_before 0 count replay False."""
    attrs = await _direct_counter(
        counted, replay_results={0: "cached-a", 1: "cached-b"}, replay_before=0
    )

    assert attrs["replay"] is False


async def test_control_runner_counts_a_replayed_prefix_as_replay(counted) -> None:
    """Control: cached results with replay_before 1 count replay True."""
    attrs = await _direct_counter(counted, replay_results={0: "cached-a"}, replay_before=1)

    assert attrs["replay"] is True


async def test_control_runner_counts_a_prefix_without_results_as_no_replay(counted) -> None:
    """Control: replay_before 2 with no cached results counts replay False."""
    attrs = await _direct_counter(counted, replay_before=2)

    assert attrs["replay"] is False
