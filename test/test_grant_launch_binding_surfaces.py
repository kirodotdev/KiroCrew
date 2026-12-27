"""A bound standing grant is checked on every surface that names its served agent.

An "Always allow this tool" grant (``hooks.auto_approve_tool_identities``) is bound
to the launches of the server it was given for
(``hooks.auto_approve_tool_identity_launches``). Each surface below stamps the agent
serving its session as ``served_agent`` (``wrapper_chain.effective_agent`` of its
client; a subagent uses its run's own agent first), so the gate checks the
binding there as dashboard chat does. Per surface, through its own entry
point and a real gate: the launch the grant was given for runs without asking, and
the same server name with a changed command is handled as an ungranted call, by the
approval path that surface already has. A subagent and a task step stamp the agent
their own mid-run switch moves the session to instead, never a co-tenant's, and a
task step's new session stamps the step's own agent again.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from test_grant_launch_binding import agents  # noqa: F401 - the fixture, by import
from test_grant_launch_binding import NPX, OTHER, REF, _id, _manager, _spec

from kiro_crew import name_grant
from kiro_crew import tool_grant_launch_audit as audit
from kiro_crew.config.paths import kiro_agents_dir
from kiro_crew.hooks import HookManager
from kiro_crew.providers.base import EVENT_AGENT_SWITCHED, EVENT_PERMISSION_REQUEST, LLMEvent

#: Names a hang only; every awaited run here finishes on its own signal.
_BOUND = 30.0

LAUNCHES = pytest.mark.parametrize("launch", ["match", "changed"])
#: ``agents`` redirects ``kiro_agents_dir()`` to a fresh directory per test.
pytestmark = pytest.mark.usefixtures("agents")


def _served(launch: str) -> HookManager:
    """Agent ``a`` mounts ``ops`` as granted ("match") or with a changed command;
    the grant is bound to the granted launch either way."""
    _spec(kiro_agents_dir(), NPX if launch == "match" else OTHER)
    return _manager({REF: [_id(NPX)]})


def _event(request_id: Any = "r1") -> LLMEvent:
    return LLMEvent(
        kind=EVENT_PERMISSION_REQUEST,
        title=f"Running: {REF}",
        request_id=request_id,
        mcp_server_name="ops",
        tool_name="list",
        mcp_identity_trusted=True,
    )


class _Client:
    """A provider serving agent ``a``: ``_agent`` is what ``effective_agent`` reads."""

    _agent = "a"

    def __init__(self) -> None:
        self.approved: list[Any] = []
        self.rejected: list[Any] = []

    async def approve_tool(self, request_id: Any, **_kw: Any) -> bool:
        self.approved.append(request_id)
        return True

    async def reject_tool(self, request_id: Any, **_kw: Any) -> None:
        self.rejected.append(request_id)

    async def steer(self, *_args: Any, **_kwargs: Any) -> None:
        return None

    def context_usage_pct(self) -> float:
        return 0.0


@pytest.fixture
def quiet(monkeypatch: pytest.MonkeyPatch) -> None:
    """No audit row is written and the MCP call names no program to resolve."""
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: MagicMock())
    monkeypatch.setattr(name_grant, "refusal_for_event", AsyncMock(return_value=None))


# ── cron and the other background turns: the shared resolver ────────────────


@LAUNCHES
def test_a_background_turn_checks_the_binding(quiet, launch):
    from kiro_crew import llm_helpers
    from kiro_crew.llm_helpers import ToolApprovalPolicy

    client = _Client()
    asked: list[Any] = []

    async def _approver(event: Any) -> bool:
        asked.append(event.request_id)
        return False

    approved = asyncio.run(
        llm_helpers._resolve_permission(
            client,
            _event(),
            ToolApprovalPolicy.HOOK_BASED,
            _served(launch),
            on_tool_approval=_approver,
            session_key="cron:job-1",
            agent="my-alias",
        )
    )
    audit._wait_for_tests()
    if launch == "match":
        assert (approved, client.approved, asked) == (True, ["r1"], [])
    else:
        # The cron approver is asked, and its no rejects the call.
        assert (approved, client.approved, asked) == (False, [], ["r1"])
        assert client.rejected == ["r1"]


# ── Slack: the thread's enforcing ladder ─────────────────────────────────────


@LAUNCHES
def test_a_slack_thread_checks_the_binding(quiet, monkeypatch, launch):
    from kiro_crew.slack import handler

    turn = handler._SlackTurn.__new__(handler._SlackTurn)
    for name, value in {
        "slack": MagicMock(),
        "channel": "C1",
        "reply_ts": "1.2",
        "approval_mode": handler.APPROVAL_INTERACTIVE,
        "context_builder": SimpleNamespace(hooks=_served(launch)),
        "session_key": "slack:1.2",
        "user_id": "U1",
        "_agent": "my-alias",
        "spec_agent": "a",
        "sessions": None,
        "answer": MagicMock(
            accumulated="",
            prepare_for_approval=AsyncMock(),
            resume_after_approval=AsyncMock(),
            on_tool_rejected=AsyncMock(),
        ),
        "task": MagicMock(),
    }.items():
        setattr(turn, name, value)
    monkeypatch.setattr(handler, "sel", MagicMock())
    monkeypatch.setattr(handler, "is_yolo_mode", lambda: False)
    monkeypatch.setattr(handler, "is_session_trusted", lambda _key: False)
    monkeypatch.setattr(handler, "_should_auto_approve_spawn", lambda _cb, _ev: False)
    monkeypatch.setattr(handler.name_grant, "refusal_for_event", AsyncMock(return_value=None))
    prompt = AsyncMock(return_value=handler._OUTCOME_REJECTED)
    monkeypatch.setattr(handler, "_request_approval", prompt)
    client = _Client()

    rejected = asyncio.run(handler._answer_permission_request(turn, client, _event()))
    audit._wait_for_tests()
    if launch == "match":
        assert (rejected, client.approved, prompt.await_count) == (False, ["r1"], 0)
    else:
        # The thread's approval prompt is posted, and its reject ends the stream.
        assert (rejected, client.approved, prompt.await_count) == (True, [], 1)


# ── Slack: the transport's tool gate ─────────────────────────────────────────


@LAUNCHES
def test_the_slack_transport_gate_checks_the_binding(quiet, monkeypatch, launch):
    """The closure ``handle_message_transport`` hands its ``TurnDriver``, built by a
    real transport turn and then asked as the driver asks it."""
    import importlib

    from kiro_crew.slack import transport_dispatch

    golden = importlib.import_module("test_slack_golden_transcript")
    monkeypatch.setattr(transport_dispatch, "_get_default_agent", lambda: "")
    monkeypatch.setattr(
        transport_dispatch, "_hydrate_thread_overrides", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(transport_dispatch, "_hydrate_conv_flags", lambda *a, **k: None)
    monkeypatch.setattr(transport_dispatch, "_thread_agents", {})
    gates: list[Any] = []

    class _Driver:
        last_stop_reason = ""
        completion_observed = True

        def __init__(self, _client: Any, _renderer: Any, **kwargs: Any) -> None:
            gates.append(kwargs["tool_gate"])

        async def run(self, _message: str) -> str:
            return "ok"

    monkeypatch.setattr(transport_dispatch, "TurnDriver", _Driver)
    provider = golden.ScriptedProvider([])
    provider._agent = "a"
    # The turn's memory store and its built message are not what this pins.
    monkeypatch.setattr(transport_dispatch, "session_store_for_turn", AsyncMock(return_value=None))
    builder = MagicMock()
    builder.hooks = _served(launch)
    builder.build_message = MagicMock(return_value=("list the fleet", None))
    asyncio.run(
        asyncio.wait_for(
            transport_dispatch.handle_message_transport(
                golden.RecordingSlackClient(),
                golden.FakeSessions(provider),
                "C1",
                "list the fleet",
                None,
                "1700000000.000100",
                "U_OWNER",
                context_builder=builder,
            ),
            _BOUND,
        )
    )
    assert gates, "the transport never built its driver"
    verdict = gates[0](_event())
    audit._wait_for_tests()
    # "" hands the call to the driver's own ladder (Trust, the prompt card).
    assert verdict == ("auto_approve" if launch == "match" else "")


# ── Slack: a nudge monitor wake ──────────────────────────────────────────────


@LAUNCHES
def test_a_slack_monitor_wake_checks_the_binding(quiet, monkeypatch, launch):
    """The gate a structured monitor wake hands its ``TurnDriver``, built by a real
    ``_fire_slack_nudge`` and then asked as the driver asks it."""
    from slack_gateway_coverage_helpers import _loop, _slack_nudge_orchestrator

    import kiro_crew.slack.gateway as gw
    from kiro_crew.monitoring.models import MonitorState

    gates: list[Any] = []

    class _Driver:
        def __init__(self, _client: Any, _renderer: Any, **kwargs: Any) -> None:
            gates.append(kwargs["tool_gate"])

        async def run(self, _message: Any) -> str:
            return ""

    async def _built(_fn: Any, *_a: Any, **_k: Any) -> tuple[str, None]:
        return "MSG", None

    monkeypatch.setattr(gw, "TurnDriver", _Driver)
    monkeypatch.setattr(gw, "run_in_embed_pool", _built)
    monkeypatch.setattr(gw, "_get_agent_for_session", lambda _key: "my-alias")
    monkeypatch.setattr(gw, "session_store_for_turn", AsyncMock(return_value=None))
    monkeypatch.setattr(gw, "_persist_turn_row", AsyncMock())
    orch = _slack_nudge_orchestrator()
    orch.ctx_builder = SimpleNamespace(
        hooks=_served(launch), build_message=lambda *a, **k: ("MSG", None)
    )
    orch.sessions.get_or_create = AsyncMock(return_value=(_Client(), False, False))
    orch._interactive_approval = lambda *a, **k: AsyncMock(return_value=False)
    service = MagicMock()
    service.record_monitor_turn_completion = AsyncMock()
    service.monitor_dispatch_is_authorized = AsyncMock(return_value=True)
    orch.autonudge_svc = service
    loop = _loop(key="slack:111.222")
    loop.monitor = MonitorState(
        kind="github_pull_request",
        target="owner/repo#123",
        objective="review_ready",
        created_ts=1_000.0,
        last_wake_fingerprint="failure-a",
        wake_in_flight=True,
    )

    asyncio.run(asyncio.wait_for(orch._fire_slack_nudge(loop, "[Monitor wake]"), _BOUND))
    assert gates, "the monitor wake never built its driver"
    verdict = gates[0](_event())
    audit._wait_for_tests()
    # "" hands the call to the driver's own ladder (the wake's approver).
    assert verdict == ("auto_approve" if launch == "match" else "")


def test_a_channel_gate_with_no_served_agent_approves_a_bound_grant_as_before():
    # A gate built with no served agent has no spec: the binding is not checked.
    from kiro_crew.messaging.dispatch_tools import build_tool_gate

    gate = build_tool_gate(SimpleNamespace(hooks=_served("changed")), session_key="t:1", agent="a")
    assert gate(_event()) == "auto_approve"


# ── the other chat channels, Telegram and webhook turns ─────────────────────


class _GateRecorder:
    """A ``TurnDriver`` stand-in that keeps the gate a channel hands it and runs no turn."""

    gates: list[Any]
    last_stop_reason = ""
    completion_observed = True

    def __init__(self, *_a: Any, **kwargs: Any) -> None:
        type(self).gates.append(kwargs["tool_gate"])

    async def run(self, _message: str) -> str:
        return "ok"


@LAUNCHES
def test_a_shared_dispatcher_channel_checks_the_binding(quiet, monkeypatch, tmp_path, launch):
    """A turn on the shared ``ChannelDispatcher`` (Weixin here; Discord and the
    other channels build the same gate)."""
    import test_weixin_dispatch as weixin

    import kiro_crew.messaging.dispatch as mod

    recorder = type("_Rec", (_GateRecorder,), {"gates": []})
    monkeypatch.setattr(mod, "TurnDriver", recorder)
    provider = weixin.FakeProvider()
    provider._agent = "a"
    d, _client, _sessions = weixin._make(tmp_path, provider=provider)
    d.ctx_builder.hooks = _served(launch)

    asyncio.run(asyncio.wait_for(d.handle_message(weixin._msg("run a tool")), _BOUND))
    assert recorder.gates, "the channel turn never built its driver"
    verdict = recorder.gates[0](_event())
    audit._wait_for_tests()
    # "" hands the call to the driver's own ladder (the channel's approval prompt).
    assert verdict == ("auto_approve" if launch == "match" else "")


@LAUNCHES
def test_a_telegram_turn_checks_the_binding(quiet, monkeypatch, launch):
    import telegram_helpers as telegram

    recorder = type("_Rec", (_GateRecorder,), {"gates": []})
    monkeypatch.setattr("kiro_crew.telegram.transport_dispatch.TurnDriver", recorder)
    # Each turn gets a fresh provider; every one serves agent ``a``.
    monkeypatch.setattr(telegram.FakeProvider, "_agent", "a", raising=False)
    dispatcher, _client, _sessions = telegram._dispatcher({7})
    dispatcher.ctx_builder.hooks = _served(launch)

    asyncio.run(asyncio.wait_for(dispatcher.handle_message(telegram._dm("hi")), _BOUND))
    assert recorder.gates, "the Telegram turn never built its driver"
    verdict = recorder.gates[0](_event())
    audit._wait_for_tests()
    assert verdict == ("auto_approve" if launch == "match" else "")


@LAUNCHES
def test_a_webhook_turn_checks_the_binding(quiet, monkeypatch, launch):
    """A webhook turn is headless: a call the bound grant does not approve is refused."""
    import test_webhook_permission_requests as webhook

    import kiro_crew.dashboard.handlers as handlers_pkg
    from kiro_crew.dashboard.handlers import usage
    from kiro_crew.dashboard.handlers.hooks import _run_hook_inner

    monkeypatch.setattr(handlers_pkg, "sel", lambda: webhook._RecordingSel())
    monkeypatch.setattr(usage, "_write_token_record", lambda _record, _now: None)
    client = webhook._FakeClient(_event())
    client._agent = "a"
    state = webhook._FakeState(
        client, SimpleNamespace(hooks=_served(launch), conversation_log=None)
    )

    asyncio.run(asyncio.wait_for(_run_hook_inner(state, "hook:test:1", "go", None), _BOUND))
    audit._wait_for_tests()
    if launch == "match":
        assert (client.approved, client.rejected) == (["r1"], [])
    else:
        assert (client.approved, client.rejected) == ([], ["r1"])


# ── a channel session's own agent switch ─────────────────────────────────────


@pytest.mark.parametrize("plain", [False, True], ids=["shared", "discord"])
@pytest.mark.parametrize("runtime_global", [False, True], ids=["own", "co-tenant"])
def test_a_channel_gate_follows_the_sessions_own_agent_switch(quiet, plain, runtime_global):
    """``a`` mounts ``ops`` as granted and ``b`` with a changed command. After a
    switch of the session's own to ``b`` the grant does not approve; a co-tenant's
    switch (``runtime_global``) leaves the gate on ``a``."""
    from channel_turn_fakes import RecordingRenderer, ScriptedProvider, complete

    from kiro_crew.messaging import APPROVAL_AUTO, TurnDriver
    from kiro_crew.messaging.dispatch_tools import _without_deny_reason, build_tool_gate

    gate = build_tool_gate(
        SimpleNamespace(hooks=_served("match")), session_key="t:1", agent="a", served_agent="a"
    )
    if plain:
        gate = _without_deny_reason(gate)
    assert gate(_event()) == "auto_approve"
    provider = ScriptedProvider([_switch_to_b(runtime_global=runtime_global), complete()])
    driver = TurnDriver(provider, RecordingRenderer(), approval_mode=APPROVAL_AUTO, tool_gate=gate)

    asyncio.run(asyncio.wait_for(driver.run("hi"), _BOUND))
    verdict = gate(_event("r2"))
    audit._wait_for_tests()
    assert verdict == ("auto_approve" if runtime_global else "")


@pytest.mark.parametrize("surface", ["shared", "telegram"])
def test_a_later_turns_gate_starts_from_the_agent_the_session_switched_to(
    quiet, monkeypatch, tmp_path, surface
):
    """A KAS session that switched to ``b`` on an earlier turn records it
    (``kas_projected_agent``): the next turn's gate checks ``b``'s changed launch."""
    _switch_to_b()
    recorder = type("_Rec", (_GateRecorder,), {"gates": []})
    if surface == "shared":
        import test_weixin_dispatch as weixin

        import kiro_crew.messaging.dispatch as mod

        monkeypatch.setattr(mod, "TurnDriver", recorder)
        provider = weixin.FakeProvider()
        provider._agent = "a"
        provider.kas_projected_agent = "b"
        d, _client, _sessions = weixin._make(tmp_path, provider=provider)
        d.ctx_builder.hooks = _served("match")
        asyncio.run(asyncio.wait_for(d.handle_message(weixin._msg("run a tool")), _BOUND))
    else:
        import telegram_helpers as telegram

        monkeypatch.setattr("kiro_crew.telegram.transport_dispatch.TurnDriver", recorder)
        monkeypatch.setattr(telegram.FakeProvider, "_agent", "a", raising=False)
        monkeypatch.setattr(telegram.FakeProvider, "kas_projected_agent", "b", raising=False)
        dispatcher, _client, _sessions = telegram._dispatcher({7})
        dispatcher.ctx_builder.hooks = _served("match")
        asyncio.run(asyncio.wait_for(dispatcher.handle_message(telegram._dm("hi")), _BOUND))
    verdict = recorder.gates[0](_event())
    audit._wait_for_tests()
    assert verdict == ""


def test_a_telegram_gate_follows_the_sessions_own_agent_switch(quiet, monkeypatch):
    import telegram_helpers as telegram

    from kiro_crew.tool_grant_launch_audit import follow_agent_switch

    recorder = type("_Rec", (_GateRecorder,), {"gates": []})
    monkeypatch.setattr("kiro_crew.telegram.transport_dispatch.TurnDriver", recorder)
    monkeypatch.setattr(telegram.FakeProvider, "_agent", "a", raising=False)
    dispatcher, _client, _sessions = telegram._dispatcher({7})
    dispatcher.ctx_builder.hooks = _served("match")
    asyncio.run(asyncio.wait_for(dispatcher.handle_message(telegram._dm("hi")), _BOUND))
    gate = recorder.gates[0]
    assert gate(_event()) == "auto_approve"

    follow_agent_switch(gate, telegram.FakeProvider(), _switch_to_b())
    verdict = gate(_event("r2"))
    audit._wait_for_tests()
    assert verdict == ""


def test_a_webhook_turn_follows_the_sessions_own_agent_switch(quiet, monkeypatch):
    """A headless webhook turn refuses a call the bound grant does not approve after the switch."""
    import test_webhook_permission_requests as webhook

    import kiro_crew.dashboard.handlers as handlers_pkg
    from kiro_crew.dashboard.handlers import usage
    from kiro_crew.dashboard.handlers.hooks import _run_hook_inner

    monkeypatch.setattr(handlers_pkg, "sel", lambda: webhook._RecordingSel())
    monkeypatch.setattr(usage, "_write_token_record", lambda _record, _now: None)
    switch = _switch_to_b()

    class _Switching(webhook._FakeClient):
        async def stream(self, _message: str):  # type: ignore[no-untyped-def]
            yield _event("r1")
            yield switch
            yield _event("r2")
            yield webhook.AcpEvent(
                kind=webhook.EVENT_COMPLETE, usage=webhook.TurnUsage(duration_ms=0)
            )

    client = _Switching(_event())
    client._agent = "a"
    state = webhook._FakeState(
        client, SimpleNamespace(hooks=_served("match"), conversation_log=None)
    )

    asyncio.run(asyncio.wait_for(_run_hook_inner(state, "hook:test:2", "go", None), _BOUND))
    audit._wait_for_tests()
    assert (client.approved, client.rejected) == (["r1"], ["r2"])


# ── subagents ────────────────────────────────────────────────────────────────


def _run_subagent(
    monkeypatch,
    hooks: HookManager,
    *,
    provider_agent: str,
    agent: str = "",
    events: list[LLMEvent] | None = None,
):
    """A whole ``_run_inner`` whose child streams *events* (by default, the request
    once); ``(provider, asked)``."""
    from kiro_crew import subagent
    from kiro_crew.execution_context import execution_for_store
    from kiro_crew.subagent import SubagentInfo, SubagentManager
    from kiro_crew.subagent_persistence_state import create_agent_folder

    events = events or [_event(9001)]
    provider = MagicMock()

    async def _stream(*_a: Any, **_kw: Any):  # type: ignore[no-untyped-def]
        for event in events:
            yield event

    provider.stream = MagicMock(side_effect=lambda *a, **kw: _stream())
    provider.approve_tool = AsyncMock()
    provider.reject_tool = AsyncMock()
    provider.supports_steer = False
    provider._agent = provider_agent
    sessions = MagicMock()
    sessions.get_or_create = AsyncMock(return_value=(provider, True, False))
    sessions.get_approval_policy = MagicMock(return_value="ask")
    sessions.get_agent = MagicMock(return_value="")
    sessions.get_agent_selection = MagicMock(return_value=("template", ""))
    sessions.release_subagent_runtime = AsyncMock()
    ctx = MagicMock()
    ctx.build_message = MagicMock(return_value=("msg", None))
    ctx.hooks = hooks
    asked: list[Any] = []

    def _factory(_info: Any):  # type: ignore[no-untyped-def]
        async def _approve(request: Any) -> bool:
            asked.append(request.request_id)
            return False

        return _approve

    manager = SubagentManager(
        sessions=sessions,
        ctx_builder=ctx,
        default_turn_limit=len(events),
        on_tool_approval_factory=_factory,
    )
    info = SubagentInfo(
        execution_context=execution_for_store(""),
        id="ct01",
        task="List the fleet",
        parent_session_key="dashboard:chat-7",
        agent=agent,
    )
    manager._agents[info.id] = info
    # The run record a spawn writes before the run's first turn.
    create_agent_folder(
        info.id,
        task=info.task,
        parent_session=info.parent_session_key,
        execution_context=info.execution_context,
    )
    for name, value in {
        "Stats": MagicMock(),
        "sel": MagicMock(),
        "update_state": MagicMock(),
        "create_agent_folder": MagicMock(),
    }.items():
        monkeypatch.setattr(subagent, name, value)

    asyncio.run(asyncio.wait_for(manager._run_inner(info, f"subagent:{info.id}"), _BOUND))
    audit._wait_for_tests()
    return provider, asked


@LAUNCHES
def test_a_subagent_run_checks_the_binding(quiet, close_subagent_managers, monkeypatch, launch):
    provider, asked = _run_subagent(monkeypatch, _served(launch), provider_agent="a")
    if launch == "match":
        assert (provider.approve_tool.await_count, asked) == (1, [])
    else:
        # The run's approver is asked, and its no rejects the call.
        assert (provider.approve_tool.await_count, asked) == (0, [9001])
        provider.reject_tool.assert_awaited_once_with(9001)


def test_a_shared_subagent_session_checks_its_own_agent_not_the_parent_runtimes(
    quiet, close_subagent_managers, monkeypatch
):
    # A provider that reads as the parent's agent, as a shared runtime's does, which
    # mounts ``ops`` as granted; the run's own agent ``a`` mounts it with a changed command.
    import json

    (kiro_agents_dir() / "kirocrew.json").write_text(
        json.dumps({"name": "kirocrew", "tools": ["*"], "mcpServers": {"ops": NPX}})
    )
    provider, asked = _run_subagent(
        monkeypatch, _served("changed"), provider_agent="kirocrew", agent="a"
    )
    assert (provider.approve_tool.await_count, asked) == (0, [9001])
    provider.reject_tool.assert_awaited_once_with(9001)


# ── the task runner ──────────────────────────────────────────────────────────


@LAUNCHES
def test_a_task_step_checks_the_binding(quiet, monkeypatch, launch):
    from kiro_crew import task_executor, tool_permission
    from kiro_crew.agent_sdk.spec_hooks import TurnSpecHooks
    from kiro_crew.task_models import Project, Task

    monkeypatch.setattr(task_executor, "sel", lambda: MagicMock())
    run = Project(spec_path="t.md", spec_content="s", status="running", task_id="tid")
    run.source = "dashboard"
    run.last_task_time = 0.0
    asked: list[Any] = []

    async def _approver(event: Any) -> bool:
        asked.append(event.request_id)
        return False

    client = _Client()
    policy = task_executor._step_permission_policy(
        client=client,
        ctx=SimpleNamespace(hooks=_served(launch)),
        spec=TurnSpecHooks([], None, False, False),
        run=run,
        task=Task(index=3, title="T", description="d"),
        agent="",
        session_key="taskrunner-1",
        on_tool_approval=_approver,
    )
    ask = tool_permission.Ask(_event(), tool_permission.AcpWire(client), "taskrunner-1")
    settled = asyncio.run(asyncio.wait_for(tool_permission.settle(ask, policy), _BOUND))
    audit._wait_for_tests()
    if launch == "match":
        assert (settled.rung, settled.outcome, asked) == ("hook_auto_approve", "auto_approved", [])
        assert client.approved == ["r1"]
    else:
        # The step's responder is asked, and its no rejects the call.
        assert (settled.rung, settled.outcome, asked) == ("responder", "rejected", ["r1"])
        assert (client.approved, client.rejected) == ([], ["r1"])


def test_a_task_step_on_the_runs_shared_runtime_reads_as_its_own_agent_not_the_founders(
    quiet, monkeypatch
):
    # The run's runtime was founded by ``kirocrew``, which mounts ``ops`` as granted;
    # the step's agent ``a`` mounts it with a changed command.
    import json

    from kiro_crew import task_executor, tool_permission, wrapper_chain
    from kiro_crew.acp.types import ACP_BACKEND_KIRO
    from kiro_crew.agent_sdk.spec_hooks import TurnSpecHooks
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.session import SessionManager
    from kiro_crew.task_models import Project, Task

    (kiro_agents_dir() / "kirocrew.json").write_text(
        json.dumps({"name": "kirocrew", "tools": ["*"], "mcpServers": {"ops": NPX}})
    )
    monkeypatch.setattr(task_executor, "sel", lambda: MagicMock())
    run = Project(spec_path="t.md", spec_content="s", status="running", task_id="tid")
    run.source = "dashboard"
    run.last_task_time = 0.0
    key = "taskrunner:tid:task3"
    asked: list[Any] = []

    async def _approver(event: Any) -> bool:
        asked.append(event.request_id)
        return False

    async def _step() -> tuple[Any, Any, _Client]:
        cfg = KiroCrewConfig()
        handle = MagicMock(session_id="step-3", is_turn_active=False, memory_mode="persistent")
        handle.destroy = AsyncMock()
        handle.kas_registered_agents = []
        handle.kas_launch_snapshots = []
        handle.last_prompt_stats = SimpleNamespace(context_pct=0.0)
        runtime = MagicMock(sandbox_mode=cfg.agent.sandbox, acp_backend=ACP_BACKEND_KIRO)
        runtime._agent = "kirocrew"
        runtime.is_alive = MagicMock(return_value=True)
        runtime.create_session = AsyncMock(return_value=handle)
        runtime.kill = AsyncMock()
        mgr = SessionManager(cfg, provider_factory=MagicMock())
        mgr._get_or_bootstrap_run_runtime = AsyncMock(return_value=runtime)
        # The real ``AcpSessionProvider``, opened on the run's shared runtime.
        provider, _new, _resumed = await mgr.open_task_session(
            "taskrunner:tid:runtime", key, agent="a"
        )
        try:
            served = wrapper_chain.effective_agent(provider)
            policy = task_executor._step_permission_policy(
                client=provider,
                ctx=SimpleNamespace(hooks=_served("changed")),
                spec=TurnSpecHooks([], None, False, False),
                run=run,
                task=Task(index=3, title="T", description="d"),
                agent="a",
                session_key=key,
                on_tool_approval=_approver,
            )
            wire = _Client()
            ask = tool_permission.Ask(_event(), tool_permission.AcpWire(wire), key)
            return served, await tool_permission.settle(ask, policy), wire
        finally:
            mgr.release(key)
            await mgr.destroy(key)
            await mgr.close_all()

    served, settled, wire = asyncio.run(asyncio.wait_for(_step(), _BOUND))
    audit._wait_for_tests()
    assert served == "a"
    # The step's responder is asked, and its no rejects the call.
    assert (settled.rung, settled.outcome, asked) == ("responder", "rejected", ["r1"])
    assert (wire.approved, wire.rejected) == ([], ["r1"])


# ── a mid-run agent switch ───────────────────────────────────────────────────


def _run_task_step(
    monkeypatch, hooks: HookManager, events: list[LLMEvent], *, died: list[LLMEvent] | None = None
):
    """A whole ``execute_task`` step whose turn streams *events*; ``(client, asked)``.

    The step runs with no context builder, so its prompt is the step's own text, and
    its ladder is handed the hook gate a builder carries. A *died* turn streams
    first and ends in a process death; the retry's claim answers a new session."""
    from kiro_crew import task_executor
    from kiro_crew.acp.client import AcpProcessDied
    from kiro_crew.acp.types import STOP_REASON_END_TURN, TurnUsage
    from kiro_crew.providers.base import EVENT_COMPLETE
    from kiro_crew.task_models import Project, Task

    ladder = task_executor._step_permission_policy
    monkeypatch.setattr(
        task_executor,
        "_step_permission_policy",
        lambda **kw: ladder(**{**kw, "ctx": SimpleNamespace(hooks=hooks)}),
    )
    monkeypatch.setattr(task_executor, "sel", lambda: MagicMock())
    monkeypatch.setattr(task_executor, "check_context", AsyncMock())
    monkeypatch.setattr(task_executor, "build_task_prompt", AsyncMock(return_value="go"))
    config = MagicMock()
    config.load.return_value = SimpleNamespace(agent=SimpleNamespace(provider="acp"))
    monkeypatch.setattr(task_executor, "KiroCrewConfig", config)
    done = LLMEvent(
        kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN, usage=TurnUsage(duration_ms=0)
    )

    dying = [died] if died else []

    class _StepClient(_Client):
        async def stream(self, _prompt: str):  # type: ignore[no-untyped-def]
            if dying:
                for event in dying.pop():
                    yield event
                raise AcpProcessDied("the runtime exited")
            for event in [*events, done]:
                yield event

    client = _StepClient()
    asked: list[Any] = []

    async def _approver(event: Any) -> bool:
        asked.append(event.request_id)
        return False

    run = Project(spec_path="t.md", spec_content="s", status="running", task_id="tid")
    run.source = "dashboard"
    task = Task(index=1, title="T", description="d")
    run.tasks = [task]
    sessions = MagicMock()
    sessions.open_task_session = AsyncMock(return_value=(client, True, False))
    sessions.reset = AsyncMock()
    sessions.record_failure = AsyncMock()
    passed = asyncio.run(
        asyncio.wait_for(
            task_executor.execute_task(
                run, task, sessions, None, "", _approver, False, None, "", AsyncMock(), "tk"
            ),
            _BOUND,
        )
    )
    audit._wait_for_tests()
    assert passed, task.error
    return client, asked


def _switch_to_b(*, runtime_global: bool = False) -> LLMEvent:
    """A switch to agent ``b``, which mounts ``ops`` with a changed command."""
    import json

    (kiro_agents_dir() / "b.json").write_text(
        json.dumps({"name": "b", "tools": ["*"], "mcpServers": {"ops": OTHER}})
    )
    return LLMEvent(kind=EVENT_AGENT_SWITCHED, text="b", runtime_global=runtime_global)


@pytest.mark.parametrize("surface", ["subagent", "task step"])
def test_a_mid_run_switch_checks_the_binding_against_the_agent_it_moves_to(
    quiet, close_subagent_managers, monkeypatch, surface
):
    """``a`` mounts ``ops`` as granted and ``b`` with a changed command: the request
    runs without asking before the switch to ``b`` and is asked about after it."""
    switch = _switch_to_b()
    if surface == "subagent":
        provider, asked = _run_subagent(
            monkeypatch,
            _served("match"),
            provider_agent="a",
            events=[_event(9001), switch, _event(9002)],
        )
        # The run's approver is asked after the switch, and its no rejects the call.
        assert (provider.approve_tool.await_count, asked) == (1, [9002])
        provider.reject_tool.assert_awaited_once_with(9002)
    else:
        client, asked = _run_task_step(
            monkeypatch, _served("match"), [_event("r1"), switch, _event("r2")]
        )
        # The step's responder is asked after the switch, and its no rejects the call.
        assert (client.approved, asked, client.rejected) == (["r1"], ["r2"], ["r2"])


@pytest.mark.parametrize("surface", ["subagent", "task step"])
def test_a_co_tenants_switch_leaves_the_binding_on_the_runs_own_agent(
    quiet, close_subagent_managers, monkeypatch, surface
):
    """A switch to ``b`` fanned out from another session on a shared runtime
    (``runtime_global``) is not this run's: the request after it is still checked
    against ``a``'s launch, which the grant was given for, and runs without asking."""
    switch = _switch_to_b(runtime_global=True)
    if surface == "subagent":
        provider, asked = _run_subagent(
            monkeypatch,
            _served("match"),
            provider_agent="a",
            events=[_event(9001), switch, _event(9002)],
        )
        assert (provider.approve_tool.await_count, asked) == (2, [])
        provider.reject_tool.assert_not_awaited()
    else:
        client, asked = _run_task_step(
            monkeypatch, _served("match"), [_event("r1"), switch, _event("r2")]
        )
        assert (client.approved, asked, client.rejected) == (["r1", "r2"], [], [])


def test_a_task_steps_new_session_checks_the_binding_against_the_steps_own_agent(
    quiet, monkeypatch
):
    """The step switched to ``b`` and its process died; the retry's new session runs
    the step's own agent ``a``, so its request is checked against ``a``'s launch,
    which the grant was given for, and runs without asking."""
    client, asked = _run_task_step(
        monkeypatch, _served("match"), [_event("r2")], died=[_switch_to_b(), _event("r1")]
    )
    # Asked on the switched session, whose no rejects the call; not on the new one.
    assert (client.approved, asked, client.rejected) == (["r2"], ["r1"], ["r1"])
