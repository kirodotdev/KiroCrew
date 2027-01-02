"""What Trust and YOLO answer for a sub-agent and for a cron run: the rule table's other half.

``test_trust_yolo_rule_table.py`` holds the table and the chats. Here a spawned sub-agent
is judged by the run's real permission ladder (``RunEventCoordinator._permission_policy``)
with the gateway's real approver behind it, under a chat and under a cron job; and a cron
job fires through the gateway's real callback with a scripted provider.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aws_vend_fakes import (  # noqa: F401 - fixtures
    event_from_wire,
    fake_aws_fixture,
    temp_data_home_fixture,
)
from dashboard_approval_helpers import _make_slot, _make_state
from denied_builtins_on import keystone_with_builtins_on, manager_with_builtins_on
from slack_gateway_cron_exec_coverage_helpers import (
    _cron_message_cb,
    _job,
    _make_orchestrator,
    _message_arm_sessions,
)
from test_aws_vend_access_tool import ARGS
from test_aws_vend_access_tool import _ask as _hand_to_transport
from test_aws_vend_access_tool import _client as _transport
from test_deny_session_override import _scripted_gate
from test_slack_approval_requester import _gateway
from test_tool_permission import RecordingWire, _low_fidelity_event
from test_trust_yolo_rule_table import (
    CHMOD,
    CHMOD_ETC,
    CHMOD_KEY,
    DEV_TCP,
    EC2_ONE,
    EC2_TWO,
    FOR_THE_SESSION,
    MKFS,
    MKFS_KEY,
    S3_ONE,
    TEARDOWN,
    TEARDOWN_KEY,
    deny_rules_verdict,
    shell,
)

from kiro_crew import mate_held_rules
from kiro_crew.agent_sdk.spec_hooks import TurnSpecHooks
from kiro_crew.aws_vend import access
from kiro_crew.cron_service import run_mode
from kiro_crew.dashboard import answering_mode, chat_handlers, cron_deny_allow
from kiro_crew.dashboard.deny_override import (
    DENY_OVERRIDE_META_KEY,
    DENY_OVERRIDE_ONCE,
    DENY_OVERRIDE_SESSION,
)
from kiro_crew.dashboard.handlers import browser_card_ask
from kiro_crew.dashboard.interaction_coordinator import ApprovalCoordinator
from kiro_crew.dashboard.session_approvals import (
    CARD_META_KEY,
    ONCE_ONLY_META_KEY,
    SESSION_ONLY_META_KEY,
    kinds_of,
    note_session_yes,
)
from kiro_crew.dashboard.workflow_session_port import WorkflowSessionPort
from kiro_crew.dashboard.workflow_step_mode import RunLaunch
from kiro_crew.hooks import HookManager, ToolHookResult
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent
from kiro_crew.safety_override import SafetyOverride, safety_override
from kiro_crew.security import soft_confirm
from kiro_crew.slack import gateway as gw
from kiro_crew.subagent import SubagentInfo, SubagentManager
from kiro_crew.subagent_backend_guards import BackendGuardHold
from kiro_crew.testing.wait import async_wait_until, await_until, finished
from kiro_crew.tool_permission import Ask, Settled, settle

pytestmark = pytest.mark.usefixtures(
    "close_subagent_managers", "healthy_host_memory", "ample_host_free_memory"
)

CHAT, CRON = "dashboard:chat-1", "cron:job-1"
#: A step of the workflow run ``run-1``.
STEP = "wf:run-1:0"
_LIMIT = "its rule to ask before a shell command"
#: A child's request whose arguments its transport routed: judged like the agent's own.
_ROUTED = {"raw_params_trusted": True, "shell_classified": True}

both_modes = pytest.mark.parametrize("mode", ["trust", "yolo"])
posix_only = pytest.mark.skipif(os.name != "posix", reason="no masked child exists on Windows")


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


# ── A spawned sub-agent ──


class _Wire(RecordingWire):
    """A wire whose client takes deny waivers, as every shipped transport's does."""

    class client:  # noqa: N801 -- read as an attribute, never made
        @staticmethod
        async def approve_tool(request_id: str, deny_waivers: frozenset[str] = frozenset()) -> bool:
            raise AssertionError("the ladder answers on the wire")


@dataclass
class Run:
    """One sub-agent run, and the cards its chat (or the approvals page) showed for it."""

    state: Any
    policy: Any
    info: SubagentInfo
    slot: Any = None
    log: list[Any] = field(default_factory=list)
    cards: list[dict[str, Any]] = field(default_factory=list)
    #: The deny-rule keys the last call's approval carried to the transport.
    waived: frozenset[str] = frozenset()
    #: Builds the policy again, as an agent switch does.
    rebuilt: Callable[[], Any] | None = None

    async def call(
        self, event: LLMEvent, answer: str | Callable[[], str] | None = "rejected"
    ) -> Settled:
        """Settle *event*; each card it shows is recorded and answered with *answer*, or
        with what it returns for that card (``None`` leaves it waiting)."""
        ask = Ask(event, _Wire(self.log), f"subagent:{self.info.id}")
        task = asyncio.ensure_future(settle(ask, self.policy))
        pending = self.state._pending_approvals
        answered: set[str] = set()
        while not task.done():
            await async_wait_until(
                lambda: task.done() or bool(pending.keys() - answered),
                describe=lambda: f"{event.title!r} neither settled nor asked",
            )
            for approval in pending.keys() - answered:
                answered.add(approval)
                self.cards.append(dict(pending[approval]))
                if answer is None:
                    continue
                self.answer(approval, answer() if callable(answer) else answer)
        settled = await await_until(task, what="the call being settled")
        self.waived = ask.deny_waivers
        return settled

    def answer(self, approval: str, said: str) -> None:
        """Give the waiting card *approval* the answer *said*."""
        if ApprovalCoordinator.resolve_state_override(self.state, approval, said):
            return
        if said == FOR_THE_SESSION:
            note_session_yes(self.state._approval_futures[approval])
        self.state.resolve_state_approval(approval, said != "rejected")


@pytest.fixture
def run_under(tmp_path, monkeypatch):
    """Build a :class:`Run` under a chat or a cron job on a mode.

    With *in_step*, a step of a workflow run that *root* started spawned it. *slack* is
    the owner's Slack, where the gateway posts a copy of each card.
    """

    def _build(
        root: str,
        mode: str,
        *,
        follows: bool = True,
        gate: Callable[..., Any] = deny_rules_verdict,
        in_step: bool = False,
        slack: Any = None,
        forwarded: bool = False,
    ) -> Run:
        state, _client = _make_state(tmp_path)
        slot = None
        if root == CHAT:
            slot = state._slots["chat-1"] = _make_slot("chat-1", trust=mode == "trust")
        if mode == "yolo":
            state.enable_yolo()
        if root == CRON:
            run_mode.begin(CRON, lambda: "auto" if mode == "trust" else "")
        gateway = _gateway()
        gateway.slack, gateway.dashboard_state, gateway.sessions = slack, state, state.sessions
        state.sessions.get_approval_policy = MagicMock(
            return_value="auto" if mode == "trust" else ""
        )
        manager = SubagentManager(
            sessions=state.sessions,
            ctx_builder=None,
            on_tool_approval=gateway._interactive_approval("subagent"),
        )
        manager.spawn_dashboard_state = state
        parent = STEP if in_step else root
        info = SubagentInfo(id="a1", task="t", parent_session_key=parent)
        info._deny_follows_chat_mode, info._jobs_own = follows, root == CRON and follows
        # What the parent session stores for its sub-agents while it is on Trust; a
        # workflow's step stores nothing.
        inherited = "auto" if mode == "trust" and not in_step else ""
        port = WorkflowSessionPort(state)
        port.launches.bind("run-1", RunLaunch(state, root, follows), AsyncMock())
        state.workflow_service = SimpleNamespace(_session_port=port)
        info._approval_lineage = ((root, 0),) if inherited else None
        if forwarded:  # the spawn named "auto" itself, which has no lineage
            info.approval_mode, info._approval_lineage = "auto", ()
        manager._agents["a1"] = info
        state.subagents = manager
        log: list[Any] = []
        sel = MagicMock()
        sel.log_tool_invocation.side_effect = lambda **row: log.append(("row", row))
        rebuilt = functools.partial(
            manager._run_events._permission_policy,
            info,
            spec=TurnSpecHooks([], None, False, False),
            parent_policy=inherited,
            ask_key=parent,
            consult=gate,
            sel=lambda: sel,
            log=logging.getLogger("kiro_crew.subagent"),
        )
        monkeypatch.setattr("kiro_crew.slack.handler.get_dashboard_state", lambda: state)
        return Run(state, rebuilt(), info, slot, log, rebuilt=rebuilt)

    return _build


@pytest.mark.parametrize("root", [CHAT, CRON])
@both_modes
@pytest.mark.asyncio
async def test_a_sub_agents_ordinary_call_and_browser_script_ask_nobody(run_under, root, mode):
    run = run_under(root, mode)
    settled = await run.call(shell(1, "ls", **_ROUTED))
    assert settled.approved and run.cards == []
    for op in sorted(browser_card_ask.OPS):
        assert browser_card_ask.trusts_all_tools(run.state, "subagent:a1", op) is True


@both_modes
@pytest.mark.asyncio
async def test_a_sub_agent_of_a_workflows_step_follows_the_chat_that_started_the_run(
    run_under, mode
):
    run = run_under(CHAT, mode, in_step=True)
    assert (await run.call(shell(1, "ls", **_ROUTED))).approved and run.cards == []
    for key in ("subagent:a1", STEP):
        assert browser_card_ask.trusts_all_tools(run.state, key, "js") is True
    denied = await run.call(shell(2, CHMOD, **_ROUTED), DENY_OVERRIDE_SESSION)
    again = await run.call(shell(3, CHMOD_ETC, **_ROUTED))
    assert denied.approved and again.approved
    assert len(run.cards) == (1 if mode == "trust" else 0)


@pytest.mark.parametrize(
    "root, mode, follows",
    [(CHAT, "normal", True), (CHAT, "trust", False), (CHAT, "yolo", False), (CRON, "normal", True)],
)
@pytest.mark.asyncio
async def test_no_mode_answers_for_a_step_or_its_sub_agent_where_none_answers_the_starter(
    run_under, root, mode, follows
):
    run = run_under(root, mode, follows=follows, in_step=True)
    for key in ("subagent:a1", STEP):
        assert browser_card_ask.trusts_all_tools(run.state, key, "js") is False
    denied = await run.call(shell(1, CHMOD, **_ROUTED))
    assert not denied.approved


@pytest.mark.asyncio
async def test_yolo_reaches_a_step_of_a_scheduled_jobs_workflow_and_its_sub_agent(run_under):
    run = run_under(CRON, "yolo", in_step=True)
    for key in ("subagent:a1", STEP):
        assert browser_card_ask.trusts_all_tools(run.state, key, "js") is True
    assert (await run.call(shell(1, CHMOD, **_ROUTED))).approved and run.cards == []


@pytest.mark.parametrize("launch, reply", [(True, ""), (False, "yolo")], ids=["launch", "picked"])
def test_a_slack_reply_under_a_job_takes_no_yolo_the_gateway_was_launched_with(
    monkeypatch, launch, reply
):
    grant = SimpleNamespace(is_cli_launch=launch)
    monkeypatch.setattr("kiro_crew.safety_override.safety_override", lambda: grant)
    state = SimpleNamespace(is_yolo_active=lambda: True, yolo_reaches=lambda _slot: True)
    assert answering_mode.of_session(state, CRON).mode == reply
    run_mode.begin(CRON, lambda: "")  # the job's own turn
    assert answering_mode.of_session(state, CRON).mode == "yolo"


@pytest.mark.parametrize(
    "app, steered, forwarded",
    [("", False, False), ("", True, False), ("", False, True), ("", True, True)]
    + [("made-up", False, True), ("made-up", True, True)],
)
@pytest.mark.asyncio
async def test_a_job_switched_off_trust_ends_the_auto_its_run_holds(
    run_under, app, steered, forwarded
):
    run = run_under(CRON, "trust", forwarded=forwarded)
    run.info.app = app
    if steered:  # by a turn that does not follow the job, and then its agent switches
        run.info._deny_follows_chat_mode = False
        assert run.rebuilt is not None
        run.policy = run.rebuilt()
    assert (await run.call(shell(1, "ls", **_ROUTED))).approved and run.cards == []
    run_mode.begin(CRON, lambda: "")
    assert not (await run.call(shell(2, "ls", **_ROUTED))).approved and len(run.cards) == 1


@pytest.mark.asyncio
async def test_a_job_switched_off_trust_ends_it_for_the_sub_agent_it_started(run_under):
    """Its session still stores the "auto" the run started with."""
    run = run_under(CRON, "trust")
    assert (await run.call(shell(1, "ls", **_ROUTED))).approved and run.cards == []
    assert browser_card_ask.trusts_all_tools(run.state, "subagent:a1", "js") is True
    run_mode.begin(CRON, lambda: "")
    assert browser_card_ask.trusts_all_tools(run.state, "subagent:a1", "js") is False
    assert not (await run.call(shell(2, "ls", **_ROUTED))).approved and len(run.cards) == 1


@pytest.mark.asyncio
async def test_no_mode_answers_for_a_sub_agent_of_a_workflow_run_this_process_does_not_know(
    run_under,
):
    run = run_under(CHAT, "yolo", in_step=True)
    run.info.parent_session_key = "wf:run-0:0"
    for key in ("subagent:a1", "wf:run-0:0"):
        assert browser_card_ask.trusts_all_tools(run.state, key, "js") is False


@pytest.mark.parametrize("root", [CHAT, CRON])
@pytest.mark.asyncio
async def test_a_sub_agents_browser_script_asks_on_neither_mode(run_under, root):
    run = run_under(root, "normal")
    assert browser_card_ask.trusts_all_tools(run.state, "subagent:a1", "js") is False


@pytest.mark.parametrize("root", [CHAT, CRON])
@both_modes
@posix_only
@pytest.mark.asyncio
@pytest.mark.usefixtures("temp_data_home", "fake_aws")
async def test_a_sub_agents_first_aws_use_asks_nobody(run_under, tmp_path, monkeypatch, root, mode):
    audit = MagicMock()
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: audit)
    run = run_under(root, mode)
    event, options = event_from_wire(with_options=True)
    settled = await run.call(event)
    assert settled.approved and run.cards == []
    transport, _sent = _transport(tmp_path / "harness", session="subagent:a1")
    _hand_to_transport(transport, event, options)
    assert await transport.approve_tool(42) is True
    assert (await access.answer("subagent:a1", ARGS))["ok"] is True
    resources = audit.log_api_access.call_args.kwargs["resources"]
    assert resources.endswith(f" confirmed_by={mode}")


@both_modes
@pytest.mark.asyncio
async def test_a_sub_agents_dangerous_cloud_command_asks_once_a_service_under_trust_only(
    run_under, mode
):
    run = run_under(CHAT, mode, gate=lambda _event: ToolHookResult.allow())
    settled = [
        await run.call(shell(1, EC2_ONE, **_ROUTED), FOR_THE_SESSION),
        await run.call(shell(2, EC2_TWO, **_ROUTED)),
        await run.call(shell(3, S3_ONE, **_ROUTED)),
    ]
    if mode == "yolo":
        assert run.cards == []
        assert all(one.approved for one in settled)
        return
    assert [card[CARD_META_KEY] for card in run.cards] == ["aws ec2", "aws s3"]
    assert [one.approved for one in settled] == [True, True, False]
    assert kinds_of(run.slot) == {"cloud:aws ec2"}


@pytest.mark.parametrize("command", [EC2_ONE, "ls"], ids=["cloud", "limit"])
@pytest.mark.asyncio
async def test_a_plain_yes_to_a_sub_agents_card_covers_that_one_call(
    run_under, monkeypatch, command
):
    """A saved Always allow, a Trust press, the Subagents panel, an app: none of them said
    the scope, so the same question is asked again."""
    limits = [_LIMIT] if command == "ls" else []
    monkeypatch.setattr(mate_held_rules, "held_for", lambda *_a, **_k: limits)
    run = run_under(CHAT, "trust", gate=lambda _event: ToolHookResult.allow())
    for number in (1, 2):
        assert (await run.call(shell(number, command, **_ROUTED), "approved")).approved
    assert len(run.cards) == 2
    assert kinds_of(run.slot) == frozenset()


@pytest.mark.parametrize(
    ("commands", "said"),
    [
        ((EC2_ONE, EC2_TWO), FOR_THE_SESSION),
        (("ls", "cat notes"), FOR_THE_SESSION),
        ((CHMOD, CHMOD_ETC), DENY_OVERRIDE_SESSION),
    ],
    ids=["cloud", "limit", "deny_rule"],
)
@pytest.mark.asyncio
async def test_a_session_yes_answers_the_same_question_that_already_waits(
    run_under, monkeypatch, commands, said
):
    """Two parallel sub-agents ask at once: the yes to one is the answer to both."""
    limits = [_LIMIT] if commands[0] == "ls" else []
    monkeypatch.setattr(mate_held_rules, "held_for", lambda *_a, **_k: limits)
    gated = {} if commands[0] == CHMOD else {"gate": lambda _event: ToolHookResult.allow()}
    run = run_under(CHAT, "trust", **gated)
    pending = run.state._pending_approvals
    calls = []
    for number, command in enumerate(commands, 1):
        event = shell(number, command, **_ROUTED)
        calls.append(asyncio.ensure_future(run.call(event, answer=None)))
        await async_wait_until(
            lambda number=number: len(pending) == number, describe=lambda: "no card was drawn"
        )
    run.answer(next(iter(pending)), said)
    for call in calls:
        assert (await await_until(call, what="the call being settled")).approved


@pytest.mark.asyncio
async def test_a_wake_the_chat_runs_now_takes_nothing_from_a_run_it_started_before(run_under):
    """The chat runs a job's wake that takes no grant while its sub-agent asks."""
    run = run_under(CHAT, "trust", gate=lambda _event: ToolHookResult.allow())
    run.slot.task = asyncio.get_running_loop().create_future()
    run.slot._turn_job_wake = run.slot._wake_card_wrote = True
    assert (await run.call(shell(1, "ls", **_ROUTED))).approved and run.cards == []
    assert (await run.call(shell(2, EC2_ONE, **_ROUTED), FOR_THE_SESSION)).approved
    assert (await run.call(shell(3, EC2_TWO, **_ROUTED))).approved and len(run.cards) == 1


@pytest.mark.parametrize("scope", ["", "remote-dispatch:ended"], ids=["switched", "expired"])
@pytest.mark.asyncio
async def test_a_session_yes_pressed_after_trust_ended_answers_its_own_card_alone(run_under, scope):
    """A kept yes counts for nothing off Trust, so the other card still asks."""
    run = run_under(CHAT, "trust")
    pending = run.state._pending_approvals
    first = asyncio.ensure_future(run.call(shell(1, CHMOD, **_ROUTED), answer=None))
    await async_wait_until(lambda: len(pending) == 1, describe=lambda: "no first card")
    second = asyncio.ensure_future(run.call(shell(2, CHMOD_ETC, **_ROUTED), answer=None))
    await async_wait_until(lambda: len(pending) == 2, describe=lambda: "no second card")
    one, other = pending
    run.slot._trust, run.slot._trust_scope = False, scope
    run.answer(one, DENY_OVERRIDE_SESSION)
    assert (await await_until(first, what="the call being settled")).approved
    assert list(pending) == [other] and not second.done()
    run.answer(other, "rejected")
    assert not (await await_until(second, what="the call being settled")).approved


@pytest.mark.parametrize("nested", [False, True], ids=["sub_agent", "sub_agent_of_a_sub_agent"])
@pytest.mark.asyncio
async def test_an_expiring_trust_answers_a_sub_agent_only_while_it_lasts(
    run_under, monkeypatch, nested
):
    """A nested run is asked under the chat too (``turn_session._chain_chat_asks``)."""
    run = run_under(CHAT, "normal", gate=lambda _event: ToolHookResult.allow())
    if nested:
        run.info.parent_session_key, run.info.root_session_key = "subagent:kid01", CHAT
    lasts = [True]
    monkeypatch.setattr(SafetyOverride, "is_scope_active", lambda _self, _scope: lasts[0])
    run.slot._trust_scope = "scope:x"
    assert (await run.call(shell(1, "ls", **_ROUTED))).approved and run.cards == []
    lasts[0] = False
    assert not (await run.call(shell(2, "ls", **_ROUTED), answer="rejected")).approved
    assert len(run.cards) == 1


@pytest.mark.asyncio
async def test_a_session_yes_starts_no_sub_agent_held_for_a_backend_guard(run_under, monkeypatch):
    """Two starts wait on one Bot limit, and one would also lose a guard: that one needs its
    own yes, as it does under YOLO."""
    run = run_under(CHAT, "trust", gate=lambda _event: ToolHookResult.allow())
    pending, holds = run.state._pending_approvals, [_LIMIT]
    monkeypatch.setattr(mate_held_rules, "current_held", lambda: tuple(holds))
    plain = asyncio.ensure_future(run.call(shell(1, "ls", **_ROUTED), answer=None))
    await async_wait_until(lambda: len(pending) == 1, describe=lambda: "no card was drawn")
    holds.append(BackendGuardHold("worker", "kas", ("its preToolUse hook",)))
    guarded = asyncio.ensure_future(run.call(shell(2, "ls", **_ROUTED), answer=None))
    await async_wait_until(lambda: len(pending) == 2, describe=lambda: "no second card")
    first, second = pending
    run.answer(first, FOR_THE_SESSION)
    assert (await await_until(plain, what="the call being settled")).approved
    assert second in pending and not guarded.done()
    run.answer(second, "rejected")
    assert not (await await_until(guarded, what="the call being settled")).approved


@pytest.mark.parametrize("held", ["deny_rule", "limit"])
@pytest.mark.asyncio
async def test_a_kept_yes_answers_no_sub_agent_of_a_chat_back_on_normal(
    run_under, monkeypatch, held
):
    limits = [_LIMIT] if held == "limit" else []
    monkeypatch.setattr(mate_held_rules, "held_for", lambda *_a, **_k: limits)
    run = run_under(CHAT, "normal")
    run.slot._session_approvals = {"deny:permissions", f"limit:{_LIMIT}"}
    settled = await run.call(shell(1, CHMOD if held == "deny_rule" else "ls", **_ROUTED))
    assert not settled.approved and len(run.cards) == 1


@pytest.mark.asyncio
async def test_a_plain_yes_leaves_the_same_question_waiting(run_under):
    run = run_under(CHAT, "trust", gate=lambda _event: ToolHookResult.allow())
    pending = run.state._pending_approvals
    first = asyncio.ensure_future(run.call(shell(1, EC2_ONE, **_ROUTED), answer=None))
    await async_wait_until(lambda: len(pending) == 1, describe=lambda: "no card was drawn")
    second = asyncio.ensure_future(run.call(shell(2, EC2_TWO, **_ROUTED), answer=None))
    await async_wait_until(lambda: len(pending) == 2, describe=lambda: "no second card")
    one, other = pending
    run.answer(one, "approved")
    assert (await await_until(first, what="the call being settled")).approved
    assert not second.done() and other in pending
    run.answer(other, "rejected")
    assert not (await await_until(second, what="the call being settled")).approved


@pytest.mark.parametrize("command", ["ls", EC2_ONE], ids=["ordinary", "cloud"])
@pytest.mark.asyncio
async def test_a_steps_sub_agent_follows_its_chat_with_no_slack_to_read_it_from(
    run_under, monkeypatch, command
):
    """The approver finds the chat from the state the manager holds, as the ladder does."""
    run = run_under(CHAT, "trust", in_step=True, gate=lambda _event: ToolHookResult.allow())
    monkeypatch.setattr("kiro_crew.slack.handler.get_dashboard_state", lambda: None)
    for number in (1, 2):
        settled = await run.call(shell(number, command, **_ROUTED), FOR_THE_SESSION)
        assert settled.approved
    assert len(run.cards) == (0 if command == "ls" else 1)


@pytest.mark.parametrize(("command", "covers"), [(EC2_ONE, f"aws ec2, {_LIMIT}"), ("ls", _LIMIT)])
@pytest.mark.asyncio
async def test_the_slack_copy_of_a_sub_agents_card_says_what_a_yes_covers(
    run_under, monkeypatch, command, covers
):
    monkeypatch.setattr(mate_held_rules, "held_for", lambda *_a, **_k: [_LIMIT])
    slack = AsyncMock()
    slack.open_dm.return_value, slack.post_blocks.return_value = "D_OWNER", "1.2"
    run = run_under(CHAT, "trust", gate=lambda _event: ToolHookResult.allow(), slack=slack)
    assert (await run.call(shell(1, command, **_ROUTED), FOR_THE_SESSION)).approved
    [post] = slack.post_blocks.await_args_list
    drawn = json.dumps(post.args[1])
    assert f"Approving covers {covers} for this session." in drawn
    # That yes is the session's one answer there: no Trust button shares the card.
    assert "approve_tool" in drawn and "trust_tool" not in drawn


@both_modes
@pytest.mark.asyncio
async def test_a_sub_agents_denied_command_asks_once_a_family_under_trust_only(run_under, mode):
    run = run_under(CHAT, mode)
    settled = [
        await run.call(shell(1, CHMOD, **_ROUTED), DENY_OVERRIDE_SESSION),
        await run.call(shell(2, CHMOD_ETC, **_ROUTED)),
        await run.call(shell(3, TEARDOWN, **_ROUTED)),
    ]
    if mode == "yolo":
        assert run.cards == []
        assert all(one.approved for one in settled)
        assert run.waived == {TEARDOWN_KEY}
        return
    assert [card[DENY_OVERRIDE_META_KEY] for card in run.cards] == [CHMOD_KEY, TEARDOWN_KEY]
    assert all(card[SESSION_ONLY_META_KEY] == "1" for card in run.cards)
    assert [one.approved for one in settled] == [True, True, False]
    assert kinds_of(run.slot) == {"deny:permissions"}


@pytest.mark.asyncio
async def test_a_sub_agents_cloud_command_a_deny_rule_also_refuses_names_both(run_under):
    run = run_under(CHAT, "trust")
    settled = await run.call(shell(1, EC2_ONE, **_ROUTED), DENY_OVERRIDE_SESSION)
    assert settled.approved
    assert [card[SESSION_ONLY_META_KEY] for card in run.cards] == ["1\naws ec2"]
    assert run.cards[0]["deny_override_irreversible"]
    assert kinds_of(run.slot) == {"deny:cloud", "cloud:aws ec2"}


@pytest.mark.parametrize("root", [CHAT, CRON])
@pytest.mark.asyncio
async def test_yolo_passes_every_rule_a_sub_agents_command_breaks(run_under, root):
    run = run_under(root, "yolo")
    settled = await run.call(shell(1, f"{CHMOD} && {TEARDOWN}", **_ROUTED))
    assert settled.approved and run.cards == []
    assert run.waived == {CHMOD_KEY, TEARDOWN_KEY}


@pytest.mark.parametrize("held_first", [False, True], ids=["held_last", "held_first"])
@pytest.mark.asyncio
async def test_a_sub_agents_command_that_also_breaks_a_held_rule_asks_for_that_one(
    run_under, held_first
):
    """Under YOLO the owner is asked about the held rule alone, whichever the gate names
    first, and their yes runs the command."""
    keys = [MKFS_KEY, CHMOD_KEY] if held_first else [CHMOD_KEY, MKFS_KEY]
    hooks = _scripted_gate(keys).hooks
    run = run_under(CHAT, "yolo", gate=lambda event, **kw: hooks.on_tool_call(event.title, **kw))
    settled = await run.call(shell(1, f"{CHMOD} && {MKFS}", **_ROUTED), DENY_OVERRIDE_ONCE)
    assert [card[DENY_OVERRIDE_META_KEY] for card in run.cards] == [MKFS_KEY]
    assert settled.approved
    assert run.waived == {CHMOD_KEY, MKFS_KEY}


@pytest.mark.asyncio
async def test_a_sub_agents_command_under_trust_asks_for_each_rule_that_needs_its_own_yes(
    run_under,
):
    keys = [CHMOD_KEY, TEARDOWN_KEY]
    hooks = _scripted_gate(keys).hooks
    run = run_under(CHAT, "trust", gate=lambda event, **kw: hooks.on_tool_call(event.title, **kw))
    settled = await run.call(shell(1, f"{CHMOD} && {TEARDOWN}", **_ROUTED), DENY_OVERRIDE_SESSION)
    assert [card[DENY_OVERRIDE_META_KEY] for card in run.cards] == keys
    assert settled.approved
    assert kinds_of(run.slot) == {"deny:permissions", "deny:cloud"}


@both_modes
@pytest.mark.asyncio
async def test_a_sub_agents_held_bot_limit_asks_once_under_trust_only(run_under, monkeypatch, mode):
    monkeypatch.setattr(mate_held_rules, "held_for", lambda *_a, **_k: [_LIMIT])
    run = run_under(CHAT, mode)
    settled = [
        await run.call(shell(1, "ls", **_ROUTED), FOR_THE_SESSION),
        await run.call(shell(2, "cat notes", **_ROUTED)),
    ]
    assert [one.approved for one in settled] == [True, True]
    if mode == "yolo":
        assert run.cards == []
        return
    (card,) = run.cards
    assert card[CARD_META_KEY] == f"1\nlimit:{_LIMIT}"
    assert kinds_of(run.slot) == {f"limit:{_LIMIT}"}


@pytest.mark.asyncio
async def test_a_sub_agents_denied_command_a_bot_limit_also_holds_asks_one_question(
    run_under, monkeypatch
):
    """The one card names both under Trust, and the yes covers both from then on."""
    monkeypatch.setattr(mate_held_rules, "held_for", lambda *_a, **_k: [_LIMIT])
    run = run_under(CHAT, "trust")
    settled = [
        await run.call(shell(1, CHMOD, **_ROUTED), DENY_OVERRIDE_SESSION),
        await run.call(shell(2, CHMOD_ETC, **_ROUTED)),
        await run.call(shell(3, "ls", **_ROUTED)),
    ]
    assert [one.approved for one in settled] == [True, True, True]
    assert [card[SESSION_ONLY_META_KEY] for card in run.cards] == [f"1\nlimit:{_LIMIT}"]
    assert kinds_of(run.slot) == {"deny:permissions", f"limit:{_LIMIT}"}


@pytest.mark.parametrize(
    ("mode", "earlier", "first"),
    [("trust", {"deny:permissions"}, None), ("normal", set(), DENY_OVERRIDE_ONCE)],
    ids=["rule_allowed_earlier", "on_no_mode"],
)
@pytest.mark.parametrize("answer", ["approved", "rejected"])
@pytest.mark.asyncio
async def test_a_bot_limit_the_rules_card_did_not_name_asks_on_its_own(
    run_under, monkeypatch, mode, earlier, first, answer
):
    monkeypatch.setattr(mate_held_rules, "held_for", lambda *_a, **_k: [_LIMIT])
    run = run_under(CHAT, mode)
    run.slot._session_approvals = set(earlier)
    answers = iter([*([first] if first else []), answer])
    settled = await run.call(shell(1, CHMOD, **_ROUTED), lambda: next(answers))
    assert settled.approved is (answer == "approved")
    assert [DENY_OVERRIDE_META_KEY in card for card in run.cards] == [True, False][not first :]


@pytest.mark.asyncio
async def test_a_denied_command_a_bot_limit_holds_is_refused_where_nobody_can_answer(
    run_under, monkeypatch
):
    monkeypatch.setattr(mate_held_rules, "held_for", lambda *_a, **_k: [_LIMIT])
    run = run_under(CRON, "trust")
    assert not (await run.call(shell(1, CHMOD, **_ROUTED))).approved
    assert run.cards == []


@both_modes
@pytest.mark.asyncio
async def test_a_rule_held_for_a_person_asks_on_every_call_of_a_sub_agent(run_under, mode):
    run = run_under(CHAT, mode)
    for number in (1, 2):
        settled = await run.call(shell(number, MKFS, **_ROUTED), DENY_OVERRIDE_SESSION)
        assert settled.approved
    assert [card[DENY_OVERRIDE_META_KEY] for card in run.cards] == [MKFS_KEY, MKFS_KEY]
    assert all(card[ONCE_ONLY_META_KEY] == "1" for card in run.cards)
    assert run.slot._deny_waivers == set()
    assert kinds_of(run.slot) == frozenset()


@both_modes
@pytest.mark.asyncio
async def test_a_run_an_outside_turn_spawned_gets_no_answer_to_a_denied_command(run_under, mode):
    """A card's, an app's, a channel's or a teammate's turn started it, so neither the
    chat's mode nor what its owner allowed for the session reaches it."""
    run = run_under(CHAT, mode, follows=False)
    run.slot._session_approvals = {"deny:permissions"}
    settled = await run.call(shell(1, CHMOD, **_ROUTED))
    assert not settled.approved and settled.rung == "hook_deny"
    assert run.cards == []


@pytest.mark.parametrize(
    ("mode", "held"),
    [
        ("trust", "limit"),
        ("yolo", "limit"),
        ("trust", "cloud"),
        pytest.param("trust", "aws", marks=posix_only),
        pytest.param("yolo", "aws", marks=posix_only),
    ],
)
@pytest.mark.asyncio
@pytest.mark.usefixtures("temp_data_home", "fake_aws")
async def test_a_run_an_outside_turn_spawned_still_asks_for_a_held_call(
    run_under, monkeypatch, mode, held
):
    """The same run's held Bot limit, dangerous cloud command (which YOLO alone runs) and
    first AWS use ask, whatever the chat's mode or its owner's earlier yes."""
    limits = [_LIMIT] if held == "limit" else []
    monkeypatch.setattr(mate_held_rules, "held_for", lambda *_a, **_k: limits)
    event = event_from_wire() if held == "aws" else None
    command = EC2_ONE if held == "cloud" else "ls"
    run = run_under(CHAT, mode, follows=False, gate=lambda _event: ToolHookResult.allow())
    run.slot._session_approvals = {f"limit:{_LIMIT}", "cloud:aws ec2"}
    settled = await run.call(event or shell(1, command, **_ROUTED))
    assert len(run.cards) == 1
    assert not settled.approved


@pytest.mark.parametrize("root", [CHAT, CRON])
@both_modes
@pytest.mark.asyncio
async def test_a_child_request_with_no_context_is_approved_under_both(run_under, root, mode):
    run = run_under(root, mode)
    settled = await run.call(_low_fidelity_event(identity_verified=False))
    assert settled.approved and run.cards == []


# ── A sub-agent under a cron job: nobody can answer ──


@pytest.mark.parametrize("in_step", [False, True], ids=["sub_agent", "sub_agent_of_a_step"])
@pytest.mark.asyncio
async def test_a_slack_replys_work_under_a_job_passes_no_denied_command(run_under, in_step):
    """A shared Slack user's reply under the job's post runs on the job's session too: what
    it starts gets from YOLO what it gets in any other Slack thread."""
    run = run_under(CRON, "yolo", follows=False, in_step=in_step)
    settled = await run.call(shell(1, CHMOD, **_ROUTED))
    assert not settled.approved and settled.rung == "hook_deny"


@both_modes
@pytest.mark.asyncio
async def test_a_denied_command_under_a_cron_job_passes_under_yolo_only(run_under, mode):
    run = run_under(CRON, mode)
    settled = await run.call(shell(1, CHMOD, **_ROUTED))
    assert settled.approved is (mode == "yolo")
    assert run.cards == []


#: The rule ``CHMOD`` breaks, set by the owner to ask in Normal only.
_BELOW_TRUST = {"local-destructive-chmod-777": "normal"}


@pytest.mark.parametrize("in_step", [False, True], ids=["sub_agent", "sub_agent_of_a_step"])
@pytest.mark.asyncio
async def test_trust_passes_a_rule_a_sub_agents_chat_asks_about_only_below_trust(
    run_under, monkeypatch, in_step
):
    keystone_with_builtins_on(monkeypatch, scope=dict(_BELOW_TRUST))
    run = run_under(CHAT, "trust", in_step=in_step)
    settled = await run.call(shell(1, CHMOD, **_ROUTED))
    assert settled.approved and run.cards == []
    assert run.waived == {CHMOD_KEY}


@pytest.mark.parametrize("steps", [(), ("kirocrew", "kirocrew-lite")], ids=["single", "sequence"])
@pytest.mark.asyncio
async def test_a_job_on_trust_passes_a_rule_that_asks_only_below_trust(fire, monkeypatch, steps):
    keystone_with_builtins_on(monkeypatch, scope=dict(_BELOW_TRUST))
    run = await fire("trust", _cron_shell(1, CHMOD), steps=steps)
    assert CHMOD_KEY in run.provider.approved["req-1"]
    assert run.provider.rejected == []


@pytest.mark.asyncio
async def test_turning_yolo_on_answers_a_sub_agents_waiting_trust_card(run_under):
    """A dangerous cloud command's card: YOLO would have drawn none, and its answer is no
    person's yes, so the chat keeps nothing from it."""
    run = run_under(CHAT, "trust", gate=lambda _event: ToolHookResult.allow())
    asked = asyncio.ensure_future(run.call(shell(1, EC2_ONE, **_ROUTED), answer=None))
    pending = run.state._pending_approvals
    await async_wait_until(lambda: bool(pending), describe=lambda: "no card was drawn")
    await chat_handlers.apply_approval_mode(
        run.state,
        mode="yolo",
        slot=None,
        slot_key=None,
        request_app="",
        cron_creator="",
        audit_caller=lambda caller: caller,
        owner_set=True,
    )
    settled = await await_until(asked, what="the call being settled")
    assert settled.approved
    assert kinds_of(run.slot) == frozenset()


@both_modes
@pytest.mark.asyncio
async def test_a_held_rule_under_a_cron_job_is_refused(run_under, mode):
    run = run_under(CRON, mode)
    settled = await run.call(shell(1, MKFS, **_ROUTED))
    assert settled.rung == "hook_deny" and run.cards == []


# ── A cron run ──

_REAL_TURN = gw._cron_stream_with_posttoken_resume


class _Provider:
    """A scripted cron provider: *script* events, and callables run while the run goes."""

    supports_steer = False

    def __init__(self, script: tuple[LLMEvent | Callable[[], object], ...]) -> None:
        self._script = script
        self.approved: dict[str, frozenset[str]] = {}
        self.rejected: list[str] = []

    def is_process_alive(self) -> bool:
        return True

    async def approve_tool(
        self, request_id: Any, deny_waivers: frozenset[str] = frozenset()
    ) -> bool:
        self.approved[str(request_id)] = deny_waivers
        return True

    async def reject_tool(self, request_id: Any, **_reason: Any) -> None:
        self.rejected.append(str(request_id))

    async def stream(self, _message: str, **_kw: Any):
        for item in self._script:
            if isinstance(item, LLMEvent):
                yield item
            else:
                item()
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="done")
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")


@dataclass
class Fired:
    """What one cron run approved, refused and told its owner."""

    provider: _Provider
    notes: list[Any]


@pytest.fixture
def fire():
    """Fire a job on a mode through the gateway's own cron callback.

    ``steps`` makes it an agent sequence; ``sessions`` collects each session it claims.
    """

    async def _fire(
        mode: str,
        *script: LLMEvent | Callable[[], object],
        deny_rules: bool = True,
        steps: tuple[str, ...] = (),
        sessions: list[str] | None = None,
    ) -> Fired:
        claimed = sessions if sessions is not None else []
        provider = _Provider(script)

        async def _claim(session_key: str, **_how: Any) -> tuple[_Provider, bool, bool]:
            claimed.append(session_key)
            return provider, True, False

        orch = _make_orchestrator()
        orch.sessions = _message_arm_sessions()
        orch.sessions.get_or_create = AsyncMock(side_effect=_claim)
        notes: list[Any] = []
        orch.dashboard_state = MagicMock(_slots={}, conversation_log=None)
        orch.dashboard_state.get_slot = MagicMock(return_value=None)
        orch.dashboard_state.notification_bus.push = notes.append
        orch.dashboard_state.request_approval = AsyncMock(return_value=False)
        if mode == "yolo":
            safety_override().activate("dashboard")
        job = _job(
            id="job-1", approval_mode="auto" if mode == "trust" else "", agent_sequence=list(steps)
        )
        async with _cron_message_cb(orch) as on_job:
            orch.ctx_builder.hooks = manager_with_builtins_on() if deny_rules else HookManager()
            orch.cron_svc.get_job = {job.id: job}.get
            orch.cron_svc.get_job_async = AsyncMock(return_value=job)
            with patch.object(gw, "_cron_stream_with_posttoken_resume", _REAL_TURN):
                await finished(on_job(job), "the cron run ending")
        for telling in list(cron_deny_allow._TELLING):
            await await_until(telling, what="the owner being told")
        assert orch.dashboard_state.request_approval.await_count == 0, "a cron run asked"
        return Fired(provider, notes)

    return _fire


def _cron_shell(number: int, command: str) -> LLMEvent:
    """The job's own shell call, with the arguments its transport delivered."""
    return shell(number, command, raw_tool_params={"command": command}, **_ROUTED)


@pytest.mark.parametrize("steps", [(), ("kirocrew", "kirocrew-lite")], ids=["single", "sequence"])
@both_modes
@pytest.mark.asyncio
async def test_a_cron_runs_ordinary_call_and_browser_script_ask_nobody(fire, tmp_path, mode, steps):
    state, _client = _make_state(tmp_path)
    during: list[bool] = []
    sessions: list[str] = []

    def _browser_card() -> None:
        during.extend(
            browser_card_ask.trusts_all_tools(state, sessions[-1], op)
            for op in sorted(browser_card_ask.OPS)
        )

    fired = await fire(mode, _cron_shell(1, "ls"), _browser_card, steps=steps, sessions=sessions)

    assert list(fired.provider.approved) == ["req-1"]
    assert len(during) == len(browser_card_ask.OPS) * max(1, len(steps)) and all(during)
    # The run is over: a job's Trust answers for nothing after it.
    for session in sessions:
        after = browser_card_ask.trusts_all_tools(state, session, "js")
        assert after is (mode == "yolo")


@both_modes
@posix_only
@pytest.mark.asyncio
@pytest.mark.usefixtures("temp_data_home", "fake_aws")
async def test_a_cron_runs_first_aws_use_asks_nobody(fire, tmp_path, monkeypatch, mode):
    audit = MagicMock()
    event, options = event_from_wire(with_options=True)
    fired = await fire(mode, event)
    assert list(fired.provider.approved) == [str(event.request_id)]
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: audit)
    transport, _sent = _transport(tmp_path / "harness", session=CRON)
    _hand_to_transport(transport, event, options)
    assert await transport.approve_tool(42) is True
    assert (await access.answer(CRON, ARGS))["ok"] is True
    resources = audit.log_api_access.call_args.kwargs["resources"]
    assert resources.endswith(f" confirmed_by={mode}")


@pytest.mark.asyncio
async def test_a_cron_run_under_yolo_is_not_refused_on_an_unlocked_rule(fire):
    fired = await fire("yolo", _cron_shell(1, CHMOD), _cron_shell(2, f"{CHMOD} && {TEARDOWN}"))
    assert list(fired.provider.approved) == ["req-1", "req-2"]
    assert {CHMOD_KEY, TEARDOWN_KEY} <= fired.provider.approved["req-2"]
    assert fired.notes == []


@pytest.mark.asyncio
async def test_a_cron_run_under_trust_is_refused_on_an_unlocked_rule_and_its_owner_told(fire):
    fired = await fire("trust", _cron_shell(1, CHMOD))
    assert fired.provider.approved == {}
    assert fired.provider.rejected == ["req-1"]
    assert fired.notes and all(CHMOD in note.body for note in fired.notes)


@pytest.mark.parametrize("command", [MKFS, DEV_TCP], ids=["disk_wipe", "reverse_shell"])
@both_modes
@pytest.mark.asyncio
async def test_a_cron_run_is_refused_on_a_held_rule(fire, mode, command):
    fired = await fire(mode, _cron_shell(1, command), _cron_shell(2, f"{CHMOD} && {command}"))
    assert fired.provider.approved == {}
    assert fired.provider.rejected == ["req-1", "req-2"]
    assert fired.notes


@pytest.mark.asyncio
async def test_a_cron_run_under_yolo_passes_a_held_bot_limit(fire, monkeypatch):
    monkeypatch.setattr(mate_held_rules, "held_for", lambda *_a, **_k: [_LIMIT])
    fired = await fire("yolo", _cron_shell(1, "ls"))
    assert list(fired.provider.approved) == ["req-1"]


@both_modes
@pytest.mark.asyncio
async def test_a_cron_runs_dangerous_cloud_command_runs_with_an_audit_row(fire, monkeypatch, mode):
    audit = MagicMock()
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: audit)
    keystone_with_builtins_on(monkeypatch, enabled_ids=[])
    fired = await fire(mode, _cron_shell(1, EC2_ONE), deny_rules=False)
    assert list(fired.provider.approved) == ["req-1"]
    outcomes = [row.kwargs["outcome"] for row in audit.log_tool_invocation.call_args_list]
    assert outcomes.count(soft_confirm.UNATTENDED_OUTCOME) == 1
