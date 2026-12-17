"""A rerun that replays calls keeps the prior run's ``ctx.now``.

A call replays only when its fingerprint, a hash over its prompt, equals the prior
call's. A prompt built from ``ctx.now`` therefore matches only when the rerun runs
with the prior run's stamp. The stamp is kept on the run record (``RunHandle.now``)
and a rerun from call 1 or later reuses it; a rerun from call 0, an edited rerun and
a record without a stamp take a fresh one.
"""

from __future__ import annotations

import itertools

import pytest

import kiro_crew.workflows.service as service_mod
from kiro_crew.testing.wait import async_wait_until
from kiro_crew.workflows.registry import RunHandle
from kiro_crew.workflows.service import WorkflowService

SOURCE = (
    'META = {"name": "dated-report", "description": "d", "phases": []}\n'
    "async def workflow(ctx):\n"
    '    plan = await ctx.agent("Today is " + ctx.now + ". Plan.", label="plan")\n'
    '    body = await ctx.agent("Write from: " + str(plan), label="write")\n'
    '    return {"plan": plan, "body": body}\n'
)

EDITED_SOURCE = SOURCE.replace(". Plan.", ". Plan it.")


class _Sessions:
    """The few session-manager calls a stubbed run makes."""

    async def get_or_create(self, key, **kw):
        return object(), True, False

    def release(self, key, *, cleanup=False):
        return None

    async def destroy(self, key):
        return None


@pytest.fixture
def live_calls(monkeypatch) -> list[str]:
    """The prompts that reach the stubbed model, in order; answers are numbered."""
    prompts: list[str] = []

    def fake_build_agent_fn(sessions, **kw):
        async def agent(prompt, opts):
            prompts.append(prompt)
            return f"answer #{len(prompts)}"

        return agent

    monkeypatch.setattr(service_mod, "build_agent_fn", fake_build_agent_fn)
    return prompts


def _service() -> WorkflowService:
    stamps = (f"2026-12-12T01:28:{n:02d}Z" for n in itertools.count())
    return WorkflowService(
        sessions=_Sessions(), persist=False, pool_agents=False, now_fn=lambda: next(stamps)
    )


async def _terminal(svc: WorkflowService, run_id: str) -> RunHandle:
    def done():
        handle = svc.registry.get(run_id)
        return handle if handle is not None and handle.status != "running" else None

    handle = await async_wait_until(done, describe=lambda: f"run {run_id} did not end")
    assert handle.status == "finished"
    return handle


async def _first_run(svc: WorkflowService) -> RunHandle:
    started = await svc.start(SOURCE, name="", args={}, author="s", session_key="s")
    return await _terminal(svc, started["run_id"])


async def _rerun(svc: WorkflowService, run_id: str, **kw) -> RunHandle:
    out = await svc.rerun_subtree(run_id, caller_session="s", owner=True, **kw)
    return await _terminal(svc, out["run_id"])


@pytest.mark.asyncio
async def test_rerun_from_call_one_replays_a_call_that_names_ctx_now(live_calls) -> None:
    svc = _service()
    prior = await _first_run(svc)
    assert prior.now and prior.now in live_calls[0]
    before = len(live_calls)

    handle = await _rerun(svc, prior.run_id, from_index=1)

    assert live_calls[before:] == ["Write from: answer #1"]
    assert handle.now == prior.now
    assert handle.agent_results[0] == prior.agent_results[0]


@pytest.mark.asyncio
async def test_rerun_from_call_zero_takes_a_fresh_stamp(live_calls) -> None:
    svc = _service()
    prior = await _first_run(svc)
    before = len(live_calls)

    handle = await _rerun(svc, prior.run_id, from_index=0)

    assert handle.now and handle.now != prior.now
    assert len(live_calls) - before == 2
    assert handle.now in live_calls[before]


@pytest.mark.asyncio
async def test_edited_rerun_takes_a_fresh_stamp(live_calls) -> None:
    svc = _service()
    prior = await _first_run(svc)

    handle = await _rerun(svc, prior.run_id, from_index=1, source=EDITED_SOURCE)

    assert handle.now and handle.now != prior.now


@pytest.mark.asyncio
async def test_a_record_without_a_stamp_reruns_with_a_fresh_one(live_calls) -> None:
    svc = _service()
    prior = await _first_run(svc)
    prior.now = ""
    before = len(live_calls)

    handle = await _rerun(svc, prior.run_id, from_index=1)

    assert handle.now
    assert len(live_calls) - before == 2


def test_the_stamp_round_trips_through_the_store_record() -> None:
    handle = RunHandle(run_id="wf_now", name="n", now="2026-12-12T01:28:16Z")

    assert RunHandle.from_store_json(handle.to_store_json()).now == "2026-12-12T01:28:16Z"
    legacy = handle.to_store_json()
    del legacy["now"]
    assert RunHandle.from_store_json(legacy).now == ""
