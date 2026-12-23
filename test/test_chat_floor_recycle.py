"""A raised chat floor preserves only children on a known sufficient live process."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, PropertyMock

import pytest
from test_sandbox_tier_recycle import _KEY, _manager, _run, _Runs

from kiro_crew import chat_sandbox_floor


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tier,alive,kept",
    [
        pytest.param("cc", True, True, id="equal"),
        pytest.param("strict", True, True, id="stricter"),
        pytest.param("auto", True, False, id="lower"),
        pytest.param("unknown", True, False, id="unknown"),
        pytest.param("", True, False, id="empty"),
        pytest.param(None, True, False, id="missing"),
        pytest.param("strict", False, False, id="dead"),
        pytest.param("unreadable", True, False, id="unreadable"),
    ],
)
async def test_recycle_keeps_only_runs_whose_own_live_process_has_a_known_sufficient_tier(
    monkeypatch, tier, alive, kept
):
    manager, _, events = _manager("auto")
    first, _, _ = await manager.get_or_create(_KEY)
    manager.release(_KEY)
    companion = MagicMock(sandbox_mode=tier, _work_dir="/ws")
    companion.is_alive.return_value = alive
    companion.kill = AsyncMock()
    if tier == "unreadable":
        type(companion).sandbox_mode = PropertyMock(side_effect=OSError("tier unreadable"))
    parent_runtime = SimpleNamespace(sandbox_mode="auto", is_alive=lambda: True)
    on_parent = _run("on-parent", _KEY, runtime=parent_runtime)
    on_companion = _run("on-companion", _KEY, runtime=companion)
    # The canonical companion's tier says nothing about a different host's tier.
    on_unknown = _run("on-unknown", _KEY, runtime=SimpleNamespace(is_alive=lambda: True))
    manager.set_child_teardown_handler(_Runs(events, [on_parent, on_companion, on_unknown]))
    manager._subagent_runtimes[_KEY] = companion
    await asyncio.to_thread(chat_sandbox_floor.save_floor, _KEY, "cc")
    factory = manager._provider_factory

    def at_floor(*args, **kwargs):
        provider = factory(*args, **kwargs)
        provider.sandbox_mode = chat_sandbox_floor.session_tier("auto", _KEY)
        return provider

    monkeypatch.setattr(manager, "_provider_factory", at_floor)
    monkeypatch.setattr("kiro_crew.session._sync_kill_provider", MagicMock())
    try:
        second, _, _ = await manager.get_or_create(_KEY)
        assert second is not first and second.sandbox_mode == "cc"
        assert on_parent.done and on_unknown.done
        assert on_companion.done is not kept
        if kept:
            assert manager._subagent_runtimes[_KEY] is companion
            companion.kill.assert_not_awaited()
            second.disown_work_dir.assert_called_once()
            manager.release(_KEY)
            again, _, _ = await manager.get_or_create(_KEY)
            assert again is second
            assert await manager.get_subagent_runtime(_KEY) is companion
        else:
            assert _KEY not in manager._subagent_runtimes
            companion.kill.assert_awaited_once()
        manager.release(_KEY)
    finally:
        await manager.close_all()
    companion.kill.assert_awaited_once()


@pytest.mark.asyncio
async def test_recycle_releases_only_the_companion_judged_under_the_lock(monkeypatch):
    manager, _, _ = _manager("auto")
    first, _, _ = await manager.get_or_create(_KEY)
    manager.release(_KEY)
    old = MagicMock(sandbox_mode="auto")
    old.is_alive.return_value = True
    old.kill = AsyncMock()
    replacement = MagicMock(sandbox_mode="strict")
    replacement.kill = AsyncMock()
    manager._subagent_runtimes[_KEY] = old
    await asyncio.to_thread(chat_sandbox_floor.save_floor, _KEY, "cc")

    async def replaced():
        manager._subagent_runtimes[_KEY] = replacement

    first.shutdown.side_effect = replaced
    monkeypatch.setattr("kiro_crew.session._sync_kill_provider", MagicMock())
    try:
        allocation = manager._allocation_boundary()
        await allocation._evict_stale_session(_KEY, allocation._sessions[_KEY])
        assert manager._subagent_runtimes[_KEY] is replacement
        replacement.kill.assert_not_awaited()
    finally:
        await manager.close_all()
