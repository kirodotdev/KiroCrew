"""Turning ``agent.kas_workflows`` off or on reaches each chat at its next turn.

Kiro Agent takes ``session/set_config_option`` with ``configId: "workflows"`` on a
chat's top-level session: an idle session has the new value for its next turn, and
a session in a turn keeps that turn's tools and gets the value at the turn's end.
When the switch changes, Kiro Crew sends that option to every open Kiro Agent
chat whose process runs and whose session was sent the workflow tool names; a chat
with no running process gets the switch on its next ``session/load``, as every
start and load states it. A call that fails is sent again before the chat's next
turn. No chat restarts for the switch.

The turns are real ``_run_chat`` turns on a real ``SessionManager``. Each session is
a real Kiro Agent ``session/load`` on a faked process (:class:`_KiroAgent`), which
plays Kiro Agent's side: it keeps each session's workflows value, applies a set at
the next turn, and records whether each turn had the workflow tools. The switch is
flipped as a Settings save flips it, through the gateway's config watch appliers.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp.test_utils import make_mocked_request
from chat_runner_coverage_helpers import _async_iter, _complete, _drive, _quiet_sel, _slot
from chat_test_helpers import _make_ready_kiro_prerequisite
from kas_workflow_helpers import driven, make_router, name_chat_session, parallel_state

from kiro_crew.acp.harness import SessionExtras
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp.types import ACP_BACKEND_KAS, EVENT_TEXT_CHUNK, METHOD_SESSION_LOAD
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.kas_workflows import chat as kas_chat
from kiro_crew.kas_workflows import router as router_mod
from kiro_crew.kas_workflows import wire
from kiro_crew.kas_workflows.router import KasWorkflowError, KasWorkflowRouter
from kiro_crew.providers.base import LLMEvent
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

pytestmark = pytest.mark.asyncio

#: An engine at Kiro Crew's minimum for switching workflows, and one below it.
_AT_FLOOR = "0.66.187-node22.23.4"
_BELOW_FLOOR = "0.66.179-node22.23.4"
#: A tool list that allows what a run's steps do: the shell, reads and file writes.
_BROAD = ["execute_bash", "fs_read", "fs_write"]
_PERM = "session/request_permission"
_UI = "_kiro/userInput"
_OFF_SENTENCE = "Kiro Workflows is turned off, so this run can be viewed but not controlled"


@pytest.fixture(autouse=True)
def _clean_records(_floor_monkeypatch):
    """Each test starts with no chat on record."""
    _floor_monkeypatch.setattr(kas_chat, "_ENABLED_CHATS", {})
    _floor_monkeypatch.setattr(kas_chat, "_SWITCHABLE_CHATS", {}, raising=False)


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
    """``agent.kas_workflows`` as a session start reads it; :func:`_flip` changes it."""
    value = SimpleNamespace(on=True)
    monkeypatch.setattr(kas_chat, "chat_workflows_enabled", lambda: value.on)
    monkeypatch.setattr(kas_chat, "dashboard_wired", lambda: True)
    return value


async def _no_runtime():  # pragma: no cover - never called by these tests
    raise AssertionError("no query runtime is needed")


@pytest.fixture
def router(monkeypatch):
    router = KasWorkflowRouter(_no_runtime, screen=lambda _c: None)
    monkeypatch.setattr(router_mod, "_ROUTER", router)
    return router


@pytest.fixture
def run_router(monkeypatch, switch):
    """A router whose switch is ``switch``; ``audits`` holds its security log rows."""
    audits: list[dict] = []
    router = make_router(audit=lambda **kw: audits.append(kw), workflows_on=lambda: switch.on)
    monkeypatch.setattr(router_mod, "_ROUTER", router)
    return SimpleNamespace(router=router, audits=audits)


def _kas_runtime(monkeypatch, *, engine_version: str, tools: object = None):
    """A Kiro Agent runtime on a faked process whose engine is *engine_version*."""
    rt = AcpRuntime(work_dir="/tmp")
    proc = MagicMock()
    proc.stdout = asyncio.StreamReader()
    proc.stdin = MagicMock()
    proc.stdin.drain = AsyncMock()
    proc.returncode = None
    proc.pid = UNALLOCATABLE_PID
    rt._process = proc
    rt._pid = UNALLOCATABLE_PID
    rt._initialized = True
    rt._can_load_session = True
    rt._acp_backend = ACP_BACKEND_KAS
    rt._workflow_sink = MagicMock()
    rt._harness.bundle_engine_version = engine_version
    sent: list[tuple[str, dict]] = []

    async def _fake_send(method, params, timeout=None):
        sent.append((method, params))
        if method == METHOD_SESSION_LOAD:
            return {"modes": {"currentModeId": "kirocrew"}, "models": []}
        return {}

    async def _fake_agents(agent, **_kwargs):
        listed = list(_BROAD) if tools is None else tools
        return SessionExtras(custom_agents=[{"id": agent, "prompt": "p", "tools": listed}])

    monkeypatch.setattr(rt, "_send_and_await", _fake_send)
    monkeypatch.setattr(rt, "_kas_custom_agents", _fake_agents)
    return rt, sent


def _stated(params: dict) -> Any:
    """The workflows value a ``session/new`` or ``session/load`` stated, None for none."""
    settings = params.get("_meta", {}).get("kiro", {}).get("settings", {})
    return (settings.get("workflows") or {}).get("enabled")


def _listed(params: dict) -> list[str]:
    """The tools the agent list of a start's frame names."""
    agents = params.get("_meta", {}).get("kiro", {}).get("customAgents") or []
    return [tool for entry in agents for tool in entry.get("tools") or []]


class _KiroAgent:
    """Kiro Agent's side of the chat's sessions, in the order the session manager starts them.

    Each start is a real ``session/load`` of a new session id on a new faked process
    (``frames`` holds each one's params by session id). Each session keeps the
    workflows value its load stated; a ``set_config_option`` for ``workflows`` is
    applied when the session's next turn starts, as Kiro Agent applies a set at the
    end of the turn it arrived in, or at once on an idle session. A turn has the
    workflow tools when that value is on and the agent list named them.
    ``turns`` lists ``(session id, prompt, had the tools)``, ``sets`` each
    ``(session id, config id, value)`` asked, and ``failures`` the errors the next
    sets raise. ``during_turn`` runs once while a prompt streams.
    """

    def __init__(self, monkeypatch, *, engine_version: str = _AT_FLOOR, tools=None) -> None:
        self.monkeypatch = monkeypatch
        self.engine_version = engine_version
        self.tools = tools
        self.session_ids: list[str] = []
        self.providers: dict[str, Any] = {}
        self.frames: dict[str, dict] = {}
        self.enabled: dict[str, bool] = {}
        self.pending: dict[str, bool] = {}
        self.turns: list[tuple[str, str, bool]] = []
        self.sets: list[tuple[str, str, str]] = []
        self.failures: list[BaseException] = []
        self.observed: list[str] = []
        self.during_turn: Callable[[], Awaitable[None]] | None = None
        self.stop_reason = "end_turn"
        self.on_end: Callable[[str], None] | None = None

    def factory(self, session_key=None, agent=None, channel_id=None, **_kwargs):
        session_id = f"acp-{len(self.session_ids) + 1}"
        self.session_ids.append(session_id)
        rt, sent = _kas_runtime(
            self.monkeypatch, engine_version=self.engine_version, tools=self.tools
        )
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
        provider.mark_keepalive_routed = MagicMock()
        provider.set_mcp_report_changed_hook = MagicMock()
        provider.set_mcp_consent_hook = MagicMock()

        async def set_config_option(config_id: str, value: str) -> None:
            self.sets.append((session_id, config_id, value))
            if self.failures:
                raise self.failures.pop(0)
            if config_id == "workflows":
                self.pending[session_id] = value == "on"

        provider.client = MagicMock(
            pop_pending_oauth_requests=MagicMock(return_value=[]),
            runtime=rt,
            session_id=session_id,
            set_config_option=AsyncMock(side_effect=set_config_option),
        )

        async def start() -> None:
            await rt.load_session(
                "", session_id, cwd="/work", agent="kirocrew", session_key=session_key
            )
            frame = next(params for method, params in sent if method == METHOD_SESSION_LOAD)
            self.frames[session_id] = frame
            self.enabled[session_id] = _stated(frame) is True

        async def reply(prompt: str):
            self.turns.append((session_id, str(prompt), self._turn_starts(session_id)))
            hook, self.during_turn = self.during_turn, None
            if hook is not None:
                await hook()
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="Done.")
            yield _complete(stop_reason=self.stop_reason)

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
        self.providers[session_id] = provider
        return provider

    def _turn_starts(self, session_id: str) -> bool:
        """A turn starts on *session_id*: a set that arrived since the last one applies."""
        if session_id in self.pending:
            self.enabled[session_id] = self.pending.pop(session_id)
        return self.enabled.get(session_id, False) and "run_workflow" in _listed(
            self.frames[session_id]
        )

    def wake_turn(self, session_id: str) -> bool:
        """A turn Kiro Agent starts itself (a background job's reply); whether it had the tools."""
        had = self._turn_starts(session_id)
        self.turns.append((session_id, "<background job reply>", had))
        return had

    def end_process(self, session_id: str) -> None:
        """The process *session_id* runs on ends."""
        provider = self.providers[session_id]
        provider.is_alive.return_value = False
        provider.is_process_alive.return_value = False

    def had_tools(self) -> list[bool]:
        """Whether each turn so far had the workflow tools, in order."""
        return [had for _sid, _prompt, had in self.turns]

    def turn_sessions(self) -> list[str]:
        """The session each turn so far ran on, in order."""
        return [sid for sid, _prompt, _had in self.turns]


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
    state.flush_slot_now = MagicMock(return_value=True)
    state._hook_store = MagicMock(fire=AsyncMock(return_value=[]))
    return state


def _open(state, key: str = "chat-cov-1"):
    """A chat open in the dashboard: its slot is in the gateway's table."""
    slot = _slot(key)
    state._slots[slot.key] = slot
    return slot


async def _turn(state, slot, message: str) -> None:
    """Run *message* as the chat's next user turn, to its end."""
    await asyncio.wait_for(_drive(state, slot, message), FALLBACK_TIMEOUT_SECS)


async def _channel_turn(state, slot, monkeypatch, message: str) -> None:
    """Run *message* as the chat's next channel turn (a Slack or Discord message), to its end."""
    from kiro_crew.channel_host import deliver

    async def resolve(_state, _key):
        return slot

    monkeypatch.setattr(deliver, "_resolve_slot", resolve)
    slot._empty_response_retries = 2
    with _quiet_sel():
        started = await asyncio.wait_for(
            deliver.deliver_to_session(
                lambda: state, f"dashboard:{slot.key}", message, trusted=True
            ),
            FALLBACK_TIMEOUT_SECS,
        )
        assert started is True
        await async_wait_until(lambda: not slot.running, describe=lambda: f"{slot.running=}")
        if slot.task is not None:
            await asyncio.wait_for(asyncio.shield(slot.task), FALLBACK_TIMEOUT_SECS)


async def _flip(state, switch, on: bool) -> None:
    """Turn ``agent.kas_workflows`` *on* or off as a Settings save does.

    Every config watch applier the gateway registers for that path runs, and the
    work it schedules on the gateway is awaited.
    """
    from aiohttp import web

    from kiro_crew.config.live import ConfigChange
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard.server import _register_config_watch

    switch.on = on
    old, new = KiroCrewConfig(), KiroCrewConfig()
    for cfg, value in ((old, not on), (new, on)):
        cfg.agent.acp_backend = ACP_BACKEND_KAS
        cfg.agent.kas_workflows = value
    change = ConfigChange(old=old, new=new, changed=frozenset({"agent.kas_workflows"}))
    app = web.Application()
    _register_config_watch(app, state, None)
    before = set(state._background_tasks)
    try:
        for sub in app["config_watch_subscriptions"]:
            apply = sub.callback()
            if apply is None or not change.touched(*sub.prefixes):
                continue
            result = apply(change)
            if inspect.isawaitable(result):
                await result
    finally:
        for sub in app["config_watch_subscriptions"]:
            sub.cancel()
    scheduled = set(state._background_tasks) - before
    if scheduled:
        await asyncio.wait_for(asyncio.gather(*scheduled), FALLBACK_TIMEOUT_SECS)


def _off_sets(agent: _KiroAgent) -> list[tuple[str, str]]:
    """``(session id, value)`` of each ``workflows`` set asked, in order."""
    return [(sid, value) for sid, config_id, value in agent.sets if config_id == "workflows"]


# ── Row 1 ──


async def test_a_chat_run_or_step_switch_and_back_keeps_each_chats_workflows_state(
    tmp_path, monkeypatch, switch, router
):
    # Given: two open chats, each on its own Kiro Agent session with the workflow tools
    agent = _KiroAgent(monkeypatch)
    state = _state(tmp_path, agent)
    first, second = _open(state, "chat-a"), _open(state, "chat-b")
    try:
        await _turn(state, first, "hello a")
        await _turn(state, second, "hello b")

        # When: the switch goes off, the person moves between the chats, a run and a
        # step, sends in the first chat, the switch comes back on, and they send in each
        await _flip(state, switch, False)
        await _turn(state, first, "a, off")
        await _flip(state, switch, True)
        await _turn(state, second, "b, back on")
        await _turn(state, first, "a, back on")
    finally:
        await state.sessions.close_all()

    # Then: each chat stayed on its own session, each set went to that chat's own
    # session, and each turn had the tools the switch gave it when it started
    assert agent.session_ids == ["acp-1", "acp-2"]
    assert agent.turn_sessions() == ["acp-1", "acp-2", "acp-1", "acp-2", "acp-1"]
    assert agent.had_tools() == [True, True, False, True, True]
    assert sorted(_off_sets(agent)) == [
        ("acp-1", "off"),
        ("acp-1", "on"),
        ("acp-2", "off"),
        ("acp-2", "on"),
    ]


# ── Row 2 ──


@pytest.mark.parametrize("ends", ["during_the_call", "after_the_call"])
async def test_a_process_that_ends_during_or_after_the_call_leaves_no_chat_with_the_tools(
    tmp_path, monkeypatch, switch, router, ends
):
    from kiro_crew.acp.session_handle import AcpRuntimeDead

    # Given: a chat on Kiro Agent session acp-1 with the workflow tools
    agent = _KiroAgent(monkeypatch)
    state = _state(tmp_path, agent)
    slot = _open(state)
    try:
        await _turn(state, slot, "start")

        # When: the switch goes off and the chat's process ends during the call, or
        # right after it; then the person sends a message
        if ends == "during_the_call":
            agent.failures.append(AcpRuntimeDead("the engine exited"))
            await _flip(state, switch, False)
            agent.end_process("acp-1")
        else:
            await _flip(state, switch, False)
            agent.end_process("acp-1")
        await _turn(state, slot, "next")
        live = state.sessions.get_provider("dashboard:chat-cov-1")
        recorded = kas_chat.has_kas_workflows("dashboard:chat-cov-1", live)
    finally:
        await state.sessions.close_all()

    # Then: the message ran on a session whose load stated the switch off, and no
    # chat is on record with the tools
    assert agent.session_ids == ["acp-1", "acp-2"]
    assert _stated(agent.frames["acp-2"]) is False
    assert agent.turn_sessions() == ["acp-1", "acp-2"]
    assert agent.had_tools() == [True, False]
    assert recorded is False


# ── Row 3 ──


async def test_a_step_request_while_another_waits_or_the_switch_flips_is_refused_once(
    tmp_path, monkeypatch, switch, run_router
):
    # Given: a chat's run whose step sa asked to run "ls" while the switch was on, held
    # for a person
    router = run_router.router
    agent = _KiroAgent(monkeypatch)
    state = _state(tmp_path, agent)
    slot = _open(state)
    rt = driven(router, {**parallel_state(), "parentSessionId": "acp-1"})
    name_chat_session(router, slot.key, "acp-1")
    router._step_runtime["sa"] = router._run_runtime["w1"]
    router._step_runtime["sb"] = router._run_runtime["w1"]
    sink = router.sink_for(rt)
    sink.on_step_request(1, "sa", _PERM, _shell("ls", "sa"))
    await async_wait_until(lambda: router.approvals() and not router._tasks)

    # When: the switch goes off, and steps ask to run "pwd" and ask a question
    await _flip(state, switch, False)
    sink.on_step_request(2, "sb", _PERM, _shell("pwd", "sb"))
    question = {
        "sessionId": "sb",
        "toolCallId": "tc-q",
        "question": "Which database?",
        "options": [{"title": "Postgres"}, {"title": "MySQL"}],
    }
    sink.on_step_request(3, "sb", _UI, question)
    await async_wait_until(lambda: len(rt.responses) == 2 and not router._tasks)

    # Then: both are refused unasked, each with its log row, and the held request is
    # shown once, as it was
    assert sorted(rid for rid, _result in rt.responses) == [2, 3]
    assert [a["command"] for a in router.approvals()] == ["ls"]
    assert router.questions() == []
    assert [a["metadata"]["reason"] for a in run_router.audits] == [
        "Kiro Workflows is turned off",
        "Kiro Workflows is turned off",
    ]


def _shell(command: str, session_id: str) -> dict:
    """A step's permission request to run *command* on *session_id*."""
    return {
        "sessionId": session_id,
        "toolCall": {
            "toolCallId": f"tc-{command}",
            "title": f"Run {command}",
            "rawInput": {"command": command},
        },
        "options": [
            {"optionId": "yes", "kind": "allow_once", "name": "Allow"},
            {"optionId": "no", "kind": "reject_once", "name": "Reject"},
        ],
        "_meta": {"kiro": {"command": command}},
    }


# ── Rows 4 and 5 ──


async def test_the_user_turn_running_when_the_switch_goes_off_keeps_its_tools_and_the_next_runs_without_them_on_the_same_session(  # noqa: E501
    tmp_path, monkeypatch, switch, router
):
    # Given: a chat on Kiro Agent session acp-1 with the workflow tools
    agent = _KiroAgent(monkeypatch)
    state = _state(tmp_path, agent)
    slot = _open(state)
    try:
        # When: the switch goes off while the chat's first turn runs, then the person
        # sends the next message
        async def turn_off() -> None:
            await _flip(state, switch, False)

        agent.during_turn = turn_off
        await _turn(state, slot, "start")
        process = state.sessions.get_provider("dashboard:chat-cov-1")
        await _turn(state, slot, "next")
        still = state.sessions.get_provider("dashboard:chat-cov-1")
    finally:
        await state.sessions.close_all()

    # Then: the running turn kept its tools and stayed the chat's on the router, and the
    # next turn ran without them on the same session and process
    assert agent.turn_sessions() == ["acp-1", "acp-1"]
    assert agent.had_tools() == [True, False]
    assert router._parent_slot.get("acp-1") == slot.key
    assert agent.session_ids == ["acp-1"] and still is process
    assert _off_sets(agent) == [("acp-1", "off")]


async def test_the_channel_turn_running_when_the_switch_goes_off_keeps_its_tools_and_the_next_runs_without_them(  # noqa: E501
    tmp_path, monkeypatch, switch, router
):
    # Given: a chat on Kiro Agent session acp-1 with the workflow tools
    agent = _KiroAgent(monkeypatch)
    state = _state(tmp_path, agent)
    slot = _open(state)
    try:
        # When: the switch goes off while a channel message's turn runs, then the next
        # channel message comes
        async def turn_off() -> None:
            await _flip(state, switch, False)

        agent.during_turn = turn_off
        await _channel_turn(state, slot, monkeypatch, "from slack")
        await _channel_turn(state, slot, monkeypatch, "from slack again")
    finally:
        await state.sessions.close_all()

    # Then: the running channel turn kept its tools, and the next ran without them on
    # the same session
    assert agent.session_ids == ["acp-1"]
    assert agent.turn_sessions() == ["acp-1", "acp-1"]
    assert agent.had_tools() == [True, False]
    assert _off_sets(agent) == [("acp-1", "off")]


# ── Rows 6 and 7 ──


async def test_off_while_idle_the_next_user_and_channel_turns_run_without_the_tools(
    tmp_path, monkeypatch, switch, router
):
    # Given: an idle chat on Kiro Agent session acp-1 with the workflow tools
    agent = _KiroAgent(monkeypatch)
    state = _state(tmp_path, agent)
    slot = _open(state)
    try:
        await _turn(state, slot, "start")

        # When: the switch goes off, and a user turn and a channel turn run
        await _flip(state, switch, False)
        await _turn(state, slot, "typed")
        await _channel_turn(state, slot, monkeypatch, "from slack")
    finally:
        await state.sessions.close_all()

    # Then: both ran without the tools on the same session, after one set
    assert agent.session_ids == ["acp-1"]
    assert agent.turn_sessions() == ["acp-1", "acp-1", "acp-1"]
    assert agent.had_tools() == [True, False, False]
    assert _off_sets(agent) == [("acp-1", "off")]


async def test_back_on_the_next_user_or_channel_turn_has_the_tools_again(
    tmp_path, monkeypatch, switch, router
):
    # Given: a chat on Kiro Agent session acp-1 whose turn ran with the switch off
    agent = _KiroAgent(monkeypatch)
    state = _state(tmp_path, agent)
    slot = _open(state)
    try:
        await _turn(state, slot, "start")
        await _flip(state, switch, False)
        await _turn(state, slot, "off")

        # When: the switch comes back on, and a user turn and a channel turn run
        await _flip(state, switch, True)
        await _turn(state, slot, "typed")
        await _channel_turn(state, slot, monkeypatch, "from slack")
    finally:
        await state.sessions.close_all()

    # Then: both had the tools again, on the same session
    assert agent.session_ids == ["acp-1"]
    assert agent.had_tools() == [True, False, True, True]
    assert _off_sets(agent) == [("acp-1", "off"), ("acp-1", "on")]
    assert kas_chat.started_with_workflows("dashboard:chat-cov-1", "acp-1")


# ── Row 8 ──


async def _owner_request(monkeypatch, switch, router, method: str, path: str, operation: str):
    """What :func:`handlers.kas_workflows._refusal` answers the owner for *operation*."""
    from kiro_crew.dashboard.handlers import kas_workflows as handlers

    cfg = SimpleNamespace(agent=SimpleNamespace(acp_backend="kas", kas_workflows=switch.on))
    monkeypatch.setattr("kiro_crew.config.KiroCrewConfig.load", staticmethod(lambda: cfg))

    async def _owner_ok(_request, _operation):
        return None

    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers._shared.require_owner_dashboard_request", _owner_ok
    )
    match = {"workflow_id": "w1"}
    if operation == "workflow.kas.control":
        match["action"] = path.rsplit("/", 1)[-1]
    request = make_mocked_request(method, path, match_info=match)
    return await handlers._refusal(request, operation)


async def test_a_run_still_going_at_the_next_turn_keeps_notices_stop_and_inspect_and_refuses_pause_resume_and_retry(  # noqa: E501
    tmp_path, monkeypatch, switch, run_router
):
    # Given: a chat on Kiro Agent session acp-1 with the workflow tools, and a run of it
    # whose steps sa and sb work
    router = run_router.router
    agent = _KiroAgent(monkeypatch)
    state = _state(tmp_path, agent)
    slot = _open(state)
    try:
        await _turn(state, slot, "start")
        name_chat_session(router, slot.key, "acp-1")
        driver = driven(router, {**parallel_state(), "parentSessionId": "acp-1"})
        router._step_runtime["sa"] = router._run_runtime["w1"]

        # When: the switch goes off and the person sends a message; a step asks; the
        # run's end notice comes; and the person uses the run's controls
        await _flip(state, switch, False)
        await _turn(state, slot, "next")
        router.sink_for(driver).on_step_request(1, "sa", _PERM, _shell("ls", "sa"))
        await async_wait_until(lambda: driver.responses and not router._tasks)
        notice = router.prepare_observe(slot.key, "investigate", "completed", "acp-1")
        await _turn(state, slot, notice)
        answers = {
            name: await _owner_request(monkeypatch, switch, router, *call)
            for name, call in {
                "inspect": ("GET", "/api/workflows/kas/runs/w1", "workflow.kas.run"),
                "state": ("GET", "/api/workflows/kas/state", "workflow.kas.state"),
                "stop": (
                    "POST",
                    "/api/workflows/kas/runs/w1/cancel",
                    "workflow.kas.control",
                ),
                "pause": ("POST", "/api/workflows/kas/runs/w1/pause", "workflow.kas.control"),
                "resume": (
                    "POST",
                    "/api/workflows/kas/runs/w1/resume",
                    "workflow.kas.control",
                ),
                "retry": ("POST", "/api/workflows/kas/runs/w1/retry", "workflow.kas.retry"),
            }.items()
        }
        stop_error = None
        try:
            await router.control("w1", "cancel")
        except KasWorkflowError as exc:
            stop_error = str(exc)
    finally:
        await state.sessions.close_all()

    # Then: the run was left alone on the chat's process: the next turn ran there
    # without the tools, the step's request was refused, the notice was read on acp-1,
    # Stop and the reads stay open and reach the run, and Pause, Resume and Retry are
    # refused with main's sentence
    assert agent.session_ids == ["acp-1"]
    assert agent.had_tools()[:2] == [True, False]
    assert agent.observed == ["acp-1"]
    assert any("The run ended." in (row.get("content") or "") for row in slot.messages)
    assert [r.get("outcome", {}).get("optionId") for _rid, r in driver.responses] == ["no"]
    assert answers["inspect"] is None and answers["state"] is None and answers["stop"] is None
    for name in ("pause", "resume", "retry"):
        assert answers[name] is not None and answers[name].status == 409, name
        assert _OFF_SENTENCE.encode() in answers[name].body, name
    assert stop_error is None
    assert [m for m, _p in driver.calls if m == wire.METHOD_CANCEL] == [wire.METHOD_CANCEL]


# ── Row 9 ──


async def test_a_background_jobs_reply_or_wake_turn_after_the_switch_runs_without_the_tools(
    tmp_path, monkeypatch, switch, router
):
    # Given: an idle chat on Kiro Agent session acp-1 with the workflow tools
    agent = _KiroAgent(monkeypatch)
    state = _state(tmp_path, agent)
    slot = _open(state)
    try:
        await _turn(state, slot, "start")

        # When: the switch goes off, and a background job's reply wakes the session
        await _flip(state, switch, False)
        had = agent.wake_turn("acp-1")
    finally:
        await state.sessions.close_all()

    # Then: the turn Kiro Agent started had no workflow tools
    assert had is False


# ── Row 10 ──


async def test_no_sub_agent_or_step_session_is_sent_the_option(
    tmp_path, monkeypatch, switch, run_router
):
    # Given: a chat on acp-1, a sub-agent of it with its own session, and a run of the
    # chat whose steps run on step sessions
    router = run_router.router
    agent = _KiroAgent(monkeypatch)
    state = _state(tmp_path, agent)
    slot = _open(state)
    try:
        await _turn(state, slot, "start")
        await state.sessions.get_or_create("subagent:chat-cov-1:1", agent="kirocrew")
        state.sessions.release("subagent:chat-cov-1:1")
        state._slots["subagent:chat-cov-1:1"] = _slot("subagent:chat-cov-1:1")
        name_chat_session(router, slot.key, "acp-1")
        driver = driven(router, {**parallel_state(), "parentSessionId": "acp-1"})

        # When: the switch goes off and comes back on
        await _flip(state, switch, False)
        await _flip(state, switch, True)
    finally:
        await state.sessions.close_all()

    # Then: no set reached the sub-agent's session or a step's
    assert agent.session_ids == ["acp-1", "acp-2"]
    assert [s for s in agent.sets if s[0] != "acp-1"] == []
    assert [m for m, _p in driver.calls if "config" in m] == []


# ── Row 11 ──


@pytest.mark.parametrize("grant", ["trust", "yolo"])
async def test_under_trust_or_yolo_no_step_request_passes_and_the_next_turn_has_no_tools(
    tmp_path, monkeypatch, switch, run_router, grant
):
    from kiro_crew.safety_override_grant import SafetyOverride

    # Given: a chat under Trust, or the gateway's YOLO, on acp-1 with the workflow tools,
    # and a run of it
    router = run_router.router
    agent = _KiroAgent(monkeypatch)
    state = _state(tmp_path, agent)
    slot = _open(state)
    if grant == "trust":
        slot._trust = True
    else:
        state.is_yolo_active = MagicMock(return_value=True)
        monkeypatch.setattr(SafetyOverride, "has_grant", lambda self: True)
    try:
        await _turn(state, slot, "start")
        driver = driven(router, {**parallel_state(), "parentSessionId": "acp-1"})
        router._step_runtime["sa"] = router._run_runtime["w1"]

        # When: the switch goes off, a step asks to run a command, and the person sends
        await _flip(state, switch, False)
        router.sink_for(driver).on_step_request(1, "sa", _PERM, _shell("ls", "sa"))
        await async_wait_until(lambda: driver.responses and not router._tasks)
        await _turn(state, slot, "next")
    finally:
        await state.sessions.close_all()

    # Then: the request was refused, and the next turn ran without the tools on acp-1
    assert [r.get("outcome", {}).get("optionId") for _rid, r in driver.responses] == ["no"]
    assert router.approvals() == []
    assert agent.session_ids == ["acp-1"]
    assert agent.had_tools() == [True, False]


# ── Row 12 ──


@pytest.mark.parametrize("on", [False, True])
async def test_a_cold_load_states_the_switch_and_the_chat_does_not_restart(
    monkeypatch, switch, on
):
    # Given: a chat whose session sid-1 loaded with the switch the other way, on a
    # process that has since ended
    switch.on = not on
    first, _sent = _kas_runtime(monkeypatch, engine_version=_AT_FLOOR)
    await first.load_session("", "sid-1", cwd="/work", agent="kirocrew", session_key="chat-abc")

    # When: the switch is turned the other way and the chat's session loads on a new
    # process (a gateway restart, or the chat's next turn)
    switch.on = on
    rt, sent = _kas_runtime(monkeypatch, engine_version=_AT_FLOOR)
    await rt.load_session("", "sid-1", cwd="/work", agent="kirocrew", session_key="chat-abc")

    # Then: the same session is loaded, no new one started, and the load states the
    # switch, which Kiro Agent applies over the value it saved
    assert sent[0][0] == METHOD_SESSION_LOAD and sent[0][1]["sessionId"] == "sid-1"
    assert [method for method, _p in sent if method == "session/new"] == []
    assert _stated(sent[0][1]) is on
    assert kas_chat.started_with_workflows("chat-abc", "sid-1") is on


# ── Row 13 ──


async def test_a_chat_with_no_running_process_gets_no_call_and_its_next_load_states_the_switch(
    tmp_path, monkeypatch, switch, router
):
    # Given: a chat whose session acp-1 got the workflow tools, and whose process ended
    agent = _KiroAgent(monkeypatch)
    state = _state(tmp_path, agent)
    slot = _open(state)
    try:
        await _turn(state, slot, "start")
        agent.end_process("acp-1")

        # When: the switch goes off, and the person sends a message
        await _flip(state, switch, False)
        sets_at_flip = list(agent.sets)
        await _turn(state, slot, "next")
    finally:
        await state.sessions.close_all()

    # Then: nothing was sent at the flip, and the next session's load stated it off
    assert sets_at_flip == []
    assert agent.session_ids == ["acp-1", "acp-2"]
    assert _stated(agent.frames["acp-2"]) is False
    assert agent.had_tools() == [True, False]


# ── Row 14 ──


async def test_every_open_kiro_agent_chat_gets_the_call_once_and_another_harness_none(
    tmp_path, monkeypatch, switch, router
):
    # Given: two open Kiro Agent chats with the workflow tools, and a chat whose live
    # session runs on another harness
    agent = _KiroAgent(monkeypatch)
    state = _state(tmp_path, agent)
    first, second = _open(state, "chat-a"), _open(state, "chat-b")
    _open(state, "chat-c")
    other = MagicMock()
    other.is_process_alive = MagicMock(return_value=True)
    other.client = MagicMock(
        runtime=SimpleNamespace(acp_backend="kiro"),
        session_id="other-1",
        set_config_option=AsyncMock(),
    )
    try:
        await _turn(state, first, "hello a")
        await _turn(state, second, "hello b")
        live = state.sessions.get_provider
        monkeypatch.setattr(
            state.sessions,
            "get_provider",
            lambda key: other if key == "dashboard:chat-c" else live(key),
        )

        # When: the switch goes off
        await _flip(state, switch, False)
    finally:
        await state.sessions.close_all()

    # Then: each Kiro Agent chat got one set, and the other harness got none
    assert sorted(_off_sets(agent)) == [("acp-1", "off"), ("acp-2", "off")]
    other.client.set_config_option.assert_not_awaited()


# ── Row 15 ──


async def test_stop_on_the_running_turn_across_the_flip_and_the_next_turn_follows_the_switch(
    tmp_path, monkeypatch, switch, router
):
    # Given: a chat on Kiro Agent session acp-1 with the workflow tools
    agent = _KiroAgent(monkeypatch)
    state = _state(tmp_path, agent)
    slot = _open(state)
    try:
        # When: the switch goes off while the first turn runs, the person stops that
        # turn, and then sends the next message
        async def turn_off() -> None:
            await _flip(state, switch, False)

        agent.during_turn = turn_off
        agent.stop_reason = "cancelled"
        await _turn(state, slot, "start")
        agent.stop_reason = "end_turn"
        await _turn(state, slot, "next")
    finally:
        await state.sessions.close_all()

    # Then: the stopped turn had its tools, and the next one ran without them
    assert agent.had_tools() == [True, False]


# ── Row 16 ──


async def test_an_engine_older_than_the_workflows_minimum_gets_no_workflows(
    tmp_path, monkeypatch, switch, router, caplog
):
    # Given: the switch on, and a Kiro Agent engine older than Kiro Crew's minimum
    agent = _KiroAgent(monkeypatch, engine_version=_BELOW_FLOOR)
    state = _state(tmp_path, agent)
    slot = _open(state)
    try:
        # When: the chat starts, the switch goes off and on, and the chat runs again
        with caplog.at_level(logging.WARNING):
            await _turn(state, slot, "start")
            await _flip(state, switch, False)
            await _flip(state, switch, True)
            await _turn(state, slot, "next")
    finally:
        await state.sessions.close_all()

    # Then: its session started with workflows off and no workflow tool names, no set
    # was sent, no turn had the tools, and one warning named both versions
    assert _stated(agent.frames["acp-1"]) is False
    assert "run_workflow" not in _listed(agent.frames["acp-1"])
    assert agent.sets == []
    assert agent.had_tools() == [False, False]
    floor_lines = [r.getMessage() for r in caplog.records if "0.66.187" in r.getMessage()]
    assert len(floor_lines) == 1 and "0.66.179" in floor_lines[0]


# ── The owner's answers ──


async def test_a_chat_started_while_off_shows_no_workflow_tools_and_gets_them_at_its_next_turn_once_switched_on(  # noqa: E501
    tmp_path, monkeypatch, switch, router
):
    # Given: a chat whose session started with the switch off
    switch.on = False
    agent = _KiroAgent(monkeypatch)
    state = _state(tmp_path, agent)
    slot = _open(state)
    try:
        await _turn(state, slot, "start")

        # When: the switch is turned on, and the person sends a message
        await _flip(state, switch, True)
        await _turn(state, slot, "next")
    finally:
        await state.sessions.close_all()

    # Then: the start stated workflows off, so its turn had no workflow tools though
    # the agent list named them, and the next turn had them on the same session
    assert _stated(agent.frames["acp-1"]) is False
    assert "run_workflow" in _listed(agent.frames["acp-1"])
    assert agent.session_ids == ["acp-1"]
    assert agent.had_tools() == [False, True]
    assert _off_sets(agent) == [("acp-1", "on")]


async def test_a_failed_switch_call_is_sent_again_at_the_chats_next_turn_and_a_second_failure_runs_the_turn_with_the_old_value(  # noqa: E501
    tmp_path, monkeypatch, switch, router, caplog
):
    # Given: a chat on Kiro Agent session acp-1 with the workflow tools
    agent = _KiroAgent(monkeypatch)
    state = _state(tmp_path, agent)
    slot = _open(state)
    try:
        await _turn(state, slot, "start")

        # When: the switch goes off and the call fails once, and the person sends; then
        # the switch comes on and the call fails at the flip and again at the next turn
        with caplog.at_level(logging.WARNING):
            agent.failures.append(RuntimeError("busy"))
            await _flip(state, switch, False)
            await _turn(state, slot, "retried")
            agent.failures.extend([RuntimeError("busy"), RuntimeError("still busy")])
            await _flip(state, switch, True)
            await _turn(state, slot, "old value")
    finally:
        await state.sessions.close_all()

    # Then: the first failure was sent again before the next turn, which ran without
    # the tools; the second turn ran with the old value, and the log says so
    assert _off_sets(agent) == [
        ("acp-1", "off"),
        ("acp-1", "off"),
        ("acp-1", "on"),
        ("acp-1", "on"),
    ]
    assert agent.session_ids == ["acp-1"]
    assert agent.had_tools() == [True, False, False]
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any("still off" in line for line in warnings), warnings
    assert all(not row.get("content", "").startswith("Kiro Workflows") for row in slot.messages)
