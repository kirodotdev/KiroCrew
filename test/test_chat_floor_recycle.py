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
    "requested,tier,alive,kept,required",
    [
        pytest.param("auto", "cc", True, True, "cc", id="equal"),
        pytest.param("auto", "strict", True, True, "cc", id="stricter"),
        pytest.param("strict", "standard", True, False, "cc", id="lower"),
        pytest.param("strict", "off", True, False, "cc", id="off"),
        pytest.param("strict", "unknown", True, False, "cc", id="unknown"),
        pytest.param("strict", "", True, False, "cc", id="empty"),
        pytest.param("strict", None, True, False, "cc", id="missing"),
        pytest.param("strict", "strict", False, False, "cc", id="dead"),
        pytest.param("strict", "unreadable", True, False, "cc", id="unreadable"),
        pytest.param("auto", "strict", True, True, "strict", id="governance-clamped"),
    ],
)
async def test_recycle_keeps_only_runs_whose_own_live_process_has_a_known_sufficient_tier(
    monkeypatch, requested, tier, alive, kept, required
):
    manager, _, events = _manager("auto")
    first, _, _ = await manager.get_or_create(_KEY)
    manager.release(_KEY)
    companion = MagicMock(sandbox_mode=requested, sandbox_level=tier, _work_dir="/ws")
    companion.is_alive.return_value = alive
    companion.kill = AsyncMock()
    if tier is None:
        del companion.sandbox_level
    elif tier == "unreadable":
        type(companion).sandbox_level = PropertyMock(side_effect=OSError("tier unreadable"))
    parent_runtime = SimpleNamespace(sandbox_mode="auto", is_alive=lambda: True)
    on_parent = _run("on-parent", _KEY, runtime=parent_runtime)
    on_companion = _run("on-companion", _KEY, runtime=companion)
    # The canonical companion's tier says nothing about a different host's tier.
    on_unknown = _run("on-unknown", _KEY, runtime=SimpleNamespace(is_alive=lambda: True))
    manager.set_child_teardown_handler(_Runs(events, [on_parent, on_companion, on_unknown]))
    manager._subagent_runtimes[_KEY] = companion
    await asyncio.to_thread(chat_sandbox_floor.save_floor, _KEY, required)
    factory = manager._provider_factory

    def at_floor(*args, **kwargs):
        provider = factory(*args, **kwargs)
        provider.sandbox_mode = chat_sandbox_floor.session_tier("auto", _KEY)
        return provider

    monkeypatch.setattr(manager, "_provider_factory", at_floor)
    monkeypatch.setattr("kiro_crew.session._sync_kill_provider", MagicMock())
    try:
        second, _, _ = await manager.get_or_create(_KEY)
        assert second is not first and second.sandbox_mode == required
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
    replacement = MagicMock(sandbox_mode="strict", sandbox_level="strict")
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
    late = MagicMock(sandbox_mode=tier, sandbox_level=tier, kill=AsyncMock())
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
@pytest.mark.parametrize("change", ["tier", "parent", "applied-tier"])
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
            self.sandbox_level = "strict" if change == "applied-tier" else ""
            self.kill = AsyncMock()
            runtimes.append(self)

        async def spawn(self, **kwargs):
            if change in ("tier", "applied-tier"):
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
        elif change == "applied-tier":
            assert runtime.sandbox_mode == "auto" and runtime.sandbox_level == "strict"
            assert len(runtimes) == 1
            runtime.kill.assert_not_awaited()
        else:
            successor.disown_work_dir.assert_called_once()
    finally:
        await manager.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "requested,applied,recycled",
    [
        pytest.param("auto", "strict", False, id="already-applied"),
        pytest.param("strict", "off", False, id="opt-in-off"),
        pytest.param("strict", "", False, id="unmeasured-sufficient-request"),
        pytest.param("auto", "", True, id="unmeasured-looser-request"),
        pytest.param("auto", "standard", True, id="applied-too-loose"),
    ],
)
async def test_parent_restart_uses_applied_tier_without_overriding_unsandboxed_opt_in(
    monkeypatch, requested, applied, recycled
):
    manager, _, events = _manager(requested)
    first, _, _ = await manager.get_or_create(_KEY)
    manager.release(_KEY)
    first.sandbox_level = applied
    host = SimpleNamespace(sandbox_mode=requested, sandbox_level=applied, is_alive=lambda: True)
    child = _run("on-parent", _KEY, runtime=host)
    manager.set_child_teardown_handler(_Runs(events, [child]))
    await asyncio.to_thread(chat_sandbox_floor.save_floor, _KEY, "strict")
    factory = manager._provider_factory

    def at_floor(*args, **kwargs):
        provider = factory(*args, **kwargs)
        provider.sandbox_mode = "strict"
        return provider

    monkeypatch.setattr(manager, "_provider_factory", at_floor)
    kill = MagicMock()
    monkeypatch.setattr("kiro_crew.session._sync_kill_provider", kill)
    try:
        second, _, _ = await manager.get_or_create(_KEY)
        assert (second is not first) is recycled
        assert child.done is recycled
        assert kill.call_count == int(recycled)
        assert first.shutdown.await_count == int(recycled)
        manager.release(_KEY)
    finally:
        await manager.close_all()


def test_unmeasured_provider_declares_an_empty_applied_tier():
    from kiro_crew.providers.base import LLMProvider

    assert LLMProvider.sandbox_level.fget(object()) == ""


def test_restart_does_not_confuse_protocol_liveness_with_the_applied_tier():
    from kiro_crew.session_allocation_parts.eviction import _runtime_meets_tier

    key = "dashboard:stalled-protocol"
    chat_sandbox_floor.note_floor(key, "strict")
    runtime = SimpleNamespace(sandbox_mode="auto", sandbox_level="strict", is_alive=lambda: False)
    assert not chat_sandbox_floor.below_floor(runtime, key)
    assert not _runtime_meets_tier(runtime, "strict")
