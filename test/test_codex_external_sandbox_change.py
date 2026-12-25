"""A change of ``agent.codex_external_sandbox`` reaches the next session.

Codex is told at spawn whether it may run commands in Crew's sandbox alone, so a
process that started before the change must serve no new session: a warm spare is
replaced, and the shared background runtime leaves its slot while the sessions on it
finish.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from _hot_reload_helpers import change
from test_update_provider import _UNALLOCATABLE_PID

from kiro_crew.agent_sdk.backends import ACP_BACKEND_CODEX, ACP_BACKEND_KAS
from kiro_crew.config import KiroCrewConfig
from kiro_crew.session import SessionManager

_KEY = "agent.codex_external_sandbox"

pytestmark = pytest.mark.parametrize("turned_on", [True, False], ids=["on", "off"])


def _config(backend: str, enabled: bool) -> KiroCrewConfig:
    cfg = KiroCrewConfig()
    cfg.agent.acp_backend = backend
    cfg.agent.codex_external_sandbox = enabled
    return cfg


def _manager(backend: str, enabled: bool) -> SessionManager:
    return SessionManager(_config(backend, enabled), provider_factory=MagicMock())


async def _apply(mgr: SessionManager, backend: str, enabled: bool) -> KiroCrewConfig:
    """Hand *mgr* the config watcher's change, with no real process started."""
    new = _config(backend, enabled)
    with (
        patch("kiro_crew.session.build_provider_factory", return_value=MagicMock()),
        patch.object(mgr, "start_pool", AsyncMock()),
    ):
        await mgr._on_config_change(change(new, _KEY, old=mgr._cfg))
    return new


def _runtime(backend: str, *, busy: bool = False) -> AsyncMock:
    rt = AsyncMock()
    rt.pid = _UNALLOCATABLE_PID
    rt.acp_backend = backend
    rt.sandbox_mode = "auto"
    rt.is_alive = lambda: True
    rt.has_active_or_initializing_sessions = lambda: busy
    rt._is_stale = AsyncMock(return_value=None)
    rt.create_session = AsyncMock(return_value=object())
    return rt


@pytest.mark.asyncio
async def test_the_provider_factory_is_rebuilt(turned_on):
    mgr = _manager(ACP_BACKEND_CODEX, not turned_on)
    before = mgr._provider_factory
    new = await _apply(mgr, ACP_BACKEND_CODEX, turned_on)
    assert mgr._factory_cfg is new
    assert mgr._provider_factory is not before
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_new_chat_cannot_claim_a_spare_from_before_the_change(turned_on):
    mgr = _manager(ACP_BACKEND_CODEX, not turned_on)
    spare = MagicMock()
    mgr._warm_pool.put_nowait((spare, 0.0))
    with patch.object(mgr, "_discard_pool_provider", AsyncMock()) as discard:
        await _apply(mgr, ACP_BACKEND_CODEX, turned_on)
    assert discard.await_args.args[0] is spare
    assert await mgr._drain_and_claim(mgr._pool_agent or None) is None
    await mgr.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize("busy", [False, True], ids=["idle", "busy"])
async def test_a_new_background_session_gets_a_new_codex_runtime(turned_on, busy):
    mgr = _manager(ACP_BACKEND_CODEX, not turned_on)
    old, fresh = _runtime(ACP_BACKEND_CODEX, busy=busy), _runtime(ACP_BACKEND_CODEX)
    mgr._bg_runtime = old
    await _apply(mgr, ACP_BACKEND_CODEX, turned_on)
    with patch("kiro_crew.acp.runtime.AcpRuntime", return_value=fresh):
        session = await mgr.get_bg_session()
    assert session is fresh.create_session.return_value
    # Parked, not killed: the sessions it already serves finish on it.
    old.create_session.assert_not_awaited()
    old.kill.assert_not_awaited()
    assert mgr._draining_bg_runtimes == [old]
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_background_runtime_of_another_backend_stays(turned_on):
    mgr = _manager(ACP_BACKEND_KAS, not turned_on)
    runtime = _runtime(ACP_BACKEND_KAS)
    mgr._bg_runtime = runtime
    await _apply(mgr, ACP_BACKEND_KAS, turned_on)
    assert mgr._bg_runtime is runtime
    assert mgr._draining_bg_runtimes == []
    await mgr.close_all()
