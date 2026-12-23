"""Every shared start repeated for a floor raise retains its startup recovery."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import chat_sandbox_floor, subagent_backend_guards
from kiro_crew.agent_sdk.drivers.acp_vocab import AcpRequestTimeout, AcpScopeAdmissionTimeout
from kiro_crew.subagent import SubagentInfo
from kiro_crew.subagent_manager import turn_session
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.ids import UNALLOCATABLE_PID


@pytest.mark.asyncio
@pytest.mark.parametrize("replacement", ["floor", "retiring-parent"])
@pytest.mark.parametrize("failure", ["spawn", "timeout", "late-below-floor", "scope"])
async def test_repeated_shared_start_recovers_and_rechecks_the_floor(
    monkeypatch, failure, replacement
):
    import kiro_crew.subagent as facade
    from kiro_crew.recovery import ladder

    clock = ManualClock()
    clock.install(monkeypatch, facade)
    parent, child = "dashboard:repeated-start", "subagent:repeated-start"
    own = SimpleNamespace(sandbox_mode="auto")
    first = SimpleNamespace(_runtime=own, shutdown=AsyncMock())
    late = SimpleNamespace(
        _runtime=SimpleNamespace(sandbox_mode="cc" if failure == "late-below-floor" else "strict"),
        shutdown=AsyncMock(),
    )
    final = SimpleNamespace(_runtime=SimpleNamespace(sandbox_mode="strict"), shutdown=AsyncMock())
    dedicated = SimpleNamespace(sandbox_mode="cc", shutdown=AsyncMock())
    dedicated_final = SimpleNamespace(sandbox_mode="strict", shutdown=AsyncMock())
    error = (
        RuntimeError("companion spawn failed")
        if failure == "spawn"
        else (
            AcpScopeAdmissionTimeout("scope admission timed out")
            if failure == "scope"
            else AcpRequestTimeout("session/new timed out")
        )
    )
    manager = MagicMock()
    manager._agents = {}
    manager._sessions.is_retiring.return_value = replacement == "retiring-parent"
    manager._sessions.get_or_create = AsyncMock(
        side_effect=[(dedicated, True, False), (dedicated_final, True, False)]
    )
    manager._get_parent_runtime.return_value = own
    starts = iter((first, error, final))

    async def create(*args):
        result = next(starts)
        if result is first:
            info._pid = UNALLOCATABLE_PID
            info._rss_generation = 3
            info._rss_samples = 7
            info.last_rss_gb = 2.0
            info._exec_started = info._exec_started_mono = 1.0
            info._start_queue_wait_ms = info._start_queue_wait_mono_ms = 5.0
            info._gate_wait_started = info._gate_wait_started_mono = 1.0
        if result is first and replacement == "retiring-parent":
            chat_sandbox_floor.note_floor(parent, "cc" if failure == "spawn" else "strict")
        if isinstance(result, Exception):
            raise result
        return result

    manager._create_shared_session = AsyncMock(side_effect=create)
    manager._await_late_start = AsyncMock(return_value=late)

    async def price(info):
        assert info._pid is None
        assert info._rss_generation == 4
        assert info._rss_samples == 0 and info.last_rss_gb == 0.0
        assert info._exec_started == clock.time()
        assert info._exec_started_mono == clock.monotonic()
        assert info._start_queue_wait_ms == info._start_queue_wait_mono_ms == 0.0
        assert info._gate_wait_started is info._gate_wait_started_mono is None

    manager._ensure_dedicated_start_priced = AsyncMock(side_effect=price)
    manager._is_cc_provider.return_value = False
    coordinator = SimpleNamespace(_manager=manager)
    info = SubagentInfo(id="repeated-start", task="t", parent_session_key=parent)
    info._session_sharing = True
    observe = MagicMock()
    monkeypatch.setattr(ladder, "default_ladder", lambda: SimpleNamespace(observe_failure=observe))
    monkeypatch.setattr(subagent_backend_guards, "check_start", AsyncMock())
    monkeypatch.setattr(subagent_backend_guards, "planned_host_backend", lambda *args: "")
    monkeypatch.setattr(
        subagent_backend_guards, "planned_dedicated_backend", AsyncMock(return_value="")
    )

    async def reproject(_sessions, _key, _agent, claimed, _claim):
        return claimed

    async def fresh(client, *_args):
        return client

    ready = []
    initial_ready = [first] if replacement == "floor" else []

    async def mcp(client, *_args, **_kwargs):
        ready.append(client)
        if client is first:
            chat_sandbox_floor.note_floor(parent, "cc" if failure == "spawn" else "strict")
        elif client is dedicated:
            chat_sandbox_floor.note_floor(parent, "strict")

    monkeypatch.setattr(facade, "reproject_claimed_session", reproject)
    monkeypatch.setattr(facade, "replace_stale_shared_session", fresh)
    monkeypatch.setattr(turn_session, "wait_for_declared_mcp", mcp)
    start = turn_session.acquire_session(
        coordinator, info, child, "", parent_policy="", extra_kwargs={}, use_session_sharing=True
    )
    if failure == "scope":
        with pytest.raises(RuntimeError, match="^start_timeout: scope admission timed out$"):
            await start
        observe.assert_not_called()
        manager._sessions.get_or_create.assert_not_awaited()
    else:
        client, is_new, resumed, _, shared = await start
        assert is_new and not resumed
        if failure == "spawn":
            assert client is dedicated_final and shared is False
            assert info._session_sharing is False
            assert manager._sessions.get_or_create.await_count == 2
            manager._sessions.rearm_first_turn.assert_called_once_with(
                child, dedicated, resumed=False
            )
            manager._sessions.release.assert_called_once_with(child)
            observe.assert_called_once()
            assert ready == initial_ready + [dedicated, dedicated_final]
        else:
            assert client is (final if failure == "late-below-floor" else late) and shared
            manager._await_late_start.assert_awaited_once_with(info, child, error)
            manager._sessions.get_or_create.assert_not_awaited()
            observe.assert_not_called()
            if failure == "late-below-floor":
                late.shutdown.assert_awaited_once()
                assert ready == initial_ready + [late, final]
            else:
                assert ready == initial_ready + [late]
    first.shutdown.assert_awaited_once()


@pytest.mark.asyncio
async def test_shared_start_keeps_a_governance_clamped_process(monkeypatch):
    import kiro_crew.subagent as facade

    parent, child = "dashboard:applied-floor", "subagent:applied-floor"
    chat_sandbox_floor.note_floor(parent, "strict")
    runtime = SimpleNamespace(sandbox_mode="auto", sandbox_level="strict", is_alive=lambda: True)
    client = SimpleNamespace(_runtime=runtime, shutdown=AsyncMock())
    manager = MagicMock()
    manager._agents = {}
    manager._get_parent_runtime.return_value = runtime
    manager._sessions.is_retiring.return_value = False
    manager._sessions.get_or_create = AsyncMock(side_effect=AssertionError("no dedicated start"))
    manager._create_shared_session = AsyncMock(
        side_effect=[client, AssertionError("the sufficient process was replaced")]
    )
    manager._ensure_dedicated_start_priced = AsyncMock()
    coordinator = SimpleNamespace(_manager=manager)
    info = SubagentInfo(id="applied-floor", task="t", parent_session_key=parent)
    monkeypatch.setattr(subagent_backend_guards, "check_start", AsyncMock())
    monkeypatch.setattr(subagent_backend_guards, "planned_host_backend", lambda *args: "")
    monkeypatch.setattr(subagent_backend_guards, "planned_dedicated_backend", AsyncMock())
    monkeypatch.setattr(facade, "replace_stale_shared_session", AsyncMock(return_value=client))
    monkeypatch.setattr(turn_session, "wait_for_declared_mcp", AsyncMock())
    result = await turn_session.acquire_session(
        coordinator, info, child, "", parent_policy="", extra_kwargs={}, use_session_sharing=True
    )
    assert result[0] is client and result[-1] is True
    manager._create_shared_session.assert_awaited_once()
    client.shutdown.assert_not_awaited()
