"""An approval card Slack refuses with a 429 waits and is posted once, on every Slack path.

The card is how a person answers: refused, the call dies. These drive a whole transport
turn, the native prompt and a dashboard chat linked to a thread against a client that
answers 429 a set number of times. Nothing but the person's click approves the call.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from dashboard_approval_helpers import (
    _answer_approval,
    _complete_event,
    _context_builder,
    _make_slot,
    _make_state,
    _patch_stats,
    _permission_event,
    _set_stream,
)
from slack_handler_helpers import FakeProvider
from slack_transport_dispatch_helpers import ScriptedProvider, make_event
from test_slack_answer_rate_limited import (  # noqa: F401 - waits is a fixture
    _LimitedSlack,
    _rate_limited,
    waits,
)
from test_slack_handler_turn_outcomes import _TrackNativeSessions
from test_slack_transport_dispatch_turn_outcomes import _MSG_TS, _VerdictSessions
from test_trust_yolo_rule_table import (  # noqa: F401 - chat_of is a fixture
    EC2_ONE,
    NOBODY,
    OWNER_CHAT,
    chat_of,
    shell,
)

from conftest import MockSlackClient
from kiro_crew import hook_approval_events
from kiro_crew.acp.types import STOP_REASON_END_TURN
from kiro_crew.dashboard import session_approvals
from kiro_crew.dashboard.chat import _run_chat
from kiro_crew.providers.base import (
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    EVENT_TEXT_CHUNK,
)
from kiro_crew.slack import handler, retry, transport_dispatch
from kiro_crew.slack.renderer import SlackApprovalDecider
from kiro_crew.testing.wait import async_wait_until

pytestmark = pytest.mark.usefixtures("ample_host_free_memory")

CARD = "Tool approval requested"


class _Slack(_LimitedSlack):
    """Streams, refuses the first *refusals* posts, and clicks *click* on a card that lands."""

    def __init__(self, refusals: int, *, click: bool | None = True) -> None:
        super().__init__(refusals, streams=True)
        self.click = click
        self.on_refusal = lambda: None

    def _post(self, text: str) -> None:
        if self.refusals > 0:
            self.on_refusal()
        super()._post(text)

    async def post_blocks(self, channel, blocks, text, thread_ts=None) -> str:
        sent = await super().post_blocks(channel, blocks, text, thread_ts)
        if text == CARD:
            ((key, nonce),) = SlackApprovalDecider._NONCES.items()
            assert SlackApprovalDecider.resolve_global(key, bool(self.click), nonce=nonce)
        return sent


class _Sessions(_VerdictSessions):
    stops = 0

    def stop_generation(self, _key) -> int:
        return self.stops


def _run(monkeypatch, slack: _Slack) -> tuple[ScriptedProvider, _Sessions]:
    monkeypatch.setattr(transport_dispatch, "_get_default_agent", lambda: "kirocrew")
    monkeypatch.setattr(transport_dispatch, "_hydrate_thread_overrides", AsyncMock())
    monkeypatch.setattr(transport_dispatch, "_hydrate_conv_flags", lambda *a, **k: None)
    monkeypatch.setattr(transport_dispatch, "_thread_agents", {})
    provider = ScriptedProvider(
        [
            make_event(
                EVENT_PERMISSION_REQUEST,
                request_id="rq1",
                title="touch a.txt",
                options=[{"id": "approve"}],
            ),
            make_event(EVENT_TEXT_CHUNK, text="done"),
            make_event(EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
        ]
    )
    sessions = _Sessions(provider)

    def _count_stop() -> None:
        if slack.click is None:
            sessions.stops += 1

    slack.on_refusal = _count_stop
    asyncio.run(
        transport_dispatch.handle_message_transport(
            slack=slack,
            sessions=sessions,
            channel="C1",
            text="hello",
            thread_ts=None,
            msg_ts=_MSG_TS,
            user_id="U_OWNER",
            context_builder=None,
            conversation_log=None,
            approval_mode="interactive",
        )
    )
    return provider, sessions


@pytest.mark.parametrize("refusals", [1, 3])
@pytest.mark.parametrize("click", [True, False], ids=["approve", "reject"])
def test_a_refused_card_is_posted_once_and_its_click_decides(
    monkeypatch, waits, refusals, click  # noqa: F811 - the fixture imported above
):
    slack = _Slack(refusals, click=click)

    provider, _ = _run(monkeypatch, slack)

    assert slack.landed.count(CARD) == 1
    assert (provider.approved, provider.rejected) == ((["rq1"], []) if click else ([], ["rq1"]))
    assert not any("Something went wrong" in t for t in slack.landed)
    assert waits == [1.0] * (2 * refusals), "Slack asked for 2 s each time"


def test_a_card_refused_past_the_patience_approves_nothing(
    monkeypatch, waits  # noqa: F811 - the fixture imported above
):
    slack = _Slack(10_000)

    provider, sessions = _run(monkeypatch, slack)

    assert slack.landed == [] and provider.approved == []
    assert sessions.calls["failure"] == 1
    assert not SlackApprovalDecider._NONCES, "no window stays open for a card nobody saw"


def test_a_stop_during_the_wait_posts_no_card_and_refuses_the_call(
    monkeypatch, waits  # noqa: F811 - the fixture imported above
):
    slack = _Slack(1, click=None)

    provider, _ = _run(monkeypatch, slack)

    assert waits == [1.0], "the Stop is seen before the 2 s are over"
    assert CARD not in slack.landed
    assert (provider.approved, provider.rejected) == ([], ["rq1"])
    assert not any("Something went wrong" in t for t in slack.landed)


@pytest.mark.asyncio
async def test_a_card_that_may_have_landed_is_never_sent_again(
    waits,  # noqa: F811 - the fixture imported above
):
    post = AsyncMock(side_effect=TimeoutError())

    with pytest.raises(TimeoutError):
        await retry.post_card(post, unwanted=lambda: True)

    assert post.await_count == 1 and waits == []


@pytest.mark.asyncio
async def test_the_native_prompt_waits_out_a_429(
    waits,  # noqa: F811 - the fixture imported above
):
    async def _post(*_a, **_k) -> str:
        post.calls += 1
        if post.calls < 3:
            raise _rate_limited()
        asyncio.get_running_loop().call_later(0, _click)
        return "1000.1"

    def _click() -> None:
        pending = handler._pending_approvals.get("D1:1000.1")
        if pending is None:
            asyncio.get_running_loop().call_later(0, _click)
        else:
            pending.future.set_result(handler._OUTCOME_APPROVED)

    post = SimpleNamespace(calls=0)
    slack = SimpleNamespace(post_blocks=_post, delete_message=AsyncMock())
    provider = SimpleNamespace(reject_tool=AsyncMock())

    outcome = await handler._request_approval(
        slack, provider, "D1", "1.0", _permission_event(), "s"
    )

    assert outcome == handler._OUTCOME_APPROVED and post.calls == 3
    provider.reject_tool.assert_not_awaited()


@pytest.mark.parametrize("stop", [False, True])
def test_a_native_turn_stopped_during_the_wait_posts_no_card(
    waits, stop  # noqa: F811 - the fixture imported above
):
    class _Native(MockSlackClient):
        cards = 0

        async def post_blocks(self, channel, blocks, text, thread_ts=None, **kw):
            if text != "Manual approval required":
                return await super().post_blocks(channel, blocks, text, thread_ts)
            self.cards += 1
            if self.cards == 1:
                sessions._stop_gen = int(stop)
                raise _rate_limited()
            sent = await super().post_blocks(channel, blocks, text, thread_ts)
            asyncio.get_running_loop().call_soon(
                lambda: handler._pending_approvals[f"{channel}:{sent}"].future.set_result(
                    handler._OUTCOME_APPROVED
                )
            )
            return sent

    slack = _Native()
    provider = FakeProvider([_permission_event()])
    sessions = _TrackNativeSessions(provider)

    asyncio.run(
        handler.handle_message(
            slack, sessions, "C1", "q?", None, "msg1", "U1", approval_mode="interactive"
        )
    )

    assert slack.cards == (1 if stop else 2)
    assert provider.rejected == (["req-1"] if stop else [])
    assert not handler._pending_approvals


@pytest.fixture
def hooks(monkeypatch):
    """Each approval hook event fired, with its decision."""
    fired: list[tuple[str, str]] = []

    async def _fire(_store, event, *, decision="", **_kw) -> None:
        fired.append((event, decision))

    monkeypatch.setattr(hook_approval_events, "_fire", _fire)
    return fired


def _linked(tmp_path, post):
    state, client = _make_state(tmp_path, context_builder=_context_builder())
    state.slack_client = AsyncMock()
    state.slack_client.post_blocks = AsyncMock(side_effect=post)
    state.sessions.get_slack_link = MagicMock(return_value=("", ""))
    slot = _make_slot()
    slot._slack_linked = True
    slot._slack_channel = "C1"
    slot._slack_thread_ts = "1700000000.000100"
    _set_stream(client, [_permission_event(), _complete_event()])
    return state, client, slot


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answered",
    ["in Slack", "in the dashboard", "thread left", "Slack taken down", "Slack replaced"],
)
async def test_a_linked_chats_card_waits_and_an_answer_elsewhere_ends_the_wait(
    tmp_path, waits, hooks, answered  # noqa: F811 - the fixture imported above
):
    sent: list[str] = []

    async def _post(_channel, _blocks, text, _thread=None) -> str:
        sent.append(text)
        if answered == "in Slack" and len(sent) == 2:
            asyncio.get_running_loop().create_task(_answer_approval(slot, "req-1", "approved"))
            return "1700000000.000200"
        if answered == "in the dashboard":
            await _answer_approval(slot, "req-1", "approved")
        elif answered != "in Slack":
            if answered == "thread left":
                slot._slack_linked = False
            else:
                state.slack_client = None if answered == "Slack taken down" else AsyncMock()
            asyncio.get_running_loop().create_task(_answer_approval(slot, "req-1", "approved"))
        raise _rate_limited()

    state, client, slot = _linked(tmp_path, _post)
    with _patch_stats():
        await _run_chat(state, slot, "hello")

    client.approve_tool.assert_awaited_once_with("req-1")
    client.reject_tool.assert_not_awaited()
    assert len(sent) == (2 if answered == "in Slack" else 1)
    assert waits == ([1.0, 1.0] if answered == "in Slack" else [1.0])
    assert not any("auto-declined" in str(m.get("content")) for m in slot.messages)
    await async_wait_until(lambda: len(hooks) >= 2)
    assert hooks == [("ApprovalRequested", ""), ("ApprovalDecided", "approved")]


@pytest.mark.asyncio
async def test_a_linked_card_slack_never_takes_is_declined_and_ends_for_the_hooks(
    tmp_path, waits, hooks  # noqa: F811 - the fixture imported above
):
    state, client, slot = _linked(tmp_path, AsyncMock(side_effect=_rate_limited()))
    with _patch_stats():
        await _run_chat(state, slot, "hello")

    client.approve_tool.assert_not_awaited()
    assert any("auto-declined" in str(m.get("content")) for m in slot.messages)
    await async_wait_until(lambda: len(hooks) >= 2)
    assert [event for event, _ in hooks] == ["ApprovalRequested", "ApprovalDecided"]
    assert hooks[1][1] != "approved"


@pytest.mark.asyncio
async def test_a_sessions_yes_during_the_wait_answers_the_linked_card(
    chat_of, waits  # noqa: F811 - the fixtures imported above
):
    chat = chat_of(OWNER_CHAT, "trust", deny_rules=False)
    chat.slot._slack_linked = True
    chat.slot._slack_channel, chat.slot._slack_thread_ts = "C1", "1700000000.000100"
    chat.state.sessions.get_slack_link = MagicMock(return_value=("", ""))

    async def _post(*_a, **_k) -> str:
        session_approvals.remember(chat.slot, ["cloud:aws ec2"])
        raise _rate_limited()

    chat.state.slack_client = AsyncMock()
    chat.state.slack_client.post_blocks = AsyncMock(side_effect=_post)

    await chat.turn(shell(1, EC2_ONE), answers={"req-1": NOBODY})

    assert chat.approved == ["req-1"]
    assert waits == [1.0] and chat.state.slack_client.post_blocks.await_count == 1


@pytest.mark.asyncio
async def test_a_turn_cancelled_while_its_linked_card_waits_leaves_no_open_prompt(
    tmp_path, monkeypatch, hooks
):
    waiting = asyncio.Event()

    async def _never(_post, *, unwanted=None):
        waiting.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(retry, "post_card", _never)
    state, client, slot = _linked(tmp_path, None)
    with _patch_stats():
        turn = asyncio.ensure_future(_run_chat(state, slot, "hello"))
        await waiting.wait()
        assert slot._approval_futures
        turn.cancel()
        await asyncio.gather(turn, return_exceptions=True)

    await async_wait_until(lambda: len(hooks) >= 2)
    assert hooks == [("ApprovalRequested", ""), ("ApprovalDecided", "expired")]
    assert not slot._approval_futures, "the chat does not stay blocked on it"
    client.approve_tool.assert_not_awaited()
