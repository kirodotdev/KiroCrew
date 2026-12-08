"""``reset_sessions`` reports how many sessions the reset reached.

A config change (Computer Use enable, MCP sync, a project-server approval, Apply &
Restart, a broker restart) calls ``reset_sessions`` on the real ``SessionManager``.
Its first step, ``reload_provider_factory(defer_busy=True)``, already retires every
idle session; the count the route answers with (``sessions_reset``) must still
name them, so the Computer Use panel can say "your chat sessions were restarted".
"""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock, patch

import pytest
from session_helpers import (  # noqa: F401 -- the fixture is requested by name
    _mock_provider_factory,
    cfg_fixture,
)

from kiro_crew.config import KiroCrewConfig
from kiro_crew.dashboard.handlers.sessions_parts.restart import reset_sessions
from kiro_crew.session import SessionManager
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


def _state(mgr: SessionManager) -> MagicMock:
    state = MagicMock()
    state.sessions = mgr
    state.broadcast_ws = MagicMock()
    state.push_refresh = MagicMock()
    state.push_slots_update = MagicMock()
    state._background_tasks = set()
    return state


@pytest.mark.asyncio
async def test_idle_sessions_reset_are_counted(cfg):
    mgr = SessionManager(cfg, provider_factory=_mock_provider_factory())
    try:
        first, _, _ = await mgr.get_or_create("dashboard:a")
        mgr.release("dashboard:a")
        second, _, _ = await mgr.get_or_create("dashboard:b")
        mgr.release("dashboard:b")
        assert mgr.count == 2

        with (
            patch.object(KiroCrewConfig, "load", return_value=cfg),
            patch.object(cfg, "create_provider_factory", return_value=_mock_provider_factory()),
        ):
            reset = await asyncio.wait_for(
                reset_sessions(_state(mgr), wait=True), timeout=FALLBACK_TIMEOUT_SECS
            )

        # Both sessions really were reset (shut down and dropped from the registry) ...
        first.shutdown.assert_awaited()
        second.shutdown.assert_awaited()
        assert not mgr.has_session("dashboard:a")
        assert not mgr.has_session("dashboard:b")
        # ... so the reply must say two, not zero.
        assert reset == 2
    finally:
        await asyncio.wait_for(mgr.close_all(), timeout=FALLBACK_TIMEOUT_SECS)


@pytest.mark.asyncio
async def test_busy_session_reset_after_its_turn_is_counted_with_idle_ones(cfg):
    mgr = SessionManager(cfg, provider_factory=_mock_provider_factory())
    try:
        busy, _, _ = await mgr.get_or_create("dashboard:busy")  # holds the turn
        idle, _, _ = await mgr.get_or_create("dashboard:idle")
        mgr.release("dashboard:idle")

        with (
            patch.object(KiroCrewConfig, "load", return_value=cfg),
            patch.object(cfg, "create_provider_factory", return_value=_mock_provider_factory()),
        ):
            reset = await asyncio.wait_for(
                reset_sessions(_state(mgr), wait=True), timeout=FALLBACK_TIMEOUT_SECS
            )

        idle.shutdown.assert_awaited()
        busy.shutdown.assert_not_awaited()  # deferred to its turn's end
        # The idle one is reset now and the busy one when its turn ends: both count.
        assert reset == 2
        _, deferred_reset = mgr._deferred_resets["dashboard:busy"]
        mgr.release("dashboard:busy")
        await asyncio.wait_for(deferred_reset, timeout=FALLBACK_TIMEOUT_SECS)
        busy.shutdown.assert_awaited()
    finally:
        await asyncio.wait_for(mgr.close_all(), timeout=FALLBACK_TIMEOUT_SECS)
