"""Kiro Crew's own workflow tool sends a chat to Kiro Agent's ``run_workflow`` only while it has it.

A chat's model holds Kiro Agent's ``run_workflow`` while the switch is on and the
chat's live session is the Kiro Agent session that was started or loaded with the
workflow tools. There a new Kiro Crew workflow is refused with 409
``kas_workflows_in_chat``. With the switch off, or once the chat's live session is
another one (a harness pin moved it to Kiro CLI), ``POST /api/workflows/run`` starts
Kiro Crew's own workflow, as on main.

Driven through the real route, with the real switch (the config and the dashboard's
turn starter), a real Kiro Agent session load that records the chat, and a real
session manager holding the chat's live session.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from kas_workflow_helpers import ChatProvider, FakeRuntime
from member_memory_helpers import env as _member_env
from member_memory_helpers import make_request
from test_kas_workflows_chat_session import _kas_runtime

from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.config import live
from kiro_crew.dashboard.handlers import workflows
from kiro_crew.kas_workflows import router as router_mod
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = [pytest.mark.asyncio, pytest.mark.xdist_group("memory_workflow_http")]
env = _member_env

KEY = "dashboard:chat-1"


@pytest.fixture(autouse=True)
def _fast_runtime_start(_floor_monkeypatch):
    """The same two pins test_acp_runtime applies to a faked session start."""
    import kiro_crew.acp.session_handle as sh
    from kiro_crew.kiro_cli import SPEC_PERMISSIONS_MIN_VERSION

    _floor_monkeypatch.setattr(sh, "_MCP_DRAIN_NO_REPORT_CEILING", 0.05, raising=False)
    _floor_monkeypatch.setattr(
        "kiro_crew.kiro_cli.installed_kiro_cli_version", lambda: SPEC_PERMISSIONS_MIN_VERSION
    )


@pytest.fixture
def switch(monkeypatch):
    """``agent.kas_workflows`` on a Kiro Agent gateway whose dashboard is wired; set it with ``on``."""
    monkeypatch.setattr(router_mod, "_TURN_STARTER", object())

    def turn(on: bool) -> None:
        cfg = SimpleNamespace(agent=SimpleNamespace(acp_backend=ACP_BACKEND_KAS, kas_workflows=on))
        monkeypatch.setattr(live, "snapshot", lambda: cfg)

    turn(True)
    return turn


async def _loaded_with_workflows(monkeypatch, session_id: str) -> None:
    """The chat's Kiro Agent session *session_id* is loaded with the switch on."""
    rt, _sent = _kas_runtime(monkeypatch)
    await rt.load_session("", session_id, cwd="/work", agent="kirocrew", session_key=KEY)


def _live_session(backend: str, session_id: str):
    """A session manager whose live session for the chat runs on *backend* as *session_id*."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.session import SessionManager

    def factory(session_key=None, agent=None, channel_id=None, **_kwargs):
        rt = FakeRuntime()
        rt.acp_backend = backend
        provider = AsyncMock()
        provider.client = ChatProvider(rt, session_id).client
        provider.capabilities = capabilities_for(backend)
        provider.kas_auto_approved_capabilities = frozenset()
        provider.kas_registered_agents = None
        provider.kas_projected_agent = ""
        provider._session_key = ""
        provider.context_usage_pct = lambda: 0.0
        provider.is_alive.return_value = True
        provider.is_process_alive = lambda: True
        return provider

    cfg = KiroCrewConfig()
    cfg.agent.provider = "acp"
    cfg.session.pool_size = 0
    return SessionManager(cfg, provider_factory=factory)


async def _run_workflow(env, sessions) -> tuple[int, dict, AsyncMock]:
    """The chat calls Kiro Crew's ``POST /api/workflows/run``; its status, body and the service's start."""
    service = SimpleNamespace(start=AsyncMock(return_value={"run_id": "crew-run"}))
    env.state.workflow_service = service
    env.state.sessions = sessions
    await asyncio.wait_for(sessions.get_or_create(KEY, agent="kirocrew"), FALLBACK_TIMEOUT_SECS)
    sessions.release(KEY)
    request = make_request(
        env.state, "/api/workflows/run", body={"source": "print(1)"}, owner=True, session=KEY
    )
    try:
        response = await workflows.api_workflow_run(request)
    finally:
        await sessions.close_all()
    return response.status, json.loads(response.body), service.start


async def test_a_chat_on_its_kiro_agent_session_with_the_switch_on_is_sent_to_run_workflow(
    env, monkeypatch, switch
):
    # Given: the chat's Kiro Agent session loaded with the workflow tools, still its live one
    await _loaded_with_workflows(monkeypatch, "acp-1")
    sessions = _live_session(ACP_BACKEND_KAS, "acp-1")

    # When: the chat starts a new Kiro Crew workflow
    status, body, start = await _run_workflow(env, sessions)

    # Then: it is told to use Kiro Agent's run_workflow, and no Crew workflow starts
    assert (status, body["code"]) == (409, "kas_workflows_in_chat"), body
    assert "run_workflow" in body["error"]
    start.assert_not_awaited()


async def test_with_the_switch_off_the_chats_new_workflow_is_kiro_crews_own(
    env, monkeypatch, switch
):
    # Given: the same chat and session, and then the switch turned off
    await _loaded_with_workflows(monkeypatch, "acp-1")
    sessions = _live_session(ACP_BACKEND_KAS, "acp-1")
    switch(False)

    # When: the chat starts a new Kiro Crew workflow
    status, body, start = await _run_workflow(env, sessions)

    # Then: Kiro Crew's own workflow starts, as on main
    assert status == 200, body
    assert body["run_id"] == "crew-run"
    assert start.await_args.kwargs["session_key"] == KEY


@pytest.mark.parametrize(
    ("backend", "session_id"),
    [(ACP_BACKEND_KIRO, "cli-1"), (ACP_BACKEND_KAS, "acp-2")],
    ids=["moved-to-kiro-cli", "another-kiro-agent-session"],
)
async def test_a_chat_whose_live_session_is_another_one_gets_kiro_crews_own_workflow(
    env, monkeypatch, switch, backend, session_id
):
    # Given: the chat was loaded on Kiro Agent session acp-1 with the workflow tools,
    # and its live session is now another one, with the switch still on
    await _loaded_with_workflows(monkeypatch, "acp-1")
    sessions = _live_session(backend, session_id)

    # When: the chat starts a new Kiro Crew workflow
    status, body, start = await _run_workflow(env, sessions)

    # Then: Kiro Crew's own workflow starts, since that session has no run_workflow
    assert status == 200, body
    assert start.await_args.kwargs["session_key"] == KEY
