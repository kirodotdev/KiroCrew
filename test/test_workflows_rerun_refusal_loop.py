"""A refused ``open_session`` / ``send_to_session`` on a replaying rerun leaves after one loop turn.

A workflow script imports nothing, so a retry loop around a refused call suspends
only inside that call. These tests run real ``WorkflowService`` reruns from call 1
of scripts that retry a fixed number of times (every loop here is bounded), with
a stubbed model and a made-up session port, and read what the run's event stream
holds and how many loop turns the side task gets while the rerun runs.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from test_workflows_service import FakeSessions

import kiro_crew.workflows.service as service_module
from kiro_crew.testing.wait import async_wait_until, await_until
from kiro_crew.workflows.runner import _RunContext
from kiro_crew.workflows.service import WorkflowService

pytestmark = pytest.mark.asyncio

LIMIT = _RunContext._FAILED_TASK_LOG_LIMIT
REFUSED = "refused on a rerun that replays earlier calls"
ENDED = "retries ended"
MARKER = "(further refusals in this run are not logged)"
TERMINAL = ("finished", "failed", "cancelled")
VERB_CALLS = {
    "open_session": 'await ctx.open_session("worker")',
    "send_to_session": 'await ctx.send_to_session(ctx.args["slot"], "start")',
}


class _MadeUpSessionPort:
    """The three methods the service binds, on made-up data."""

    def __init__(self) -> None:
        self.opened = 0
        self.sent = 0

    async def open_session(self, **_kw: Any) -> str:
        self.opened += 1
        return f"slot-{self.opened}"

    async def send_to_session(self, **kw: Any) -> dict:
        self.sent += 1
        return {"ok": True, "slot": kw.get("slot", "")}

    async def set_session_mode(self, **_kw: Any) -> dict:
        return {"ok": True}


def _retry_script(call: str, tries: int) -> str:
    return (
        'META = {"name": "retry-refused", "description": "d", "phases": []}\n'
        "async def workflow(ctx):\n"
        '    plan = await ctx.agent("plan the work", label="plan")\n'
        "    caught = 0\n"
        f"    for _ in range({tries}):\n"
        "        try:\n"
        f"            {call}\n"
        "            break\n"
        "        except Exception:\n"
        "            caught += 1\n"
        f'    ctx.log("{ENDED}")\n'
        '    return {"caught": caught}\n'
    )


_BOTH_VERBS = (
    'META = {"name": "retry-both", "description": "d", "phases": []}\n'
    "async def workflow(ctx):\n"
    '    plan = await ctx.agent("plan the work", label="plan")\n'
    "    caught = 0\n"
    "    for _ in range(15):\n"
    "        try:\n"
    f"            {VERB_CALLS['open_session']}\n"
    "            break\n"
    "        except Exception:\n"
    "            caught += 1\n"
    "    for _ in range(15):\n"
    "        try:\n"
    f"            {VERB_CALLS['send_to_session']}\n"
    "            break\n"
    "        except Exception:\n"
    "            caught += 1\n"
    '    return {"caught": caught}\n'
)

_OPEN_ONCE = (
    'META = {"name": "open-once", "description": "d", "phases": []}\n'
    "async def workflow(ctx):\n"
    '    plan = await ctx.agent("plan the work", label="plan")\n'
    f"    slot = {VERB_CALLS['open_session']}\n"
    '    return {"slot": slot}\n'
)


@pytest.fixture
def port(monkeypatch: pytest.MonkeyPatch) -> _MadeUpSessionPort:
    async def model(prompt: str, opts: dict) -> str:
        await asyncio.sleep(0)
        return "ok"

    monkeypatch.setattr(service_module, "build_agent_fn", lambda sessions, **kw: model)
    return _MadeUpSessionPort()


def _service(port: _MadeUpSessionPort) -> WorkflowService:
    return WorkflowService(
        sessions=FakeSessions([]), persist=False, pool_agents=False, session_port=port
    )


async def _settled(svc: WorkflowService, run_id: str):
    handle = svc.registry.get(run_id)
    assert handle is not None
    await async_wait_until(
        lambda: handle.status in TERMINAL, describe=lambda: f"{run_id} is {handle.status}"
    )
    return handle


async def _first_run(svc: WorkflowService, script: str):
    started = await svc.start(script, name="", args={"slot": "slot-9"}, author="s", session_key="s")
    return await _settled(svc, started["run_id"])


async def _rerun_from_one(svc: WorkflowService, prior):
    again = await svc.rerun_subtree(prior.run_id, 1, caller_session="s", owner=True)
    assert "run_id" in again, again
    return again["run_id"]


def _logs(handle) -> list[str]:
    return [str(e.data.get("message", "")) for e in handle.events if e.type == "log"]


def _refusals(handle) -> list[str]:
    return [line for line in _logs(handle) if REFUSED in line]


@pytest.mark.parametrize("verb", sorted(VERB_CALLS))
async def test_200_retried_refusals_log_the_limit_and_one_marker(port, verb) -> None:
    svc = _service(port)
    prior = await _first_run(svc, _retry_script(VERB_CALLS[verb], 200))
    assert prior.status == "finished" and prior.result == {"caught": 0}
    handle = await _settled(svc, await _rerun_from_one(svc, prior))
    lines = _refusals(handle)
    assert (handle.status, handle.result) == ("finished", {"caught": 200}), handle.error
    assert len(lines) == LIMIT, len(lines)
    assert lines[-1].endswith(MARKER), lines[-1]
    assert [line for line in lines if MARKER in line] == [lines[-1]]


@pytest.mark.parametrize("verb", sorted(VERB_CALLS))
async def test_a_retry_loop_gives_the_loop_a_turn_per_refusal(port, verb) -> None:
    svc = _service(port)
    prior = await _first_run(svc, _retry_script(VERB_CALLS[verb], 300))
    run_id = await _rerun_from_one(svc, prior)
    handle = svc.registry.get(run_id)
    assert handle is not None
    turns = {"count": 0}
    over = asyncio.Event()

    async def side_task() -> None:
        # Bounded. Counts the turns from the first logged refusal to the script's
        # own "retries ended" line, and ends there or when the rerun settles.
        try:
            for _ in range(100_000):
                logs = _logs(handle)
                if ENDED in logs or handle.status in TERMINAL:
                    break
                if _refusals(handle):
                    turns["count"] += 1
                await asyncio.sleep(0)
        finally:
            over.set()

    task = asyncio.ensure_future(side_task())
    try:
        await await_until(over, what="the side task sees the rerun settled")
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    await _settled(svc, run_id)
    assert handle.status == "finished", handle.error
    assert turns["count"] >= 200, turns["count"]


async def test_both_verbs_share_the_one_cap(port) -> None:
    svc = _service(port)
    prior = await _first_run(svc, _BOTH_VERBS)
    assert prior.status == "finished" and prior.result == {"caught": 0}
    handle = await _settled(svc, await _rerun_from_one(svc, prior))
    lines = _refusals(handle)
    assert (handle.status, handle.result) == ("finished", {"caught": 30}), handle.error
    assert len(lines) == LIMIT, len(lines)
    assert lines[-1].endswith(MARKER) and "ctx.send_to_session" in lines[-1]


async def test_control_one_refused_call_logs_the_error_text_and_fails_the_run(port) -> None:
    svc = _service(port)
    prior = await _first_run(svc, _OPEN_ONCE)
    handle = await _settled(svc, await _rerun_from_one(svc, prior))
    lines = _refusals(handle)
    assert handle.status == "failed"
    assert len(lines) == 1 and MARKER not in lines[0], lines
    assert lines[0] in str(handle.error)
    assert port.opened == 1


async def test_control_19_refusals_log_19_lines_and_no_marker(port) -> None:
    svc = _service(port)
    prior = await _first_run(svc, _retry_script(VERB_CALLS["open_session"], 19))
    handle = await _settled(svc, await _rerun_from_one(svc, prior))
    lines = _refusals(handle)
    assert (handle.status, handle.result) == ("finished", {"caught": 19}), handle.error
    assert len(lines) == LIMIT - 1, len(lines)
    assert not [line for line in lines if MARKER in line]


async def test_control_a_fresh_run_opens_its_session_live_and_logs_no_refusal(port) -> None:
    svc = _service(port)
    handle = await _first_run(svc, _OPEN_ONCE)
    assert (handle.status, handle.result) == ("finished", {"slot": "slot-1"}), handle.error
    assert port.opened == 1
    assert _refusals(handle) == []
