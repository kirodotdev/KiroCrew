"""A saved MCP server edit runs the declaration watch at once and waits for its pass."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from kiro_crew.mcp_gateway.declaration_wake import DeclarationWake

pytestmark = pytest.mark.asyncio

#: Far longer than a test runs: only a wake ends such a pause.
_NEVER = 3600.0


async def _started(wake: DeclarationWake, one_pass) -> asyncio.Task:
    async def watch():
        while True:
            await wake.pause(_NEVER)
            await one_pass()

    task = asyncio.create_task(watch())
    await asyncio.sleep(0)
    return task


async def _stop(task: asyncio.Task) -> None:
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def test_a_caller_waits_until_the_pass_it_started_ends() -> None:
    wake, go, order = DeclarationWake(), asyncio.Event(), []

    async def one_pass():
        order.append("read")
        await go.wait()
        order.append("applied")

    task = await _started(wake, one_pass)
    caller = asyncio.create_task(wake.run_pass(_NEVER))
    while not order:
        await asyncio.sleep(0)
    assert not caller.done()
    go.set()
    assert await caller is True
    assert order == ["read", "applied"]
    await _stop(task)


async def test_a_call_during_a_pass_waits_for_the_next_one() -> None:
    """The running pass may have read the files before the caller's write."""
    wake, go, passes = DeclarationWake(), asyncio.Semaphore(0), []

    async def one_pass():
        passes.append(1)
        await go.acquire()

    task = await _started(wake, one_pass)
    first = asyncio.create_task(wake.run_pass(_NEVER))
    while len(passes) < 1:
        await asyncio.sleep(0)
    second = asyncio.create_task(wake.run_pass(_NEVER))
    await asyncio.sleep(0)
    go.release()
    assert await first is True
    while len(passes) < 2:
        await asyncio.sleep(0)
    assert not second.done()
    go.release()
    assert await second is True
    await _stop(task)


async def test_nobody_waits_when_no_watch_runs_or_a_pass_takes_too_long() -> None:
    wake = DeclarationWake()
    assert await wake.run_pass(_NEVER) is False

    task = await _started(wake, asyncio.Event().wait)
    assert await wake.run_pass(0) is False
    await _stop(task)


async def test_a_watch_that_ends_lets_its_waiters_go() -> None:
    wake = DeclarationWake()
    task = await _started(wake, AsyncMock())
    caller = asyncio.create_task(wake.run_pass(_NEVER))
    task.cancel()
    assert await caller is False
    assert await wake.run_pass(_NEVER) is False


async def test_the_watch_waits_on_the_wake_the_dashboard_calls(monkeypatch) -> None:
    from kiro_crew.mcp_gateway import auto_share
    from kiro_crew.slack.gateway import GatewayOrchestrator

    monkeypatch.setattr(auto_share, "declaration_files_stat", lambda: ())
    monkeypatch.setattr(auto_share, "declared_launches", lambda: {})
    monkeypatch.setattr(auto_share, "mcp_sources_fingerprint", lambda: "same")
    passes = AsyncMock()
    orch = SimpleNamespace(
        _cfg=SimpleNamespace(mcp_gateway=SimpleNamespace(enabled=False)),
        _mcp_declaration_wake=None,
        _retry_unsaved_launch_approvals=passes,
    )
    assert await GatewayOrchestrator._apply_mcp_declarations_now(orch) is False
    task = asyncio.create_task(GatewayOrchestrator._watch_mcp_declarations(orch, _NEVER))
    while orch._mcp_declaration_wake is None or not orch._mcp_declaration_wake._watching:
        await asyncio.sleep(0)
    assert await GatewayOrchestrator._apply_mcp_declarations_now(orch) is True
    passes.assert_awaited_once()
    await _stop(task)


@pytest.mark.parametrize("answer", [True, False, RuntimeError("no broker")])
async def test_a_save_never_fails_on_the_pass(answer) -> None:
    from kiro_crew.dashboard.handlers.mcp_custom import _apply_to_broker

    apply = AsyncMock(side_effect=[answer])
    state = SimpleNamespace(_mcp_declarations_apply=apply)
    await _apply_to_broker(SimpleNamespace(app={"state": state}))
    apply.assert_awaited_once()
    await _apply_to_broker(SimpleNamespace(app={}))
