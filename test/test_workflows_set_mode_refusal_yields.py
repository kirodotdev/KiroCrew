"""A refused ``ctx.set_session_mode`` leaves after one loop turn.

A workflow script imports nothing, so a retry loop around a refused call suspends
only inside that call. These tests run scripts that retry a fixed number of times
(every loop here is bounded) through a real ``WorkflowService`` with a stubbed model
and a made-up session port that refuses at once, and count the loop turns a side
task gets while the script retries. One test drives the dashboard's own session
port, whose ``mode_not_allowed`` refusal comes before its first await.
"""

from __future__ import annotations

import asyncio
from typing import Any, Callable

import pytest
from chat_test_helpers import _make_state
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
    _key,
    _slot,
)
from test_workflows_service import FakeSessions

import kiro_crew.workflows.service as service_module
from kiro_crew.dashboard.workflow_session_port import WorkflowSessionPort
from kiro_crew.history import ConversationLog
from kiro_crew.testing.wait import async_wait_until, await_until, finished
from kiro_crew.workflows.runner import WorkflowRunner, _RunContext
from kiro_crew.workflows.service import WorkflowService

pytestmark = pytest.mark.asyncio

TERMINAL = ("finished", "failed", "cancelled")
BEGIN = "retries begin"
ENDED = "retries ended"
CALL = 'await ctx.set_session_mode("slot-1", "normal")'
NO_PORT = "ctx.set_session_mode is not available for this run (no session port)"
NOW = "2026-10-28T00:00:00Z"


class _CodedRefusal(Exception):
    """A refusal that carries a machine-readable ``code``, like the dashboard's."""

    def __init__(self, message: str, code: str) -> None:
        super().__init__(message)
        self.code = code


REFUSALS: dict[str, Callable[[], Exception]] = {
    "runtime_error": lambda: RuntimeError("made-up refusal"),
    "coded_error": lambda: _CodedRefusal("made-up coded refusal", "mode_not_allowed"),
}


class _MadeUpSessionPort:
    """The three methods the service binds; ``set_session_mode`` refuses on demand."""

    def __init__(self, refusal: Callable[[], Exception] | None = None, suspend: bool = False):
        self.refusal = refusal
        self.suspend = suspend
        self.mode_calls = 0

    async def open_session(self, **_kw: Any) -> str:
        return "slot-1"

    async def send_to_session(self, **_kw: Any) -> dict:
        return {"ok": True}

    async def set_session_mode(self, **kw: Any) -> dict:
        self.mode_calls += 1
        if self.suspend:
            await asyncio.sleep(0)
        if self.refusal is not None:
            raise self.refusal()
        return {"ok": True, "mode": kw.get("mode", "")}


def _retry_script(tries: int) -> str:
    return (
        'META = {"name": "retry-mode", "description": "d", "phases": []}\n'
        "async def workflow(ctx):\n"
        '    plan = await ctx.agent("plan the work", label="plan")\n'
        f'    ctx.log("{BEGIN}")\n'
        "    caught = 0\n"
        f"    for _ in range({tries}):\n"
        "        try:\n"
        f"            {CALL}\n"
        "        except Exception:\n"
        "            caught += 1\n"
        f'    ctx.log("{ENDED}")\n'
        '    return {"caught": caught}\n'
    )


def _catch_script(call: str) -> str:
    return (
        'META = {"name": "catch-mode", "description": "d", "phases": []}\n'
        "async def workflow(ctx):\n"
        '    plan = await ctx.agent("plan the work", label="plan")\n'
        "    try:\n"
        f"        {call}\n"
        "    except Exception as exc:\n"
        "        code = None\n"
        "        try:\n"
        "            code = exc.code\n"
        "        except Exception:\n"
        "            pass\n"
        '        return {"repr": repr(exc), "text": str(exc), "code": code}\n'
        '    return {"unreached": True}\n'
    )


@pytest.fixture
def stub_model(monkeypatch: pytest.MonkeyPatch) -> None:
    async def model(prompt: str, opts: dict) -> str:
        await asyncio.sleep(0)
        return "ok"

    monkeypatch.setattr(service_module, "build_agent_fn", lambda sessions, **kw: model)


def _service(port: _MadeUpSessionPort | None) -> WorkflowService:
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


async def _run(svc: WorkflowService, script: str):
    started = await svc.start(script, name="", args={}, author="s", session_key="s")
    return await _settled(svc, started["run_id"])


def _logs(handle) -> list[str]:
    return [str(e.data.get("message", "")) for e in handle.events if e.type == "log"]


@pytest.mark.parametrize("kind", sorted(REFUSALS))
async def test_a_retry_loop_gives_the_loop_a_turn_per_refusal(stub_model, kind) -> None:
    svc = _service(_MadeUpSessionPort(REFUSALS[kind]))
    started = await svc.start(_retry_script(300), name="", args={}, author="s", session_key="s")
    handle = svc.registry.get(started["run_id"])
    assert handle is not None
    turns = {"count": 0}
    over = asyncio.Event()

    async def side_task() -> None:
        # Bounded. Counts the turns between the script's two log lines, and ends
        # at the second one or when the run settles.
        try:
            for _ in range(100_000):
                logs = _logs(handle)
                if ENDED in logs or handle.status in TERMINAL:
                    break
                if BEGIN in logs:
                    turns["count"] += 1
                await asyncio.sleep(0)
        finally:
            over.set()

    task = asyncio.ensure_future(side_task())
    try:
        await await_until(over, what="the side task sees the run settled")
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    await _settled(svc, started["run_id"])
    assert (handle.status, handle.result) == ("finished", {"caught": 300}), handle.error
    assert turns["count"] >= 200, turns["count"]


@pytest.mark.parametrize("kind", sorted(REFUSALS))
async def test_the_script_catches_the_ports_own_error(stub_model, kind) -> None:
    expected = REFUSALS[kind]()
    handle = await _run(_service(_MadeUpSessionPort(REFUSALS[kind])), _catch_script(CALL))
    assert handle.status == "finished", handle.error
    assert handle.result == {
        "repr": repr(expected),
        "text": str(expected),
        "code": getattr(expected, "code", None),
    }


async def test_cancel_reaches_a_run_that_retries_a_refused_mode(stub_model) -> None:
    port = _MadeUpSessionPort(REFUSALS["runtime_error"])
    svc = _service(port)
    started = await svc.start(_retry_script(20_000), name="", args={}, author="s", session_key="s")
    run_id = started["run_id"]
    handle = svc.registry.get(run_id)
    assert handle is not None
    await async_wait_until(lambda: BEGIN in _logs(handle), describe=lambda: "the loop begins")
    await svc.cancel(run_id)
    await _settled(svc, run_id)
    assert handle.status == "cancelled", (handle.status, handle.result)
    assert ENDED not in _logs(handle)
    assert port.mode_calls < 20_000, port.mode_calls


async def test_control_a_successful_call_returns_the_ports_answer(stub_model) -> None:
    port = _MadeUpSessionPort()
    script = (
        'META = {"name": "mode-ok", "description": "d", "phases": []}\n'
        "async def workflow(ctx):\n"
        '    plan = await ctx.agent("plan the work", label="plan")\n'
        '    return await ctx.set_session_mode("slot-1", "trust_reads")\n'
    )
    handle = await _run(_service(port), script)
    assert (handle.status, handle.result) == ("finished", {"ok": True, "mode": "trust_reads"})
    assert port.mode_calls == 1


async def test_control_a_context_with_no_port_raises_the_not_available_error() -> None:
    # The validator refuses a script that names an unwired verb, so the context's
    # own check is reached by calling the method on a context with no port.
    ctx = object.__new__(_RunContext)
    ctx._set_session_mode_fn = None
    with pytest.raises(RuntimeError) as raised:
        await ctx.set_session_mode("slot-1", "normal")
    assert str(raised.value) == NO_PORT


@pytest.mark.parametrize("kind", sorted(REFUSALS))
async def test_control_a_port_that_suspends_first_still_raises_its_error(stub_model, kind) -> None:
    expected = REFUSALS[kind]()
    port = _MadeUpSessionPort(REFUSALS[kind], suspend=True)
    handle = await _run(_service(port), _catch_script(CALL))
    assert handle.status == "finished", handle.error
    assert handle.result == {
        "repr": repr(expected),
        "text": str(expected),
        "code": getattr(expected, "code", None),
    }
    assert port.mode_calls == 1


async def test_the_dashboard_port_refusal_before_its_first_await_gives_the_loop_a_turn(
    tmp_path,
) -> None:
    state = _make_state(tmp_path)
    state.conversation_log = ConversationLog()
    launcher = _slot(state, "chat-1")
    port = WorkflowSessionPort(state)

    async def model(prompt: str, opts: dict) -> str:
        return "ok"

    async def set_session_mode(**kw: Any) -> dict:
        return await port.set_session_mode(run_id="wf_mode", **kw)

    script = (
        'META = {"name": "real-port", "description": "d", "phases": []}\n'
        "async def workflow(ctx):\n"
        "    caught = 0\n"
        "    code = None\n"
        "    for _ in range(300):\n"
        "        try:\n"
        '            await ctx.set_session_mode("chat-2", "no-such-mode")\n'
        "        except Exception as exc:\n"
        "            caught += 1\n"
        "            code = exc.code\n"
        '    return {"caught": caught, "code": code}\n'
    )
    runner = WorkflowRunner(
        agent_fn=model,
        ports={"set_session_mode": set_session_mode},
        audit=lambda *a, **k: None,
    )
    turns = {"count": 0, "stop": False}

    async def side_task() -> None:
        for _ in range(100_000):
            if turns["stop"]:
                break
            turns["count"] += 1
            await asyncio.sleep(0)

    task = asyncio.ensure_future(side_task())
    try:
        result = await finished(
            runner.run(script, run_id="wf_mode", now=NOW, session_key=_key(launcher)),
            what="the run over the dashboard port",
        )
    finally:
        turns["stop"] = True
        await asyncio.gather(task, return_exceptions=True)
    assert result.ok, result.error
    assert result.result == {"caught": 300, "code": "mode_not_allowed"}
    assert turns["count"] >= 200, turns["count"]
