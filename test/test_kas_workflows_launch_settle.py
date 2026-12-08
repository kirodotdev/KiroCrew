"""A launch settles the chat's live session the way the chat's next turn would, before the run.

A chat turn runs a fixed set of steps on the chat's live session before its claim
(``chat_turn.live_session_settle``): a model pick the chat owes is committed or
landed, a session on another model, harness or agent than the chat names is reset,
an owed reset lands, a session on a previous Kiro account is retired, and a session
whose agent batch auto-approves what a PreToolUse hook now covers is re-projected.
The launch route runs the same function on an idle chat, so a run starts on the
session the chat's next turn keeps, under the hooks that turn meets. While a turn
holds the chat, a model pick that turn's end lands counts as an owed teardown.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from kas_workflow_helpers import ChatProvider, FakeRuntime, chat_resolves_as
from test_kas_workflows_parity_routes import kas  # noqa: F401 -- the routes' fixture
from test_kas_workflows_parity_routes import _app_with, _Chat, _kas_session, _launch, _own_start

from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.kas_workflows import wire
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

# ``kas`` puts the routes' router in place and stubs the switch and owner check.
pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("kas")]

KEY = "dashboard:chat-1"


class _Agent:
    """Kiro Agent sessions the session manager starts, one runtime each, in order."""

    def __init__(self, approved: frozenset[str]) -> None:
        self.approved = approved
        self.runtimes: list[FakeRuntime] = []

    def factory(self, session_key=None, agent=None, channel_id=None, **_kwargs):
        rt = FakeRuntime()
        rt.answers[wire.METHOD_NEW] = {
            "workflowId": f"w{len(self.runtimes) + 1}",
            "initialState": {"status": "running", "workflowName": "count-notes"},
        }
        self.runtimes.append(rt)
        provider = AsyncMock()
        provider.client = ChatProvider(rt).client
        provider.capabilities = capabilities_for(ACP_BACKEND_KAS)
        # What the session's registered agent batch lets Kiro Agent run unasked.
        provider.kas_auto_approved_capabilities = self.approved
        provider.kas_registered_agents = None
        provider.kas_projected_agent = ""
        provider._session_key = ""
        provider.context_usage_pct = lambda: 0.0
        provider.is_alive.return_value = True
        provider.is_process_alive = lambda: True
        return provider


def _sessions(agent: _Agent):
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.session import SessionManager

    cfg = KiroCrewConfig()
    cfg.agent.provider = "acp"
    cfg.session.pool_size = 0
    return SessionManager(cfg, provider_factory=agent.factory)


@pytest.fixture
def hooks(tmp_path, monkeypatch):
    """The Hooks page's store and the agents folder, both empty to start."""
    from kiro_crew.acp import kas_agents
    from kiro_crew.agent_sdk import spec_hooks
    from kiro_crew.config import paths as paths_mod
    from kiro_crew.hooks import HOOK_EVENT_PRE_TOOL_USE, ScriptHook, ScriptHookStore

    agents = tmp_path / "agents"
    agents.mkdir()
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: agents)
    store = ScriptHookStore(config_dir=tmp_path / "hooks")
    monkeypatch.setattr(kas_agents, "get_global_hook_store", lambda: store)
    spec_hooks._cache.clear()

    def add(matcher: str) -> None:
        store._hooks["page"] = ScriptHook(
            id="page", event=HOOK_EVENT_PRE_TOOL_USE, matcher=matcher, command="guard.sh"
        )
        spec_hooks._cache.clear()

    (agents / "a1.json").write_text(
        json.dumps({"name": "a1", "prompt": "p", "allowedTools": ["web_fetch"]}), encoding="utf-8"
    )
    yield add
    spec_hooks._cache.clear()


def _resolved_as(monkeypatch, agent: str, model: str = "") -> None:
    """The chat's bindings resolve to *agent* and its *model*, as the background start resolves them."""
    from kiro_crew.dashboard import chat_runner

    _own_start(monkeypatch)
    chat_resolves_as(monkeypatch, agent, model)

    async def start(_state, slot, _key, *, allow_resume):
        return chat_runner._SlotSessionStart(
            chat_runner._slot_binding(slot), agent, "", "", "default"
        )

    monkeypatch.setattr(chat_runner, "_slot_session_start", start, raising=False)
    monkeypatch.setattr(chat_runner, "_retire_sessions_on_identity_change", AsyncMock())


async def test_a_launch_on_a_session_a_new_hook_made_stale_runs_on_a_fresh_one(
    tmp_path, monkeypatch, hooks
):
    # Given: an idle chat on agent a1 whose live session auto-approves web_fetch,
    # and then a PreToolUse hook on web_fetch added on the Hooks page
    agent = _Agent(frozenset({"web_fetch"}))
    sessions = _sessions(agent)
    _resolved_as(monkeypatch, "a1")
    chat = _Chat(str(tmp_path), agent="a1")
    try:
        await asyncio.wait_for(sessions.get_or_create(KEY, agent="a1"), FALLBACK_TIMEOUT_SECS)
        sessions.release(KEY)
        stale = agent.runtimes[0]
        hooks("web_fetch")

        # When: a run is launched in the chat
        status, body = await _launch(chat, sessions)
    finally:
        await sessions.close_all()

    # Then: the run started on a session started after the hook, not on the stale one
    assert status == 200, body
    assert [m for m, _p in stale.calls if m == wire.METHOD_NEW] == []
    assert len(agent.runtimes) == 2
    assert [m for m, _p in agent.runtimes[1].calls] == [wire.METHOD_NEW, wire.METHOD_INVOKE]


async def test_a_launch_on_a_session_no_hook_made_stale_runs_on_it(tmp_path, monkeypatch, hooks):
    # Given: the same chat with a hook on another capability
    agent = _Agent(frozenset({"web_fetch"}))
    sessions = _sessions(agent)
    _resolved_as(monkeypatch, "a1")
    chat = _Chat(str(tmp_path), agent="a1")
    try:
        await asyncio.wait_for(sessions.get_or_create(KEY, agent="a1"), FALLBACK_TIMEOUT_SECS)
        sessions.release(KEY)
        hooks("web_search")

        # When: a run is launched in the chat
        status, body = await _launch(chat, sessions)
    finally:
        await sessions.close_all()

    # Then: it runs on the live session, which no turn would reset
    assert status == 200, body
    assert len(agent.runtimes) == 1
    assert [m for m, _p in agent.runtimes[0].calls] == [wire.METHOD_NEW, wire.METHOD_INVOKE]


async def test_a_launch_on_a_session_started_on_a_model_the_chat_no_longer_inherits_runs_fresh(
    tmp_path, monkeypatch, hooks
):
    from kiro_crew.dashboard import chat_runner

    # Given: an idle chat on agent a1 that pins no model, whose live session started
    # on m-old, and then a1's model changed to m-new
    agent = _Agent(frozenset())
    sessions = _sessions(agent)
    _resolved_as(monkeypatch, "a1", model="m-new")
    consumed: list[str] = []

    async def consume(state, slot, **_kwargs):
        key = slot._pending_reset_history_key
        if not key:
            return False
        consumed.append(key)
        slot._pending_reset_history_key = None
        return await state.sessions.reset(key, skip_if_busy=True)

    monkeypatch.setattr(chat_runner, "_consume_pending_reset", consume)
    chat = _Chat(str(tmp_path), agent="a1")
    try:
        await asyncio.wait_for(
            sessions.get_or_create(KEY, agent="a1", model="m-old"), FALLBACK_TIMEOUT_SECS
        )
        sessions.release(KEY)
        stale = agent.runtimes[0]

        # When: a run is launched in the chat
        status, body = await _launch(chat, sessions)
    finally:
        await sessions.close_all()

    # Then: the reset the chat's next turn would arm landed first, and the run started
    # on the session started after it
    assert status == 200, body
    assert consumed == [KEY]
    assert [m for m, _p in stale.calls if m == wire.METHOD_NEW] == []
    assert [m for m, _p in agent.runtimes[1].calls] == [wire.METHOD_NEW, wire.METHOD_INVOKE]


async def test_a_launch_during_a_turn_whose_end_lands_a_model_pick_is_refused_unsent(tmp_path):
    # Given: a chat whose turn runs on a live Kiro Agent session, with a model pick
    # the picker deferred to that turn's end, which can land by a session reset
    rt, sessions = _kas_session()
    chat = _Chat(str(tmp_path), running=True, _deferred_model_switch_key=KEY)

    # When: a run is launched in it
    status, body = await _launch(chat, sessions)

    # Then: the no-session refusal, and nothing reached the session the pick may stop
    assert (status, body["code"]) == (409, "kas_workflow_error"), body
    assert body["error"].startswith("The workflow could not start: this chat has no running")
    assert rt.calls == [] and chat.rows == []


async def test_an_idle_chats_owed_reset_lands_before_the_run_starts(tmp_path, monkeypatch):
    from kiro_crew.dashboard import chat_runner

    # Given: an idle chat whose live session owes a project-change reset, and
    # whose next claim brings up the session in the new project
    old_rt, sessions = _kas_session()
    new_rt, started = _kas_session()
    sessions.starts = started.provider
    _own_start(monkeypatch)
    chat = _Chat(str(tmp_path), _pending_reset_history_key=KEY)
    consumed = []

    async def consume(_state, slot, **_kwargs):
        consumed.append(slot.running)
        slot._pending_reset_history_key = None
        sessions.provider = None
        return True

    monkeypatch.setattr(chat_runner, "_consume_pending_reset", consume)

    # When: a run is launched in it
    async with TestClient(TestServer(_app_with({"chat-1": chat}, sessions))) as client:
        resp = await client.post(
            "/api/workflows/kas/runs", json={"slot": "chat-1", "source": "bundled://x"}
        )
        assert resp.status == 200, await resp.text()

    # Then: the reset landed first and the run started on the session started after it
    assert consumed == [False]
    assert old_rt.calls == []
    assert [method for method, _p in new_rt.calls] == [wire.METHOD_NEW, wire.METHOD_INVOKE]


async def test_a_launch_on_a_session_left_on_a_previous_account_is_refused_unsent(
    tmp_path, monkeypatch
):
    from kiro_crew.dashboard import chat_runner

    # Given: a chat whose live session the Kiro account check marked for retiring
    rt, sessions = _kas_session()
    checks = []

    async def check(state, **_kwargs):
        checks.append(state.sessions)
        sessions.retiring = True

    monkeypatch.setattr(chat_runner, "_retire_sessions_on_identity_change", check)
    chat = _Chat(str(tmp_path))

    # When: a run is launched in it
    status, body = await _launch(chat, sessions)

    # Then: the account check ran first, and the launch got the no-session refusal unsent
    assert checks == [sessions]
    assert (status, body["code"]) == (409, "kas_workflow_error"), body
    assert rt.calls == [] and chat.rows == []
