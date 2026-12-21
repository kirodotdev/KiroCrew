"""Only a person answers a call of the AWS access tool, on every surface.

Part 1 sends the real permission event for ``aws_access`` through each of the
seven places that can answer a permission request without a person, with the
rung that would approve it there switched on: session Trust, YOLO, an ``auto``
job, a hook grant, a parent grant, channel trust. None answers it; the ask a
person gets shows the account and role the host resolved.

Part 2 leaves a first-use card waiting in each of the three card stores (a
chat, the background registry, a channel) and then switches YOLO on, and Trust
on for all chats, through the real mode handler. Every card is still waiting.

Both parts bite. Each caller test also runs with the hold removed, and with the
real hold after a person said yes to the identity in another chat: the rung then
approves the call. Each sweep test also holds an unmarked card, and the sweep
answers that one.

Fakes only: no harness, no AWS call, a data home per test.
"""

from __future__ import annotations

import asyncio
import json
import os
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aws_vend_fakes import (  # noqa: F401 - fixtures
    ACCOUNT,
    ROLE,
    event_from_wire,
    fake_aws_fixture,
    temp_data_home_fixture,
)
from chat_mode_security_helpers import state_fixture  # noqa: F401 - fixture

import kiro_crew.slack.gateway  # noqa: F401  (binds sel before any patch; see deny_notice)
from kiro_crew import person_ask, tool_permission
from kiro_crew.aws_vend import hold, state
from kiro_crew.aws_vend.identity import IdentityKey
from kiro_crew.dashboard import chat_handlers, chat_runner
from kiro_crew.providers.base import EVENT_COMPLETE, LLMEvent

pytestmark = [
    pytest.mark.usefixtures(
        "temp_data_home", "fake_aws", "healthy_host_memory", "ample_host_free_memory"
    ),
    pytest.mark.skipif(os.name != "posix", reason="no masked child exists on Windows"),
]


#: The identity the fake host setup resolves the default request to.
KEY = IdentityKey(ACCOUNT, "role", ROLE, "aws")
EARLIER_CHAT = "dashboard:made-up-earlier-chat"


@pytest.fixture(params=["held", "hold-removed", "after-a-yes"])
def held(request, monkeypatch, temp_data_home) -> bool:
    """Run a caller with the hold, and twice more with the hold out of the way.

    Once with the hold removed, and once with the real hold after a person said
    yes to the identity in another chat: the rung must then approve.
    """
    if request.param == "hold-removed":

        async def _never(event: Any) -> str:
            return ""

        monkeypatch.setattr(hold, "first_use", _never)
    elif request.param == "after-a-yes":
        state.confirm(KEY, EARLIER_CHAT)
    return request.param == "held"


def _shows_identity(text: str) -> None:
    """The ask names the account and role the host resolved."""
    assert f"Account: {ACCOUNT}" in text and f"Role: {ROLE}" in text


def _names_no_identity(text: str) -> None:
    assert ACCOUNT not in text and ROLE not in text


# ── Part 1: the seven callers ────────────────────────────────────────────────


class _Wire:
    def __init__(self) -> None:
        self.answers: list[str] = []

    async def allow(self, ask: Any, stopping: Any = None) -> bool:
        self.answers.append("allow")
        return True

    async def refuse(self, ask: Any, notice: Any) -> None:
        self.answers.append("reject")


class _Audit:
    def refused(self, ask: Any, refusal: Any) -> None: ...

    def approved(self, ask: Any, settled: Any) -> None: ...

    def declined(self, ask: Any, refusal: Any, tier: str) -> None: ...


@pytest.mark.asyncio
async def test_sub_agents_and_task_runner_steps(held):
    """``tool_permission.settle``, with a hook grant and a parent grant both offering a yes."""
    event = event_from_wire()
    asked: list[Any] = []

    class _Person:
        name = "person"
        attended = True

        async def ask(self, ask: Any) -> tool_permission.Answer:
            asked.append(ask.event)
            return tool_permission.Answer(approved=False)

    class _Gate:
        def judge(self, ask: Any) -> tool_permission.Hit:
            return tool_permission.Hit("hook_auto_approve", tool_permission.Evidence.IDENTITY)

    class _Grant:
        async def offer(self, ask: Any) -> tool_permission.Hit:
            return tool_permission.Hit("parent_policy_auto", tool_permission.Evidence.NONE)

    wire = _Wire()
    policy = tool_permission.Policy(
        gate=_Gate(),
        audit=_Audit(),
        otherwise=tool_permission.Refusal.host("headless", "nobody here", "surface_policy"),
        grants=(tool_permission.GATE_GRANT, _Grant()),
        responders=(_Person(),),
    )

    await tool_permission.settle(tool_permission.Ask(event, wire, "k", "made-up-agent"), policy)

    if held:
        assert asked == [event] and wire.answers == ["reject"]
        _shows_identity(asked[0].tool_input)
    else:
        assert asked == [] and wire.answers == ["allow"]


def _provider() -> MagicMock:
    provider = MagicMock(supports_steer=True, supports_refusal_steer=True)
    provider.steer = AsyncMock(return_value=True)
    provider.approve_tool = AsyncMock()
    provider.reject_tool = AsyncMock()
    return provider


@pytest.mark.asyncio
async def test_unattended_turns_with_an_approver(held):
    """``llm_helpers``: an ``auto`` job whose caller can ask a person."""
    from kiro_crew import mate_held_rules
    from kiro_crew.llm_helpers import ToolApprovalPolicy, _resolve_permission

    event = event_from_wire()
    asked: list[tuple[Any, bool]] = []
    provider = _provider()

    async def approver(ev: Any) -> bool:
        # An approver that would answer on its own (YOLO, a trusted slot) reads
        # this mark and asks a person instead.
        asked.append((ev, mate_held_rules.call_is_held()))
        return False

    with patch("kiro_crew.permission_floor.refusal_for", return_value=None):
        await _resolve_permission(
            provider,
            event,
            ToolApprovalPolicy.AUTO_APPROVE,
            None,
            on_tool_approval=approver,
            agent="made-up-agent",
        )

    provider.approve_tool.assert_not_awaited()
    assert asked == [(event, held)]
    if held:
        _shows_identity(asked[0][0].tool_input)


@pytest.mark.asyncio
@pytest.mark.parametrize("policy_name", ["AUTO_APPROVE", "HOOK_BASED", "READ_ONLY", "REJECT_ALL"])
async def test_a_scheduled_run_is_refused_at_once(policy_name):
    """Nobody is there to ask: no wait, no approval, and no identity in what the agent reads."""
    from kiro_crew.llm_helpers import ToolApprovalPolicy, _resolve_permission

    event = event_from_wire()
    provider = _provider()

    with patch("kiro_crew.permission_floor.refusal_for", return_value=None):
        approved = await _resolve_permission(
            provider,
            event,
            ToolApprovalPolicy[policy_name],
            None,
            on_tool_approval=None,
            agent="made-up-agent",
        )

    assert approved is False
    provider.approve_tool.assert_not_awaited()
    provider.reject_tool.assert_awaited_once()
    for call in provider.steer.await_args_list:
        _names_no_identity(json.dumps([str(a) for a in call.args] + [str(call.kwargs)]))


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["hold-removed", "after-a-yes"])
async def test_an_auto_job_with_nobody_to_ask_approves_once_the_hold_is_out_of_the_way(
    monkeypatch, why
):
    """The bite for the scheduled run: without the hold, ``auto`` answers the call itself.

    So does the real hold once a person said yes to the identity in another chat.
    """
    from kiro_crew.llm_helpers import ToolApprovalPolicy, _resolve_permission

    async def _never(event: Any) -> str:
        return ""

    if why == "hold-removed":
        monkeypatch.setattr(hold, "first_use", _never)
    else:
        state.confirm(KEY, EARLIER_CHAT)
    provider = _provider()

    with patch("kiro_crew.permission_floor.refusal_for", return_value=None):
        await _resolve_permission(
            provider,
            event_from_wire(),
            ToolApprovalPolicy.AUTO_APPROVE,
            None,
            on_tool_approval=None,
            agent="made-up-agent",
        )

    provider.approve_tool.assert_awaited_once()


def test_messaging_channels(held, monkeypatch):
    """``messaging/driver.py``: Discord, Telegram, Teams and the rest, in ``auto`` mode."""
    from test_messaging_driver import _RecordingRenderer, _ScriptedProvider

    from kiro_crew.messaging import driver as driver_mod
    from kiro_crew.messaging.driver import APPROVAL_AUTO, TurnDriver

    monkeypatch.setattr(driver_mod.name_grant, "refusal_for_event", AsyncMock(return_value=None))
    event = event_from_wire()
    asked: list[Any] = []

    async def decider(ev: Any) -> bool:
        asked.append(ev)
        return False

    provider = _ScriptedProvider([event, LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")])
    asyncio.run(
        TurnDriver(
            provider, _RecordingRenderer(), decider=decider, approval_mode=APPROVAL_AUTO
        ).run("hello")
    )

    if held:
        assert asked == [event]
        _shows_identity(asked[0].tool_input)
        assert provider.approved == [] and provider.rejected == [event.request_id]
    else:
        assert asked == [] and provider.approved == [event.request_id]


@pytest.mark.asyncio
@pytest.mark.parametrize("rung", ["hook", "auto", "trust", "yolo"])
async def test_the_owners_slack_thread(held, monkeypatch, rung):
    """``slack/handler_runtime/permission_ladder.py``: every rung that approves on its own."""
    from test_slack_ladder_held_bot_limit import _rung

    from kiro_crew.slack import handler

    monkeypatch.setattr(handler, "sel", MagicMock())
    event = event_from_wire()
    prompts: list[str] = []

    async def prompt(slack, client, channel, reply_ts, ev, session_key="", **kwargs) -> str:
        # The blocks the real prompt would post, built by the real builder.
        prompts.append(json.dumps(handler._build_approval_blocks(ev, is_dm=True)))
        return "rejected"

    monkeypatch.setattr(handler, "_request_approval", prompt)
    client = MagicMock()
    client.approve_tool = AsyncMock(return_value=True)
    client.reject_tool = AsyncMock()

    await handler._answer_permission_request(_rung(monkeypatch, rung), client, event)

    if held:
        client.approve_tool.assert_not_awaited()
        assert len(prompts) == 1
        assert ACCOUNT in prompts[0] and ROLE in prompts[0]
    else:
        client.approve_tool.assert_awaited_once()
        assert prompts == []


@pytest.mark.asyncio
async def test_the_background_card(held):
    """``slack/gateway_runtime/turn_approvals.py``: a dispatched worker under Trust and YOLO."""
    from test_background_approval_routing import _make_gateway, _slot

    event = event_from_wire()
    gateway = _make_gateway()
    gateway.dashboard_state._slots = {"slot-owner": _slot(running=True, trust=True)}
    gateway._cfg.hooks.get = MagicMock(return_value=["autonudge"])
    gateway.dashboard_state.request_approval = AsyncMock(return_value=False)

    with patch("kiro_crew.slack.handler.is_yolo_mode", return_value=True):
        approved = await gateway._interactive_approval("autonudge")(event, "dashboard:slot-owner")

    card = gateway.dashboard_state.request_approval
    if held:
        assert approved is False
        card.assert_awaited_once()
        # The mark that keeps a later Trust or YOLO sweep off this card (part 2).
        assert card.await_args.kwargs["person_only"] is True
        # The mark that keeps the card's text beside its choices on the dashboard.
        assert card.await_args.kwargs["aws_first_use"] == "1"
        _shows_identity(card.await_args.kwargs["tool_input"])
    else:
        assert approved is True
        card.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_heartbeat_refuses_even_a_tool_its_allowlist_names(monkeypatch):
    """The heartbeat's approver answers on its own, so an allowlist entry must not reach it.

    An edition can pin more tools as heartbeat-safe. With the access tool pinned
    that way, the approver still refuses: nobody is there to ask.
    """
    from test_background_approval_routing import _make_gateway

    from kiro_crew.slack import gateway as gateway_mod
    from kiro_crew.slack.gateway_runtime import turn_approvals

    for module in (gateway_mod, turn_approvals):
        monkeypatch.setattr(module, "_is_heartbeat_safe_tool", lambda event: True, raising=False)
    log = MagicMock()
    monkeypatch.setattr(gateway_mod, "sel", lambda: log)
    event = event_from_wire()

    assert await _make_gateway()._heartbeat_approval(event) is False

    row = log.log_tool_invocation.call_args.kwargs
    assert row["outcome"] == "denied" and row["metadata"]["reason"] == hold.TERM

    # The bite: with the hold removed, the pinned allowlist entry approves it.
    async def _never(event: Any) -> str:
        return ""

    monkeypatch.setattr(hold, "first_use", _never)
    assert await _make_gateway()._heartbeat_approval(event_from_wire()) is True


@pytest.mark.asyncio
async def test_a_channel_agent(held, monkeypatch):
    """``channel.py``: an agent in a dashboard channel that is trusted."""
    from test_channel_blocked_tools import _open_gates

    from kiro_crew.channel import _stream_task

    _open_gates(monkeypatch)
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: MagicMock())
    monkeypatch.setattr(
        "kiro_crew.channel.session_mode_permitted", lambda mode: True, raising=False
    )
    event = event_from_wire()
    agent = SimpleNamespace(
        id="a1",
        role="dev",
        agent_name="made-up-agent",
        session_key="channel:made-up",
        _approval_future=None,
        _trusted_commands=set(),
        _trusted_bases=set(),
        _pending_approval_command="",
        _pending_approval_person_only=False,
    )
    cards: list[tuple[str, dict, bool]] = []

    async def post(agent_id, prose, **kwargs):
        if kwargs.get("msg_type") == "approval":
            # The mark as the sweep would find it while the card waits (part 2).
            cards.append((prose, kwargs.get("meta") or {}, agent._pending_approval_person_only))
            agent._approval_future.set_result("rejected")

    channel = SimpleNamespace(id="c1", trusted=True, members={}, _broadcast=MagicMock(), post=post)

    async def stream(message):
        yield event
        yield SimpleNamespace(kind=EVENT_COMPLETE)

    client = SimpleNamespace(
        stream=stream, approve_tool=AsyncMock(), reject_tool=AsyncMock(), steer=AsyncMock()
    )

    await _stream_task(agent, channel, client, "hi")

    if held:
        client.approve_tool.assert_not_awaited()
        assert len(cards) == 1
        prose, meta, person_only = cards[0]
        assert person_only is True
        _shows_identity(meta["tool_input"])
        _shows_identity(prose)
    else:
        client.approve_tool.assert_awaited_once()
        assert cards == []


def _chat_turn(tmp_path, mode: str, event: Any):
    from chat_runner_coverage_helpers import _complete, _runner_state, _set_stream, _slot

    state, client = _runner_state(tmp_path)
    slot = _slot()
    if mode == "trust":
        slot._trust = True
    else:
        state.is_yolo_active = MagicMock(return_value=True)
    _set_stream(client, [event, _complete()])
    return state, client, slot


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["trust", "yolo"])
async def test_a_dashboard_chat(held, tmp_path, mode):
    """``dashboard/chat_turn/tool_approval.py``: session Trust and YOLO."""
    from chat_runner_coverage_helpers import _drive

    event = event_from_wire()
    state, client, slot = _chat_turn(tmp_path, mode, event)
    with (
        patch.object(chat_runner, "tool_approval_timeout_secs", return_value=0.0),
        patch.object(chat_runner, "safety_override") as override,
        patch("kiro_crew.safety_override.SafetyOverride.has_grant", return_value=mode == "yolo"),
        patch.object(chat_runner, "_name_grant_refusal_off_loop", new=AsyncMock(return_value=None)),
        patch.object(chat_runner, "_name_grant_refusal_for", new=AsyncMock(return_value=None)),
    ):
        override.return_value.is_scope_active.return_value = False
        override.return_value.is_active.return_value = mode == "yolo"
        await _drive(state, slot)

    cards = [m for m in slot.messages if m.get("role") == "permission"]
    if held:
        client.approve_tool.assert_not_awaited()
        assert len(cards) == 1
        meta = json.loads(cards[0]["cls"])
        # The mark that keeps a later Trust or YOLO sweep off this card (part 2),
        # and no offer of a standing grant.
        assert meta.get(person_ask.CARD_META_KEY) == "1"
        assert "trust_grantable" not in meta and "trust_command_grantable" not in meta
        # The mark that keeps the card's text beside its choices, and the text itself.
        assert meta.get("aws_first_use") == "1"
        _shows_identity(meta["tool_input"])
        _shows_identity(json.dumps(cards[0]))
    else:
        client.approve_tool.assert_awaited_once()
        assert cards == []


# ── Part 2: a mode switched on while the card waits ──────────────────────────


async def _switch_on(state, mode: str) -> None:
    """Switch *mode* on for every chat through the real mode handler."""
    override = MagicMock()
    override.return_value.activate.return_value = SimpleNamespace(active=True)
    with (
        patch.object(chat_handlers, "sel", MagicMock()),
        patch.object(chat_handlers, "safety_override", override),
    ):
        response = await chat_handlers.apply_approval_mode(
            state,
            mode=mode,
            slot=None,
            slot_key=None,
            request_app="",
            cron_creator="",
            audit_caller=lambda c: c,
        )
    assert response.status == 200


async def _until(condition) -> None:
    """Yield to the loop until *condition* holds (bounded by the test's own timeout)."""
    while not condition():
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_a_waiting_chat_card_survives_yolo_and_trust_for_all_chats(tmp_path):
    """The card the real chat turn raised is still waiting after both switches."""
    from chat_runner_coverage_helpers import _settle

    event = event_from_wire()
    state, client, slot = _chat_turn(tmp_path, "trust", event)
    state._slots[slot.key] = slot
    slot._empty_response_retries = 2
    audit = MagicMock()
    with (
        patch.object(chat_runner, "sel", return_value=audit),
        patch.object(chat_runner, "tool_approval_timeout_secs", return_value=600.0),
        patch.object(chat_runner, "_name_grant_refusal_off_loop", new=AsyncMock(return_value=None)),
        patch.object(chat_runner, "_name_grant_refusal_for", new=AsyncMock(return_value=None)),
    ):
        turn = asyncio.ensure_future(chat_runner._run_chat(state, slot, "hello"))
        try:
            await asyncio.wait_for(_until(lambda: bool(slot._approval_futures)), timeout=60)
            (waiting,) = slot._approval_futures.values()

            await _switch_on(state, "yolo")
            await _switch_on(state, "trust")

            assert not waiting.done()
            client.approve_tool.assert_not_awaited()
            waiting.set_result("rejected")  # the person's No ends the turn
            await asyncio.wait_for(turn, timeout=60)
        finally:
            if not turn.done():
                turn.cancel()
            await _settle(slot)
    client.approve_tool.assert_not_awaited()
    # The No is recorded as the person's: the card's text is not read as a shell command.
    rows = [call.kwargs for call in audit.log_tool_invocation.call_args_list]
    assert [r["metadata"] for r in rows if r["outcome"] == "rejected"] == [
        {"reason": "interactive"}
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["yolo", "trust"])
async def test_the_chat_sweep_answers_a_card_without_the_mark(state, mode):
    """The bite for the chat store: only the person-only mark keeps the sweep off."""
    from chat_runner_coverage_helpers import _slot

    loop = asyncio.get_running_loop()
    slot = _slot()
    marked, unmarked = loop.create_future(), loop.create_future()
    slot._approval_futures = {"first-use": marked, "plain": unmarked}
    slot.messages = [
        {
            "role": "permission",
            "cls": json.dumps({"request_id": "first-use", person_ask.CARD_META_KEY: "1"}),
        },
        {"role": "permission", "cls": json.dumps({"request_id": "plain"})},
    ]
    state._slots[slot.key] = slot

    await _switch_on(state, mode)

    assert not marked.done()
    assert unmarked.result() == "approved"


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["yolo", "trust"])
async def test_waiting_background_and_channel_cards_survive_the_switch(state, mode):
    """The background registry and the channel store, with the marks the callers set.

    Part 1 shows the real callers set these marks (``person_only`` on the
    registry's record, ``_pending_approval_person_only`` on the channel agent).
    The unmarked card beside each is the bite: the sweep answers that one.
    """
    registered = asyncio.ensure_future(
        state.request_approval(
            "bg-first-use",
            "autonudge",
            "@kirocrew-core/aws_access",
            person_only=True,
            aws_first_use="1",
        )
    )
    plain = asyncio.ensure_future(state.request_approval("bg-plain", "autonudge", "made-up tool"))
    await asyncio.wait_for(
        _until(lambda: {"bg-first-use", "bg-plain"} <= set(state._approval_futures)), timeout=60
    )
    loop = asyncio.get_running_loop()
    held_ch, plain_ch = loop.create_future(), loop.create_future()
    agents = {
        "a": SimpleNamespace(
            agent_name="a", _approval_future=held_ch, _pending_approval_person_only=True
        ),
        "b": SimpleNamespace(
            agent_name="b", _approval_future=plain_ch, _pending_approval_person_only=False
        ),
    }
    state.channel_manager = MagicMock()
    state.channel_manager._channels = {
        "c1": SimpleNamespace(id="c1", members=agents, trusted=False, _save=lambda: None)
    }

    try:
        await _switch_on(state, mode)

        assert not state._approval_futures["bg-first-use"].done()
        # The record a browser draws the card from carries the mark.
        assert state._pending_approvals["bg-first-use"]["aws_first_use"] == "1"
        assert not held_ch.done()
        assert await asyncio.wait_for(plain, timeout=60) is True
        assert plain_ch.result() == "approved"
    finally:
        state.resolve_approval("bg-first-use", False)
        await asyncio.wait_for(registered, timeout=60)
