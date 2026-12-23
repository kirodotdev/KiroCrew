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


@pytest.mark.asyncio
@pytest.mark.parametrize("verb", ["remove", "ending-reset"])
async def test_ending_a_parent_releases_a_companion_registered_during_shutdown(verb):
    manager, _, _ = _manager("auto")
    parent, _, _ = await manager.get_or_create(_KEY)
    manager.release(_KEY)
    companion = MagicMock(sandbox_mode="strict", kill=AsyncMock())

    async def register_companion():
        assert _KEY not in manager._sessions
        assert _KEY not in manager._subagent_runtimes
        manager._subagent_runtimes[_KEY] = companion

    parent.shutdown.side_effect = register_companion
    try:
        if verb == "remove":
            await manager.remove(_KEY)
        else:
            await manager.reset(_KEY, ends_conversation=True)
        parent.shutdown.assert_awaited_once()
        companion.kill.assert_awaited_once()
        assert _KEY not in manager._subagent_runtimes
    finally:
        await manager.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize("verb", ["remove", "ending-reset", "recycling-reset"])
@pytest.mark.parametrize("replaced", [False, True])
async def test_ending_without_a_parent_releases_only_its_captured_companion(
    monkeypatch, verb, replaced
):
    manager, _, _ = _manager("auto")
    old = MagicMock(sandbox_mode="strict", kill=AsyncMock())
    successor = MagicMock(sandbox_mode="strict", kill=AsyncMock())
    manager._subagent_runtimes[_KEY] = old
    lifecycle = manager._lifecycle_boundary()
    events = []
    release = manager.release_subagent_runtime

    async def cancelled(*args, **kwargs):
        events.append("children")
        if replaced:
            manager._subagent_runtimes[_KEY] = successor

    async def released(*args, **kwargs):
        events.append("release")
        assert kwargs == {"expected": old}
        return await release(*args, **kwargs)

    monkeypatch.setattr(lifecycle, "_cancel_parent_children", cancelled)
    monkeypatch.setattr(manager, "release_subagent_runtime", released)
    try:
        if verb == "remove":
            await manager.remove(_KEY)
        else:
            await manager.reset(_KEY, ends_conversation=verb == "ending-reset")
        if verb == "recycling-reset":
            assert events == [] and manager._subagent_runtimes[_KEY] is old
        else:
            assert events == ["children", "release"]
            assert old.kill.await_count == int(not replaced)
            if replaced:
                assert manager._subagent_runtimes[_KEY] is successor
                successor.kill.assert_not_awaited()
            else:
                assert _KEY not in manager._subagent_runtimes
    finally:
        monkeypatch.setattr(manager, "release_subagent_runtime", release)
        await manager.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize("tier", ["auto", "strict", "unknown"])
@pytest.mark.parametrize("prior", [False, True])
async def test_recycle_rejudges_a_companion_registered_during_shutdown(monkeypatch, tier, prior):
    manager, _, events = _manager("auto")
    first, _, _ = await manager.get_or_create(_KEY)
    manager.release(_KEY)
    old = MagicMock(sandbox_mode="auto", kill=AsyncMock())
    if prior:
        manager._subagent_runtimes[_KEY] = old
    late = MagicMock(sandbox_mode=tier, kill=AsyncMock())
    late.is_alive.return_value = True
    child = _run("late-child", _KEY, runtime=late)
    children = []
    manager.set_child_teardown_handler(_Runs(events, children))

    async def register_late():
        manager._subagent_runtimes[_KEY] = late
        children.append(child)

    first.shutdown.side_effect = register_late
    manager._cfg.agent.sandbox = "strict"
    monkeypatch.setattr("kiro_crew.session._sync_kill_provider", MagicMock())
    try:
        allocation = manager._allocation_boundary()
        await allocation._evict_stale_session(_KEY, allocation._sessions[_KEY])
        if tier == "strict":
            assert manager._subagent_runtimes[_KEY] is late
            late.kill.assert_not_awaited()
            assert not child.done
        else:
            assert child.done
            late.kill.assert_awaited_once()
            assert _KEY not in manager._subagent_runtimes
    finally:
        await manager.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["tier", "parent"])
async def test_companion_publication_rechecks_tier_and_current_parent_workdir(monkeypatch, change):
    manager, _, _ = _manager("auto")
    await manager.get_or_create(_KEY)
    manager.release(_KEY)
    successor = MagicMock(cwd="/ws", shutdown=AsyncMock())
    runtimes = []
    monkeypatch.setattr(manager, "_parent_runtime_kwargs", lambda key: {"work_dir": "/ws"})

    class Runtime:
        def __init__(self, **kwargs):
            self.sandbox_mode = kwargs.get("sandbox_mode", "auto")
            self._work_dir = kwargs["work_dir"]
            self.kill = AsyncMock()
            runtimes.append(self)

        async def spawn(self, **kwargs):
            if change == "tier":
                manager._cfg.agent.sandbox = "strict"
            else:
                manager._sessions[_KEY].provider = successor

        def is_alive(self):
            return True

    monkeypatch.setattr("kiro_crew.session._load_bg_runtime_types", lambda: (Runtime, OSError))
    try:
        runtime = await manager.get_subagent_runtime(_KEY)
        if change == "tier":
            assert runtime.sandbox_mode == "strict"
            assert len(runtimes) == 2
            runtimes[0].kill.assert_awaited_once()
        else:
            successor.disown_work_dir.assert_called_once()
    finally:
        await manager.close_all()
