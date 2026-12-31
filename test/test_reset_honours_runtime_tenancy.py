"""A session reset leaves alone a process a sub-agent tenancy still holds.

A session-sharing sub-agent runs its turn on its parent chat's runtime and defends
it with a TENANCY claim, not a lease. When a reset pops that chat (an MCP stub
change resets every open chat), the provider's own shutdown is refused by the
ownership gate, and the reset's survivor branch must not SIGKILL the process
anyway. These drive ``SessionManager.reset`` with a fake provider and fake kill
functions: no real process is started or signalled.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from test_chat_runtime_sharing import FakeRuntime

import kiro_crew.runtime_ownership as ro
from kiro_crew import platform_compat
from kiro_crew.config import KiroCrewConfig
from kiro_crew.session import SessionManager


def _provider(pid: int, *, chat_shared: bool) -> AsyncMock:
    provider = AsyncMock()
    provider.context_usage_pct = MagicMock(return_value=0.0)
    if chat_shared:
        provider._shared_runtime = True
    client = MagicMock()
    client._pid = pid
    client._child_pids = {pid + 1: (100, b"node")}
    provider._client = client
    return provider


@pytest.fixture
def kills(monkeypatch):
    """Record every kill and child sweep the reset asks for, and deliver none."""
    calls: list[tuple[str, int]] = []

    async def kill_tree(pid: int, sig: int) -> bool:
        calls.append(("tree", pid))
        return True

    async def kill_pid(pid: int, sig: int) -> bool:
        calls.append(("pid", pid))
        return True

    def sweep(children: dict) -> None:
        calls.extend(("sweep", child) for child in children)

    monkeypatch.setattr(platform_compat, "pid_exists", lambda pid: True)
    monkeypatch.setattr(platform_compat, "kill_process_tree_async", kill_tree)
    monkeypatch.setattr(platform_compat, "kill_pid_async", kill_pid)
    monkeypatch.setattr("kiro_crew.acp.client._get_child_pids", lambda pid: [])
    monkeypatch.setattr("kiro_crew.acp.client._kill_escaped_children", sweep)
    ro._reset_for_tests()
    try:
        yield calls
    finally:
        ro._reset_for_tests()


async def _reset(provider: AsyncMock) -> SessionManager:
    cfg = KiroCrewConfig()
    cfg.session.timeout_secs = 2
    mgr = SessionManager(cfg, provider_factory=lambda *_, **__: provider)
    await mgr.get_or_create("dashboard:chat-1")
    assert await mgr.reset("dashboard:chat-1") is True
    provider.shutdown.assert_awaited_once()
    return mgr


@pytest.mark.asyncio
async def test_a_subagent_tenancy_keeps_an_unshared_chats_process_alive(kills):
    runtime = FakeRuntime(pid=48290)
    claim = ro.claim_runtime_tenancy(runtime, holder="subagent:subagent:s1")

    await _reset(_provider(48290, chat_shared=False))

    assert kills == [], "the reset killed a process a sub-agent is mid-turn on"
    # The kill the reset declined is owed: the tenant's last release hands the
    # runtime back so it is torn down when the sub-agent's turn ends.
    assert ro.release_runtime_tenancy(claim) is runtime


@pytest.mark.asyncio
async def test_an_unheld_unshared_process_is_still_killed(kills):
    await _reset(_provider(48291, chat_shared=False))

    assert ("tree", 48291) in kills
    assert ("sweep", 48292) in kills


@pytest.mark.asyncio
async def test_a_chat_shared_process_a_tenant_holds_is_left_alone(kills):
    runtime = FakeRuntime(pid=48293)
    claim = ro.claim_runtime_tenancy(runtime, holder="subagent:subagent:s2")

    await _reset(_provider(48293, chat_shared=True))

    assert kills == []
    assert ro.release_runtime_tenancy(claim) is runtime


@pytest.mark.asyncio
async def test_an_unheld_chat_shared_process_is_still_killed(kills):
    await _reset(_provider(48295, chat_shared=True))

    assert ("tree", 48295) in kills
    assert ("sweep", 48296) in kills


@pytest.mark.asyncio
async def test_two_tenants_keep_it_until_the_last_one_leaves(kills):
    runtime = FakeRuntime(pid=48297)
    first = ro.claim_runtime_tenancy(runtime, holder="subagent:subagent:s3")
    second = ro.claim_runtime_tenancy(runtime, holder="subagent:subagent:s4")

    await _reset(_provider(48297, chat_shared=False))

    assert kills == []
    assert ro.release_runtime_tenancy(first) is None
    assert ro.release_runtime_tenancy(second) is runtime


@pytest.mark.asyncio
async def test_a_tenant_that_leaves_during_the_shutdown_no_longer_holds_it(kills):
    runtime = FakeRuntime(pid=48299)
    claim = ro.claim_runtime_tenancy(runtime, holder="subagent:subagent:s5")
    provider = _provider(48299, chat_shared=False)
    released: list[object] = []

    async def shutdown() -> None:
        released.append(ro.release_runtime_tenancy(claim))

    provider.shutdown.side_effect = shutdown

    await _reset(provider)

    # It left before any kill was owed, so it hands nothing back, and the reset
    # stops the process nobody holds any more.
    assert released == [None]
    assert ("tree", 48299) in kills
    assert ("sweep", 48300) in kills
