"""A chat channel's approval card stays open while its turn goes on.

``TurnDriver`` runs here with a scripted provider and each channel's own decider; the
person presses, or types, when the test says so. What a renderer shows at the wait runs
against each channel's recording client.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, Callable
from unittest.mock import MagicMock

import pytest
import test_slack_transport_dispatch_flat_dm as flat_dm
from channel_turn_fakes import FakeSessions as PipelineSessions
from channel_turn_fakes import RecordingRenderer, ScriptedProvider, answer
from channel_turns_helpers import KEY as PIPELINE_KEY
from channel_turns_helpers import (  # noqa: F401 (autouse stubs)
    _answer,
    _asker,
    _turns,
    governance_fixture,
    published_fixture,
    spooled_fixture,
)
from discord_helpers import FakeClient as FakeDiscordClient
from telegram_helpers import FakeClient as FakeTelegramClient
from telegram_helpers import _dispatcher as _telegram_dispatcher
from telegram_helpers import _dm
from test_channel_turns import _Hook
from test_late_approvals import _Provider, _request, _wait_for_a_card
from test_slack_renderer import _RecSlack

from kiro_crew import late_approvals, platform_compat
from kiro_crew.acp.types import STOP_REASON_CANCELLED
from kiro_crew.constants import DENY_CAUSE_APPROVAL_TIMEOUT
from kiro_crew.deny_notice import DENY_CAUSE_APPROVAL_DEFERRED
from kiro_crew.discord import renderer_approval as discord_approval
from kiro_crew.discord import renderer_status as discord_status
from kiro_crew.discord.renderer import DiscordRenderer
from kiro_crew.discord.transport import DISCORD_CAPABILITIES
from kiro_crew.messaging import APPROVAL_INTERACTIVE, TurnDriver, approval, late_cards
from kiro_crew.messaging.dispatch import DISCORD_DRIFT, MonitorWake
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent
from kiro_crew.session_allocation import SessionAllocationService
from kiro_crew.slack import renderer as slack_renderer
from kiro_crew.slack.renderer import SlackApprovalDecider, SlackRenderer
from kiro_crew.teams.approvals import TeamsApprovalDecider
from kiro_crew.telegram import renderer_approval as telegram_approval
from kiro_crew.telegram import renderer_status as telegram_status
from kiro_crew.telegram.renderer import TelegramRenderer
from kiro_crew.telegram.transport import TELEGRAM_CAPABILITIES
from kiro_crew.testing.wait import async_wait_until
from kiro_crew.whatsapp.transport_dispatch import WhatsAppDispatcher

KEY = "chan:agentA:direct:u1"
ROOM = "room-1"


def _look_every(patch: pytest.MonkeyPatch, secs: float) -> None:
    patch.setattr(late_approvals, "_LOOK_SECS", secs)
    patch.setattr(late_cards, "_LOOK_SECS", secs)


@pytest.fixture(autouse=True)
def _short_wait(_floor_monkeypatch):
    _wait_for_a_card(_floor_monkeypatch, 0.01)
    _look_every(_floor_monkeypatch, 0.01)
    yield
    approval.reset_for_tests()


class _Channel:
    """One channel's decider, how its prompt opens and how its person answers."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.nonces: dict[str, str] = {}
        self.widgets = approval.PendingApprovals("webex")
        self.decider: Any = {
            "slack": lambda: SlackApprovalDecider(session_key=KEY),
            "discord": lambda: discord_approval.DiscordApprovalDecider(session_key=KEY),
            "telegram": lambda: telegram_approval.TelegramApprovalDecider(session_key=KEY),
            "teams": lambda: TeamsApprovalDecider(session_key=KEY),
            "webex": lambda: approval.SessionApprovalDecider(self.widgets, session_key=KEY),
            "whatsapp": lambda: approval.TextReplyApprovalDecider(KEY),
        }[name]()

    def draw(self, rid: str) -> None:
        key = f"{KEY}:{rid}"
        if self.name == "discord":
            self.nonces[rid] = discord_approval.DiscordApprovalDecider.register_nonce(key)
        elif self.name == "telegram":
            self.nonces[rid] = f"n{rid}"
            telegram_approval.TelegramApprovalDecider.arm(key, self.nonces[rid])
        elif self.name == "webex":
            self.nonces[rid] = self.widgets.reserve(KEY, rid)
        elif self.name == "teams":
            self.nonces[rid] = f"n{rid}"
            self.decider.arm(rid, self.nonces[rid])
        elif self.name == "whatsapp":
            approval.open_approval(KEY, rid, conversation_id=ROOM)
        else:
            self.nonces[rid] = self.decider.reserve(rid)

    def press(self, rid: str, approved: bool) -> bool:
        key, nonce = f"{KEY}:{rid}", self.nonces.get(rid, "")
        if self.name == "whatsapp":
            verdict = approval.APPROVE if approved else approval.DENY
            return approval.deliver_verdict(KEY, verdict, ROOM) != approval.RECEIPT_EXPIRED
        if self.name == "webex":
            return self.widgets.resolve(KEY, approved, request_id=rid, expected_nonce=nonce)
        if self.name == "teams":
            return self.decider.resolve(rid, nonce, approved=approved)
        return type(self.decider).resolve_global(key, approved, nonce=nonce)


CHANNELS = ("slack", "discord", "telegram", "teams", "webex", "whatsapp")
BUTTONS = ("slack", "discord", "telegram")


class _Shown(RecordingRenderer):
    """A renderer that opens the channel's prompt as the channel's own does."""

    def __init__(self, channel: _Channel) -> None:
        super().__init__()
        self.channel = channel
        self.cards: list[str] = []
        self.waits: list[str] = []

    async def on_prompt_choice(self, options: Any, request_id: Any, *args: Any) -> None:
        self.cards.append(str(request_id))
        self.channel.draw(str(request_id))

    async def on_person_wait(self) -> None:
        self.waits.append("".join(self.shown))


class _Scripted(_Provider):
    """Asks for *calls*, one list for each prompt, then answers."""

    def __init__(self, *calls: list[LLMEvent]) -> None:
        super().__init__(0)
        self.calls = list(calls)
        self.wire: list[tuple[str, str]] = []

    async def stream(self, message: str, **_kw):
        self.prompts.append(str(message))
        for call in self.calls.pop(0) if self.calls else []:
            yield call
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=f"answer {len(self.prompts)}")
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

    async def approve_tool(self, request_id, **_kw) -> bool:
        self.wire.append(("yes", str(request_id)))
        return True

    async def reject_tool(self, request_id, **_kw) -> None:
        self.wire.append(("no", str(request_id)))


def _call(n: int, command: str = "make deploy") -> LLMEvent:
    return _request(command, request_id=f"r{n}", tool_call_id=f"t{n}")


class _Turn:
    def __init__(
        self,
        name: str,
        *calls: list[LLMEvent],
        awaited: Callable[[], bool] | None = lambda: False,
        **driver: Any,
    ) -> None:
        self.channel = _Channel(name)
        self.renderer = _Shown(self.channel)
        self.provider = _Scripted(*calls)
        self.stop = False
        self.looks = 0
        driver.setdefault("decider", self.channel.decider)
        self.driver = TurnDriver(
            self.provider,
            self.renderer,
            approval_mode=APPROVAL_INTERACTIVE,
            audit_session_key=KEY,
            stopped=self._stopped,
            turn_awaited=awaited,
            **driver,
        )

    def _stopped(self) -> bool:
        self.looks += 1
        return self.stop

    async def looked_on(self) -> None:
        """The turn and its card looked several times more at what ends the wait."""
        seen = self.looks
        await async_wait_until(lambda: self.looks > seen + 5)

    def start(self) -> asyncio.Task[str]:
        return asyncio.create_task(self.driver.run("go"))

    async def at_its_end(self) -> None:
        await async_wait_until(lambda: bool(self.renderer.waits))


# ── What every channel does ──────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("name", CHANNELS)
async def test_the_agent_goes_on_and_a_late_yes_runs_the_call_once(name):
    turn = _Turn(name, [_call(1)], [_call(2), _call(3)])
    run = turn.start()
    await turn.at_its_end()
    assert turn.provider.wire == [("no", "r1")], "the call is declined for now"
    assert turn.renderer.waits[0].startswith("answer 1"), "the agent went on"
    assert turn.channel.press("r1", True)
    # The yes is used by the same call, once: the third ask draws a new card.
    await async_wait_until(lambda: turn.renderer.cards == ["r1", "r3"])
    assert turn.provider.wire[:2] == [("no", "r1"), ("yes", "r2")]
    assert "approved the call" in turn.provider.prompts[1]
    await async_wait_until(lambda: len(turn.renderer.waits) == 2)
    assert turn.channel.press("r3", False)
    text = await run
    assert turn.provider.wire == [("no", "r1"), ("yes", "r2"), ("no", "r3")]
    assert len(turn.provider.prompts) == 3
    assert text.count("answer") == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("name", CHANNELS)
async def test_a_card_answered_at_once_is_what_it_was(name, _floor_monkeypatch):
    _wait_for_a_card(_floor_monkeypatch, 30)
    turn = _Turn(name, [_call(1)])
    run = turn.start()
    await async_wait_until(lambda: turn.renderer.cards == ["r1"])
    assert turn.channel.press("r1", True)
    await run
    assert turn.provider.wire == [("yes", "r1")]
    assert len(turn.provider.prompts) == 1 and not turn.renderer.waits


@pytest.mark.asyncio
async def test_the_deferral_is_told_to_the_agent_as_nobodys_refusal():
    turn = _Turn("slack", [_call(1)])
    told: list[str] = []

    async def _steer(_event, _reason, *, cause, **_kw):
        told.append(cause)

    turn.driver._steer_host_deny = _steer  # type: ignore[method-assign]
    run = turn.start()
    await turn.at_its_end()
    assert told == [DENY_CAUSE_APPROVAL_DEFERRED]
    turn.channel.press("r1", False)
    await run


@pytest.mark.asyncio
@pytest.mark.parametrize("name", CHANNELS)
async def test_a_turn_nobody_opened_waits_each_card_out(name):
    """A monitor's or a nudge's wake passes no ``turn_awaited``."""
    turn = _Turn(name, [_call(1)], awaited=None)
    run = turn.start()
    await async_wait_until(lambda: turn.renderer.cards == ["r1"])
    await asyncio.sleep(0)
    assert turn.driver.cards is None and turn.provider.wire == []
    assert turn.channel.press("r1", True)
    await run
    assert turn.provider.wire == [("yes", "r1")] and not turn.renderer.waits


@pytest.mark.asyncio
async def test_a_sender_who_may_not_approve_gets_no_card():
    turn = _Turn("slack", [_call(1)], decider=None)
    await turn.start()
    assert turn.renderer.cards == [] and turn.provider.wire == [("no", "r1")]
    assert len(turn.provider.prompts) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("mark", ({"child_calls_marked": False}, {"sub_session_id": "child"}))
async def test_a_child_agents_call_waits_its_card_out(mark):
    call = _request(request_id="r1", **mark)
    turn = _Turn("slack", [call])
    run = turn.start()
    await async_wait_until(lambda: turn.renderer.cards == ["r1"])
    assert turn.driver.cards is not None and not turn.driver.cards.waits()
    turn.channel.press("r1", True)
    await run
    assert turn.provider.wire == [("yes", "r1")]


# ── How a card ends without an answer ────────────────────────────────────────


#: The channel's own window in the tests that see it end. No test needs it to last.
_OVER_SOON = 0.01


def _windows(patch: pytest.MonkeyPatch, secs: float = _OVER_SOON) -> None:
    patch.setattr(slack_renderer, "_APPROVAL_TIMEOUT", secs)
    patch.setattr(discord_approval, "_APPROVAL_TIMEOUT_S", secs)
    patch.setattr(telegram_approval, "_APPROVAL_TIMEOUT_S", secs)


@pytest.mark.asyncio
@pytest.mark.parametrize("name", BUTTONS)
async def test_a_card_outlives_the_channels_own_window_until_a_message_waits(
    name, _floor_monkeypatch
):
    _windows(_floor_monkeypatch)
    queued: list[str] = []
    looked: list[bool] = []

    def _awaited() -> bool:
        looked.append(bool(queued))
        return bool(queued)

    turn = _Turn(name, [_call(1)], awaited=_awaited)
    run = turn.start()
    # It asks only once the window it had before is over.
    await async_wait_until(lambda: len(looked) > 2)
    assert not run.done() and turn.driver.cards.waits()
    queued.append("a message")
    await run
    assert "Nobody answered" in turn.provider.prompts[1]
    assert not turn.channel.press("r1", True), "the card is closed"
    assert turn.provider.wire == [("no", "r1")]


@pytest.mark.asyncio
@pytest.mark.parametrize("name", BUTTONS)
async def test_a_message_does_not_close_a_card_within_the_channels_own_window(
    name, _floor_monkeypatch
):
    _windows(_floor_monkeypatch, 3600)
    turn = _Turn(name, [_call(1)], awaited=lambda: True)
    run = turn.start()
    await turn.at_its_end()
    await turn.looked_on()
    assert not run.done()
    assert turn.channel.press("r1", True)
    await run
    assert "approved the call" in turn.provider.prompts[1]


@pytest.mark.asyncio
@pytest.mark.parametrize("ends", ("yes", "no", "expired"))
async def test_an_answer_that_came_late_has_an_audit_row(ends, _floor_monkeypatch):
    log = MagicMock()
    _floor_monkeypatch.setattr(late_cards, "sel", lambda: log)
    if ends == "expired":
        _windows(_floor_monkeypatch)
    turn = _Turn("slack", [_call(1)], awaited=lambda: ends == "expired")
    run = turn.start()
    await turn.at_its_end()
    if ends != "expired":
        assert turn.channel.press("r1", ends == "yes")
    await run
    rows = [
        (c.kwargs["outcome"], c.kwargs["resources"].partition(" ")[0], c.kwargs["resources"][-16:])
        for c in log.log_api_access.call_args_list
        if "reason=a" in c.kwargs["resources"] and "deferred" not in c.kwargs["resources"]
    ]
    reason = "approval_expired" if ends == "expired" else "on=answered_late"
    outcome = "approved" if ends == "yes" else "denied"
    assert rows == [(outcome, "request_id=r1", reason)]


@pytest.mark.asyncio
async def test_teams_names_the_expiry_after_its_card_was_closed(_floor_monkeypatch):
    """Another card's wait can end during that edit, and it takes the cause."""
    _floor_monkeypatch.setattr("kiro_crew.teams.approvals.APPROVAL_TIMEOUT_SECS", _OVER_SOON)
    decider = TeamsApprovalDecider(session_key=KEY)
    taken: list[str] = []

    async def _edit(_rid: str) -> None:
        taken.append(late_cards.take_deny_cause(decider))

    decider.on_expired = _edit
    decider.arm("r1", "n1")
    assert not await decider(_call(1))
    assert taken == [""]
    assert late_cards.take_deny_cause(decider) == DENY_CAUSE_APPROVAL_TIMEOUT


@pytest.mark.asyncio
async def test_a_card_does_not_yield_while_its_agent_works():
    cards = late_cards.TurnCards(_Turn("slack").driver, lambda: True)
    cards.prompt_runs = True
    assert not cards._yields()
    cards.prompt_runs = False
    assert cards._yields()


@pytest.mark.asyncio
async def test_a_card_closes_after_two_hours(_floor_monkeypatch):
    _windows(_floor_monkeypatch)
    now = [100.0]
    _floor_monkeypatch.setattr(platform_compat, "deadline_now", lambda: now[0])
    turn = _Turn("slack", [_call(1)])
    run = turn.start()
    await turn.at_its_end()
    now[0] += late_cards.CARD_SECS - 1
    await turn.looked_on()
    assert not run.done()
    now[0] += 2
    await run
    assert "Nobody answered" in turn.provider.prompts[1]


@pytest.mark.asyncio
@pytest.mark.parametrize("name", CHANNELS)
async def test_a_stop_closes_the_card_and_sends_nothing_more(name):
    turn = _Turn(name, [_call(1)])
    run = turn.start()
    await turn.at_its_end()
    turn.stop = True
    await run
    assert len(turn.provider.prompts) == 1
    assert turn.driver.last_stop_reason == STOP_REASON_CANCELLED, "not a turn that ended well"
    assert not turn.channel.press("r1", True)


@pytest.mark.asyncio
async def test_a_cancelled_turn_leaves_no_open_card():
    turn = _Turn("slack", [_call(1)])
    run = turn.start()
    await turn.at_its_end()
    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run
    await async_wait_until(lambda: not SlackApprovalDecider._REGISTRY)
    assert not turn.channel.press("r1", True)


@pytest.mark.asyncio
@pytest.mark.parametrize("name", CHANNELS)
async def test_a_turn_that_fails_closes_its_card(name):
    turn = _Turn(name)

    async def _dies(_message: str, **_kw):
        yield _call(1)
        raise ConnectionError("the stream dropped")

    turn.provider.stream = _dies  # type: ignore[method-assign]
    with pytest.raises(ConnectionError):
        await turn.start()
    assert turn.provider.wire == [("no", "r1")]
    assert not turn.driver.cards.waits() and not turn.channel.press("r1", True)


@pytest.mark.asyncio
async def test_a_turn_the_backend_never_finished_does_not_wait_for_its_card():
    turn = _Turn("slack")

    async def _unfinished(_message: str, **_kw):
        yield _call(1)
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="error: overloaded")

    turn.provider.stream = _unfinished  # type: ignore[method-assign]
    await turn.start()
    assert not turn.renderer.waits and not turn.channel.press("r1", True)


# ── Whose yes it is ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_yes_given_to_the_owners_turn_is_not_used_by_someone_elses():
    turn = _Turn("slack", [_call(1)], [_call(2)])
    turn.driver.owners_turn = True
    run = turn.start()
    await turn.at_its_end()
    turn.driver.owners_turn = False
    turn.channel.press("r1", True)
    await async_wait_until(lambda: turn.renderer.cards == ["r1", "r2"])
    assert ("yes", "r2") not in turn.provider.wire
    turn.stop = True
    await run


@pytest.mark.asyncio
async def test_a_yes_ends_with_its_turn():
    turn = _Turn("slack", [_call(1)])
    run = turn.start()
    await turn.at_its_end()
    turn.channel.press("r1", True)
    await run
    assert len(turn.provider.prompts) == 2, "the agent did not use the yes"
    turn.provider.calls = [[_call(5)]]
    again = turn.start()
    await async_wait_until(lambda: turn.renderer.cards == ["r1", "r5"])
    turn.stop = True
    await again
    assert ("yes", "r5") not in turn.provider.wire


@pytest.mark.asyncio
async def test_another_command_does_not_use_the_yes():
    turn = _Turn("slack", [_call(1)], [_call(2, "make destroy")])
    run = turn.start()
    await turn.at_its_end()
    turn.channel.press("r1", True)
    await async_wait_until(lambda: turn.renderer.cards == ["r1", "r2"])
    turn.stop = True
    await run
    assert ("yes", "r2") not in turn.provider.wire


@pytest.mark.asyncio
async def test_a_yes_to_another_held_rule_is_not_used():
    turn = _Turn("slack")
    cards = late_cards.TurnCards(turn.driver, lambda: False)
    asked: list[str] = []

    async def _ask(n: int, held: list[str]) -> late_cards.CardAnswer:
        async def _show() -> None:
            asked.append(f"r{n}")
            turn.channel.draw(f"r{n}")

        async def _by_mode() -> str:
            return ""

        return await cards.ask_person(
            _call(n), held, _show, lambda: turn.channel.decider(_call(n)), _by_mode
        )

    with pytest.raises(late_approvals.ApprovalDeferred):
        await _ask(1, ["pushes"])
    turn.channel.press("r1", True)
    assert await cards.answered()
    with pytest.raises(late_approvals.ApprovalDeferred):
        await _ask(2, ["deletes"])
    assert asked == ["r1", "r2"]
    assert (await _ask(3, ["pushes"])).approved and asked == ["r1", "r2"]
    cards.close()


@pytest.mark.asyncio
async def test_trust_given_meanwhile_runs_the_call_and_closes_its_card():
    turn = _Turn("slack", [_call(1), _call(2)], auto_approve_session=lambda: turn.trusted)
    turn.trusted = False
    decline = turn.provider.reject_tool

    async def _then_trust(request_id, **kw) -> None:
        await decline(request_id, **kw)
        turn.trusted = True

    turn.provider.reject_tool = _then_trust  # type: ignore[method-assign]
    await turn.start()
    assert turn.provider.wire == [("no", "r1"), ("yes", "r2")]
    assert turn.renderer.cards == ["r1"] and not turn.renderer.waits


@pytest.mark.asyncio
async def test_what_the_agent_says_after_the_answer_is_the_reply_of_a_turn_a_directive_ended():
    turn = _Turn("slack", [_call(1)])
    run = turn.start()
    await turn.at_its_end()
    turn.driver.terminal_directive_applied = True
    turn.channel.press("r1", True)
    assert "answer 2" in await run
    assert not turn.driver.terminal_directive_applied


# ── Two cards of one turn ────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("name", BUTTONS)
async def test_each_card_ends_with_its_own_answer(name):
    turn = _Turn(name, [_call(1), _call(2, "make clean")])
    run = turn.start()
    await turn.at_its_end()
    assert turn.renderer.cards == ["r1", "r2"], "button cards are open side by side"
    assert turn.channel.press("r2", False)
    await async_wait_until(lambda: len(turn.provider.prompts) == 2)
    assert "make clean" in turn.provider.prompts[1]
    assert "make deploy" not in turn.provider.prompts[1]
    assert turn.channel.press("r1", True)
    await run
    assert "make deploy" in turn.provider.prompts[2]


def test_a_cause_belongs_to_the_card_whose_wait_ended():
    decider = SimpleNamespace(last_deny_cause=DENY_CAUSE_APPROVAL_TIMEOUT)
    assert late_cards.CardAnswer(False, late_cards.take_deny_cause(decider)).expired
    assert not late_cards.CardAnswer(False, late_cards.take_deny_cause(decider)).expired


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ("webex", "whatsapp"))
async def test_a_typed_answer_channel_shows_one_card_at_a_time(name):
    turn = _Turn(name, [_call(1), _call(2, "make clean")])
    run = turn.start()
    await turn.at_its_end()
    assert turn.renderer.cards == ["r1"], "a typed 1 names no card"
    assert turn.channel.press("r1", True)
    await async_wait_until(lambda: turn.renderer.cards == ["r1", "r2"])
    assert turn.channel.press("r2", False)
    await run


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ("webex", "whatsapp"))
async def test_trust_given_on_a_typed_card_answers_the_next_with_no_card(name, _floor_monkeypatch):
    answered = late_cards.TurnCards.answered

    async def _all_answered(cards, *args) -> bool:
        """The turn's wait, ended by the last answer: Trust answers the second call off the
        loop, and the agent can be told of the first one before that."""
        told = await answered(cards, *args)
        await async_wait_until(lambda: not cards._cards)
        return told

    _floor_monkeypatch.setattr(late_cards.TurnCards, "answered", _all_answered)
    trusted: list[bool] = []
    turn = _Turn(
        name,
        [_call(1), _call(2, "make clean")],
        [_call(3, "make clean")],
        auto_approve_session=lambda: bool(trusted),
    )
    run = turn.start()
    await turn.at_its_end()
    stream, cards = turn.provider.stream, turn.driver.cards

    async def _once_answered(message: str, **kw: Any):
        # The agent asks again once no card is open: Trust's yes to r3 closes an open r2.
        await async_wait_until(lambda: not cards._cards)
        async for event in stream(message, **kw):
            yield event

    turn.provider.stream = _once_answered  # type: ignore[method-assign]
    trusted.append(True)
    assert turn.channel.press("r1", True)
    await run
    assert turn.renderer.cards == ["r1"]
    assert ("yes", "r3") in turn.provider.wire
    assert "make clean" in "".join(turn.provider.prompts[1:])


@pytest.mark.asyncio
@pytest.mark.parametrize("late", (False, True))
async def test_a_call_a_mode_approved_behind_another_card_is_audited_as_the_modes(
    late, _floor_monkeypatch
):
    log = MagicMock()
    _floor_monkeypatch.setattr(late_cards, "sel", lambda: log)
    _floor_monkeypatch.setattr("kiro_crew.messaging.driver.sel", lambda: log)
    trusted: list[bool] = []
    turn = _Turn("webex", auto_approve_session=lambda: bool(trusted))
    cards = turn.driver.cards = late_cards.TurnCards(turn.driver, lambda: False)
    if not late:
        _wait_for_a_card(_floor_monkeypatch, 30)

    def _ask(n: int, command: str) -> asyncio.Task[Any]:
        ask = late_cards.answer(turn.driver, _call(n, command), held=[], purpose="")
        return asyncio.ensure_future(ask)

    first = _ask(1, "make deploy")
    await async_wait_until(lambda: turn.renderer.cards == ["r1"])
    second = _ask(2, "make clean")
    if late:
        await asyncio.wait({first, second})
    else:
        await asyncio.sleep(0)
        await async_wait_until(lambda: len(cards._shown._waiters or ()) == 1)
    trusted.append(True)
    turn.channel.press("r1", True)
    if late:
        assert isinstance(second.exception(), late_approvals.ApprovalDeferred)
        assert isinstance(first.exception(), late_approvals.ApprovalDeferred)
        assert await cards.answered()
        await async_wait_until(lambda: not cards._cards)
        rows = [c.kwargs for c in log.log_api_access.call_args_list]
        assert ("auto_approved", True) in [
            (row["outcome"], "request_id=r2" in row["resources"]) for row in rows
        ]
        assert any(row["resources"].endswith("reason=session_trust") for row in rows)
    else:
        assert (await first).mode == ""
        assert (await second).mode == "session_trust"
    assert turn.renderer.cards == ["r1"]
    cards.close()


@pytest.mark.asyncio
async def test_the_turn_audits_a_modes_answer_as_the_modes(_floor_monkeypatch):
    log = MagicMock()
    _floor_monkeypatch.setattr("kiro_crew.messaging.driver.sel", lambda: log)

    async def _by_trust(*_a: Any, **_k: Any) -> late_cards.CardAnswer:
        return late_cards.CardAnswer(True, mode="session_trust")

    _floor_monkeypatch.setattr(late_cards, "answer", _by_trust)
    await _Turn("webex", [_call(1)]).start()
    row = log.log_api_access.call_args_list[-1].kwargs
    assert row["outcome"] == "auto_approved"
    assert row["resources"].endswith("reason=session_trust")


@pytest.mark.asyncio
async def test_once_the_turn_went_on_only_a_number_answers_whatsapps_prompt():
    dispatcher = SimpleNamespace(
        _session_key=lambda *_a, **_k: KEY,
        sessions=None,
        transport=SimpleNamespace(is_operator=lambda _inbound: True),
    )

    def _typed(text: str) -> str:
        inbound = SimpleNamespace(conversation_id=ROOM, text=text)
        return WhatsAppDispatcher._consume_approval_reply(dispatcher, inbound)

    turn = _Turn("whatsapp", [_call(1)])
    run = turn.start()
    await turn.at_its_end()
    assert _typed("yes") == "", "a yes is a message to the agent now"
    assert _typed("1") == approval.RECEIPT_APPROVED
    await run
    assert "approved the call" in turn.provider.prompts[1]


@pytest.mark.asyncio
async def test_a_prompt_shown_after_the_turn_went_on_takes_only_a_number():
    turn = _Turn("whatsapp", [_call(1), _call(2, "make clean")])
    run = turn.start()
    await turn.at_its_end()
    turn.channel.press("r1", False)
    await async_wait_until(lambda: turn.renderer.cards == ["r1", "r2"])
    await turn.looked_on()
    assert approval.pending_for(KEY, ROOM).numbers_only
    turn.channel.press("r2", False)
    await run


# ── What the reader sees while the turn waits ────────────────────────────────


@pytest.mark.asyncio
async def test_slack_shows_the_reply_so_far_and_appends_the_rest():
    slack = _RecSlack()
    renderer = SlackRenderer(slack, "C1", "T1")
    await renderer.on_turn_start()
    await renderer.on_text_chunk("The part that is done.\n\n[OPTIONS: Ship it | Wait]\n\n")
    assert not [c for c in slack.calls if c[0] == "append_stream"]
    await renderer.on_person_wait()
    shown = "".join(c[1]["text"] for c in slack.calls if c[0] == "append_stream")
    assert "The part that is done." in shown and "OPTIONS" not in shown
    await renderer.on_text_chunk("Deployed.")
    await renderer.on_done()
    shown = "".join(c[1]["text"] for c in slack.calls if c[0] == "append_stream")
    assert shown.count("The part that is done.") == 1 and "Deployed." in shown
    assert "Ship it" in str(slack.calls), "the choices still get their buttons"


@pytest.mark.asyncio
@pytest.mark.parametrize("held, asked", ((False, False), (True, False), (True, True)))
@pytest.mark.parametrize("reply", ("", "The part that is done."))
async def test_slack_leaves_no_step_running_while_the_turn_waits(held, asked, reply):
    slack = _RecSlack()
    renderer = SlackRenderer(slack, "C1", "T1")
    await renderer.on_turn_start()
    await renderer.on_text_chunk("I will deploy now")
    renderer.tool_text_held = held
    await renderer.on_tool_call("t1", "make deploy")
    timer = renderer._tool_timer_task
    assert timer is not None
    if asked:  # The card shows the narration so far on its step.
        await renderer.on_prompt_choice([{"id": "allow", "label": "Allow"}], "r1", "make deploy")
    await renderer.on_tool_result("t1", "refused")
    if reply:
        renderer._accumulated = reply
    await renderer.on_person_wait()
    await asyncio.wait({timer})
    assert timer.cancelled() and renderer._tool_timer_task is None
    steps = [c[1] for c in slack.calls if c[0] == "append_task"]
    assert steps[-1]["status"] == "complete" and not renderer._active_task_id
    details = "".join(step["details"] for step in steps)
    assert details.count("I will deploy now") == 1 and details.count("refused") == 1
    assert ("I will deploy now…" in details) is held, "a narration without its end reads as cut"
    assert slack.calls[-1] == ("set_thread_status", {"status": "is waiting for your approval"})

    drawn = len(steps)
    if held:
        await renderer.on_text_continuation(".")
    await renderer.on_text_chunk("Deployed.")
    await renderer.on_done()
    assert len([c for c in slack.calls if c[0] == "append_task"]) == drawn
    shown = "".join(c[1]["text"] for c in slack.calls if c[0] == "append_stream")
    assert "Deployed." in shown and reply in shown


@pytest.mark.asyncio
async def test_slack_keeps_text_it_could_not_append(_floor_monkeypatch):
    slack = _RecSlack()
    renderer = SlackRenderer(slack, "C1", "T1")
    await renderer.on_turn_start()
    await renderer.on_text_chunk("The part that is done.")

    async def _refused(_text: str) -> bool:
        renderer._stream_debt = True
        return False

    _floor_monkeypatch.setattr(renderer, "_append_stream", _refused)
    await renderer.on_person_wait()
    assert renderer._accumulated == "The part that is done."
    assert not renderer._stream_debt, "the end of the turn sends it"


@pytest.mark.asyncio
async def test_slack_keeps_what_is_left_of_a_long_reply_it_sent_in_part(_floor_monkeypatch):
    slack = _RecSlack()
    renderer = SlackRenderer(slack, "C1", "T1")
    await renderer.on_turn_start()
    await renderer.on_text_chunk("first " * 2500 + "LAST")
    append, sent = renderer._append_stream, []

    async def _once(text: str) -> bool:
        sent.append(text)
        renderer._stream_debt = len(sent) > 1
        return len(sent) == 1 and await append(text)

    _floor_monkeypatch.setattr(renderer, "_append_stream", _once)
    await renderer.on_person_wait()
    assert len(sent) == 2, "the reply is longer than one append"
    _floor_monkeypatch.setattr(renderer, "_append_stream", append)
    await renderer.on_text_chunk("\n\nDeployed.")
    await renderer.on_done()
    shown = "".join(c[1]["text"] for c in slack.calls if c[0] == "append_stream")
    assert shown.count("first") == 2500 and shown.count("LAST") == 1 and "Deployed." in shown


@pytest.mark.asyncio
@pytest.mark.parametrize("same_message", (True, False))
async def test_slack_puts_what_a_wait_sent_only_into_an_edit_of_that_message(same_message):
    slack = _RecSlack()
    renderer = SlackRenderer(slack, "C1", "T1")
    await renderer.on_turn_start()
    await renderer.on_text_chunk("The part that is done.")
    await renderer.on_person_wait()
    renderer._use_slack_stream = False  # Slack takes no more appends.
    if not same_message:
        renderer._stream_ts = "a-placeholder"
    await renderer.on_text_chunk("Deployed.")
    await renderer.on_done()
    edit = [c[1]["text"] for c in slack.calls if c[0] == "update_message"][-1]
    assert "Deployed." in edit and ("The part that is done." in edit) is same_message


@pytest.mark.asyncio
async def test_slack_shows_text_that_came_after_a_wait_when_the_turn_fails():
    slack = _RecSlack()
    renderer = SlackRenderer(slack, "C1", "T1")
    await renderer.on_turn_start()
    await renderer.on_text_chunk("The part that is done.")
    await renderer.on_person_wait()
    await renderer.on_text_chunk("Half of the next")
    await renderer.release_held_text()
    shown = "".join(c[1]["text"] for c in slack.calls if c[0] == "append_stream")
    assert shown.count("The part that is done.") == 1 and "Half of the next" in shown


@pytest.mark.asyncio
async def test_slack_without_a_thread_sends_all_of_it_and_goes_on_in_a_new_message():
    slack = _RecSlack()
    renderer = SlackRenderer(slack, "D1", None)
    await renderer.on_turn_start()
    await renderer.on_text_chunk("first " * 1500 + "LAST")
    await renderer.on_person_wait()
    seen = str(slack.calls)
    assert "LAST" in seen, "not only its first part"
    assert renderer._stream_ts is None, "the next text does not replace it"
    before = len(slack.calls)
    await renderer.on_text_chunk("Deployed.")
    await renderer.on_done()
    after = str(slack.calls[before:])
    assert "Deployed." in after and "LAST" not in after and "first" not in after


@pytest.mark.asyncio
async def test_discord_shows_held_back_text_and_stops_typing(_floor_monkeypatch):
    _floor_monkeypatch.setattr("kiro_crew.discord.renderer._EDIT_THROTTLE_S", 1e9)
    client = FakeDiscordClient()
    renderer = DiscordRenderer(client, "c1", DISCORD_CAPABILITIES, session_key="sk")
    await renderer.on_text_chunk("first ")
    await renderer.on_text_chunk("second")
    assert "second" not in (client.final_text() or "")
    await renderer.on_person_wait()
    assert "first second" in client.final_text()
    assert renderer._person_wait
    renderer._set_phase("thinking")
    assert not renderer._person_wait, "it types again once the agent works"
    await renderer.close()


@pytest.mark.asyncio
async def test_telegram_shows_held_back_text_and_stops_typing(_floor_monkeypatch):
    _floor_monkeypatch.setattr("kiro_crew.telegram.renderer_live._EDIT_THROTTLE_S", 1e9)
    client = FakeTelegramClient()
    renderer = TelegramRenderer(client, 55, TELEGRAM_CAPABILITIES, session_key="sk")
    await renderer.on_text_chunk("first ")
    await renderer.on_text_chunk("second")
    await renderer.on_person_wait()
    assert "first second" in str(client.sent + client.edits)
    assert renderer._awaiting_approval and renderer._stall_mark() == ""
    await renderer.close()


def _type_every(patch: pytest.MonkeyPatch, module: Any, secs: float) -> None:
    patch.setattr(module, "_TYPING_REFRESH_S", secs)


async def _types(renderer: Any, sent: Callable[[], int]) -> bool:
    """Whether the typing loop sends a sign in its next few rounds."""
    before = sent()
    loop = asyncio.create_task(renderer._typing_loop())
    for _ in range(10):
        await asyncio.sleep(0)
    loop.cancel()
    await asyncio.wait({loop})
    return sent() > before


@pytest.mark.asyncio
async def test_discord_and_telegram_do_not_type_while_the_turn_waits(_floor_monkeypatch):
    _type_every(_floor_monkeypatch, discord_status, 0)
    _type_every(_floor_monkeypatch, telegram_status, 0)
    signs: list[str] = []

    async def _sign(*_a: Any, **_k: Any) -> None:
        signs.append("typing")

    discord, telegram = FakeDiscordClient(), FakeTelegramClient()
    discord.send_typing = telegram.send_typing = _sign  # type: ignore[method-assign]
    for renderer, again in (
        (
            DiscordRenderer(discord, "c1", DISCORD_CAPABILITIES, session_key="sk"),
            lambda r: r._set_phase("thinking"),
        ),
        (
            TelegramRenderer(telegram, 55, TELEGRAM_CAPABILITIES, session_key="sk"),
            lambda r: r._note_progress(),
        ),
    ):
        assert await _types(renderer, lambda: len(signs))
        await renderer.on_person_wait()
        assert not await _types(renderer, lambda: len(signs))
        again(renderer)
        assert await _types(renderer, lambda: len(signs)), "it types again once the agent works"
        await renderer.close()


def test_a_renderer_that_shows_nothing_new_needs_no_hook():
    renderer = RecordingRenderer()
    asyncio.run(renderer.on_person_wait())
    assert renderer.events == []


# ── Who waits for the turn ───────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_queued_message_or_a_waiting_turn_awaits_the_session():
    session = SimpleNamespace(queue=[], semaphore=asyncio.Semaphore(1))
    service = SimpleNamespace(
        _sessions={"k": session}, _owner=SimpleNamespace(_fold_key=lambda key: key.lower())
    )

    def _awaited(key: str = "K") -> bool:
        return SessionAllocationService.turn_awaited(service, key)

    assert not _awaited() and not _awaited("other")
    session.queue.append(("t", "hi", {}))
    assert _awaited()
    session.queue.clear()
    await session.semaphore.acquire()
    assert not _awaited(), "the turn that runs does not wait for itself"
    claim = asyncio.create_task(session.semaphore.acquire())
    await asyncio.sleep(0)
    assert _awaited()
    session.semaphore.release()
    await claim


# ── Which turns go on ────────────────────────────────────────────────────────


def _driver_kwargs(patch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []
    real = TurnDriver.__init__

    def _init(self: TurnDriver, *args: Any, **kwargs: Any) -> None:
        seen.append(kwargs)
        real(self, *args, **kwargs)

    patch.setattr(TurnDriver, "__init__", _init)
    return seen


def test_a_shared_pipeline_turn_goes_on_and_a_monitors_wake_does_not(_floor_monkeypatch):
    seen = _driver_kwargs(_floor_monkeypatch)
    sessions = PipelineSessions(ScriptedProvider(answer(), answer()))
    sessions.turn_awaited = lambda key: key == PIPELINE_KEY  # type: ignore[attr-defined]
    turns = _turns(sessions, drift=DISCORD_DRIFT)
    _answer(turns, asker=_asker(route=None))
    _answer(turns, asker=_asker(route=None), monitor=MonitorWake(_Hook(), lambda: True))
    assert seen[0]["turn_awaited"]() is True
    assert seen[1]["turn_awaited"] is None


def test_a_telegram_turn_goes_on(_floor_monkeypatch):
    seen = _driver_kwargs(_floor_monkeypatch)
    dispatcher, _client, sessions = _telegram_dispatcher({7})
    sessions.turn_awaited = lambda key: key.startswith("telegram:")
    asyncio.run(dispatcher.handle_message(_dm("hi")))
    assert seen[0]["turn_awaited"]() is True


def test_a_slack_turn_goes_on(_floor_monkeypatch):
    seen = _driver_kwargs(_floor_monkeypatch)
    flat_dm.TestFlatDmTransportWiring()._prep(_floor_monkeypatch)
    _floor_monkeypatch.setattr(
        flat_dm._LinkCapturingSessions, "turn_awaited", lambda _self, key: bool(key), raising=False
    )
    flat_dm.TestFlatDmTransportWiring()._run(
        _floor_monkeypatch, channel="C1", thread_ts="1.1", enabled=False
    )
    assert seen[0]["turn_awaited"]() is True
