"""What Trust and YOLO answer for a dynamic workflow's step (``dashboard/workflow_step_mode``).

A real ``WorkflowService`` starts a run from a chat, and both real executors (the warm pool
and the per-call one) stream its step through a scripted provider, so each request below is
judged by the resolver and the permission floor a step meets in the gateway. A step has
nobody to ask: a call no mode answers is refused.
"""

from __future__ import annotations

import asyncio
import dataclasses
import gc
import os
from collections.abc import Callable
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aws_vend_fakes import (  # noqa: F401 - fixtures
    event_from_wire,
    fake_aws_fixture,
    temp_data_home_fixture,
)
from dashboard_approval_helpers import _make_slot, _make_state
from denied_builtins_on import keystone_with_builtins_on
from session_control_helpers import _busy
from test_trust_yolo_rule_table import CHMOD, CHMOD_ETC, EC2_ONE, MKFS, MKFS_KEY, TEARDOWN, shell

from kiro_crew import mate_held_rules, workflow_memory
from kiro_crew.aws_vend import hold
from kiro_crew.aws_vend import state as aws_state
from kiro_crew.cron_service import run_mode
from kiro_crew.dashboard import card_send, chat_yolo, deny_override
from kiro_crew.dashboard.handlers import workflows as workflow_routes
from kiro_crew.dashboard.workflow_session_port import WorkflowSessionPort
from kiro_crew.dashboard.workflow_step_mode import current_launch, launch_on_arrival
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent
from kiro_crew.security import deny_scope, soft_confirm
from kiro_crew.subagent import SubagentInfo
from kiro_crew.testing.wait import async_wait_until
from kiro_crew.workflows.registry import ACTIVE_STATUSES
from kiro_crew.workflows.service import WorkflowService

CHAT, CRON, PAGE = "dashboard:chat-1", "cron:job-1", "dashboard:ui"
_LIMIT = "its rule to ask before a shell command"
_ROUTED = {"raw_params_trusted": True, "shell_classified": True}
_SCRIPT = (
    'META = {"name": "one-step", "description": "d", "phases": []}\n'
    "async def workflow(ctx):\n"
    "    return await ctx.agent('do it')\n"
)

_START_ROUTES = (
    "api_workflow_definition_run",
    "api_workflow_run",
    "api_workflow_run_intent",
    "api_workflow_run_rerun",
)

both_executors = pytest.mark.parametrize("pooled", [True, False], ids=["pool", "per_call"])
both_modes = pytest.mark.parametrize("mode", ["trust", "yolo"])
posix_only = pytest.mark.skipif(os.name != "posix", reason="no masked child exists on Windows")


class _Provider:
    """A step's backend: streams *script*, and a callable in it runs as the turn does."""

    supports_steer = False

    def __init__(self, script: list[LLMEvent | Callable[[], object]]) -> None:
        self._script = script
        self.approved: dict[str, frozenset[str]] = {}
        self.rejected: list[str] = []

    async def approve_tool(
        self, request_id: Any, deny_waivers: frozenset[str] = frozenset()
    ) -> bool:
        self.approved[str(request_id)] = deny_waivers
        return True

    async def reject_tool(self, request_id: Any, **_kwargs: Any) -> None:
        self.rejected.append(str(request_id))

    def set_delete_delay(self, _seconds: float) -> None:
        return None

    async def stream(self, _message: str, **_kwargs: Any):
        for item in self._script:
            if isinstance(item, LLMEvent):
                yield item
            else:
                item()
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="done")
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")


class _Sessions:
    def __init__(self) -> None:
        self.script: list[LLMEvent | Callable[[], object]] = []
        self.providers: list[_Provider] = []

    async def get_or_create(self, _key: str, **_kwargs: Any) -> tuple[_Provider, bool, bool]:
        self.providers.append(_Provider(self.script))
        return self.providers[-1], True, False

    def release(self, _key: str, *, cleanup: bool = False) -> None:
        return None

    async def destroy(self, _key: str) -> None:
        return None


class Host:
    """One gateway: a chat on a mode with a turn running, and its workflow service."""

    def __init__(self, tmp_path: Any, monkeypatch: Any, *, pooled: bool = False) -> None:
        self.state, _client = _make_state(tmp_path)
        self.slot = self.state._slots["chat-1"] = _busy(_make_slot("chat-1"))
        self.state.subagents = None
        self._monkeypatch = monkeypatch
        self.pooled = pooled
        self.owner_turn()
        self.boot()

    def boot(self) -> None:
        """A gateway process: a workflow service and a port that remember nothing."""
        self.sessions = _Sessions()
        self.service = WorkflowService(
            sessions=self.sessions,
            persist=False,
            pool_agents=self.pooled,
            session_port=WorkflowSessionPort(self.state),
        )
        self.state.workflow_service = self.service

    def owner_turn(self) -> None:
        self.slot._turn_user_sent = self.slot._turn_owner_sent = True
        self.slot._turn_mode_opener = True

    def outside_turn(self, **marks: Any) -> None:
        """A turn that does not follow the chat's mode runs in the chat."""
        self.slot._turn_owner_sent = self.slot._turn_mode_opener = False
        for name, value in marks.items():
            setattr(self.slot, name, value)

    def mode(self, mode: str) -> None:
        self.slot._trust = mode == "trust"
        if mode == "yolo":
            self.state.enable_yolo()
        if mode == "chat_yolo":
            self._monkeypatch.setattr(chat_yolo, "any_live", lambda: True)
            self._monkeypatch.setattr(chat_yolo, "live", lambda session: session == CHAT)

    async def settled(self, started: dict[str, Any]) -> _Provider:
        """The backend of the run *started*'s step, once the run ended."""
        handle = self.service.registry.get(started["run_id"])
        assert handle is not None
        await async_wait_until(
            lambda: handle.status not in ACTIVE_STATUSES, describe=lambda: f"run {handle.status}"
        )
        return self.sessions.providers[-1]

    async def run(self, *script: Any, key: str = CHAT) -> _Provider:
        self.sessions.script = list(script)
        return await self.settled(await self.service.start(_SCRIPT, session_key=key, author=key))


@pytest.fixture(autouse=True)
def _an_owner_alone(_floor_monkeypatch):
    """No teammate, no policy, every built-in deny rule on, and waivers that audit."""
    _floor_monkeypatch.setattr(
        "kiro_crew.security.pinned_builtin_command_ids_for_snapshot", lambda: set()
    )
    _floor_monkeypatch.setattr("kiro_crew.dashboard.deny_override._overlay_patterns", lambda: set())
    _floor_monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: False)
    _floor_monkeypatch.setattr(
        "kiro_crew.security.deny_gate._emit_deny_exception_event", lambda *_a, **_k: True
    )
    keystone_with_builtins_on(_floor_monkeypatch)
    soft_confirm.reset_cache()
    yield
    soft_confirm.reset_cache()


@pytest.fixture
def host(tmp_path, monkeypatch) -> Host:
    return Host(tmp_path, monkeypatch)


def _calls(*commands: str) -> list[LLMEvent]:
    return [shell(number, command, **_ROUTED) for number, command in enumerate(commands, 1)]


# ── A run the chat's own turn started ──


@both_executors
@pytest.mark.parametrize("mode", ["yolo", "chat_yolo"])
@pytest.mark.asyncio
async def test_a_steps_denied_commands_pass_under_the_chats_yolo(
    tmp_path, monkeypatch, pooled, mode
):
    """The gateway's YOLO and the chat's own alike; a rule held for a person refuses."""
    host = Host(tmp_path, monkeypatch, pooled=pooled)
    host.mode(mode)
    step = await host.run(*_calls(CHMOD, TEARDOWN, MKFS, f"{CHMOD} && {MKFS}"))
    assert list(step.approved) == ["req-1", "req-2"]
    assert step.rejected == ["req-3", "req-4"]
    # The transport floor judges the call again with the same keys.
    assert all(step.approved.values())
    assert MKFS_KEY not in step.approved["req-1"]


@both_executors
@pytest.mark.asyncio
async def test_a_step_under_trust_passes_only_what_the_owner_allowed_in_the_chat(
    tmp_path, monkeypatch, pooled
):
    host = Host(tmp_path, monkeypatch, pooled=pooled)
    host.mode("trust")
    calls = _calls(CHMOD, CHMOD_ETC, TEARDOWN, MKFS)
    assert (await host.run(*calls)).approved == {}

    host.slot._session_approvals = {"deny:permissions"}
    step = await host.run(*calls)
    assert list(step.approved) == ["req-1", "req-2"]
    assert step.rejected == ["req-3", "req-4"]


@pytest.mark.parametrize("mode", ["trust", "yolo"])
@pytest.mark.asyncio
async def test_a_step_passes_a_rule_the_policy_holds_once_the_owner_allowed_it(
    host, monkeypatch, mode
):
    """A policy's YOLO stop leaves the rule to the owner's own yes, in the chat and its
    steps alike; a rule it pins stays refused."""
    rule = "local-destructive-chmod-777"
    monkeypatch.setattr(
        deny_scope, "policy_min_stop", lambda key: "yolo" if key == rule else "normal"
    )
    host.mode(mode)
    assert (await host.run(*_calls(CHMOD))).approved == {}
    host.slot._session_approvals = {f"deny-rule:{rule}"}
    assert list((await host.run(*_calls(CHMOD))).approved) == ["req-1"]
    monkeypatch.setattr(
        "kiro_crew.security.pinned_builtin_command_ids_for_snapshot", lambda: {rule}
    )
    assert (await host.run(*_calls(CHMOD))).approved == {}


@pytest.mark.asyncio
async def test_a_rule_allowed_for_the_session_passes_under_trust_unless_held(host):
    """The override card's own Allow for this session, given before the chat went on Trust."""
    host.mode("trust")
    host.slot._deny_waivers = {"terraform destroy.*", MKFS_KEY}
    step = await host.run(*_calls(TEARDOWN, MKFS))
    assert list(step.approved) == ["req-1"]


@both_executors
@pytest.mark.asyncio
async def test_a_step_under_trust_passes_a_rule_that_asks_only_below_trust(
    tmp_path, monkeypatch, pooled
):
    keystone_with_builtins_on(monkeypatch, scope={"local-destructive-chmod-777": "normal"})
    host = Host(tmp_path, monkeypatch, pooled=pooled)
    host.mode("trust")
    assert list((await host.run(*_calls(CHMOD))).approved) == ["req-1"]


def test_a_run_going_on_keeps_its_launch_however_many_start_after_it(host):
    launches = host.service._session_port.launches
    launch = launches.read(CHAT)
    going_on = launches.bind("run-first", launch, AsyncMock())
    del launch
    for number in range(300):
        launches.bind(f"run-{number}", launches.read(CHAT), AsyncMock())
    assert launches.read("wf:run-first:0").session_key == CHAT
    del going_on
    gc.collect()
    assert launches.read("wf:run-first:0").session_key == "wf:run-first:0"


@pytest.mark.asyncio
async def test_a_step_of_a_chat_on_neither_mode_keeps_the_refusal(host):
    host.slot._session_approvals = {"deny:permissions"}
    step = await host.run(*_calls(CHMOD, "ls"))
    assert list(step.approved) == ["req-2"]


@both_modes
@pytest.mark.asyncio
async def test_a_held_bot_limit_on_a_step(host, monkeypatch, mode):
    monkeypatch.setattr(mate_held_rules, "held_for", lambda *_a, **_k: [_LIMIT])
    host.mode(mode)
    assert list((await host.run(*_calls("ls"))).approved) == (["req-1"] if mode == "yolo" else [])
    host.slot._session_approvals = {f"limit:{_LIMIT}"}
    assert list((await host.run(*_calls("ls"))).approved) == ["req-1"]


@both_modes
@pytest.mark.asyncio
async def test_an_irreversible_cloud_command_still_runs_and_is_audited(host, monkeypatch, mode):
    host.mode(mode)
    monkeypatch.setattr(
        "kiro_crew.dashboard.answering_mode._rules_on", MagicMock(return_value=frozenset())
    )
    monkeypatch.setattr("kiro_crew.hooks.load_denied_commands_state", lambda: {"enabled_ids": []})
    audited = AsyncMock()
    monkeypatch.setattr(soft_confirm, "audit_unattended", audited)
    assert list((await host.run(*_calls(EC2_ONE))).approved) == ["req-1"]
    audited.assert_awaited_once()


@posix_only
@both_executors
@both_modes
@pytest.mark.asyncio
@pytest.mark.usefixtures("temp_data_home", "fake_aws")
async def test_a_first_aws_use_is_the_modes_and_covers_the_steps_session_alone(
    tmp_path, monkeypatch, pooled, mode
):
    host = Host(tmp_path, monkeypatch, pooled=pooled)
    refused = await host.run(event_from_wire())
    assert refused.approved == {} and len(refused.rejected) == 1

    host.mode(mode)
    event = event_from_wire()
    answered = MagicMock(wraps=hold.answered_by)
    monkeypatch.setattr(hold, "answered_by", answered)
    step = await host.run(event)
    assert len(step.approved) == 1 and step.rejected == []
    answered.assert_called_once_with(event, mode)
    assert aws_state._confirms == {}


@pytest.mark.asyncio
async def test_the_mode_is_read_on_each_call(host):
    host.mode("trust")
    host.slot._session_approvals = {"deny:permissions"}
    first, second = _calls(CHMOD, CHMOD_ETC)
    step = await host.run(first, lambda: host.mode("normal"), second)
    assert list(step.approved) == ["req-1"] and step.rejected == ["req-2"]


# ── Who started the run ──


@pytest.mark.parametrize(
    "marks",
    [
        pytest.param({}, id="teammate"),
        pytest.param({"_turn_channel_origin": True}, id="channel"),
        pytest.param({"_turn_foreign_steered": True}, id="steered"),
        pytest.param({"_turn_mode_opener": True, "_turn_run_from_channel": True}, id="run_end"),
        pytest.param({"_app": "made-up-app"}, id="app_chat"),
    ],
)
@pytest.mark.parametrize("mode", ["trust", "yolo", "chat_yolo"])
@pytest.mark.asyncio
async def test_a_run_an_outside_turn_started_follows_nothing(host, monkeypatch, marks, mode):
    """Not the chat's Trust, not its YOLO or the gateway's, and nothing the owner allowed."""
    monkeypatch.setattr(mate_held_rules, "held_for", lambda event, **_k: _held_only_for_ls(event))
    host.outside_turn(**marks)
    host.mode(mode)
    host.slot._session_approvals = {"deny:permissions", f"limit:{_LIMIT}"}
    step = await host.run(*_calls(CHMOD, "ls"))
    assert step.approved == {} and step.rejected == ["req-1", "req-2"]


def _held_only_for_ls(event: Any) -> list[str]:
    return [_LIMIT] if '"ls"' in (event.tool_input or "") else []


@pytest.mark.asyncio
async def test_a_run_a_cards_turn_started_follows_nothing(host):
    host.mode("yolo")
    with card_send.card_turn(CHAT):
        step = await host.run(*_calls(CHMOD))
    assert step.approved == {}


@pytest.mark.parametrize(
    ("key", "own", "answered"),
    [
        (CRON, True, True),
        # A Slack reply under the job's post runs on the job's session too.
        (CRON, False, False),
        (PAGE, False, True),
        ("", False, True),
        ("slack:made-up-thread", False, False),
        ("dashboard:closed-chat", False, False),
        ("wf-pool:wf_none:0", False, False),
    ],
)
@pytest.mark.asyncio
async def test_a_run_no_chats_turn_started_takes_the_gateways_yolo_alone(
    host, monkeypatch, key, own, answered
):
    """A cron job's run and the Workflows page's; never a channel conversation's, nor one
    whose starter this gateway cannot name. The chat's own modes reach none of them."""
    monkeypatch.setattr(run_mode, "own_turn", lambda session: own and session == CRON)
    host.mode("trust")
    host.slot._session_approvals = {"deny:permissions"}
    assert (await host.run(*_calls(CHMOD), key=key)).approved == {}
    host.mode("yolo")
    assert bool((await host.run(*_calls(CHMOD, MKFS), key=key)).approved) is answered


@pytest.mark.asyncio
async def test_an_apps_run_takes_no_mode(host):
    """``ctx.workflows`` starts it under the app's execution context, whatever chat is named."""
    host.mode("yolo")
    host.sessions.script = _calls(CHMOD)
    execution = workflow_memory.capture_execution()
    started = await host.service.start(
        _SCRIPT,
        session_key=CHAT,
        execution_context=dataclasses.replace(execution, app="made-up-app"),
    )
    assert (await host.settled(started)).approved == {}


@pytest.mark.parametrize(
    ("root", "follows", "mode", "passes"),
    [
        (CHAT, True, "chat_yolo", True),
        (CHAT, False, "yolo", False),
        (CRON, True, "yolo", True),
        (CRON, False, "yolo", False),
        ("slack:made-up-thread", False, "yolo", False),
    ],
)
@pytest.mark.asyncio
async def test_a_run_a_sub_agent_started_follows_as_the_sub_agent_does(
    host, root, follows, mode, passes
):
    info = SubagentInfo(id="a1", task="t", parent_session_key=root, root_session_key=root)
    info._deny_follows_chat_mode = follows
    host.state.subagents = MagicMock(_agents={"a1": info})
    host.mode(mode)
    step = await host.run(*_calls(CHMOD), key="subagent:a1")
    assert bool(step.approved) is passes


# ── When the decision is read ──


class _Request(dict):
    """A start route's request: what the auth middleware wrote, the app and its headers."""

    app: dict[str, Any]
    headers: dict[str, str]


def _request(host: Host, session: str, **auth: Any) -> _Request:
    request = _Request(auth)
    request.app, request.headers = {"state": host.state}, {"X-Session-Key": session}
    return request


@pytest.mark.parametrize("starter", ["owner", "outside"])
@pytest.mark.asyncio
async def test_the_start_reads_the_turn_that_asked_not_the_next_one(host, monkeypatch, starter):
    """The turn ends, and another opens, while the start awaits its memory scope."""
    host.mode("yolo")
    if starter == "outside":
        host.outside_turn()
    real = workflow_memory.capture_admission_execution

    async def _the_turn_ends(*args: Any, **kwargs: Any) -> Any:
        (host.outside_turn if starter == "owner" else host.owner_turn)()
        return await real(*args, **kwargs)

    monkeypatch.setattr(workflow_memory, "capture_admission_execution", _the_turn_ends)
    step = await host.run(*_calls(CHMOD))
    assert bool(step.approved) is (starter == "owner")


@pytest.mark.parametrize("starter", ["owner", "outside"])
@pytest.mark.asyncio
async def test_the_start_route_reads_the_turn_that_asked_when_the_request_arrives(host, starter):
    """The turn ends, and another opens, while the route reads the request."""
    host.mode("yolo")
    if starter == "outside":
        host.outside_turn()
    host.sessions.script = _calls(CHMOD)

    @launch_on_arrival
    async def _route(_request: Any) -> dict[str, Any]:
        (host.outside_turn if starter == "owner" else host.owner_turn)()
        return await host.service.start(_SCRIPT, session_key=CHAT, author=CHAT)

    step = await host.settled(await _route(_request(host, CHAT, internal_auth=True)))
    assert bool(step.approved) is (starter == "owner")


@pytest.mark.parametrize("who", ["owner", "teammate"])
@pytest.mark.asyncio
async def test_a_run_that_ends_lends_its_start_request_to_no_later_turn(host, who):
    """A run's end opens a turn in the context its start request was served in; a workflow
    started there is that turn's, whoever asked for the one that ended."""
    host.mode("yolo")
    host.sessions.script = _calls(CHMOD)
    first = await host.service.start(_SCRIPT, session_key=CHAT, author=CHAT)
    await host.settled(first)
    later: list[asyncio.Task[dict[str, Any]]] = []

    def _on_done(_run_id: str, _snapshot: dict[str, Any]) -> None:
        if not later:
            (host.outside_turn if who == "owner" else host.owner_turn)()
            start = host.service.start(_SCRIPT, session_key=CHAT, author=CHAT)
            later.append(asyncio.create_task(start))

    host.service.registry.set_on_done(_on_done)

    @launch_on_arrival
    async def _route(_request: Any) -> dict[str, Any]:
        if who == "teammate":
            return await host.service.rerun_subtree(first["run_id"], caller_session="", owner=True)
        return await host.service.start(_SCRIPT, session_key=CHAT, author=CHAT)

    auth = {"internal_auth": True} if who == "owner" else {"app": "", "user": "p_made_up"}
    await _route(_request(host, CHAT, **auth))
    await async_wait_until(lambda: later, describe=lambda: "the run's end")
    step = await host.settled(await later[0])
    assert bool(step.approved) is (who == "teammate")


@pytest.mark.parametrize("named", [CHAT, PAGE, ""], ids=["the_owners_chat", "page", "no_session"])
@pytest.mark.parametrize("rerun", [False, True], ids=["start", "rerun"])
@pytest.mark.parametrize("who", ["owner", "teammate"])
@pytest.mark.asyncio
async def test_a_teammates_start_from_the_dashboard_takes_no_mode_of_the_owners(
    host, named, rerun, who
):
    """A Shared Crew teammate passes the owner gate and names any session in the header."""
    host.mode("yolo")
    host.sessions.script = _calls(CHMOD)
    first = await host.service.start(_SCRIPT, session_key=CHAT, author=CHAT)
    await host.settled(first)

    @launch_on_arrival
    async def _route(_request: Any) -> dict[str, Any]:
        if rerun:
            return await host.service.rerun_subtree(
                first["run_id"], caller_session=named, owner=True
            )
        return await host.service.start(_SCRIPT, session_key=named, author=named)

    user = "local-app" if who == "owner" else "p_made_up"
    step = await host.settled(await _route(_request(host, named, app="", user=user)))
    assert bool(step.approved) is (who == "owner")


@pytest.mark.parametrize("starter", ["owner", "outside"])
@pytest.mark.asyncio
async def test_a_sub_agent_a_step_spawns_follows_as_the_step_does(host, starter):
    host.mode("yolo")
    if starter == "outside":
        host.outside_turn()
    started = await host.service.start(_SCRIPT, session_key=CHAT, author=CHAT)
    follows = deny_override.spawned_child_follows_chat_mode(host.state, f"wf:{started['run_id']}:0")
    await host.settled(started)
    assert follows is (starter == "owner")


@pytest.mark.parametrize("route", _START_ROUTES)
def test_every_route_that_starts_a_run_reads_its_launch_on_arrival(route):
    assert getattr(workflow_routes, route).__wrapped__.__name__ == route


@pytest.mark.parametrize("starter", ["owner", "outside"])
@pytest.mark.asyncio
async def test_the_owners_rerun_follows_as_the_run_it_repeats_did(host, starter):
    """The click is no turn of the chat, whatever turn runs there when it is made."""
    host.mode("yolo")
    if starter == "outside":
        host.outside_turn()
    host.sessions.script = _calls(CHMOD)
    first = await host.service.start(_SCRIPT, session_key=CHAT, author=CHAT)
    await host.settled(first)
    (host.outside_turn if starter == "owner" else host.owner_turn)()

    rerun = await host.service.rerun_subtree(first["run_id"], caller_session=PAGE, owner=True)
    assert bool((await host.settled(rerun)).approved) is (starter == "owner")


@pytest.mark.asyncio
async def test_a_run_repeated_after_a_gateway_restart_follows_nothing(host):
    host.mode("yolo")
    host.sessions.script = _calls(CHMOD)
    first = await host.service.start(_SCRIPT, session_key=CHAT, author=CHAT)
    await host.settled(first)
    handle = host.service.registry.get(first["run_id"])

    host.boot()
    host.sessions.script = _calls(CHMOD)
    await host.service.registry.register_async(handle, persist=False)
    rerun = await host.service.rerun_subtree(first["run_id"], caller_session=PAGE, owner=True)
    assert (await host.settled(rerun)).approved == {}


@pytest.mark.asyncio
async def test_another_sessions_rerun_follows_that_session(host):
    """An agent's rerun is a run of the turn that asked, not of the run it repeats."""
    host.mode("yolo")
    host.sessions.script = _calls(CHMOD)
    first = await host.service.start(_SCRIPT, session_key=CHAT, author=CHAT)
    await host.settled(first)
    host.outside_turn()
    rerun = await host.service.rerun_subtree(first["run_id"], caller_session=CHAT)
    assert (await host.settled(rerun)).approved == {}


@pytest.mark.parametrize("starter", ["owner", "outside"])
@pytest.mark.asyncio
async def test_a_run_a_step_starts_follows_as_its_own_run_does(host, starter):
    host.mode("yolo")
    if starter == "outside":
        host.outside_turn()
    first = await host.service.start(_SCRIPT, session_key=CHAT, author=CHAT)
    await host.settled(first)
    step = await host.run(*_calls(CHMOD), key=f"wf:{first['run_id']}:0")
    assert bool(step.approved) is (starter == "owner")


@pytest.mark.asyncio
async def test_a_launch_reaches_its_steps_turn_and_nothing_else(host):
    seen: list[Any] = []
    host.sessions.script = [lambda: seen.append(current_launch())]
    started = await host.service.start(_SCRIPT, session_key=CHAT, author=CHAT)
    assert current_launch() is None
    await host.settled(started)
    assert [launch.session_key for launch in seen] == [CHAT]
    assert await asyncio.create_task(_read_launch()) is None


async def _read_launch() -> Any:
    return current_launch()
