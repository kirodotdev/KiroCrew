"""After a takeover longer than the hold, or an ask that ran out, the chat goes on by itself.

``dashboard/browser_continue.py`` with a real chat slot whose turns are recorded: one turn
once the person handed the browser back and the chat is idle, and none when their own message,
a Stop, a usage limit or a closed chat comes first, or where the turn before it lost the chat's
mode.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import channel_turn_fakes
import channel_turns_helpers
import pytest
import slack_handler_helpers as slack_helpers
from channel_turns_helpers import (  # noqa: F401 -- autouse stubs register by import
    governance_fixture,
    published_fixture,
    spooled_fixture,
)
from chat_runner_coverage_helpers import (
    _complete,
    _quiet_sel,
    _runner_state,
    _set_stream,
    _settle,
    _slot,
)
from kas_workflow_helpers import FakeRuntime, make_router
from teammate_caller import TEAMMATE_INVITE, TEAMMATE_SUBJECT, enable_teammates
from test_browser_ops_route import _request
from test_teammate_revoked_kas_run import (
    _RUN_START,
    _gate_passes,
    _no_name_refusal,
    _revoke,
    _step_answer,
)

from conftest import MockSlackClient
from kiro_crew import usage_limit_pause
from kiro_crew.browser_harness import budgets
from kiro_crew.browser_harness import live_hub as lh
from kiro_crew.dashboard import (
    browser_continue,
    chat_runner,
    gateway_wake,
    mate_welcome,
    session_deliver,
    tailnet_live_allowlist,
)
from kiro_crew.dashboard.chat_utils_slots import effective_session_key
from kiro_crew.dashboard.deny_override import OUTSIDE_TEXT_META_KEY
from kiro_crew.dashboard.handlers import browser_ops
from kiro_crew.kas_workflows import router as router_mod
from kiro_crew.kas_workflows import wire
from kiro_crew.mcp_tools import browser as tool
from kiro_crew.messaging import turn_ceiling
from kiro_crew.providers.base import EVENT_TEXT_CHUNK, LLMEvent
from kiro_crew.shared_crew import ssm_invites, turn_gate
from kiro_crew.slack import handler as slack_handler
from kiro_crew.testing.wait import async_wait_until, default_timeout

pytestmark = pytest.mark.asyncio
KEY = "chat-1"
_REAL_TURN = mate_welcome.dispatch_hidden_turn


class _Chat:
    def __init__(self, state: Any) -> None:
        self.state, self.slot = state, state.get_or_create_slot(name=KEY)
        self.turns: list[str] = []
        self.hub = lh.get_live_hub()
        self.now = 1000.0
        self.hub._clock = lambda: self.now
        #: The session key of each Stop the session manager counted, from any surface.
        self.stops: list[str] = []
        state.sessions.stop_generation = self.stops.count

    async def held(self) -> None:
        """The person took over in the owner's own turn, whose step is parked."""
        self.hub.turn_started(KEY, "t1")
        _own_turn(self.slot)
        browser_continue.began(self.state, KEY)
        await self.hub.claim(KEY)
        self.hub.park(KEY)

    async def poll(self) -> dict[str, Any]:
        request = _request({"session_key": KEY})
        request.app.get.return_value = self.state
        self.hub._sleep = _instant
        answer: dict[str, Any] = json.loads((await browser_ops.api_browser_handback(request)).body)
        return answer

    async def ran_out(self, *contributors: str) -> dict[str, Any]:
        """The hold ended, and the turn after it, which ran the words of *contributors* too."""
        await self.held()
        self.slot._turn_contributors = contributors
        self.now += budgets.HOLD_TIMEOUT_S + 1
        self.hub.get(KEY).seen_at = self.now  # type: ignore[union-attr]  # their card is open
        answer = await self.poll()
        self.turn_over()
        return answer

    def turn_over(self) -> None:
        """What the end of a turn does here (``queue_cycle``)."""
        browser_continue.turn_ends(self.slot)
        self.slot._running_turn = None
        self.slot._turn_owner_sent = self.slot._turn_user_sent = False
        self.slot._turn_contributors = ()
        self.hub.turn_ended(KEY)

    @property
    def owed(self) -> Any:
        sess = self.hub.get(KEY)
        return sess.owed if sess is not None else None

    async def settled(self) -> None:
        """Every owed turn was started or dropped."""
        await async_wait_until(lambda: not self.owed and not gateway_wake._pending(self.state))


async def _instant(_seconds: float) -> None:
    await asyncio.sleep(0)


def _count(monkeypatch: pytest.MonkeyPatch, owner: Any, name: str) -> list[None]:
    """One entry per call of ``owner.name``, which still does its work."""
    calls: list[None] = []
    real = getattr(owner, name)

    def _counted(*args: Any, **kwargs: Any) -> Any:
        calls.append(None)
        return real(*args, **kwargs)

    monkeypatch.setattr(owner, name, _counted)
    return calls


@pytest.fixture()
def chat(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Chat]:
    lh.reset_live_hub()
    chat = _Chat(_runner_state(tmp_path)[0])
    for wait in ("SETTLE_SECONDS", "POLL_SECONDS"):
        monkeypatch.setattr(gateway_wake, wait, 0.001)  # flake-ok: a poll interval, not a bound
    monkeypatch.setattr(mate_welcome, "app_is_stopping", lambda _state: False)
    monkeypatch.setattr(usage_limit_pause, "hold_in_force", lambda: False)

    def _turn(
        _state: Any, slot: Any, prompt: str, *, human_seen: bool, rests_on: tuple[str, ...] = ()
    ) -> bool:
        assert slot is chat.slot and human_seen and rests_on == ()
        chat.turns.append(prompt)
        return True

    monkeypatch.setattr(mate_welcome, "dispatch_hidden_turn", _turn)
    yield chat
    lh.reset_live_hub()


async def test_the_hand_back_after_the_hold_starts_one_turn(
    chat: _Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    answer = await chat.ran_out()
    assert answer["hold_over"] is True and answer["continues"] is True
    again = await chat.poll()  # another call parked on the same hold
    assert again["continues"] is True
    looks = _count(monkeypatch, gateway_wake, "stopped_since")
    await async_wait_until(lambda: len(looks) > 2)
    assert chat.turns == [], "the person still has the browser"
    await chat.hub.release(KEY)
    await chat.settled()
    assert chat.turns == [browser_continue.HANDED_BACK]


async def test_work_in_the_real_window_is_no_hand_back(
    chat: _Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """**Open in Chrome**, then no sign of their card for more than ten minutes."""
    await chat.ran_out()
    sess = chat.hub.get(KEY)
    assert sess is not None
    sess.last_relay, sess.target_id = SimpleNamespace(closed=False, send=AsyncMock()), "T1"
    assert await chat.hub.open_in_browser(KEY)
    chat.now += 2 * budgets.TAKEOVER_IDLE_S + 1
    looks = _count(monkeypatch, gateway_wake, "stopped_since")
    await async_wait_until(lambda: len(looks) > 2 or not chat.owed)
    assert chat.turns == [] and sess.lock.held(), "they are still at work"
    await chat.hub.release(KEY)
    await chat.settled()
    assert chat.turns == [browser_continue.HANDED_BACK]


@pytest.mark.parametrize("ends", ["another look finds it quiet", "they close the live view"])
async def test_a_takeover_that_ends_without_a_hand_back_starts_nothing(
    chat: _Chat, ends: str
) -> None:
    await chat.ran_out()
    if ends == "they close the live view":
        assert await chat.hub.close_view(KEY)
    else:
        chat.now += budgets.TAKEOVER_IDLE_S
        assert chat.hub.in_control(KEY) is False
    await chat.settled()
    assert chat.turns == []


_THREAD = "slack:1.2"


class _Channels:
    """Each channel's own way in, up to the prompt: only the client, the session and the
    model's side are fakes."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._patch = monkeypatch
        self.prompts: list[str] = []

    def admission(self, on: bool, *, refuses: bool = False) -> None:
        self._patch.setattr(turn_gate, "admission_on", AsyncMock(return_value=on))
        no = SimpleNamespace(rejected=True, store_unavailable=False, reason=None)
        self._patch.setattr(
            turn_gate, "admit_turn", AsyncMock(return_value=no if refuses else None)
        )

    async def message(self, key: str, text: str = "leave it", **slack: Any) -> None:
        surface, _, thread = key.partition(":")
        if surface == "slack":
            provider = slack_helpers.FakeProvider()
            sessions = slack_helpers.FakeSessionManager(provider)
            client = MockSlackClient()
            await slack_handler.handle_message(
                client, sessions, "C1", text, thread, "9.9", "U1", **slack  # type: ignore[arg-type]
            )
            self.prompts += sessions.keys_seen
            return
        fakes = channel_turn_fakes.FakeSessions(
            channel_turn_fakes.ScriptedProvider(channel_turn_fakes.answer())
        )
        turns = channel_turns_helpers._turns(fakes, channel=surface)
        begun = _count(self._patch, fakes, "begin_turn")
        await turns.answer(
            channel_turns_helpers._asker(key), text, channel_turn_fakes.RecordingRenderer()
        )
        self.prompts += [key] * len(begun)


@pytest.fixture()
def channels(monkeypatch: pytest.MonkeyPatch) -> _Channels:
    return _Channels(monkeypatch)


@pytest.mark.parametrize("admission", [False, True], ids=["admission off", "admission on"])
@pytest.mark.parametrize("when", ["while the step waits", "after the turn"])
@pytest.mark.parametrize(
    ("runs_on", "arrives_on", "drops"),
    [
        (_THREAD, _THREAD, True),
        ("1.2", _THREAD, True),  # a link an older build stored
        ("discord:9", "discord:9", True),
        ("", f"dashboard:{KEY}", True),  # a conversation that resumed this chat
        (_THREAD, "slack:7.7", False),
        ("", "discord:9", False),
    ],
)
async def test_their_message_in_the_channel_calls_the_turn_off(
    chat: _Chat,
    channels: _Channels,
    runs_on: str,
    arrives_on: str,
    drops: bool,
    when: str,
    admission: bool,
) -> None:
    """As the message's own turn starts, with fair admission on or off (off as shipped)."""
    channels.admission(admission)
    chat.slot.linked_session_key = runs_on
    if when == "after the turn":
        await chat.ran_out()
        assert chat.owed
        await channels.message(arrives_on)
    else:
        await chat.held()
        await channels.message(arrives_on)
        chat.now += budgets.HOLD_TIMEOUT_S + 1
        chat.hub.get(KEY).seen_at = chat.now  # type: ignore[union-attr]
        assert (await chat.poll())["continues"] is not drops
        chat.turn_over()
    assert channels.prompts == [arrives_on]
    assert (chat.owed is None) is drops
    await chat.hub.release(KEY)
    await chat.settled()
    assert chat.turns == ([] if drops else [browser_continue.HANDED_BACK])


@pytest.mark.parametrize(
    "what",
    [
        "a nudge",
        "a monitor's wake",
        "a trusted Slack bot",
        "refused in Discord",
        "refused in Slack",
        "past the conversation's turn limit",
    ],
)
async def test_what_no_person_wrote_or_what_was_refused_leaves_the_turn(
    chat: _Chat, channels: _Channels, monkeypatch: pytest.MonkeyPatch, what: str
) -> None:
    key = _THREAD if "Slack" in what else "discord:9"
    channels.admission("Slack" in what, refuses="refused" in what)
    chat.slot.linked_session_key = key
    await chat.ran_out()
    if what == "a nudge":
        with turn_ceiling.generated_turn():
            await channels.message(key)
    elif what == "a monitor's wake":
        begun = AsyncMock()
        await turn_gate.run_channel_turn(
            session_key=key, text="over", automation=True, run=begun, refused=AsyncMock(), owner=""
        )
        begun.assert_awaited_once()
        channels.prompts.append(key)
    elif what == "a trusted Slack bot":
        await channels.message(key, from_trusted_bot=True)
    else:
        if "limit" in what:
            full = turn_ceiling.ConversationTurnCeiling(max_turns=1)
            full.check(key)
            monkeypatch.setattr(turn_ceiling, "_SHARED", full)
        await channels.message(key)
    if "limit" not in what:  # that one is counted once the session let it begin
        assert channels.prompts == ([] if "refused" in what else [key])
    assert chat.owed
    # A person's own message in the same conversation still calls it off.
    channels.admission(False)
    monkeypatch.setattr(turn_ceiling, "_SHARED", turn_ceiling.ConversationTurnCeiling())
    await channels.message(key)
    assert chat.owed is None


@pytest.mark.parametrize("polled", ["before", "after"])
@pytest.mark.parametrize("arrives", [True, False])
async def test_words_at_the_hand_back_are_the_turn_where_they_come_in(
    chat: _Chat, monkeypatch: pytest.MonkeyPatch, arrives: bool, polled: str
) -> None:
    """The page sends them as the person's own message. A send that failed leaves the turn."""
    if not arrives:
        monkeypatch.setattr(
            browser_continue, "_WORDS_SECONDS", 0.001
        )  # flake-ok: a poll interval, not a bound
    if polled == "before":
        await chat.ran_out()
        assert await chat.hub.release(KEY, note="I signed in") == lh.DELIVERED_CHAT
    else:
        await chat.held()
        chat.now += budgets.HOLD_TIMEOUT_S + 1
        assert await chat.hub.release(KEY, note="I signed in") == lh.DELIVERED_CHAT
        await chat.poll()
        chat.turn_over()
    if arrives:
        owed = chat.owed
        await async_wait_until(lambda: owed.prompt != browser_continue.HANDED_BACK)
        assert chat.turns == []
        browser_continue.forget(KEY)  # as their message is taken in
    await chat.settled()
    lost = browser_continue.HANDED_BACK + browser_continue.WORDS_LOST
    assert chat.turns == ([] if arrives else [lost])


async def test_it_waits_for_the_running_turn_to_end(
    chat: _Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = asyncio.Event()
    chat.slot.task = asyncio.ensure_future(gate.wait())
    await chat.ran_out()
    await chat.hub.release(KEY)
    looks = _count(monkeypatch, gateway_wake, "idle")
    await async_wait_until(lambda: len(looks) > 0)  # then it waits for that turn itself
    assert chat.turns == []
    gate.set()
    await chat.settled()
    assert len(chat.turns) == 1


async def test_nothing_starts_after_a_stop_a_message_or_another_step(
    chat: _Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard import chat_handlers
    from kiro_crew.dashboard.chat_api import turn_stop

    await chat.ran_out()

    async def _stop(*_a: Any, **_kw: Any) -> dict[str, Any]:
        chat.slot._stop_state = "soft_pending"  # counts it, as the first press does
        chat.slot._stop_state = "idle"
        return {}

    monkeypatch.setattr(chat_handlers, "stop_slot_turn", _stop)
    await turn_stop.stop_slot_turn_for_person(chat.state, chat.slot, person=True)
    await chat.settled()
    await chat.hub.release(KEY)

    await chat.ran_out()
    await browser_ops.run_browser_op(
        f"dashboard:{KEY}", "snapshot", {}, state=chat.state, caller=_request({})
    )
    assert not chat.owed
    await chat.hub.release(KEY)
    await asyncio.sleep(0)
    assert chat.turns == []


@pytest.mark.parametrize("linked", [False, True])
async def test_a_stop_during_the_hold_calls_off_what_a_late_poll_would_owe(
    chat: _Chat, linked: bool
) -> None:
    await chat.held()
    _stopped(chat, linked=linked)
    chat.now += budgets.HOLD_TIMEOUT_S + 1
    chat.hub.get(KEY).seen_at = chat.now  # type: ignore[union-attr]
    late = await chat.poll()
    assert late["hold_over"] is True and late["continues"] is False


async def test_a_stop_from_the_linked_channel_calls_the_turn_off(chat: _Chat) -> None:
    chat.slot.linked_session_key = "slack:C1:1.2"
    await chat.ran_out()
    assert chat.owed
    _stopped(chat, linked=True)
    await chat.settled()
    await chat.hub.release(KEY)
    await chat.settled()
    assert chat.turns == []
    # A press after it is their word again.
    assert browser_continue.ask_again(chat.state, KEY, "text") == ""
    await chat.settled()
    assert chat.turns == [browser_continue.ASK_AGAIN.format(kind="text")]


async def test_a_stop_that_comes_just_after_the_turn_ended_calls_the_turn_off(
    chat: _Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pressed as the turn ended: nothing runs any more, so no Stop is counted for it."""
    from kiro_crew.dashboard import chat_handlers

    monkeypatch.setattr(chat_handlers, "sel", lambda: MagicMock())
    await chat.ran_out()
    chat.hub.ask_ran_out(KEY, "a1", "text")
    assert chat.owed is not None
    answer = await chat_handlers.stop_slot_turn(chat.state, chat.slot)
    assert answer["info"] == "not running" and chat.owed is None
    await chat.hub.release(KEY)
    await chat.settled()
    assert chat.turns == []
    # Their own press after it stands.
    assert browser_continue.ask_again(chat.state, KEY, "text") == ""
    await chat.settled()
    assert chat.turns == [browser_continue.ASK_AGAIN.format(kind="text")]


def _stopped(chat: _Chat, *, linked: bool) -> None:
    if linked:
        chat.stops.append(effective_session_key(chat.slot))
    else:
        chat.slot._stop_state = "soft_pending"


async def test_a_stop_that_is_declined_leaves_the_follow_up(
    chat: _Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard import chat_handlers
    from kiro_crew.dashboard.chat_api import turn_stop

    async def _declined(*_a: Any, **_kw: Any) -> dict[str, Any]:
        return {"compacting": True}

    monkeypatch.setattr(chat_handlers, "stop_slot_turn", _declined)
    await chat.ran_out()
    await turn_stop.stop_slot_turn_for_person(chat.state, chat.slot, person=True)
    await chat.hub.release(KEY)
    await chat.settled()
    assert chat.turns == [browser_continue.HANDED_BACK]
    # One hold, one turn: a call that polls it late starts no second one.
    assert (await chat.poll())["continues"] is False


async def test_a_person_who_takes_it_again_before_the_chat_is_idle_is_waited_for(
    chat: _Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = asyncio.Event()
    chat.slot.task = asyncio.ensure_future(gate.wait())
    await chat.ran_out()
    await chat.hub.release(KEY)
    looks = _count(monkeypatch, gateway_wake, "idle")
    await async_wait_until(lambda: len(looks) > 0)
    chat.hub.turn_started(KEY, "t1")
    await chat.hub.claim(KEY)
    gate.set()
    waits = _count(monkeypatch, gateway_wake, "stopped_since")
    await async_wait_until(lambda: len(waits) > 2)
    assert chat.turns == []
    await chat.hub.release(KEY)
    await chat.settled()
    assert len(chat.turns) == 1


async def test_an_ask_opened_again_goes_from_the_card_once_its_turn_starts(
    chat: _Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    await chat.held()
    await chat.hub.release(KEY)
    chat.hub.ask_ran_out(KEY, "a", "text")
    chat.turn_over()
    monkeypatch.setattr(usage_limit_pause, "hold_in_force", lambda: True)
    assert browser_continue.ask_again(chat.state, KEY, "text") == "usage_limit"
    assert chat.hub.get(KEY).ask_lapsed is not None  # type: ignore[union-attr]
    monkeypatch.setattr(usage_limit_pause, "hold_in_force", lambda: False)
    # A limit row that names no reset holds a turn nobody asked for, not this press.
    monkeypatch.setattr(gateway_wake, "limit_holds", lambda _slot: True)
    assert browser_continue.ask_again(chat.state, KEY, "text") == ""
    await async_wait_until(lambda: chat.hub.get(KEY).ask_lapsed is None)  # type: ignore
    assert chat.turns == [browser_continue.ASK_AGAIN.format(kind="text")]
    assert browser_continue.ask_again(chat.state, "gone", "text") == "stale"


async def test_a_usage_limit_a_closed_chat_and_a_stopping_gateway_start_nothing(
    chat: _Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    await chat.ran_out()
    monkeypatch.setattr(usage_limit_pause, "hold_in_force", lambda: True)
    await chat.hub.release(KEY)
    await chat.settled()
    monkeypatch.setattr(usage_limit_pause, "hold_in_force", lambda: False)
    await chat.ran_out()
    monkeypatch.setattr(mate_welcome, "app_is_stopping", lambda _state: True)
    await chat.hub.release(KEY)
    await chat.settled()
    monkeypatch.setattr(mate_welcome, "app_is_stopping", lambda _state: False)
    await chat.ran_out()
    del chat.state._slots[KEY]
    await chat.hub.release(KEY)
    await chat.settled()
    assert chat.turns == []


async def test_a_limit_that_is_over_by_the_hand_back_holds_nothing(
    chat: _Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(usage_limit_pause, "hold_in_force", lambda: True)
    await chat.ran_out()
    looks = _count(monkeypatch, gateway_wake, "stopped_since")
    await async_wait_until(lambda: len(looks) > 2)
    monkeypatch.setattr(usage_limit_pause, "hold_in_force", lambda: False)
    await chat.hub.release(KEY)
    await chat.settled()
    assert chat.turns == [browser_continue.HANDED_BACK]


async def test_what_is_owed_last_is_what_the_waiting_turn_says(chat: _Chat) -> None:
    """A second call joins the wait that is on, and one turn starts."""
    await chat.ran_out()
    assert browser_continue.ask_again(chat.state, KEY, "otp") == ""
    assert len(gateway_wake._pending(chat.state)) == 1
    await chat.hub.release(KEY)
    await chat.settled()
    assert chat.turns == [browser_continue.ASK_AGAIN.format(kind="otp")]


@pytest.mark.parametrize("reset_in", ["its own tab", "another tab of the conversation"])
async def test_a_conversation_that_was_reset_is_owed_nothing(chat: _Chat, reset_in: str) -> None:
    from kiro_crew.dashboard.terminal_run_output import drop

    tab = chat.slot
    if reset_in != "its own tab":
        tab = chat.state.get_or_create_slot(name="chat-2")
        chat.slot.linked_session_key = tab.linked_session_key = "slack:C1:1.2"
    await chat.ran_out()
    chat.hub.ask_ran_out(KEY, "a", "text")
    assert chat.hub.get(KEY).ask_lapsed is not None  # type: ignore[union-attr]
    drop(chat.state, tab)
    assert chat.hub.get(KEY).ask_lapsed is None  # type: ignore[union-attr]
    await chat.hub.release(KEY)
    await chat.settled()
    assert chat.turns == []


def _own_turn(slot: Any, **marks: Any) -> Any:
    """The owner's own turn runs on *slot*, with *marks* on the turn."""
    slot._running_turn = SimpleNamespace(**marks)
    slot._turn_owner_sent = slot._turn_user_sent = True
    return slot._running_turn


#: What the running turn, and its chat, say of a turn that takes less than the chat's own mode.
#: One another party opened (an app, a card, a sender, a restored entry) opens in no chat mode.
_OUTSIDE: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {
    "opened by another": ({}, {"_turn_owner_sent": False, "_turn_mode_opener": False}),
    "a Dashboard card's": ({"_card_origin": True}, {}),
    "in an app's chat": ({}, {"_app": "notes"}),
    "a channel's": ({}, {"_turn_channel_origin": True}),
    "steered by another": (
        {},
        {"_turn_owner_sent": False, "_turn_mode_opener": True, "_turn_foreign_steered": True},
    ),
    "a run a channel started": ({}, {"_turn_run_from_channel": True}),
    "a job's wake after a card's turn": ({"_kas_wake": True}, {"_wake_card_wrote": True}),
    "such a wake the gateway started": (
        {},
        {
            "task": lambda: asyncio.get_running_loop().create_future(),
            "_turn_job_wake": True,
            "_wake_card_wrote": True,
        },
    ),
}


@pytest.mark.parametrize("comes", ["as it opens", "while the step waits"])
@pytest.mark.parametrize("whose", _OUTSIDE)
async def test_a_turn_that_takes_less_than_the_chats_mode_goes_on_with_nothing_by_itself(
    chat: _Chat, whose: str, comes: str
) -> None:
    """The turn that would follow takes the chat's whole mode."""
    marks, slot = _OUTSIDE[whose]
    await chat.held()
    if comes == "while the step waits":
        browser_continue.began(chat.state, KEY)
        assert chat.hub.get(KEY).goes_on()  # type: ignore[union-attr]
    chat.slot._running_turn.__dict__.update(marks)
    for name, value in slot.items():
        setattr(chat.slot, name, value() if callable(value) else value)
    if comes == "as it opens":
        browser_continue.began(chat.state, KEY)
    chat.now += budgets.HOLD_TIMEOUT_S + 1
    assert browser_continue.owe(chat.state, KEY) is False
    chat.hub.ask_ran_out(KEY, "a1", "text")
    assert "ask_lapsed" not in lh.live_event(chat.hub.get(KEY))  # type: ignore[arg-type]


async def test_a_teammate_who_lost_access_since_leaves_nothing_owed(
    chat: _Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Their words ran in the turn. Asked right before the turn that follows starts."""
    gone: list[str] = []
    monkeypatch.setattr(tailnet_live_allowlist, "revoked", lambda login: login in gone)
    await chat.held()
    chat.slot._turn_contributors = ("tailscale:bo",)
    chat.now += budgets.HOLD_TIMEOUT_S + 1
    chat.hub.get(KEY).seen_at = chat.now  # type: ignore[union-attr]
    assert (await chat.poll())["continues"] is True
    chat.hub.ask_ran_out(KEY, "a1", "text")
    chat.turn_over()
    sess = chat.hub.get(KEY)
    assert sess is not None and sess.goes_on() and sess.ask_lapsed is not None
    looks = _count(monkeypatch, gateway_wake, "stopped_since")
    await async_wait_until(lambda: len(looks) > 2)
    gone.append("bo")
    await chat.hub.release(KEY)
    await chat.settled()
    assert browser_continue.ask_again(chat.state, KEY, "text") == "stale"
    assert chat.turns == []


@pytest.mark.parametrize("asked", [False, True])
async def test_a_revoke_reaches_the_workflow_the_turn_that_follows_started(
    chat: _Chat, monkeypatch: pytest.MonkeyPatch, asked: bool
) -> None:
    """The real turn goes on with a teammate's words, so its workflow run rests on them too."""
    enable_teammates(monkeypatch)
    monkeypatch.setattr(ssm_invites, "_cache", {TEAMMATE_INVITE: {"secret_sha256": "x"}})
    monkeypatch.setattr(mate_welcome, "dispatch_hidden_turn", _REAL_TURN)
    monkeypatch.setattr(chat_runner, "kas_workflows_enabled", lambda _cfg: True)
    router = make_router(gate=_gate_passes, name_grant=_no_name_refusal, audit=lambda **_kw: None)
    monkeypatch.setattr(router_mod, "_ROUTER", router)
    slot, runtime = chat.slot, FakeRuntime()
    client = chat.state.sessions.get_or_create.return_value[0]
    client.client = SimpleNamespace(
        runtime=runtime, session_id="acp-parent", pop_pending_oauth_requests=lambda: []
    )
    slot._titled = slot._trust = True
    marks: list[tuple[bool, ...]] = []

    async def _stream(*_a: Any, **_k: Any) -> Any:
        router.sink_for(runtime).on_notification(wire.NOTIFY_RUN_START, dict(_RUN_START))
        marks.append((slot._turn_user_sent, slot._turn_owner_sent, slot._turn_teammate_sent))
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="I started the workflow.")
        yield _complete()

    monkeypatch.setattr(client, "stream", _stream)
    await chat.ran_out(TEAMMATE_SUBJECT)
    with _quiet_sel():
        if asked:
            browser_continue.forget(KEY)
            assert browser_continue.ask_again(chat.state, KEY, "text") == ""
        await chat.hub.release(KEY)
        await async_wait_until(lambda: bool(marks) and slot._running_turn is None)
        await _settle(slot)
    assert marks == [(False, False, False)]  # the gateway's turn, not theirs or the owner's
    assert await _step_answer(router, runtime, "a") == "yes"
    _revoke()
    assert await _step_answer(router, runtime, "b") == "held"


@pytest.mark.parametrize("came_in", [False, True])
async def test_a_servers_words_steered_in_after_the_hold_ran_out_leave_nothing_owed(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, came_in: bool
) -> None:
    """The real turn and the real steer: what the turn became is read before its marks go."""
    state, client = _runner_state(tmp_path)
    client.supports_steer, client.steer = True, AsyncMock(return_value=True)
    state._slots[KEY] = slot = _slot(KEY)
    slot._acp_client = client
    lh.reset_live_hub()
    hub = lh.get_live_hub()
    ran: list[bool] = []

    async def _turn(*_a: Any, **_k: Any) -> Any:
        if not ran:
            hub.turn_started(KEY, "t1")
            browser_continue.began(state, KEY)
            await hub.claim(KEY)
            hub.park(KEY)
            ran.append(browser_continue.owe(state, KEY))
            hub.ask_ran_out(KEY, "a", "text")
            assert hub.get(KEY).ask_lapsed is not None  # type: ignore[union-attr]
            if came_in:
                wake = session_deliver.resource("srv", "rsub_1", steer=True, delta=True)
                await session_deliver._steer_resource_wake(
                    state, slot, "the page changed", wake, None, False
                )
                assert slot._turn_foreign_steered is True
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="They have the browser.")
        yield _complete()

    monkeypatch.setattr(client, "stream", _turn)
    with _quiet_sel():
        slot.task = asyncio.ensure_future(
            chat_runner._run_chat(
                state, slot, "sign me in", _directive_user_origin=True, _directive_owner_origin=True
            )
        )
        await slot.task
        await _settle(slot)
    sess = hub.get(KEY)
    assert ran == [True] and sess is not None and slot._running_turn is None
    left = (sess.owed is not None, sess.ask_lapsed is not None, sess.goes_on())
    assert left == ((False,) * 3 if came_in else (True,) * 3)
    browser_continue.forget(KEY)
    await async_wait_until(lambda: not gateway_wake._pending(state))
    lh.reset_live_hub()


async def test_who_opened_a_turn_decides_as_the_chat_runner_marks_it(chat: _Chat) -> None:
    """An app's message, or one read back from disk, opens a turn with no chat mode."""
    from kiro_crew.dashboard import deny_override

    await chat.held()
    for turn, outside in (
        (SimpleNamespace(_crew_log_actor="app"), True),
        (SimpleNamespace(_turn_provenance_restored=True), True),
        (SimpleNamespace(_queued_entries=[{"meta": {OUTSIDE_TEXT_META_KEY: True}}]), True),
        (SimpleNamespace(_crew_log_actor="autonudge"), False),
    ):
        assert deny_override.opener_is_outside(turn) is outside
        chat.slot._turn_owner_sent, chat.slot._running_turn = False, turn
        deny_override.note_turn_opener(
            chat.slot, getattr(turn, "_crew_log_actor", ""), False, outside_text=outside
        )
        browser_continue.began(chat.state, KEY)
        assert chat.hub.get(KEY).goes_on() is not outside  # type: ignore[union-attr]


async def test_a_turn_nobody_can_name_goes_on_with_nothing(chat: _Chat) -> None:
    await chat.held()
    sess = chat.hub.get(KEY)
    assert sess is not None and lh.LiveSession(KEY).goes_on() is False
    own = chat.slot._running_turn
    browser_continue.began(chat.state, KEY)
    chat.slot._running_turn = SimpleNamespace()  # the next turn lends the old one nothing
    assert sess.goes_on() is False
    for gone in ("turn", "tab"):
        chat.slot._running_turn = own
        browser_continue.began(chat.state, KEY)
        assert sess.goes_on() is True
        if gone == "turn":
            chat.slot._running_turn = None
        else:
            chat.state._slots.pop(KEY)
        browser_continue.began(chat.state, KEY)
        chat.slot._running_turn = own
        assert sess.goes_on() is False, gone


async def test_a_job_wake_nobody_read_yet_may_be_the_one_that_browses(
    chat: _Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard import background_tasks

    await chat.held()
    chat.slot._wake_card_wrote = True
    waits = [True]
    monkeypatch.setattr(background_tasks, "_wake_pending", lambda *_a: waits[0])
    for waiting in (True, False):
        waits[0] = waiting
        browser_continue.began(chat.state, KEY)
        assert chat.hub.get(KEY).goes_on() is not waiting  # type: ignore[union-attr]


async def test_a_refused_step_leaves_what_the_chat_is_owed(
    chat: _Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    await chat.ran_out()

    async def _sites(*_a: Any, **_k: Any) -> tuple[str, ...]:
        return ("https://allowed.example",)

    monkeypatch.setattr(browser_ops, "slot_sites", _sites)
    monkeypatch.setattr(browser_ops, "_off_site_url", lambda *_a: "https://other.example")
    answer, _status = await browser_ops.run_browser_op(
        f"dashboard:{KEY}", "navigate", {}, state=chat.state, caller=_request({})
    )
    assert answer["code"] == "site_not_allowed" and chat.owed
    browser_continue.forget(KEY)


async def test_a_run_with_no_chat_is_owed_nothing(chat: _Chat) -> None:
    assert browser_continue.owe(chat.state, "subagent_x") is False
    assert browser_continue.owe(None, KEY) is False
    browser_continue.forget(KEY)


async def test_the_agent_is_told_that_it_goes_on_only_where_it_does(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tool.mcp_core, "_post", lambda *a, **k: {})
    for payload, said in (
        ({"hold_over": True, "continues": True}, "once they hand it back"),
        # A gateway from before this answers without the word.
        ({"hold_over": True}, "Continue when they say they are done"),
    ):
        monkeypatch.setattr(tool, "_post_handback", lambda *a, _p=payload, **k: (200, _p))
        wait = tool._HandbackWait(
            op="click",
            op_args={},
            body_key=KEY,
            session_header="",
            timeout_s=default_timeout(),
            interrupted=False,
            interrupted_text="",
        )
        text = wait.step()
        assert text is not None and "user_in_control" in text and said in text


@pytest.mark.parametrize(("actor", "kept"), [("", False), ("gateway", True)])
async def test_only_the_persons_own_message_drops_the_owed_turn(
    tmp_path: Any, actor: str, kept: bool
) -> None:
    state, client = _runner_state(tmp_path)
    state._slots[KEY] = slot = _slot(KEY)
    lh.reset_live_hub()
    lh.get_live_hub().turn_started(KEY, "t1")
    lh.get_live_hub().get(KEY).owed = browser_continue._Owed("", None, (0, 0), None)  # type: ignore
    _set_stream(client, [LLMEvent(kind=EVENT_TEXT_CHUNK, text="Yes."), _complete()])
    with _quiet_sel():
        await chat_runner._run_chat(
            state, slot, "go on", _turn_actor=actor, _directive_user_origin=not actor
        )
    await _settle(slot)
    assert (lh.get_live_hub().get(KEY).owed is not None) is kept  # type: ignore[union-attr]
    lh.reset_live_hub()


@pytest.mark.parametrize(("person", "kept"), [(True, False), (False, True)])
async def test_the_persons_words_steered_into_the_turn_drop_the_owed_turn(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, person: bool, kept: bool
) -> None:
    from chat_test_helpers import _make_state
    from steer_requeue_helpers import _running_slot

    from kiro_crew.dashboard.chat_delivery import steer_into_running_turn

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    slot = _running_slot(state)
    slot._acp_client = MagicMock(supports_steer=True, steer=AsyncMock(return_value=True))
    lh.reset_live_hub()
    lh.get_live_hub().turn_started(slot.key, "t1")
    lh.get_live_hub().get(slot.key).owed = browser_continue._Owed("", None, (0, 0), None)  # type: ignore
    await steer_into_running_turn(state, slot, "leave it there", user_origin=person)
    assert (lh.get_live_hub().get(slot.key).owed is not None) is kept  # type: ignore
    lh.reset_live_hub()
