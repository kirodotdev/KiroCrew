"""``agent_budget.hold``: one budget claim for a block, nothing at all while disabled."""

from __future__ import annotations

import asyncio

import pytest

from kiro_crew import agent_budget


@pytest.fixture
def calls(monkeypatch) -> list[tuple]:
    seen: list[tuple] = []
    budget = agent_budget.AGENT_BUDGET

    async def acquire(key, **kwargs):
        seen.append(("acquire", key, kwargs))

    monkeypatch.setattr(
        budget, "note_parent", lambda key, parent: seen.append(("parent", key, parent))
    )
    monkeypatch.setattr(budget, "acquire", acquire)
    monkeypatch.setattr(budget, "release", lambda key: seen.append(("release", key)))
    return seen


def _lean(seen: list[tuple]):
    async def lean() -> bool:
        seen.append(("lean",))
        return True

    return lean


def test_enabled_order_is_parent_lean_acquire_release(runtime_fabric_on, calls) -> None:
    assert agent_budget.AGENT_BUDGET.enabled

    async def run() -> None:
        async with agent_budget.hold("subagent:a", parent="chat-1-1", lean=_lean(calls)):
            calls.append(("body",))

    asyncio.run(run())
    assert calls == [
        ("parent", "subagent:a", "chat-1-1"),
        ("lean",),
        (
            "acquire",
            "subagent:a",
            {
                "priority": agent_budget.PRIORITY_CHILD,
                "lean": True,
                "own_engine": False,
                "throttle": agent_budget.ANYONE,
            },
        ),
        ("body",),
        ("release", "subagent:a"),
    ]


def test_enabled_releases_on_raise(runtime_fabric_on, calls) -> None:
    async def run() -> None:
        async with agent_budget.hold("k"):
            raise ValueError("boom")

    with pytest.raises(ValueError):
        asyncio.run(run())
    assert [c[0] for c in calls] == ["acquire", "release"]


def test_enabled_releases_on_cancel(runtime_fabric_on, calls) -> None:
    async def run() -> None:
        entered = asyncio.Event()

        async def body() -> None:
            async with agent_budget.hold("k"):
                entered.set()
                await asyncio.Event().wait()

        task = asyncio.ensure_future(body())
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())
    assert [c[0] for c in calls] == ["acquire", "release"]


def test_disabled_calls_nothing(calls, monkeypatch) -> None:
    monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)
    assert not agent_budget.AGENT_BUDGET.enabled

    async def run() -> None:
        async with agent_budget.hold("subagent:a", parent="chat-1-1", lean=_lean(calls)):
            calls.append(("body",))

    asyncio.run(run())
    assert calls == [("body",)]
