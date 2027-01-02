"""With the runtime fabric off the allocation boundary is main's.

The registry's lock is main's ``asyncio.Lock`` (the fabric's ``cpu_lane.ClaimPathLock``
only on), and a host-chosen step's open writes no parent scope.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.acp.types import ACP_BACKEND_KAS
from kiro_crew.session_allocation import SessionRegistryState


@pytest.mark.parametrize("fabric", ["0", "1"])
def test_the_registry_lock_is_mains_off_and_the_claim_lock_on(monkeypatch, fabric) -> None:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", fabric)
    lock = SessionRegistryState().lock
    if fabric == "0":
        assert type(lock) is asyncio.Lock
    else:
        from kiro_crew.cpu_lane import ClaimPathLock

        assert type(lock) is ClaimPathLock


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("fabric", "shared"), [("0", []), ("1", [("wf:r:0", "dashboard:chat-a", False)])]
)
async def test_a_host_chosen_step_shares_its_parents_scope_only_on(
    monkeypatch, fabric, shared
) -> None:
    from kiro_crew.agent_sdk import kas_mcp_sessions
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.session import SessionManager

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", fabric)
    calls: list[tuple[str, str, bool]] = []

    def share(key: str, parent: str, *, remote_only: bool) -> None:
        calls.append((key, parent, remote_only))

    monkeypatch.setattr(kas_mcp_sessions, "share_parent_scope", share)
    cfg = KiroCrewConfig()
    mgr = SessionManager(cfg, provider_factory=MagicMock())
    handle = MagicMock(session_id="step-0", is_turn_active=False, memory_mode="persistent")
    handle.destroy = AsyncMock()
    handle.kas_registered_agents = []
    handle.kas_launch_snapshots = []
    runtime = MagicMock(sandbox_mode=cfg.agent.sandbox, acp_backend=ACP_BACKEND_KAS)
    runtime.is_alive = MagicMock(return_value=True)
    runtime.create_session = AsyncMock(return_value=handle)
    runtime.kill = AsyncMock()
    try:
        await mgr.open_task_session("dashboard:chat-a", "wf:r:0", agent="w", runtime=runtime)
        assert calls == shared
    finally:
        mgr.release("wf:r:0")
        await mgr.destroy("wf:r:0")
        await mgr.close_all()
