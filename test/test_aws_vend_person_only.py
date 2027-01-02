"""Who answers a first call of the AWS access tool with no card: an approval mode, never a rule.

Part 1 sends the real permission event for ``aws_access`` through each of the
seven places that can answer a permission request without a person. A rule there (a
hook grant, a parent grant, a source's auto-approve, a heartbeat allowlist) leaves the
call to a person, whose ask shows the account and role the host resolved. An approval
mode (Trust, YOLO, an ``auto`` job or channel) answers it with no card, and the confirm
is recorded as that mode's, so it covers that one session (``aws_vend.state.confirm``).

Part 2 leaves a first-use card waiting in each of the three card stores (a chat, the
background registry, a channel) and then switches YOLO on, or Trust on for all chats,
through the real mode handler. The switch answers the card, and the confirm is again the
mode's. A card only a person may answer is still waiting.

Both parts bite. Each caller test also runs with the hold removed, and with the
real hold after a person said yes to the identity in another chat: the rule then
approves the call too. Each sweep test of person-only cards also holds an unmarked card,
and the sweep answers that one.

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
from kiro_crew.aws_vend import hold
from kiro_crew.aws_vend import state as aws_state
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
    yes to the identity in another chat: every rung must then approve.
    """
    if request.param == "hold-removed":

        async def _never(event: Any) -> str:
            return ""

        monkeypatch.setattr(hold, "first_use", _never)
    elif request.param == "after-a-yes":
        aws_state.confirm(KEY, EARLIER_CHAT)
    return request.param == "held"


def _shows_identity(text: str) -> None:
    """The ask names the account and role the host resolved."""
    assert f"Account: {ACCOUNT}" in text and f"Role: {ROLE}" in text


def _names_no_identity(text: str) -> None:
    assert ACCOUNT not in text and ROLE not in text


def _confirmed_by(event: Any) -> str:
    """Whose yes *event*'s confirm is recorded as: a mode's name, ``""`` for a person's.

    A mode's covers the session it was given in alone, a person's every chat.
    """
    ask = aws_state.ask_for(event.tool_call_id)
    assert ask is not None, "the hold never saw this call"
    return ask.by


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
@pytest.mark.parametrize("mode", ["", "trust", "yolo"])
async def test_sub_agents_and_task_runner_steps(held, mode):
    """``tool_permission.settle``, with a hook grant and a parent grant both offering a yes.

    Neither grant answers a first use; the mode of the chat or job the run follows does.
    """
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
        mode=lambda: mode,
    )

    await tool_permission.settle(tool_permission.Ask(event, wire, "k", "made-up-agent"), policy)

    if held and not mode:
        assert asked == [event] and wire.answers == ["reject"]
        _shows_identity(asked[0].tool_input)
    else:
        assert asked == [] and wire.answers == ["allow"]
    if held:
        assert _confirmed_by(event) == mode


def _provider() -> MagicMock:
    provider = MagicMock(supports_steer=True, supports_refusal_steer=True)
    provider.steer = AsyncMock(return_value=True)
    provider.approve_tool = AsyncMock()
    provider.reject_tool = AsyncMock()
    return provider


@pytest.mark.asyncio
@pytest.mark.parametrize("still_auto", [True, False])
async def test_an_auto_job_with_an_approver(held, still_auto):
    """``llm_helpers`` with a cron job's own approver: ``auto`` answers while it holds.

    A job switched off ``auto`` while its turn runs asks a person at the next call.
    """
    from kiro_crew import mate_held_rules
    from kiro_crew.cron_service.fields import auto_job_approver
    from kiro_crew.llm_helpers import ToolApprovalPolicy, _resolve_permission

    event = event_from_wire()
    asked: list[tuple[Any, bool]] = []
    provider = _provider()

    async def person(ev: Any) -> bool:
        # The mark an approver that could answer on its own reads.
        asked.append((ev, mate_held_rules.call_is_held()))
        return False

    with patch("kiro_crew.permission_floor.refusal_for", return_value=None):
        await _resolve_permission(
            provider,
            event,
            ToolApprovalPolicy.AUTO_APPROVE,
            None,
            on_tool_approval=auto_job_approver(person, holds=lambda: still_auto),
            agent="made-up-agent",
        )

    if still_auto:
        provider.approve_tool.assert_awaited_once()
        assert asked == []
    else:
        provider.approve_tool.assert_not_awaited()
        assert asked == [(event, held)]
    if held:
        _shows_identity(event.tool_input)
        assert _confirmed_by(event) == ("trust" if still_auto else "")


@pytest.mark.asyncio
@pytest.mark.parametrize("policy_name", ["AUTO_APPROVE", "HOOK_BASED", "READ_ONLY", "REJECT_ALL"])
async def test_a_run_with_no_approver_and_no_mode_is_refused_at_once(policy_name):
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
@pytest.mark.parametrize(
    ("policy_name", "approves"),
    [("AUTO_APPROVE", True), ("HOOK_BASED", True), ("READ_ONLY", False), ("REJECT_ALL", False)],
)
async def test_a_live_yolo_answers_a_run_with_no_approver(policy_name, approves):
    """Nobody is asked and nothing is refused, but on a turn whose policy approves nothing."""
    from kiro_crew.llm_helpers import ToolApprovalPolicy, _resolve_permission

    event = event_from_wire()
    provider = _provider()

    with (
        patch("kiro_crew.permission_floor.refusal_for", return_value=None),
        patch("kiro_crew.safety_override.safety_override") as override,
    ):
        override.return_value.is_active.return_value = True
        await _resolve_permission(
            provider,
            event,
            ToolApprovalPolicy[policy_name],
            None,
            on_tool_approval=None,
            session_key="cron:made-up-job",
            agent="made-up-agent",
        )

    assert provider.approve_tool.await_count == int(approves)
    assert provider.reject_tool.await_count == int(not approves)
    if approves:
        assert _confirmed_by(event) == "yolo"


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["hold-removed", "after-a-yes"])
async def test_a_run_with_no_approver_approves_once_the_hold_is_out_of_the_way(monkeypatch, why):
    """The bite for the run nobody watches: without the hold, its policy approves the call.

    So does the real hold once a person said yes to the identity in another chat.
    """
    from kiro_crew.llm_helpers import ToolApprovalPolicy, _resolve_permission

    async def _never(event: Any) -> str:
        return ""

    if why == "hold-removed":
        monkeypatch.setattr(hold, "first_use", _never)
    else:
        aws_state.confirm(KEY, EARLIER_CHAT)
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


@pytest.mark.parametrize("owners_turn", [True, False], ids=["owner", "another-sender"])
@pytest.mark.parametrize("rung", ["spawn-hook", "auto", "trust", "session", "yolo", "sender"])
def test_messaging_channels(held, monkeypatch, rung, owners_turn):
    """``messaging/driver.py``: Discord, Telegram, Teams, Slack's transport and the rest.

    On the owner's turn a session on Trust or YOLO answers a first use, each by its own
    name. A hook does not, nor ``auto``, the default the owner did not pick here, nor a
    sender's own Trust, which is another person's. On another sender's turn nothing does.
    """
    from test_messaging_driver import _RecordingRenderer, _ScriptedProvider

    from kiro_crew.messaging import driver as driver_mod
    from kiro_crew.messaging.driver import (
        APPROVAL_AUTO,
        APPROVAL_INTERACTIVE,
        APPROVAL_TRUST,
        TurnDriver,
    )

    monkeypatch.setattr(driver_mod.name_grant, "refusal_for_event", AsyncMock(return_value=None))
    event = event_from_wire()
    asked: list[Any] = []

    async def decider(ev: Any) -> bool:
        asked.append(ev)
        return False

    provider = _ScriptedProvider([event, LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")])
    asyncio.run(
        TurnDriver(
            provider,
            _RecordingRenderer(),
            decider=decider,
            approval_mode={"auto": APPROVAL_AUTO, "trust": APPROVAL_TRUST}.get(
                rung, APPROVAL_INTERACTIVE
            ),
            owners_turn=owners_turn,
            auto_approve_tool=lambda ev: rung == "spawn-hook",
            auto_approve_session=lambda: rung in ("session", "yolo"),
            auto_approve_sender=lambda ev: rung == "sender",
            soft_confirm_yolo=lambda: rung == "yolo",
        ).run("hello")
    )

    if held and (rung in ("spawn-hook", "auto", "sender") or not owners_turn):
        assert asked == [event]
        _shows_identity(asked[0].tool_input)
        assert provider.approved == [] and provider.rejected == [event.request_id]
        assert _confirmed_by(event) == ""
    else:
        assert asked == [] and provider.approved == [event.request_id]
        if held:
            assert _confirmed_by(event) == ("yolo" if rung == "yolo" else "trust")


@pytest.mark.asyncio
async def test_the_native_slack_ladder_names_yolo_when_auto_is_its_fold(held, monkeypatch):
    """The dispatcher folds a live YOLO into ``auto`` (``_resolve_approval_mode``), so the
    ladder's ``auto`` rung asks which of the two answered."""
    from test_slack_ladder_held_bot_limit import _rung

    from kiro_crew.slack import handler

    monkeypatch.setattr(handler, "sel", MagicMock())
    turn = _rung(monkeypatch, "auto")
    monkeypatch.setattr(handler, "is_yolo_mode", lambda: True)
    event = event_from_wire()
    client = MagicMock()
    client.approve_tool = AsyncMock(return_value=True)

    await handler._answer_permission_request(turn, client, event)

    client.approve_tool.assert_awaited_once()
    if held:
        assert _confirmed_by(event) == "yolo"


@pytest.mark.asyncio
@pytest.mark.parametrize("rung", ["hook", "auto", "trust", "yolo"])
async def test_the_owners_slack_thread(held, monkeypatch, rung):
    """``slack/handler_runtime/permission_ladder.py``: every rung that approves on its own.

    Trust and YOLO answer a first use; the hook's grant and ``auto``, the default mode,
    leave it to the owner's prompt.
    """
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

    if held and rung in ("hook", "auto"):
        client.approve_tool.assert_not_awaited()
        assert len(prompts) == 1
        assert ACCOUNT in prompts[0] and ROLE in prompts[0]
        assert _confirmed_by(event) == ""
    else:
        client.approve_tool.assert_awaited_once()
        assert prompts == []
        if held:
            assert _confirmed_by(event) == ("yolo" if rung == "yolo" else "trust")


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["", "trust", "yolo"])
async def test_the_background_card(held, mode):
    """``slack/gateway_runtime/turn_approvals.py``: a dispatched worker's call.

    Its source is on the auto-approve list, a rule that leaves a first use to a person;
    the worker's own chat on Trust, or a live YOLO, answers it.
    """
    from test_background_approval_routing import _make_gateway, _slot

    event = event_from_wire()
    gateway = _make_gateway()
    gateway.dashboard_state._slots = {"slot-owner": _slot(running=True, trust=mode == "trust")}
    gateway._cfg.hooks.get = MagicMock(return_value=["autonudge"])
    gateway.dashboard_state.request_approval = AsyncMock(return_value=False)

    with patch("kiro_crew.slack.gateway.safety_override") as override:
        override.return_value.is_active.return_value = mode == "yolo"
        approved = await gateway._interactive_approval("autonudge")(event, "dashboard:slot-owner")

    card = gateway.dashboard_state.request_approval
    if held and not mode:
        assert approved is False
        card.assert_awaited_once()
        # No person-only mark: a later Trust or YOLO switch answers this card (part 2).
        assert "person_only" not in card.await_args.kwargs
        # The mark that keeps the card's text beside its choices on the dashboard.
        assert card.await_args.kwargs["aws_first_use"] == "1"
        _shows_identity(card.await_args.kwargs["tool_input"])
    else:
        assert approved is True
        card.assert_not_awaited()
    if held:
        assert _confirmed_by(event) == mode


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


def _channel_agent() -> SimpleNamespace:
    return SimpleNamespace(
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


def _channel_client(event: Any) -> SimpleNamespace:
    async def stream(message):
        yield event
        yield SimpleNamespace(kind=EVENT_COMPLETE)

    return SimpleNamespace(
        stream=stream, approve_tool=AsyncMock(), reject_tool=AsyncMock(), steer=AsyncMock()
    )


@pytest.fixture
def channel_gates(monkeypatch) -> None:
    from test_channel_blocked_tools import _open_gates

    _open_gates(monkeypatch)
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: MagicMock())
    monkeypatch.setattr(
        "kiro_crew.channel.session_mode_permitted", lambda mode: True, raising=False
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["", "trust", "yolo"])
async def test_a_channel_agent(held, channel_gates, mode):
    """``channel.py``: an agent in a dashboard channel, trusted or under YOLO or neither."""
    from kiro_crew.channel import _stream_task

    event = event_from_wire()
    agent = _channel_agent()
    cards: list[tuple[str, dict, bool]] = []

    async def post(agent_id, prose, **kwargs):
        if kwargs.get("msg_type") == "approval":
            # The mark as the sweep would find it while the card waits (part 2).
            cards.append((prose, kwargs.get("meta") or {}, agent._pending_approval_person_only))
            agent._approval_future.set_result("rejected")

    channel = SimpleNamespace(
        id="c1", trusted=mode == "trust", members={}, _broadcast=MagicMock(), post=post
    )
    client = _channel_client(event)

    await _stream_task(agent, channel, client, "hi", is_yolo=lambda: mode == "yolo")

    if mode:
        client.approve_tool.assert_awaited_once()
        assert cards == []
    else:
        client.approve_tool.assert_not_awaited()
        assert len(cards) == 1
        prose, meta, person_only = cards[0]
        assert person_only is False
        (_shows_identity if held else _names_no_identity)(meta["tool_input"])
        (_shows_identity if held else _names_no_identity)(prose)
    if held:
        assert _confirmed_by(event) == mode


def _chat_turn(tmp_path, mode: str, event: Any):
    from chat_runner_coverage_helpers import _complete, _runner_state, _set_stream, _slot

    state, client = _runner_state(tmp_path)
    slot = _slot()
    if mode == "trust":
        slot._trust = True
    elif mode == "yolo":
        state.is_yolo_active = MagicMock(return_value=True)
    _set_stream(client, [event, _complete()])
    return state, client, slot


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["", "trust", "yolo"])
async def test_a_dashboard_chat(held, tmp_path, mode):
    """``dashboard/chat_turn/tool_approval.py``: session Trust, YOLO and neither."""
    from chat_runner_coverage_helpers import _drive

    from kiro_crew.dashboard.grant_answers import TRUST_ANSWERS_META_KEY, YOLO_ANSWERS_META_KEY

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
    if mode:
        client.approve_tool.assert_awaited_once()
        assert cards == []
    else:
        client.approve_tool.assert_not_awaited()
        assert len(cards) == 1
        meta = json.loads(cards[0]["cls"])
        mark = "1" if held else None
        # Trust's ordinary sweep passes this card by; the two marks beside it say which
        # switch answers it all the same (part 2).
        assert meta.get(person_ask.CARD_META_KEY) == mark
        assert meta.get(YOLO_ANSWERS_META_KEY) == mark
        assert meta.get(TRUST_ANSWERS_META_KEY) == mark
        # The mark that keeps the card's text beside its choices.
        assert meta.get("aws_first_use") == mark
        if held:
            # No offer of a standing grant, and the text itself.
            assert "trust_grantable" not in meta and "trust_command_grantable" not in meta
            _shows_identity(meta["tool_input"])
            _shows_identity(json.dumps(cards[0]))
    if held:
        assert _confirmed_by(event) == mode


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


async def _with_a_waiting_chat_card(tmp_path, event: Any, answer: Any) -> tuple[Any, Any, Any]:
    """Run a Normal chat's turn to its first-use card and *answer* it; the turn then ends.

    *answer* is awaited with the state and the card's waiting future.
    """
    from chat_runner_coverage_helpers import _settle

    dash, client, slot = _chat_turn(tmp_path, "", event)
    dash._slots[slot.key] = slot
    slot._empty_response_retries = 2
    audit = MagicMock()
    with (
        patch.object(chat_runner, "sel", return_value=audit),
        patch.object(chat_runner, "tool_approval_timeout_secs", return_value=600.0),
        patch.object(chat_runner, "_name_grant_refusal_off_loop", new=AsyncMock(return_value=None)),
        patch.object(chat_runner, "_name_grant_refusal_for", new=AsyncMock(return_value=None)),
    ):
        turn = asyncio.ensure_future(chat_runner._run_chat(dash, slot, "hello"))
        try:
            await asyncio.wait_for(_until(lambda: bool(slot._approval_futures)), timeout=60)
            (waiting,) = slot._approval_futures.values()
            client.approve_tool.assert_not_awaited()
            await answer(dash, waiting)
            await asyncio.wait_for(turn, timeout=60)
        finally:
            if not turn.done():
                turn.cancel()
            await _settle(slot)
    return client, slot, audit


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["yolo", "trust"])
async def test_a_waiting_chat_card_is_answered_by_yolo_or_trust_for_all_chats(tmp_path, mode):
    """The card the real chat turn raised in Normal is the mode's to answer once it is on."""
    event = event_from_wire()

    async def _switch(dash, waiting) -> None:
        dash.is_yolo_active = MagicMock(return_value=mode == "yolo")
        with patch(
            "kiro_crew.safety_override.SafetyOverride.has_grant", return_value=mode == "yolo"
        ):
            await _switch_on(dash, mode)
        assert waiting.result() == "approved"

    client, slot, _audit = await _with_a_waiting_chat_card(tmp_path, event, _switch)

    client.approve_tool.assert_awaited_once()
    (card,) = [m for m in slot.messages if m.get("role") == "permission"]
    assert json.loads(card["cls"])["resolved"] == mode
    # Nobody read the card, so the confirm covers this chat alone.
    assert _confirmed_by(event) == mode


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["approved", "rejected"])
async def test_a_persons_answer_to_a_waiting_chat_card_is_theirs(tmp_path, answer):
    """A yes is recorded as the person's, so it covers every chat; a No is theirs too."""
    event = event_from_wire()

    async def _click(_dash, waiting) -> None:
        waiting.set_result(answer)

    client, _slot, audit = await _with_a_waiting_chat_card(tmp_path, event, _click)

    assert client.approve_tool.await_count == int(answer == "approved")
    assert _confirmed_by(event) == ""
    if answer == "rejected":
        # The card's text is not read as a shell command.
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
    slot._approval_futures = {"person-only": marked, "plain": unmarked}
    slot.messages = [
        {
            "role": "permission",
            "cls": json.dumps({"request_id": "person-only", person_ask.CARD_META_KEY: "1"}),
        },
        {"role": "permission", "cls": json.dumps({"request_id": "plain"})},
    ]
    state._slots[slot.key] = slot

    await _switch_on(state, mode)

    assert not marked.done()
    assert unmarked.result() == "approved"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("switch", "source", "by"),
    [
        ("yolo", "autonudge", "yolo"),
        ("trust", "autonudge", "trust"),
        ("chat-yolo", "subagent", "yolo"),
    ],
)
async def test_a_waiting_background_card_is_answered_by_the_switch(state, switch, source, by):
    """The background registry, with the card the real caller draws for a chat's own work.

    YOLO for the gateway and Trust for all chats answer every such card; one chat's own
    YOLO answers its sub-agents' (``mode_scope.sweep_subagent_approvals``).
    """
    from chat_runner_coverage_helpers import _slot
    from test_background_approval_routing import _make_gateway

    from kiro_crew.dashboard import mode_scope
    from kiro_crew.dashboard.deny_override import asking_for_run

    event = event_from_wire()
    # A sub-agent the chat's own turn started; read only for the sub-agent's card.
    run = SimpleNamespace(parent_session_key="dashboard:slot-owner", _deny_follows_chat_mode=True)
    gateway = _make_gateway()
    gateway.dashboard_state = state
    slot = _slot("slot-owner")
    state._slots[slot.key] = slot

    with (
        patch("kiro_crew.slack.gateway.safety_override") as override,
        patch("kiro_crew.dashboard.effective_mode.chat_yolo_reaches", return_value=False) as own,
        patch.object(mode_scope, "_runs_under_follow_chat_mode", return_value=True),
    ):
        override.return_value.is_active.return_value = False
        with asking_for_run(run):
            call = asyncio.ensure_future(
                gateway._interactive_approval(source)(event, "dashboard:slot-owner")
            )
        try:
            await asyncio.wait_for(_until(lambda: bool(state._pending_approvals)), timeout=60)
            (record,) = state._pending_approvals.values()
            # The record a browser draws the card from carries the mark.
            assert record["aws_first_use"] == "1" and "person_only" not in record

            override.return_value.is_active.return_value = switch == "yolo"
            own.return_value = switch == "chat-yolo"
            if switch == "chat-yolo":
                answered = mode_scope.sweep_subagent_approvals(
                    state, "dashboard:slot-owner", lambda caller: caller
                )
                assert answered == 1
            else:
                await _switch_on(state, switch)

            assert await asyncio.wait_for(call, timeout=60) is True
        finally:
            call.cancel()
    # Nobody read the card, so the confirm covers that chat alone.
    assert _confirmed_by(event) == by


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["yolo", "trust"])
async def test_a_waiting_channel_card_is_answered_by_the_switch(state, channel_gates, mode):
    """The channel store, with the card ``channel.py`` draws in an untrusted channel."""
    from kiro_crew.channel import _stream_task

    event = event_from_wire()
    agent = _channel_agent()
    channel = SimpleNamespace(
        id="c1",
        trusted=False,
        members={agent.id: agent},
        _broadcast=MagicMock(),
        _save=lambda: None,
        post=AsyncMock(),
    )
    state.channel_manager = MagicMock()
    state.channel_manager._channels = {"c1": channel}
    client = _channel_client(event)

    turn = asyncio.ensure_future(_stream_task(agent, channel, client, "hi", is_yolo=lambda: False))
    try:
        await asyncio.wait_for(_until(lambda: agent._approval_future is not None), timeout=60)

        await _switch_on(state, mode)

        await asyncio.wait_for(turn, timeout=60)
    finally:
        turn.cancel()
    client.approve_tool.assert_awaited_once()
    # Nobody read the card, so the confirm covers the agent's own session alone.
    assert _confirmed_by(event) == mode


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["yolo", "trust"])
async def test_waiting_person_only_background_and_channel_cards_survive_the_switch(state, mode):
    """A card only a person may answer, in the background registry and the channel store.

    ``person_only`` on the registry's record and ``_pending_approval_person_only`` on the
    channel agent are its marks, set for an organisation's ``ask`` or a cloud command that
    cannot be undone. The unmarked card beside each is the bite: the sweep answers it.
    """
    registered = asyncio.ensure_future(
        state.request_approval(
            "bg-person-only",
            "autonudge",
            "made-up held tool",
            person_only=True,
        )
    )
    plain = asyncio.ensure_future(state.request_approval("bg-plain", "autonudge", "made-up tool"))
    await asyncio.wait_for(
        _until(lambda: {"bg-person-only", "bg-plain"} <= set(state._approval_futures)), timeout=60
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

        assert not state._approval_futures["bg-person-only"].done()
        assert not held_ch.done()
        assert await asyncio.wait_for(plain, timeout=60) is True
        assert plain_ch.result() == "approved"
    finally:
        state.resolve_approval("bg-person-only", False)
        await asyncio.wait_for(registered, timeout=60)
