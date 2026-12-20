"""A chat's next turn restarts a session that has workflow tools the switch leaves off.

A dashboard chat's Kiro Agent session keeps Kiro Agent's workflow tools for as long
as it lives, since Kiro Agent reads the setting only when a session starts or loads.
Once ``agent.kas_workflows`` is off, the chat's next turn resets that session before
its claim, as it resets a session on another model, harness or agent, so the turn runs
on a session started without the tools. The turn that was running when the switch went
off keeps them to its end, and a run's own end turn is not reset: it reads the summary
Kiro Agent posted on that session, and the reset lands on the turn after it. A chat
whose run has not ended (running, waiting on a person, or paused for any reason) keeps
its session too, since the reset would end the process the run's Stop goes through;
the first message after the run ends resets it. The launch route gets the same step through the function both call before their
claim.

The turns are real ``_run_chat`` turns on a real ``SessionManager``; each session it
starts is a real Kiro Agent ``session/load`` on a faked process, so the frame shows
whether the workflow tools were sent.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_runner_coverage_helpers import _async_iter, _complete, _drive, _slot
from chat_test_helpers import _make_ready_kiro_prerequisite
from kas_workflow_helpers import (
    ChatProvider,
    FakeRuntime,
    driven,
    loop_state,
    make_router,
    name_chat_session,
    parallel_state,
    step_node,
)
from test_kas_workflows_chat_session import _kas_runtime
from test_kas_workflows_launch_settle import _resolved_as
from test_kas_workflows_parity_routes import kas  # noqa: F401 -- the routes' fixture
from test_kas_workflows_parity_routes import _Chat, _launch
from test_kas_workflows_step_gate import PERM, _sent, _shell

from kiro_crew.acp.types import EVENT_TEXT_CHUNK, METHOD_SESSION_LOAD
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.kas_workflows import chat as kas_chat
from kiro_crew.kas_workflows import router as router_mod
from kiro_crew.kas_workflows import wire
from kiro_crew.kas_workflows.router import KasWorkflowError, KasWorkflowRouter
from kiro_crew.providers.base import LLMEvent
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _fast_runtime_start(_floor_monkeypatch):
    """The same two pins test_acp_runtime applies to a faked session start."""
    import kiro_crew.acp.session_handle as sh
    from kiro_crew.kiro_cli import SPEC_PERMISSIONS_MIN_VERSION

    _floor_monkeypatch.setattr(sh, "_MCP_DRAIN_NO_REPORT_CEILING", 0.05, raising=False)
    _floor_monkeypatch.setattr(
        "kiro_crew.kiro_cli.installed_kiro_cli_version", lambda: SPEC_PERMISSIONS_MIN_VERSION
    )


async def _no_runtime():  # pragma: no cover - never called by these tests
    raise AssertionError("no query runtime is needed")


@pytest.fixture
def switch(monkeypatch):
    """``agent.kas_workflows`` as a session start reads it; ``switch.on`` sets it."""
    value = SimpleNamespace(on=True)
    monkeypatch.setattr(kas_chat, "chat_workflows_enabled", lambda: value.on)
    return value


@pytest.fixture
def router(monkeypatch):
    router = KasWorkflowRouter(_no_runtime, screen=lambda _c: None)
    monkeypatch.setattr(router_mod, "_ROUTER", router)
    return router


class _KiroAgent:
    """The chat's Kiro Agent sessions, in the order the session manager starts them.

    Each start is a real ``session/load`` of a new session id on a faked process
    (``frames`` holds each one's params). ``prompts`` lists ``(session id, prompt)``
    for each prompt a turn sent and ``observed`` the session ids an observe turn read.
    ``during_turn`` runs while a prompt streams, and ``on_end`` with a session's id when
    the session manager shuts that session's process down.
    """

    def __init__(self, monkeypatch) -> None:
        self.monkeypatch = monkeypatch
        self.session_ids: list[str] = []
        self.frames: list[dict] = []
        self.prompts: list[tuple[str, str]] = []
        self.observed: list[str] = []
        self.during_turn = None
        self.on_end = None

    def factory(self, session_key=None, agent=None, channel_id=None, **_kwargs):
        session_id = f"acp-{len(self.session_ids) + 1}"
        self.session_ids.append(session_id)
        rt, sent = _kas_runtime(self.monkeypatch)
        provider = AsyncMock()
        provider.context_usage_pct = MagicMock(return_value=0.0)
        provider.context_usage_unknown = MagicMock(return_value=False)
        provider.context_window_tokens = MagicMock(return_value=0)
        provider.context_used_tokens = MagicMock(return_value=0)
        provider.mcp_session_report = MagicMock(return_value=None)
        provider.last_prompt_stats = None
        provider.exit_code = None
        provider.capabilities = capabilities_for(ACP_BACKEND_KAS)
        provider.kas_auto_approved_capabilities = frozenset()
        provider.kas_registered_agents = None
        provider.kas_projected_agent = ""
        provider._session_key = ""
        provider.memory_mode = "persistent"
        provider.is_alive.return_value = True
        provider.is_process_alive = MagicMock(return_value=True)
        # The provider's synchronous hooks, which an AsyncMock would answer with a coroutine.
        provider.mark_keepalive_routed = MagicMock()
        provider.set_mcp_report_changed_hook = MagicMock()
        provider.set_mcp_consent_hook = MagicMock()
        provider.client = MagicMock(
            pop_pending_oauth_requests=MagicMock(return_value=[]),
            runtime=rt,
            session_id=session_id,
        )

        async def start() -> None:
            await rt.load_session(
                "", session_id, cwd="/work", agent="kirocrew", session_key=session_key
            )
            self.frames.extend(params for method, params in sent if method == METHOD_SESSION_LOAD)

        async def reply(prompt: str):
            self.prompts.append((session_id, str(prompt)))
            if self.during_turn is not None:
                self.during_turn()
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="Done.")
            yield _complete()

        def observe(*_args, **_kwargs):
            self.observed.append(session_id)
            return _async_iter(
                [LLMEvent(kind=EVENT_TEXT_CHUNK, text="The run ended."), _complete()]
            )

        def shutdown() -> None:
            if self.on_end is not None:
                self.on_end(session_id)

        provider.start = AsyncMock(side_effect=start)
        provider.shutdown = AsyncMock(side_effect=shutdown)
        provider.stream = MagicMock(side_effect=lambda prompt, *_a, **_kw: reply(prompt))
        provider.stream_command = MagicMock(side_effect=lambda prompt, *_a, **_kw: reply(prompt))
        provider.stream_observe = MagicMock(side_effect=observe)
        return provider

    def tools(self, n: int) -> list[str]:
        """The tools the *n*-th session start (from 0) sent for the chat's agent."""
        agents = self.frames[n]["_meta"]["kiro"]["customAgents"]
        return [tool for entry in agents for tool in entry.get("tools") or []]


def _state(tmp_path, agent: _KiroAgent):
    """A dashboard over a real session manager whose sessions *agent* starts."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard.state import DashboardState
    from kiro_crew.history import ConversationLog
    from kiro_crew.session import SessionManager

    cfg = KiroCrewConfig()
    cfg.agent.provider = "acp"
    cfg.session.pool_size = 0
    state = DashboardState(
        sessions=SessionManager(cfg, provider_factory=agent.factory),
        crons=MagicMock(list_jobs=MagicMock(return_value=[]), status=MagicMock(return_value={})),
        lessons=MagicMock(load_all=MagicMock(return_value=[])),
        start_time=0.0,
        conversation_log=ConversationLog(base_dir=tmp_path),
    )
    state.kiro_prerequisite_service = _make_ready_kiro_prerequisite()
    state.broadcast_ws = MagicMock()
    state.push_slots_update = MagicMock()
    state.push_refresh = MagicMock()
    state.refresh_slot_source_status = MagicMock()
    state.broadcast_context_usage = MagicMock()
    state._hook_store = MagicMock(fire=AsyncMock(return_value=[]))
    return state


async def _turns(state, slot, *messages: str) -> None:
    """Run each message as the chat's next turn, to its end."""
    try:
        for message in messages:
            await asyncio.wait_for(_drive(state, slot, message), FALLBACK_TIMEOUT_SECS)
    finally:
        await state.sessions.close_all()


async def test_the_message_after_the_switch_went_off_runs_on_a_session_without_the_tools(
    tmp_path, monkeypatch, switch, router
):
    # Given: a chat whose first turn started a Kiro Agent session with the workflow tools
    agent = _KiroAgent(monkeypatch)
    state = _state(tmp_path, agent)
    slot = _slot()
    await asyncio.wait_for(_drive(state, slot, "start"), FALLBACK_TIMEOUT_SECS)
    assert "run_workflow" in agent.tools(0)

    # When: the switch is turned off and the person sends a message
    switch.on = False
    await _turns(state, slot, "next")

    # Then: that message runs on a new session, started without the workflow tools
    assert agent.session_ids == ["acp-1", "acp-2"]
    assert "run_workflow" not in agent.tools(1)
    assert [sid for sid, _prompt in agent.prompts] == ["acp-1", "acp-2"]


async def test_the_turn_running_when_the_switch_went_off_keeps_its_session_to_its_end(
    tmp_path, monkeypatch, switch, router
):
    # Given: a chat on a Kiro Agent session with the workflow tools
    agent = _KiroAgent(monkeypatch)
    state = _state(tmp_path, agent)
    slot = _slot()

    # When: the switch goes off while the chat's first turn runs, and then the person
    # sends two more messages
    def turn_off() -> None:
        switch.on = False
        agent.during_turn = None

    agent.during_turn = turn_off
    await _turns(state, slot, "start", "next", "and then")

    # Then: the running turn ended on its session, the next one moved to a new
    # session without the tools, and the one after that stayed there
    assert [sid for sid, _prompt in agent.prompts] == ["acp-1", "acp-2", "acp-2"]
    assert "run_workflow" in agent.tools(0) and "run_workflow" not in agent.tools(1)


async def test_a_runs_end_turn_is_not_reset_and_the_turn_after_it_is(
    tmp_path, monkeypatch, switch, router
):
    # Given: a chat on Kiro Agent session acp-1 with the workflow tools, a run of it
    # ended, and then the switch off
    agent = _KiroAgent(monkeypatch)
    state = _state(tmp_path, agent)
    slot = _slot()
    await asyncio.wait_for(_drive(state, slot, "start"), FALLBACK_TIMEOUT_SECS)
    switch.on = False
    observe = router.prepare_observe(slot.key, "investigate", "completed", "acp-1")

    # When: the run's end turn runs, then the person sends a message
    await _turns(state, slot, observe, "next")

    # Then: the end turn read the summary on acp-1, and the message ran on a new session
    assert agent.observed == ["acp-1"]
    assert any("The run ended." in (row.get("content") or "") for row in slot.messages)
    assert agent.session_ids == ["acp-1", "acp-2"]
    assert [sid for sid, _prompt in agent.prompts] == ["acp-1", "acp-2"]


@pytest.fixture
def run_router(monkeypatch, switch):
    """A router whose switch is ``switch``; ``audits`` holds its security log rows."""
    audits: list[dict] = []
    router = make_router(audit=lambda **kw: audits.append(kw), workflows_on=lambda: switch.on)
    monkeypatch.setattr(router_mod, "_ROUTER", router)
    return SimpleNamespace(router=router, audits=audits)


def _running_run() -> dict:
    """Run w1 of the chat's session acp-1, its steps sa and sb working."""
    return {**parallel_state(), "parentSessionId": "acp-1"}


def _waiting_run() -> dict:
    """Run w1 of the chat's session acp-1, paused on step sa's question to a person."""
    return {
        "status": "paused",
        "workflowName": "x",
        "parentSessionId": "acp-1",
        "root": {
            "nodeId": "w1",
            "type": "sequence",
            "status": "paused",
            "children": [step_node("a", "paused", "sa")],
        },
        "attention": [{"kind": "question", "nodeId": "a", "sessionId": "sa"}],
    }


def _person_paused_run() -> dict:
    """Run w1 of the chat's session acp-1, paused by a person, nothing asked."""
    return {
        "status": "paused",
        "workflowName": "x",
        "parentSessionId": "acp-1",
        "root": {
            "nodeId": "w1",
            "type": "sequence",
            "status": "paused",
            "children": [step_node("a", "paused", "sa")],
        },
    }


def _limit_paused_run() -> dict:
    """Run w1 of the chat's session acp-1, paused at its repeat's limit (steps s0, s1)."""
    return loop_state(parentSessionId="acp-1")


# Each unfinished run of the chat, with the step session a request comes from.
_UNFINISHED_RUNS = [
    pytest.param(_running_run, "sa", id="running"),
    pytest.param(_waiting_run, "sa", id="waiting"),
    pytest.param(_person_paused_run, "sa", id="paused"),
    pytest.param(_limit_paused_run, "s1", id="at_limit"),
]


def _ended_run() -> dict:
    """Run w1 of the chat's session acp-1, completed."""
    return {
        "status": "completed",
        "workflowName": "x",
        "parentSessionId": "acp-1",
        "root": {
            "nodeId": "w1",
            "type": "parallel",
            "status": "completed",
            "children": [step_node("a", "completed", "sa"), step_node("b", "completed", "sb")],
        },
    }


async def _chat_with_a_run(tmp_path, monkeypatch, router, run: dict):
    """A chat whose first turn ran on acp-1 with the switch on, then *run* of that session.

    The run's driver ends when the session manager shuts acp-1's process down, as
    the chat's real Kiro Agent process would. Returns the agent, state, slot and driver.
    """
    agent = _KiroAgent(monkeypatch)
    state = _state(tmp_path, agent)
    slot = _slot()
    state._slots[slot.key] = slot
    assert state.get_slot(slot.key) is slot
    await asyncio.wait_for(_drive(state, slot, "start"), FALLBACK_TIMEOUT_SECS)
    assert "run_workflow" in agent.tools(0)
    name_chat_session(router, slot.key, "acp-1")
    driver = driven(router, run)

    def end(session_id: str) -> None:
        if session_id == "acp-1":
            driver.alive = False

    agent.on_end = end
    return agent, state, slot, driver


@pytest.mark.parametrize("run, _step", _UNFINISHED_RUNS)
async def test_a_message_while_the_chats_run_is_unfinished_keeps_the_session_and_stop(
    tmp_path, monkeypatch, switch, run_router, run, _step
):
    # Given: a chat on acp-1 with the workflow tools, a run of it that has not ended,
    # and then the switch off
    router = run_router.router
    agent, state, slot, driver = await _chat_with_a_run(tmp_path, monkeypatch, router, run())
    switch.on = False
    try:
        # When: the person sends a message, then presses Stop on the run
        await asyncio.wait_for(_drive(state, slot, "next"), FALLBACK_TIMEOUT_SECS)
        session_ids = list(agent.session_ids)
        stop_error = None
        try:
            await router.control("w1", "cancel")
        except KasWorkflowError as exc:
            stop_error = str(exc)
    finally:
        await state.sessions.close_all()

    # Then: the message ran on acp-1, and Stop reached the run's process
    assert session_ids == ["acp-1"]
    assert [sid for sid, _prompt in agent.prompts] == ["acp-1", "acp-1"]
    assert stop_error is None
    assert [m for m, _p in driver.calls if m == wire.METHOD_CANCEL] == [wire.METHOD_CANCEL]


@pytest.mark.parametrize("run, _step", _UNFINISHED_RUNS)
async def test_the_first_message_after_the_chats_run_ended_resets_the_session(
    tmp_path, monkeypatch, switch, run_router, run, _step
):
    # Given: a chat on acp-1 with the workflow tools, its run not ended, the switch off,
    # and a message the run kept on acp-1
    router = run_router.router
    agent, state, slot, _driver = await _chat_with_a_run(tmp_path, monkeypatch, router, run())
    switch.on = False
    try:
        await asyncio.wait_for(_drive(state, slot, "next"), FALLBACK_TIMEOUT_SECS)
        router.mirror.apply_load({"workflowId": "w1", "state": _ended_run(), "nodePlan": []})
        assert [row["status"] for row in router.rows()] == ["completed"]

        # When: the person sends a message after the run ended
        await asyncio.wait_for(_drive(state, slot, "after"), FALLBACK_TIMEOUT_SECS)
    finally:
        await state.sessions.close_all()

    # Then: only that message moved to a new session, started without the workflow tools
    assert [sid for sid, _prompt in agent.prompts] == ["acp-1", "acp-1", "acp-2"]
    assert agent.session_ids == ["acp-1", "acp-2"]
    assert "run_workflow" not in agent.tools(1)


@pytest.mark.parametrize("run, step", _UNFINISHED_RUNS)
async def test_a_step_request_while_the_reset_waits_on_the_run_is_refused(
    tmp_path, monkeypatch, switch, run_router, run, step
):
    # Given: a chat whose unfinished run kept its session acp-1 through a message sent
    # with the switch off
    router = run_router.router
    agent, state, slot, driver = await _chat_with_a_run(tmp_path, monkeypatch, router, run())
    switch.on = False
    try:
        await asyncio.wait_for(_drive(state, slot, "next"), FALLBACK_TIMEOUT_SECS)
        session_ids = list(agent.session_ids)

        # When: a step of the run asks to run a command
        router._step_runtime[step] = router._run_runtime["w1"]
        router.sink_for(driver).on_step_request(1, step, PERM, {**_shell("ls"), "sessionId": step})
        await async_wait_until(lambda: driver.responses and not router._tasks)
    finally:
        await state.sessions.close_all()

    # Then: the session was kept, and the request was refused unasked with one log row
    assert session_ids == ["acp-1"]
    assert _sent(driver) == ["no"]
    assert router.approvals() == []
    assert [(a["outcome"], a["metadata"]["reason"]) for a in run_router.audits] == [
        ("auto_rejected", "Kiro Workflows is turned off")
    ]


@pytest.mark.usefixtures("kas")
async def test_a_launch_on_a_chat_whose_session_outlived_the_switch_runs_on_a_fresh_one(
    tmp_path, monkeypatch, switch
):
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.session import SessionManager

    # Given: an idle chat whose live Kiro Agent session was loaded with the workflow
    # tools, and the switch read as off by the step both the turn and the route take
    runtimes: list[FakeRuntime] = []

    def factory(session_key=None, agent=None, channel_id=None, **_kwargs):
        rt = FakeRuntime()
        rt.answers[wire.METHOD_NEW] = {
            "workflowId": f"w{len(runtimes) + 1}",
            "initialState": {"status": "running", "workflowName": "count-notes"},
        }
        runtimes.append(rt)
        provider = AsyncMock()
        provider.client = ChatProvider(rt, f"acp-{len(runtimes)}").client
        provider.capabilities = capabilities_for(ACP_BACKEND_KAS)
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
    sessions = SessionManager(cfg, provider_factory=factory)
    _resolved_as(monkeypatch, "kirocrew")
    consumed: list[str] = []

    async def consume(state, slot, **_kwargs):
        key = slot._pending_reset_history_key
        if not key:
            return False
        consumed.append(key)
        slot._pending_reset_history_key = None
        return await state.sessions.reset(key, skip_if_busy=True)

    monkeypatch.setattr(chat_runner, "_consume_pending_reset", consume)
    chat = _Chat(str(tmp_path))
    try:
        await asyncio.wait_for(
            sessions.get_or_create("dashboard:chat-1", agent="kirocrew"), FALLBACK_TIMEOUT_SECS
        )
        sessions.release("dashboard:chat-1")
        kas_chat.note_workflow_chat("dashboard:chat-1", "acp-1")
        switch.on = False

        # When: a run is launched in the chat
        status, body = await _launch(chat, sessions)
    finally:
        await sessions.close_all()

    # Then: the reset the chat's next turn would make landed first, and the run started
    # on the session started after it
    assert status == 200, body
    assert consumed == ["dashboard:chat-1"]
    assert [m for m, _p in runtimes[0].calls if m == wire.METHOD_NEW] == []
    assert [m for m, _p in runtimes[1].calls] == [wire.METHOD_NEW, wire.METHOD_INVOKE]
