"""A change card's outcome continues the chat that asked for it (``dashboard.card_continuation``).

Pinned with a real chat slot and the in-memory card store: one turn once the chat is
idle for an applied, failed or undone card, none for a Decline, none when a turn the
person started took the result first, none after a Stop, at a spent usage limit, in a
closed chat or while the gateway stops, one turn for cards answered together, the
chat's own approval mode, a Bot's own thread keeping its user-action note, and a chat
linked to a channel thread answering there. The turn runner is a stand-in that takes
the results as a real turn's start does; one test runs the real turn.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from change_cards_helpers import Clock, _propose
from chat_runner_coverage_helpers import _complete, _quiet_sel, _runner_state, _set_stream, _slot
from dashboard_approval_helpers import _context_builder
from test_trust_yolo_rule_table import CARD_RESULT

from kiro_crew import members as members_mod
from kiro_crew import usage_limit_pause
from kiro_crew.dashboard import card_continuation, gateway_wake, mate_user_actions, mate_welcome
from kiro_crew.dashboard.change_cards import CardStore
from kiro_crew.dashboard.chat_utils_injected_rows import (
    CARD_IDS_META_KEY,
    CARD_RESULT_KIND,
    USAGE_LIMIT_KIND,
)
from kiro_crew.dashboard.chat_utils_slots import effective_session_key
from kiro_crew.dashboard.handlers import guide_turn_origin
from kiro_crew.providers.base import EVENT_TEXT_CHUNK, LLMEvent
from kiro_crew.testing.wait import async_wait_until

KEY = "chat-1"
LINKED = "slack:C1:1.2"


def _applied(store: CardStore, value: str = "ultra-brief", *, person: bool = False) -> dict:
    params = {"path": "chat.verbosity", "value": value}
    rec = _propose(store, params=params, raised_on_person_turn=person)
    store.begin_step(rec, revision=1, op="apply", index=0)
    store.record_success(rec, op="apply", index=0, evidence={})
    store.complete_apply(rec, after={"value": value}, undo=[], undo_reason=None)
    return rec


def _failed(store: CardStore) -> dict:
    rec = _propose(store)
    store.begin_step(rec, revision=1, op="apply", index=0)
    store.record_failure(rec, op="apply", index=0, status=400, body={"code": "x"})
    return rec


def _undone(store: CardStore) -> dict:
    rec = _applied(store)
    store.complete_undo(rec)
    return rec


def _declined(store: CardStore) -> dict:
    rec = _propose(store)
    store.cancel(rec, 1)
    return rec


class _Chat:
    """A real slot whose turns are recorded instead of run, and its card store."""

    def __init__(self, state: Any):
        self.state = state
        self.slot = state.get_or_create_slot(name=KEY)
        self.store = CardStore(None, clock=Clock())
        state._change_card_store = self.store
        #: ``(slot, prompt, results heard, arguments)`` of each turn the outcome started.
        self.turns: list[tuple[Any, str, list[dict], dict[str, Any]]] = []
        #: The session key of each Stop the session manager recorded.
        self.stops: list[str] = []

    async def run_chat(self, _state: Any, slot: Any, prompt: str, **kwargs: Any) -> None:
        self.turns.append((slot, prompt, self.store.take_unreported(slot.key), kwargs))

    def answered(
        self,
        make: Callable[[CardStore], dict] = _applied,
        outcome: str = mate_user_actions.CARD_APPLIED,
        **kwargs: Any,
    ) -> dict:
        """A card of this chat was answered, and its route told the continuation."""
        rec = make(self.store)
        card_continuation.after_outcome(self.state, rec, outcome, **kwargs)
        return rec

    def stopped(self) -> None:
        """The person pressed Stop on the running turn (its stop state's first edge)."""
        self.slot._stop_state = "soft_pending"
        self.slot._stop_state = "idle"

    async def settle(self) -> None:
        await async_wait_until(
            lambda: not getattr(self.state, "_gateway_wakes", None),
            describe=lambda: "the wake",
        )
        task = self.slot.task
        if task is not None:
            await asyncio.wait({task})


def _run(tmp_path: Any, monkeypatch: Any, scenario: Callable[[_Chat], Awaitable[None]]) -> _Chat:
    monkeypatch.setattr(gateway_wake, "SETTLE_SECONDS", 0)
    monkeypatch.setattr(gateway_wake, "POLL_SECONDS", 0)

    async def go() -> _Chat:
        state, _client = _runner_state(tmp_path)
        state.subagents = None
        chat = _Chat(state)
        state.sessions.stop_generation = chat.stops.count
        monkeypatch.setattr("kiro_crew.dashboard.chat._run_chat", chat.run_chat)
        monkeypatch.setattr(mate_welcome, "app_is_stopping", lambda _state: False)
        await scenario(chat)
        await chat.settle()
        return chat

    return asyncio.run(go())


def _busy(chat: _Chat) -> asyncio.Event:
    """A turn is running in the chat until the event is set."""
    release = asyncio.Event()
    chat.slot.task = asyncio.get_running_loop().create_task(release.wait())
    return release


async def _turns_pass(count: int = 20) -> None:
    for _ in range(count):
        await asyncio.sleep(0)


def test_an_applied_card_starts_one_turn_in_the_asking_chat_once_idle(tmp_path, monkeypatch):
    async def scenario(chat):
        release = _busy(chat)
        chat.answered()
        await _turns_pass()
        assert chat.turns == []
        release.set()

    chat = _run(tmp_path, monkeypatch, scenario)
    [(slot, prompt, heard, kwargs)] = chat.turns
    assert slot is chat.slot and prompt == card_continuation.PROMPT
    assert [card["status"] for card in heard] == ["applied"]
    [row] = [m for m in chat.slot.messages if m["role"] == "inject"]
    assert row["meta"]["injectKind"] == CARD_RESULT_KIND
    assert kwargs["_current_message"] is row


@pytest.mark.parametrize(
    "make, outcome, status",
    [
        (_failed, mate_user_actions.CARD_APPLY_FAILED, "failed"),
        (_undone, mate_user_actions.CARD_UNDONE, "undone"),
    ],
)
def test_a_failed_apply_and_an_undo_start_the_turn_too(
    tmp_path, monkeypatch, make, outcome, status
):
    async def scenario(chat):
        chat.answered(make, outcome)

    [(_, _, heard, _)] = _run(tmp_path, monkeypatch, scenario).turns
    assert [card["status"] for card in heard] == [status]


def test_a_declined_card_starts_no_turn(tmp_path, monkeypatch):
    async def scenario(chat):
        chat.answered(_declined, mate_user_actions.CARD_DECLINED)
        assert not gateway_wake.pending(chat.state, CARD_RESULT_KIND, chat.slot)

    chat = _run(tmp_path, monkeypatch, scenario)
    assert chat.turns == []
    # The person is there: the Decline reaches the chat's next turn, as before.
    assert [card["status"] for card in chat.store.take_unreported(KEY)] == ["cancelled"]


def test_a_message_the_person_sends_first_takes_the_result_and_no_turn_starts(
    tmp_path, monkeypatch
):
    taken: list[list[dict]] = []

    async def scenario(chat):
        release = _busy(chat)
        chat.answered()
        await asyncio.sleep(0)
        taken.append(chat.store.take_unreported(KEY))  # the person's turn starting
        release.set()

    chat = _run(tmp_path, monkeypatch, scenario)
    assert chat.turns == [] and [card["status"] for card in taken[0]] == ["applied"]


def _a_stop(chat, _monkeypatch):
    chat.stopped()


def _a_stop_in_the_linked_thread(chat, _monkeypatch):
    chat.stops.append(LINKED)


def _account_limit(_chat, monkeypatch):
    monkeypatch.setattr(usage_limit_pause, "hold_in_force", lambda: True)


def _ended_on_a_limit(chat, _monkeypatch):
    chat.slot.append("error", "limit reached", "msg msg-err", meta={"kind": USAGE_LIMIT_KIND})


def _closing(chat, _monkeypatch):
    chat.slot._closing = 1


def _replaced(chat, _monkeypatch):
    chat.state._slots.pop(KEY)
    chat.state.get_or_create_slot(name=KEY)


def _stopping(_chat, monkeypatch):
    monkeypatch.setattr(mate_welcome, "app_is_stopping", lambda _state: True)


@pytest.mark.parametrize(
    "after",
    [
        _a_stop,
        _a_stop_in_the_linked_thread,
        _account_limit,
        _ended_on_a_limit,
        _closing,
        _replaced,
        _stopping,
    ],
)
def test_no_turn_after_stop_at_a_spent_limit_in_a_closed_chat_or_a_stopping_gateway(
    tmp_path, monkeypatch, after
):
    async def scenario(chat):
        chat.slot.linked_session_key = LINKED
        release = _busy(chat)
        chat.answered()
        after(chat, monkeypatch)
        release.set()

    chat = _run(tmp_path, monkeypatch, scenario)
    assert chat.turns == []
    # Nothing is lost: the result still reaches the chat's next turn.
    assert [card["status"] for card in chat.store.take_unreported(KEY)] == ["applied"]


def test_a_stop_before_the_answer_holds_nothing(tmp_path, monkeypatch):
    async def scenario(chat):
        release = _busy(chat)
        chat.stopped()
        release.set()
        await _turns_pass()
        chat.answered()

    assert len(_run(tmp_path, monkeypatch, scenario).turns) == 1


def test_two_cards_answered_together_share_one_turn(tmp_path, monkeypatch):
    async def scenario(chat):
        release = _busy(chat)
        chat.answered(lambda store: _applied(store, "ultra-brief"))
        chat.answered(lambda store: _applied(store, "detailed"))
        release.set()

    [(_, _, heard, _)] = _run(tmp_path, monkeypatch, scenario).turns
    assert [card["status"] for card in heard] == ["applied", "applied"]


def test_the_turn_follows_the_chats_mode(tmp_path, monkeypatch):
    """The gateway's turn: no person's authority, and the chat's Trust or YOLO.

    ``test_trust_yolo_rule_table`` runs every row of the Trust and YOLO table on a turn
    opened with these arguments (``CARD_RESULT``), in a Trust chat and a YOLO chat.
    """

    async def scenario(chat):
        chat.answered()

    [(_, _, _, kwargs)] = _run(tmp_path, monkeypatch, scenario).turns
    assert {k: v for k, v in kwargs.items() if k != "_current_message"} == CARD_RESULT.opener


def test_a_bot_thread_keeps_its_user_action_wake(tmp_path, monkeypatch):
    noted: list[tuple[str, str, bool]] = []

    def note_card(_state, rec, outcome, *, own_wake):
        noted.append((rec["id"], outcome, own_wake))
        return True

    monkeypatch.setattr(mate_user_actions, "note_card", note_card)
    cards: list[dict] = []

    async def scenario(chat):
        chat.slot.mode = members_mod.DM_SLOT_MODE
        chat.slot.agent = "atlas"
        chat.slot.executor = "local"
        cards.append(chat.answered())
        cards.append(chat.answered(_declined, mate_user_actions.CARD_DECLINED))
        assert not gateway_wake.pending(chat.state, CARD_RESULT_KIND, chat.slot)

    chat = _run(tmp_path, monkeypatch, scenario)
    assert chat.turns == []
    assert noted == [
        (cards[0]["id"], mate_user_actions.CARD_APPLIED, False),
        (cards[1]["id"], mate_user_actions.CARD_DECLINED, False),
    ]


def test_an_apply_whose_route_woke_the_chat_starts_no_second_turn(tmp_path, monkeypatch):
    async def scenario(chat):
        chat.answered(own_wake=True)
        assert not gateway_wake.pending(chat.state, CARD_RESULT_KIND, chat.slot)

    assert _run(tmp_path, monkeypatch, scenario).turns == []


def test_a_card_of_a_chat_that_is_gone_starts_nothing(tmp_path, monkeypatch):
    async def scenario(chat):
        rec = _applied(chat.store)
        chat.state._slots.pop(KEY)
        card_continuation.after_outcome(chat.state, rec, mate_user_actions.CARD_APPLIED)
        assert not getattr(chat.state, "_gateway_wakes", None)

    assert _run(tmp_path, monkeypatch, scenario).turns == []


def test_a_channel_linked_chat_answers_in_its_thread(tmp_path, monkeypatch):
    async def scenario(chat):
        chat.slot.linked_session_key = LINKED
        chat.answered()

    chat = _run(tmp_path, monkeypatch, scenario)
    [(slot, _, heard, _)] = chat.turns
    # The turn runs on the chat whose session is the thread's, so its reply goes there.
    assert slot is chat.slot and effective_session_key(slot) == LINKED
    assert [card["status"] for card in heard] == ["applied"]


def test_the_turn_names_the_cards_it_continues(tmp_path, monkeypatch):
    """The turn's row names the cards whose outcome it carries; their record says who asked."""
    answered: list[dict] = []

    async def scenario(chat):
        answered.append(chat.answered())

    chat = _run(tmp_path, monkeypatch, scenario)
    [row] = [m for m in chat.slot.messages if m["role"] == "inject"]
    assert row["meta"][CARD_IDS_META_KEY] == [answered[0]["id"]]


def test_the_turn_is_no_persons_message_and_carries_the_persons_card_request(tmp_path, monkeypatch):
    monkeypatch.setattr(gateway_wake, "SETTLE_SECONDS", 0)
    monkeypatch.setattr(gateway_wake, "POLL_SECONDS", 0)
    monkeypatch.setattr(mate_welcome, "app_is_stopping", lambda _state: False)

    async def go():
        builder = _context_builder()
        state, client = _runner_state(tmp_path, context_builder=builder)
        state.sessions.stop_generation = lambda key: 0
        state.subagents = None
        slot = _slot(KEY)
        slot._empty_response_retries = 2
        state._slots[KEY] = slot
        store = CardStore(None, clock=Clock())
        state._change_card_store = store
        built: list[tuple[str, Any]] = []

        def build_message(*args, **kwargs):
            carried = guide_turn_origin.continues_a_persons_request(store, slot)
            built.append((str((args, kwargs)), slot._turn_user_sent, carried))
            return ("hello", None)

        builder.build_message.side_effect = build_message
        _set_stream(client, [LLMEvent(kind=EVENT_TEXT_CHUNK, text="Done."), _complete()])
        rec = _applied(store, person=True)
        with _quiet_sel():
            card_continuation.after_outcome(state, rec, mate_user_actions.CARD_APPLIED)
            await async_wait_until(lambda: not state._gateway_wakes)
            await asyncio.wait({slot.task})
        assert client.stream.call_count == 1
        [(message, user_sent, carried)] = built
        assert "[CHANGE CARD RESULTS" in message and rec["title"] in message
        assert card_continuation.PROMPT in message
        # Not a message the person sent, yet it carries their request: the next card.
        assert user_sent is False and carried is True
        assert not store.unheard_ids(KEY)

    asyncio.run(go())
