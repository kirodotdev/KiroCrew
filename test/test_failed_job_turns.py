"""The hidden turn a chat gets when the turn a background job's end started failed.

KAS starts no turn again for that end, so Kiro Crew does, once, and says so when it cannot.
A person's Stop, message and queue go first.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from kiro_crew import crew_pause
from kiro_crew.agent_sdk import background_settle
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.agent_sdk import held_job_notices
from kiro_crew.dashboard import background_tasks as dash_bt
from kiro_crew.dashboard import chat_runner, mate_welcome
from kiro_crew.dashboard.state import _ChatSlot

SID = "sid-failed-job"


class _State:
    def __init__(self, slot: Any) -> None:
        self._slots = {slot.key: slot}
        self._background_tasks: set = set()

    def broadcast_ws(self, _kind: str, _payload: dict) -> None: ...


@pytest.fixture
def chat(monkeypatch):
    """One idle chat; its hidden turns in ``turns`` and its notice rows in ``notices``."""
    slot = _ChatSlot("chat-1")
    seen = SimpleNamespace(
        slot=slot, state=_State(slot), turns=[], notices=[], stopped=set(), starts=True
    )

    def dispatch(_state, a_slot, prompt, **kwargs):
        assert kwargs == {"human_seen": False, "sound_automation": True, "job_wake": True}
        if seen.starts:
            seen.turns.append((a_slot.key, prompt))
        return seen.starts

    async def loaded() -> None: ...

    monkeypatch.setattr(mate_welcome, "dispatch_hidden_turn", dispatch)
    monkeypatch.setattr(crew_pause, "ensure_loaded", loaded)
    monkeypatch.setattr(
        dash_bt, "_notice", lambda _s, key, text, _meta=None: seen.notices.append((key, text))
    )
    monkeypatch.setattr(bt, "provider_session", lambda _client: (SID, bt.BACKEND_KAS))
    monkeypatch.setattr(chat_runner, "_stop_pressed", lambda turn: id(turn) in seen.stopped)
    monkeypatch.setattr(background_settle, "FAILED_WAKE_SETTLE_SECS", 0.0)
    monkeypatch.setattr(held_job_notices, "_HELD", type(held_job_notices._HELD)())
    return seen


def _turn(**kwargs: Any) -> Any:
    """A wake KAS started that failed, unless *kwargs* say otherwise."""
    fields: dict[str, Any] = {
        "_prompt_depth": 0,
        "_agent_started": True,
        "_kas_wake": True,
        "_job_wake": False,
        "_stop_reason": "error",
        "_turn_landed": False,
        "_job_turn_cut": False,
        "died_notice": None,
        "is_slash": False,
        "client": object(),
    }
    return SimpleNamespace(**{**fields, **kwargs})


_LANDED = {"_stop_reason": "end_turn", "_turn_landed": True}
_PROMPT_TURN = {"_agent_started": False, "_kas_wake": False, **_LANDED}


async def _end(chat: Any, turn: Any, *, settle: bool = True) -> None:
    from kiro_crew.dashboard import failed_job_turns

    failed_job_turns.note_turn_end(chat.state, chat.slot, turn)
    while settle and chat.state._background_tasks:
        await asyncio.wait_for(asyncio.gather(*list(chat.state._background_tasks)), 30)
        await asyncio.sleep(0)


def _owe_notice() -> None:
    held_job_notices.note_held(SID, "n1", "<job>42</job>")
    held_job_notices.note_turn_end(SID, held_job_notices.STOP_FAILED)
    held_job_notices.note_cleared(SID, ["n1"])


@pytest.mark.asyncio
async def test_a_failed_job_turn_is_gone_on_from_once(chat):
    await _end(chat, _turn())
    assert chat.turns == [("chat-1", background_settle.FAILED_WAKE_PROMPT)]
    assert chat.notices == []
    # The hidden turn's own end, whatever it was, starts no other.
    await _end(chat, _turn(_agent_started=False, _job_wake=True, _stop_reason="error"))
    assert len(chat.turns) == 1


@pytest.mark.parametrize("stop_reason", ["", "error: process exited"])
@pytest.mark.asyncio
async def test_a_job_turn_whose_engine_died_is_gone_on_from(chat, stop_reason):
    from kiro_crew.dashboard import failed_job_turns

    turn = _turn(_stop_reason=stop_reason)
    assert failed_job_turns.cut_by_engine_death(turn) is True
    await _end(chat, turn)
    assert chat.turns == [("chat-1", background_settle.FAILED_WAKE_PROMPT)]
    assert chat.notices == []


@pytest.mark.parametrize(
    "turn", [{"_kas_wake": False}, {"_agent_started": False}, {"_prompt_depth": 1}]
)
@pytest.mark.asyncio
async def test_no_other_turn_is_gone_on_from_when_its_engine_dies(chat, turn):
    from kiro_crew.dashboard import failed_job_turns

    other = _turn(_stop_reason="error: process exited", **turn)
    assert failed_job_turns.cut_by_engine_death(other) is False
    await _end(chat, other)
    assert chat.turns == chat.notices == []


@pytest.mark.parametrize(
    "turn",
    [
        {"_stop_reason": "end_turn", "_turn_landed": True},
        {"_stop_reason": "cancelled"},
        {"_kas_wake": False},
        {"_prompt_depth": 1},
        {"_agent_started": False, "_kas_wake": False},
    ],
    ids=["landed", "cancelled", "a-check-in", "nested", "a-typed-turn"],
)
@pytest.mark.asyncio
async def test_no_other_end_starts_a_turn(chat, turn):
    await _end(chat, _turn(**turn))
    assert chat.turns == chat.notices == []


@pytest.mark.asyncio
async def test_a_stop_starts_nothing_also_while_the_chat_settles(chat):
    stopped = _turn()
    chat.stopped.add(id(stopped))
    await _end(chat, stopped)
    late = _turn()
    await _end(chat, late, settle=False)
    chat.stopped.add(id(late))
    await asyncio.gather(*list(chat.state._background_tasks))
    assert chat.turns == chat.notices == []


@pytest.mark.asyncio
async def test_a_stop_pressed_in_the_idle_chat_before_the_turn_starts_none(chat, monkeypatch):
    from kiro_crew.dashboard.chat_handlers import stop_slot_turn

    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.sel", lambda: MagicMock())
    chat.state.sessions = MagicMock()
    await _end(chat, _turn(), settle=False)
    assert (await stop_slot_turn(chat.state, chat.slot))["info"] == "not running"
    await asyncio.gather(*list(chat.state._background_tasks))
    assert chat.turns == chat.notices == []


@pytest.mark.asyncio
async def test_the_hidden_turn_is_admitted_as_its_own_work(chat, monkeypatch):
    from kiro_crew.shared_crew import turn_gate

    seen: list[str] = []
    monkeypatch.setattr(
        mate_welcome,
        "dispatch_hidden_turn",
        lambda *_a, **_k: seen.append(turn_gate._ADMITTED_WORK.get()) or True,
    )
    before = turn_gate._ADMITTED_WORK.get()
    turn_gate._ADMITTED_WORK.set("work-1")  # the failed turn's own admission
    try:
        await _end(chat, _turn())
    finally:
        turn_gate._ADMITTED_WORK.set(before)
    assert seen == [""]


@pytest.mark.asyncio
async def test_a_message_and_a_queued_entry_go_first_and_carry_the_news(chat, monkeypatch):
    chat.slot._queue.append({"id": "q1", "content": "and this?"})
    await _end(chat, _turn())
    assert chat.turns == []
    chat.slot._queue.clear()
    await _end(chat, _turn(**_PROMPT_TURN))  # the queued message's turn
    await _end(chat, _turn(**_PROMPT_TURN))
    assert chat.turns == chat.notices == []


@pytest.mark.asyncio
async def test_a_command_carries_no_news_so_the_turn_still_comes(chat):
    await _end(chat, _turn(), settle=False)
    await _end(chat, _turn(**_PROMPT_TURN, is_slash=True))
    assert len(chat.turns) == 1


@pytest.mark.asyncio
async def test_a_notice_a_failed_turn_lost_is_told_after_a_wake_that_ended_well(chat):
    _owe_notice()
    await _end(chat, _turn(**_LANDED))
    assert len(chat.turns) == 1
    # Its prompt carried the notice, so nothing is owed any more.
    assert held_job_notices.carry_owed(SID) == ["<job>42</job>"]
    held_job_notices.note_turn_start(SID, prompt=True)
    assert not held_job_notices.has_owed(SID)
    await _end(chat, _turn(**_LANDED, _agent_started=False, _job_wake=True))
    assert len(chat.turns) == 1


@pytest.mark.asyncio
async def test_a_turn_that_cannot_start_or_failed_for_good_says_so_in_the_chat(chat, monkeypatch):
    chat.starts = False  # paused, or the app is stopping
    await _end(chat, _turn())
    chat.starts = True
    chat.slot._wake_card_wrote = True  # its job's wake takes no grant
    await _end(chat, _turn())
    chat.slot._wake_card_wrote = False
    # Every retry of the hidden turn is spent.
    await _end(chat, _turn(_agent_started=False, _job_wake=True, died_notice="chat_stopped_error"))
    assert chat.turns == []
    assert [key for key, _ in chat.notices] == ["chat-1"] * 3
    assert all("Send a message to go on" in text for _, text in chat.notices)


@pytest.mark.asyncio
async def test_past_the_wake_cap_only_the_caps_own_notice_is_written(chat, monkeypatch):
    monkeypatch.setattr(dash_bt, "WAKE_CAP", 1)
    await _end(chat, _turn())
    await _end(chat, _turn())
    assert len(chat.turns) == 1
    assert [key for key, _ in chat.notices] == ["chat-1"]
    assert "Send a message to go on" not in chat.notices[0][1]


@pytest.mark.asyncio
async def test_a_discard_during_the_failed_wake_starts_no_hidden_turn(chat):
    """The discard lands in the turn's tail, before ``note_turn_end``: ``drop``
    advances the discard epoch the turn was stamped with, so nothing registers."""
    from kiro_crew.dashboard import failed_job_turns

    turn = _turn()
    failed_job_turns.stamp(chat.state, chat.slot, turn)
    failed_job_turns.drop(chat.state, chat.slot.key)  # a committed discard
    await _end(chat, turn)
    assert chat.turns == chat.notices == []


@pytest.mark.asyncio
async def test_a_discard_while_the_hidden_turn_waits_starts_none(chat):
    """An idle discard commits while the hidden turn settles: ``drop`` removes
    the waiting entry, so dispatch stands down instead of speaking in the
    fresh chat."""
    from kiro_crew.dashboard import failed_job_turns

    turn = _turn()
    failed_job_turns.stamp(chat.state, chat.slot, turn)
    await _end(chat, turn, settle=False)
    failed_job_turns.drop(chat.state, chat.slot.key)
    await asyncio.gather(*list(chat.state._background_tasks))
    assert chat.turns == chat.notices == []


@pytest.mark.asyncio
async def test_a_session_recycle_leaves_the_recovery_intact(chat):
    """A session claim or provider recycle advances the session generation
    but keeps the conversation and never calls ``drop``, so the discard
    epoch is unchanged and the hidden turn still starts. A refused discard
    likewise never calls ``drop``."""
    from kiro_crew.dashboard import failed_job_turns

    generation = [0]
    chat.state.sessions = SimpleNamespace(session_generation=lambda _key: generation[0])
    turn = _turn()
    failed_job_turns.stamp(chat.state, chat.slot, turn)
    generation[0] += 2  # claim + release, or a deferred provider reset
    await _end(chat, turn)
    assert chat.turns == [("chat-1", background_settle.FAILED_WAKE_PROMPT)]
