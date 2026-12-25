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
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from kas_workflow_helpers import ChatProvider, FakeRuntime, chat_resolves_as
from test_kas_workflows_parity_routes import kas  # noqa: F401 -- the routes' fixture
from test_kas_workflows_parity_routes import _app_with, _Chat, _kas_session, _launch, _own_start
from test_project_hooks_consent import layout  # noqa: F401 -- a folder agent with hooks
from test_project_hooks_consent_cron import _project

from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.dashboard import server
from kiro_crew.kas_workflows import wire
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

# ``kas`` puts the routes' router in place and stubs the switch and owner check.
pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("kas")]

KEY = "dashboard:chat-1"

#: The launch route's answer when no session can take the run.
NO_SESSION = (
    "The workflow could not start: this chat has no running session. Send a message "
    "first, then start it again."
)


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
        # No prompt in flight: a turn holding the session shows as its lease.
        provider.has_active_turn = lambda: False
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

    # Then: the reset the chat's next turn would set landed first, and the run started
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


async def _launch_in(state, slot_key: str) -> tuple[int, dict]:
    """POST one launch in the open chat *slot_key* of the gateway *state*; its status and body."""
    app = web.Application()
    app["state"] = state
    server._register_mcp_routes(app)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            "/api/workflows/kas/runs", json={"slot": slot_key, "source": "bundled://x"}
        )
        return resp.status, await resp.json()


async def test_a_launch_on_a_chat_holding_another_chats_model_pick_runs_on_a_session_started_on_it(
    tmp_path, monkeypatch, hooks
):
    from kiro_crew.dashboard import session_control as sc
    from kiro_crew.dashboard.chat_utils import slot_history_key

    # Given: an idle chat on agent a1 holding a model pick another chat made for it
    # through session control, and a live session started before that pick landed
    monkeypatch.setattr(sc, "session_control_enabled", lambda: True)
    agent = _Agent(frozenset())
    sessions = _sessions(agent)
    _resolved_as(monkeypatch, "a1")
    state = _make_state(tmp_path)
    state.sessions = sessions
    chat = state.get_or_create_slot("chat-1")
    caller = state.get_or_create_slot("chat-2")
    chat.project, chat.agent = str(tmp_path), "a1"
    try:
        picked = await sc.set_model_target(
            state, caller_session_key=slot_history_key(caller), target="chat-1", model="sonnet"
        )
        await asyncio.wait_for(sessions.get_or_create(KEY, agent="a1"), FALLBACK_TIMEOUT_SECS)
        sessions.release(KEY)
        stale = agent.runtimes[0]

        # When: a run is launched in it
        status, body = await _launch_in(state, "chat-1")
    finally:
        await sessions.close_all()

    # Then: the pick landed on the chat, and the run started on a session started after it
    assert chat.model == picked["model"] and chat._pending_model_pick is None
    assert status == 200, body
    assert [m for m, _p in stale.calls if m == wire.METHOD_NEW] == []
    assert [m for m, _p in agent.runtimes[1].calls] == [wire.METHOD_NEW, wire.METHOD_INVOKE]


async def test_a_launch_whose_chat_moves_to_another_agent_while_it_settles_is_refused_unsent(
    tmp_path, monkeypatch, hooks
):
    from kiro_crew.dashboard import chat_runner

    # Given: an idle chat on agent a1 with a live session, whose agent is set to a2
    # while the launch settles that session (after the bindings were read)
    agent = _Agent(frozenset())
    sessions = _sessions(agent)
    _resolved_as(monkeypatch, "a1")
    chat = _Chat(str(tmp_path), agent="a1")

    async def moved_meanwhile(_state, **_kwargs):
        chat.agent = "a2"

    monkeypatch.setattr(chat_runner, "_retire_sessions_on_identity_change", moved_meanwhile)
    try:
        await asyncio.wait_for(sessions.get_or_create(KEY, agent="a1"), FALLBACK_TIMEOUT_SECS)
        sessions.release(KEY)

        # When: a run is launched in it
        status, body = await _launch(chat, sessions)
    finally:
        await sessions.close_all()

    # Then: the no-session refusal, and no session got the run
    assert (status, body.get("error")) == (409, NO_SESSION), body
    assert [m for rt in agent.runtimes for m, _p in rt.calls] == [] and chat.rows == []


@pytest.mark.parametrize("holds", [True, False], ids=["turn-holds-the-session", "turn-reserved"])
async def test_a_launch_during_a_turn_on_a_session_a_new_hook_made_stale_is_refused_unsent(
    tmp_path, monkeypatch, hooks, holds
):
    # Given: a chat on agent a1 whose live session auto-approves web_fetch, a turn
    # that holds that session or has only been reserved, and then a PreToolUse hook
    # on web_fetch added on the Hooks page
    agent = _Agent(frozenset({"web_fetch"}))
    sessions = _sessions(agent)
    _resolved_as(monkeypatch, "a1")
    chat = _Chat(str(tmp_path), agent="a1", running=True)
    try:
        await asyncio.wait_for(sessions.get_or_create(KEY, agent="a1"), FALLBACK_TIMEOUT_SECS)
        if not holds:
            sessions.release(KEY)
        hooks("web_fetch")

        # When: a run is launched in it
        status, body = await _launch(chat, sessions)
    finally:
        if holds:
            sessions.release(KEY)
        await sessions.close_all()

    # Then: the no-session refusal, and no session got the run
    assert (status, body.get("error")) == (409, NO_SESSION), body
    assert [m for rt in agent.runtimes for m, _p in rt.calls] == [] and chat.rows == []


async def test_a_launch_during_a_turn_on_a_session_started_on_an_old_default_model_is_refused(
    tmp_path, monkeypatch, hooks
):
    # Given: a chat on agent a1 that pins no model, whose turn holds its live session
    # started on m-old, and then a1's model changed to m-new
    agent = _Agent(frozenset())
    sessions = _sessions(agent)
    _resolved_as(monkeypatch, "a1", model="m-new")
    chat = _Chat(str(tmp_path), agent="a1", running=True)
    try:
        await asyncio.wait_for(
            sessions.get_or_create(KEY, agent="a1", model="m-old"), FALLBACK_TIMEOUT_SECS
        )

        # When: a run is launched in it
        status, body = await _launch(chat, sessions)
    finally:
        sessions.release(KEY)
        await sessions.close_all()

    # Then: the no-session refusal, and the session the next turn resets got no run
    assert (status, body.get("error")) == (409, NO_SESSION), body
    assert [m for rt in agent.runtimes for m, _p in rt.calls] == [] and chat.rows == []


async def test_a_launch_on_an_idle_chat_whose_stale_session_another_turn_holds_is_refused(
    tmp_path, monkeypatch, hooks
):
    # Given: an idle chat on agent a1 whose live session auto-approves web_fetch and
    # is held by another turn, and then a PreToolUse hook on web_fetch added
    agent = _Agent(frozenset({"web_fetch"}))
    sessions = _sessions(agent)
    _resolved_as(monkeypatch, "a1")
    chat = _Chat(str(tmp_path), agent="a1")
    try:
        await asyncio.wait_for(sessions.get_or_create(KEY, agent="a1"), FALLBACK_TIMEOUT_SECS)
        hooks("web_fetch")

        # When: a run is launched in it
        status, body = await _launch(chat, sessions)
    finally:
        sessions.release(KEY)
        await sessions.close_all()

    # Then: the no-session refusal, the session left to the turn that holds it
    assert (status, body.get("error")) == (409, NO_SESSION), body
    assert [m for rt in agent.runtimes for m, _p in rt.calls] == [] and len(agent.runtimes) == 1


class _CronTab(_Agent):
    """A cron tab's sessions: the scheduled run's batch first, then the one a person's claim
    projects, each with its folder and its record of what it was projected with."""

    def __init__(self, batches: list) -> None:
        super().__init__(frozenset())
        self.batches = batches

    def factory(self, session_key=None, agent=None, channel_id=None, **kwargs):
        batch = self.batches[len(self.runtimes)]
        provider = super().factory(session_key, agent, channel_id, **kwargs)
        for name in (
            "cwd",
            "_session_key",
            "kas_auto_approved_capabilities",
            "kas_projected_agent",
            "kas_registered_agents",
            "kas_folder_hooks_projected",
        ):
            setattr(provider, name, getattr(batch, name))
        return provider


async def test_a_persons_turn_in_a_cron_tab_resets_the_idle_scheduled_batch_only_at_its_claim(
    monkeypatch,
):
    import turn_harness
    from turn_harness import SlotSpec, TurnScript, run_turn

    from kiro_crew.agent_sdk import kas_project_hooks
    from kiro_crew.agent_sdk.spec_hooks import PROJECTION_FRESH
    from kiro_crew.dashboard import chat_runner

    # Given: a cron tab whose live session is a scheduled run's idle batch that leaves
    # out the person's folder hooks, and the step that would reset it before a claim,
    # recorded
    cron_key = "cron:job-1"
    before_claim: list[str] = []
    asked: list[str] = []

    async def fresh(_sessions, _key, _agent):
        return PROJECTION_FRESH

    async def projection(_state, _slot, session_key, _agent_id):
        before_claim.append(session_key)
        return PROJECTION_FRESH

    async def scheduled_batch(provider, _agent_id, _pending):
        # The first claim finds the scheduled batch; the one after the reset, the person's.
        asked.append("asked")
        return len(asked) == 1

    # The turn's phases read these through the runner's namespace.
    monkeypatch.setattr(chat_runner, "invalidate_stale_kas_session", fresh)
    monkeypatch.setattr(chat_runner, "_person_projection", projection)
    monkeypatch.setattr(kas_project_hooks, "person_turn_reprojects", scheduled_batch)

    # The healthy manager's answers in a tab bound to a session: this turn holds the
    # session's lease, no reset leaves it unclaimed, and the claim after the reset
    # adopts the turn.
    monkeypatch.setitem(turn_harness._SESSION_ANSWERS, "is_busy", True)
    monkeypatch.setitem(turn_harness._SESSION_ANSWERS, "has_open_replay_gap", False)
    monkeypatch.setitem(turn_harness._SESSION_ANSWERS, "adopt_turn", None)

    # When: a person sends a message in the cron tab
    record = await run_turn(TurnScript(user_row=True), slot=SlotSpec(linked_session_key=cron_key))

    # Then: nothing ran before the claim, and the claim reset the batch and claimed again
    assert before_claim == []
    names = [(call.name, call.args[:1]) for call in record.session_calls]
    claims = [n for n in names if n[0] in ("get_or_create", "reset")]
    assert claims == [
        ("get_or_create", (cron_key,)),
        ("reset", (cron_key,)),
        ("get_or_create", (cron_key,)),
    ]


async def test_a_persons_turn_that_resets_the_scheduled_batch_drops_its_model_facts(monkeypatch):
    import turn_harness
    from turn_harness import SlotSpec, TurnScript, run_turn

    from kiro_crew.agent_sdk import kas_project_hooks
    from kiro_crew.agent_sdk.spec_hooks import PROJECTION_FRESH
    from kiro_crew.dashboard import chat_runner

    # Given: a cron tab whose chat recorded an engine promotion of the scheduled run's
    # idle batch, a batch that leaves out the person's folder hooks
    cron_key = "cron:job-1"
    slots = []
    asked: list[str] = []

    async def fresh(_sessions, _key, _agent):
        return PROJECTION_FRESH

    async def scheduled_batch(provider, _agent_id, _pending):
        asked.append("asked")
        return len(asked) == 1

    def promoted(ctx):
        ctx.slot._engine_promoted_model = "m-promoted"
        slots.append(ctx.slot)

    monkeypatch.setattr(chat_runner, "invalidate_stale_kas_session", fresh)
    monkeypatch.setattr(kas_project_hooks, "person_turn_reprojects", scheduled_batch)
    monkeypatch.setitem(turn_harness._SESSION_ANSWERS, "is_busy", True)
    monkeypatch.setitem(turn_harness._SESSION_ANSWERS, "has_open_replay_gap", False)
    monkeypatch.setitem(turn_harness._SESSION_ANSWERS, "adopt_turn", None)

    # When: a person sends a message in the cron tab, and its claim resets the batch
    record = await run_turn(
        TurnScript(user_row=True, setup=promoted), slot=SlotSpec(linked_session_key=cron_key)
    )

    # Then: the chat names no promotion of the session the reset ended
    assert [call.name for call in record.session_calls].count("reset") == 1
    assert slots[0]._engine_promoted_model == ""


@pytest.mark.parametrize("running", [False, True], ids=["idle", "turn-reserved"])
async def test_a_launch_in_a_cron_tab_on_the_scheduled_runs_batch_never_runs_on_it(
    monkeypatch, layout, running  # noqa: F811 -- the folder fixture
):
    import kiro_crew.project_hooks_consent as consent
    from kiro_crew.agent_sdk.kas_project_hooks import person_turn_claim

    # Given: a cron tab on agent proj whose live session a scheduled run started, so its
    # batch leaves out the hooks the person consented to for proj's folder, idle or with
    # a turn only reserved
    _home, _user, checkout = layout
    consent.set_choice(checkout, True)
    cron_key = "cron:job-1"
    batches = []
    for person in (False, True):
        with person_turn_claim(person):
            batches.append(await _project(checkout, cron_key))
    assert [batch.kas_folder_hooks_projected for batch in batches] == [False, True]
    tab = _CronTab(batches)
    sessions = _sessions(tab)
    _resolved_as(monkeypatch, "proj")
    chat = _Chat(str(checkout), agent="proj", linked_session_key=cron_key, running=running)
    try:
        await asyncio.wait_for(
            sessions.get_or_create(cron_key, agent="proj"), FALLBACK_TIMEOUT_SECS
        )
        sessions.release(cron_key)
        scheduled = tab.runtimes[0]

        # When: the person launches a run in it
        status, body = await _launch(chat, sessions)
    finally:
        await sessions.close_all()

    # Then: no step runs on the scheduled run's batch: on an idle tab the run starts on a
    # session projected for the person, and with a turn reserved the launch is refused
    assert scheduled.calls == []
    if running:
        assert (status, body.get("error")) == (409, NO_SESSION), body
        assert chat.model_state_forgotten == 0
    else:
        assert status == 200, body
        assert [m for m, _p in tab.runtimes[1].calls] == [wire.METHOD_NEW, wire.METHOD_INVOKE]
        # The chat dropped what it recorded about the session the reset ended.
        assert chat.model_state_forgotten == 1
