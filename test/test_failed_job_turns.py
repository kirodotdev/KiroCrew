"""The hidden turn a chat gets when the turn a background job's end started told nothing.

It failed, nobody cancelled it, or its session ended before the chat read it. KAS starts no
turn again for that end, so Kiro Crew does, once, and says so when it cannot. A person's
Stop, message and queue go first.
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
from kiro_crew.dashboard import chat_runner, interrupted_job_turns, mate_welcome
from kiro_crew.dashboard.chat_utils import AUTOMATION_NOTICE_KIND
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
        slot=slot,
        state=_State(slot),
        turns=[],
        notices=[],
        stopped=set(),
        starts=True,
        setting_on=True,  # ``agent.agent_started_turns``
        jobs_on=True,  # on the session the turn that ended ran on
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
    monkeypatch.setattr(bt, "provider_jobs_on", lambda _client: seen.jobs_on)
    monkeypatch.setattr(interrupted_job_turns, "_started_turns_on", lambda: seen.setting_on)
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
        "_crew_log_error": "",
        "_agent_cancel_event": None,
        "_agent_cancel_owed": False,
        "_quiet_repeat": False,
    }
    return SimpleNamespace(**{**fields, **kwargs})


_LANDED = {"_stop_reason": "end_turn", "_turn_landed": True}
_PROMPT_TURN = {"_agent_started": False, "_kas_wake": False, **_LANDED}


async def _settle(chat: Any) -> None:
    while chat.state._background_tasks:
        await asyncio.wait_for(asyncio.gather(*list(chat.state._background_tasks)), 30)
        await asyncio.sleep(0)


async def _end(chat: Any, turn: Any, *, settle: bool = True) -> None:
    from kiro_crew.dashboard import failed_job_turns

    failed_job_turns.note_turn_end(chat.state, chat.slot, turn)
    if settle:
        await _settle(chat)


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
        {"_stop_reason": "cancelled", "_agent_started": False},
        {"_stop_reason": "cancelled", "_agent_cancel_event": object()},
        {"_stop_reason": "cancelled", "_agent_cancel_owed": True},
        {"_stop_reason": "cancelled", "_quiet_repeat": True},
        {"_stop_reason": "cancelled", "_crew_log_error": "cancelled"},
        {"_kas_wake": False},
        {"_prompt_depth": 1},
        {"_agent_started": False, "_kas_wake": False},
    ],
    ids=[
        "landed",
        "a-typed-turn-cancelled",
        "cancelled-by-kiro-crew",
        "kiro-crew-cancels-it-at-its-first-event",
        "it-ended-quietly-twice",
        "its-tab-closed",
        "it-read-no-wake-and-none-is-unread",
        "nested",
        "a-typed-turn",
    ],
)
@pytest.mark.asyncio
async def test_no_other_end_starts_a_turn(chat, turn):
    await _end(chat, _turn(**turn))
    assert chat.turns == chat.notices == []


@pytest.mark.asyncio
async def test_a_job_turn_nobody_cancelled_is_gone_on_from(chat):
    await _end(chat, _turn(_stop_reason="cancelled"))
    assert chat.turns == [("chat-1", background_settle.FAILED_WAKE_PROMPT)]
    assert chat.notices == []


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


@pytest.mark.parametrize("setting_on", [True, False], ids=["a-turn-may-start", "none-may"])
@pytest.mark.asyncio
async def test_the_gateways_stop_while_the_chat_settles_starts_and_says_nothing(chat, setting_on):
    chat.setting_on = setting_on
    await _end(chat, _turn(), settle=False)
    dash_bt._registry(chat.state)["stop_began"] = True
    await _settle(chat)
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
async def test_a_queued_automation_notice_holds_back_no_turn(chat):
    """It waits for the chat's next turn and starts none itself."""
    notice = {"id": "q1", "content": "a check ran", "kind": AUTOMATION_NOTICE_KIND}
    chat.slot._queue.append(notice)
    await _end(chat, _turn())
    assert chat.turns == [("chat-1", background_settle.FAILED_WAKE_PROMPT)]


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
async def test_a_hidden_turn_whose_session_carries_no_notice_is_the_only_one(chat):
    """The chat's new session started with jobs off: no prompt of it sends the notice."""
    _owe_notice()
    hidden = {**_LANDED, "_agent_started": False, "_job_wake": True}
    await _end(chat, _turn(**hidden))  # jobs on: the notice came after its prompt was built
    assert len(chat.turns) == 1
    chat.jobs_on = False
    await _end(chat, _turn(**hidden))
    assert len(chat.turns) == 1


@pytest.mark.asyncio
async def test_a_turn_that_cannot_start_or_failed_for_good_says_so_in_the_chat(chat, monkeypatch):
    chat.starts = False  # paused, or the app is stopping
    await _end(chat, _turn())
    chat.starts = True
    chat.slot._wake_card_wrote = True  # its job's wake takes no grant
    await _end(chat, _turn())
    chat.slot._wake_card_wrote = False
    chat.setting_on = False  # the person wants no turn nobody asked for
    await _end(chat, _turn())
    chat.setting_on = True
    # Every retry of the hidden turn is spent.
    await _end(chat, _turn(_agent_started=False, _job_wake=True, died_notice="chat_stopped_error"))
    assert chat.turns == []
    assert [key for key, _ in chat.notices] == ["chat-1"] * 4
    # None has a result left to read: each says that a turn failed.
    assert all("failed" in text and "Send a message to go on" in text for _, text in chat.notices)


@pytest.mark.asyncio
async def test_past_the_wake_cap_only_the_caps_own_notice_is_written(chat, monkeypatch):
    monkeypatch.setattr(dash_bt, "WAKE_CAP", 1)
    await _end(chat, _turn())
    await _end(chat, _turn())
    assert len(chat.turns) == 1
    assert [key for key, _ in chat.notices] == ["chat-1"]
    assert "Send a message to go on" not in chat.notices[0][1]


# ── a result whose session ended before the chat read it ──

_ENGINE = object()
_KEY = "dashboard:chat-1"


def _job_ended_unread() -> None:
    """A job ended in the idle chat on :data:`_ENGINE`, and nobody read KAS's turn for it."""
    bt.STORE.upsert(
        SID,
        bt.BACKEND_KAS,
        "job-1",
        status=bt.STATUS_COMPLETED,
        runtime_tag=bt.runtime_tag(_ENGINE),
    )
    held_job_notices.note_wake(SID, "n1", "<job>42</job>", job_id="job-1")


async def _exit(chat: Any, *, expected: bool = True, settle: bool = True) -> None:
    dash_bt._on_runtime_death(chat.state)(_ENGINE, SimpleNamespace(expected=expected))
    if settle:
        await _settle(chat)


@pytest.fixture
def watched(chat):
    """:func:`chat`, whose session the dashboard watches, its end with a result unread too."""
    unhear = bt.STORE.add_unread_listener(dash_bt._on_news_left(chat.state))
    dash_bt.watch(chat.state, chat.slot, None)
    yield chat
    unhear()


@pytest.mark.parametrize("expected", [True, False], ids=["a-reset", "a-crash"])
@pytest.mark.asyncio
async def test_a_result_nobody_read_gets_a_turn_when_its_engine_exits(watched, expected):
    _job_ended_unread()
    await _exit(watched, expected=expected)
    assert watched.turns == [("chat-1", background_settle.FAILED_WAKE_PROMPT)]
    assert held_job_notices.carry_owed(SID) == ["<job>42</job>"]


@pytest.mark.parametrize("notice_came", [True, False], ids=["its-notice-came", "not-yet"])
@pytest.mark.asyncio
async def test_a_result_nobody_read_gets_a_turn_when_its_session_closes_on_a_living_engine(
    chat, notice_came
):
    """Another chat uses the engine, so no exit of it tells."""
    dash_bt.install(chat.state)
    try:
        dash_bt.watch(chat.state, chat.slot, None)
        if notice_came:
            _job_ended_unread()
        else:
            for status in (bt.STATUS_RUNNING, bt.STATUS_COMPLETED):
                bt.STORE.upsert(SID, bt.BACKEND_KAS, "job-1", status=status)
        bt.STORE.session_closed(SID)
        await _settle(chat)
    finally:
        dash_bt.uninstall()
    assert chat.turns == [("chat-1", background_settle.FAILED_WAKE_PROMPT)]
    (told,) = held_job_notices.carry_owed(SID)
    assert told == "<job>42</job>" if notice_came else 'jobId="job-1"' in told


@pytest.mark.parametrize("why", ["the-setting-is-off", "its-wake-takes-no-grant", "refused"])
@pytest.mark.asyncio
async def test_a_result_no_turn_may_start_for_is_said_to_be_unread(watched, why):
    """No turn failed: the chat says that the result waits for the person's message."""
    watched.setting_on = why != "the-setting-is-off"
    watched.slot._wake_card_wrote = why == "its-wake-takes-no-grant"
    watched.starts = why != "refused"
    _job_ended_unread()
    await _exit(watched)
    assert watched.turns == []
    ((key, text),) = watched.notices
    assert key == "chat-1" and "failed" not in text
    assert "has not read its result" in text and "Send a message to go on" in text
    assert held_job_notices.carry_owed(SID) == ["<job>42</job>"]


@pytest.mark.asyncio
async def test_a_result_the_chat_read_gets_none(watched):
    _job_ended_unread()
    bt.STORE.note_wake_notification(SID, "job-1", notice_id="n1")
    assert bt.STORE.note_wake_start(SID)
    bt.STORE.take_wake(SID)
    await _exit(watched)
    assert watched.turns == watched.notices == []


@pytest.mark.asyncio
async def test_one_result_gets_one_turn_however_many_engines_exit(watched):
    _job_ended_unread()
    await _exit(watched)
    # Its turn did not start yet, or a person stopped it: the next prompt has the result.
    await _exit(watched)
    assert len(watched.turns) == 1


@pytest.mark.parametrize("first", ["a-prompt", "a-stop", "an-edit"])
@pytest.mark.asyncio
async def test_what_settles_the_result_first_leaves_no_turn_to_start(watched, first):
    from kiro_crew.dashboard import failed_job_turns

    _job_ended_unread()
    await _exit(watched, settle=False)
    if first == "a-prompt":
        assert held_job_notices.carry_owed(SID) == ["<job>42</job>"]
        held_job_notices.note_turn_start(SID, prompt=True)
    elif first == "a-stop":
        failed_job_turns.drop(watched.state, "chat-1")
    else:
        failed_job_turns.forget(watched.state, "chat-1", "dashboard:chat-1")
        assert held_job_notices.carry_owed(SID) == []
    await _settle(watched)
    assert watched.turns == watched.notices == []


@pytest.mark.asyncio
async def test_the_gateways_own_stop_starts_no_turn(watched):
    _job_ended_unread()
    dash_bt._registry(watched.state)["stop_began"] = True
    await _exit(watched)
    assert watched.turns == watched.notices == []


@pytest.mark.asyncio
async def test_a_conversation_that_is_over_gets_no_turn_from_its_engines_exit(watched):
    """Nor from a turn that had opened for its wake."""
    _job_ended_unread()
    bt.STORE.conversation_over(_KEY)
    held_job_notices.note_wake(SID, "n2", "<job>43</job>", job_id="job-2")  # while it stops
    await _exit(watched)
    await _end(watched, _turn(_kas_wake=False, _stop_reason=""))
    assert watched.turns == watched.notices == []


@pytest.mark.parametrize("first", ["the-discard", "the-turns-end"])
@pytest.mark.asyncio
async def test_a_wake_its_discarded_conversation_cancelled_is_not_gone_on_from(watched, first):
    """The close that follows the discard cancels it, and nobody pressed Stop."""
    if first == "the-discard":
        bt.STORE.conversation_over(_KEY)
    await _end(watched, _turn(_stop_reason="cancelled"), settle=False)
    if first == "the-turns-end":
        bt.STORE.conversation_over(_KEY)
    await _settle(watched)
    assert watched.turns == watched.notices == []


@pytest.mark.asyncio
async def test_a_turn_opened_for_a_wake_another_session_held_is_gone_on_from(watched, monkeypatch):
    """The chat's session was replaced between the wake's start and the turn's claim."""
    _job_ended_unread()
    monkeypatch.setattr(bt, "provider_session", lambda _client: ("sid-new", bt.BACKEND_KAS))
    dash_bt.watch(watched.state, watched.slot, None)
    await _end(watched, _turn(_kas_wake=False, _stop_reason=""))
    assert len(watched.turns) == 1
    assert held_job_notices.carry_owed("sid-new") == ["<job>42</job>"]


@pytest.mark.parametrize("first", ["the-wakes-own-turn", "a-typed-turn"])
@pytest.mark.asyncio
async def test_a_session_whose_prompts_carry_no_notice_gets_one_turn_at_most(
    watched, monkeypatch, first
):
    """The chat moved to another harness: a turn that one starts by itself lost no news."""
    _job_ended_unread()
    monkeypatch.setattr(bt, "provider_session", lambda _client: ("sid-other", "another-harness"))
    watched.jobs_on = False
    dash_bt.watch(watched.state, watched.slot, None)
    own = {"_kas_wake": False, **_LANDED}
    await _end(watched, _turn(**(_PROMPT_TURN if first == "a-typed-turn" else own)))
    assert len(watched.turns) == (first == "the-wakes-own-turn")
    await _end(watched, _turn(**own))
    assert len(watched.turns) == (first == "the-wakes-own-turn")


@pytest.mark.asyncio
async def test_kiro_crews_own_note_starts_no_turn_when_its_engine_exits(watched):
    """Such as the one that says this chat's turns are paused: it waits for a prompt."""
    _job_ended_unread()
    held_job_notices.note_taken(SID, ["job-1"])  # the turn past the limit read its wake
    held_job_notices.note_held(SID, "note-1", "Turns are paused.", ends_wait=False)
    await _exit(watched)
    assert watched.turns == watched.notices == []
    # Nor when a later job's turn ends well before a prompt carried the note.
    await _end(watched, _turn(**_LANDED))
    assert watched.turns == watched.notices == []
    assert held_job_notices.carry_owed(SID) == ["Turns are paused."]


@pytest.mark.asyncio
async def test_a_scheduled_run_that_ended_goes_on_in_no_turn_of_its_tab(watched):
    """Stopped, or past its time limit, with a result it did not read."""
    watched.slot.linked_session_key = "cron:daily"
    dash_bt.watch(watched.state, watched.slot, None)
    _job_ended_unread()
    await _exit(watched)
    assert watched.turns == watched.notices == []


@pytest.mark.asyncio
async def test_a_turn_refused_before_it_read_its_wake_leaves_it_to_the_next(watched):
    """A credit limit, say: the wake still waits in the session, unread."""
    _job_ended_unread()
    client = SimpleNamespace(agent_turn_pending=lambda: True)
    await _end(watched, _turn(_kas_wake=False, _stop_reason="", client=client))
    await _end(watched, _turn(_kas_wake=False, _stop_reason="", client=None))
    assert watched.turns == watched.notices == []
