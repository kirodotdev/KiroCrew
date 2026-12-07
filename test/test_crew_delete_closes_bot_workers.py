"""Deleting a Bot closes the workers its open thread manages.

Closing a Bot's thread tab closes the line of workers it manages
(``test_conductor_close_closes_workers.py``). Deleting the Bot closes the same
workers with the same managed close, so none keeps its own session and turn for
a Bot that is gone. The thread slot itself stays for a same-name adopt to retire,
and a slug another live crew still derives keeps its workers.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from chat_test_helpers import _make_state

from kiro_crew import crew_mode
from kiro_crew.agent_discovery import AgentInfo
from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig
from kiro_crew.dashboard import chat_handlers as handlers
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard import session_managers
from kiro_crew.dashboard.handlers import agents
from kiro_crew.dashboard.handlers.agents import api_kirocrew_agent_delete
from kiro_crew.session_map import SessionMap

THREAD = "member-mate"
WORKERS = ("w1", "w2", "w1-sub")


@pytest.fixture(autouse=True)
def _owner_and_quiet_close(_floor_monkeypatch):
    _floor_monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
        lambda request: True,
    )
    session_managers.reset_cache()
    _floor_monkeypatch.setattr(handlers, "save_slot_off_loop", AsyncMock(return_value=True))
    _floor_monkeypatch.setattr(sc, "manager_chain_enabled", lambda: False)
    yield
    session_managers.reset_cache()


def _seed(**extra: KiroCrewAgentConfig) -> None:
    cfg = KiroCrewConfig()
    cfg.agents = {
        "kirocrew": KiroCrewAgentConfig(kiro_agent="kirocrew"),
        "mate": KiroCrewAgentConfig(kiro_agent="kirocrew", member_id="mate"),
        **extra,
    }
    cfg.default_agent = "kirocrew"
    cfg.save()


def _crew(tmp_path, thread: str = THREAD):
    """A Bot thread, two workers it opened, a worker one of them opened, and a bystander."""
    state = _make_state(tmp_path)
    state.sessions._session_map = SessionMap()
    state.sessions.refresh_defaults = AsyncMock()
    state.crons = None
    slots = {thread: state.get_or_create_slot(thread, mode=crew_mode.MATE_SLOT_MODE)}
    slots |= {n: state.get_or_create_slot(n) for n in (*WORKERS, "other")}
    slots["w1"]._created_by = thread
    slots["w2"]._created_by = thread
    slots["w1-sub"]._created_by = "w1"
    return state


def _delete_request(name: str, state: object):
    request = MagicMock(spec=web.Request)
    request.method = "DELETE"
    request.match_info = {"name": name}
    request.app = {"state": state}
    return request


@pytest.mark.asyncio
@pytest.mark.parametrize("thread", [THREAD, f"{THREAD}.memory-earlier-store"])
async def test_deleting_a_bot_closes_the_workers_its_thread_manages(tmp_path, thread):
    _seed()
    state = _crew(tmp_path, thread)

    resp = await api_kirocrew_agent_delete(_delete_request("mate", state))

    assert resp.status == 200
    assert set(state._slots) == {thread, "other"}


@pytest.mark.asyncio
async def test_a_slug_another_live_crew_derives_keeps_its_workers(tmp_path):
    _seed(twin=KiroCrewAgentConfig(kiro_agent="kirocrew", member_id="mate"))
    state = _crew(tmp_path)

    resp = await api_kirocrew_agent_delete(_delete_request("mate", state))

    assert resp.status == 200
    assert set(state._slots) == {THREAD, "other", *WORKERS}


@pytest.mark.asyncio
async def test_the_agent_sync_prune_closes_the_pruned_bots_workers(tmp_path):
    """``POST /api/agents/sync`` prunes a package Bot whose spec is gone: same close."""
    cfg = KiroCrewConfig()
    cfg.agents = {
        "kirocrew": KiroCrewAgentConfig(kiro_agent="kirocrew"),
        "mate": KiroCrewAgentConfig(kiro_agent="mate", source="package"),
    }
    cfg.default_agent = "kirocrew"
    cfg.save()
    state = _crew(tmp_path)
    request = MagicMock()
    request.get.return_value = "dashboard"
    request.app = {"state": state}
    installed = AgentInfo(
        name="kirocrew", filename="kirocrew.json", description="", model="auto", source="package"
    )

    with (
        patch.object(agents, "list_agents", return_value=[installed]),
        patch.object(agents, "_sel", return_value=MagicMock()),
    ):
        resp = await agents._do_agents_sync(request)

    assert resp.status == 200
    assert "mate" not in KiroCrewConfig.load().agents
    assert set(state._slots) == {THREAD, "other"}
