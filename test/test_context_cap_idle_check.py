"""The context cap's idle check (``dashboard/chat_turn/context_cap.py``).

A capped chat whose turn ends over its line is checked again once it has been idle
past the cache life plus ``CONTEXT_CAP_IDLE_BUFFER_SECS``, instead of only at its next
turn start. The trim then runs with no turn waiting on it, and the new session is
started in the background (``schedule_eager_spawn``), so the next turn finds no trim to
make. It never runs while a turn runs or is reserved, a prompt is queued, a background
job or its wake holds the session, a Kiro Workflows run or launch lives in it, or a
background compaction summary is written or ready for the chat; a message that arrives
during the check keeps its place.

Driven through the real ``_schedule_idle_context_cap`` / ``_idle_context_cap`` and the
real ``_cap_conductor_context`` on a real slot and dashboard state, against the session
manager stand-in of ``test_conductor_context_cap``. No wall clock is waited on: the
idle gap is read off ``_Session.last_used``, and the one test of the wait scripts the
gap and records each sleep.
"""

from __future__ import annotations

import asyncio
import copy
import logging
from typing import Any

import pytest
from test_conductor_context_cap import (
    KEY,
    _cfg,
    _check,
    _conductor,
    _Provider,
    _Sessions,
)
from turn_harness import TurnScript, run_turn

from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, STOP_REASON_END_TURN, AcpEvent
from kiro_crew.config import live
from kiro_crew.dashboard import chat_runner

# Read with a default so that, with the idle check reverted, each test fails at its own
# assertion rather than the file failing to collect.
WAIT = chat_runner.CONTEXT_CAP_CACHE_SECS + getattr(
    chat_runner, "CONTEXT_CAP_IDLE_BUFFER_SECS", 60.0
)
#: The live config the whole-turn test runs on; every other test reads ``_cfg()``.
_LIVE_SNAPSHOT = live.snapshot


@pytest.fixture(autouse=True)
def _clean(_floor_monkeypatch):
    for table in ("_CONTEXT_CAP_TRIMS", "_CONTEXT_CAP_CHARS_PER_TOKEN", "_CONTEXT_CAP_IDLE_CHECKS"):
        getattr(chat_runner, table, {}).clear()
    chat_runner._BG_COMPACT_SUMMARIES.clear()
    chat_runner._BG_COMPACT_LAUNCHES.clear()
    _floor_monkeypatch.setattr(live, "snapshot", lambda: _cfg())
    yield
    for task in list(getattr(chat_runner, "_CONTEXT_CAP_IDLE_CHECKS", {}).values()):
        task.cancel()
    for table in ("_CONTEXT_CAP_TRIMS", "_CONTEXT_CAP_CHARS_PER_TOKEN", "_CONTEXT_CAP_IDLE_CHECKS"):
        getattr(chat_runner, table, {}).clear()
    chat_runner._BG_COMPACT_SUMMARIES.clear()
    chat_runner._BG_COMPACT_LAUNCHES.clear()


@pytest.fixture
def slept(monkeypatch) -> list[float]:
    """Each wait the check sleeps, recorded and not waited: the loop only yields."""
    waits: list[float] = []
    real_sleep = asyncio.sleep

    async def _sleep(secs: float) -> None:
        if secs >= 1:
            waits.append(secs)
            secs = 0
        await real_sleep(secs)

    monkeypatch.setattr(chat_runner.asyncio, "sleep", _sleep)  # flake-ok: scripted wait
    return waits


@pytest.fixture
def spawns(monkeypatch, slept) -> list[Any]:
    """The background starts the idle check asked for, one slot per start."""
    started: list[Any] = []
    monkeypatch.setattr(
        chat_runner, "schedule_eager_spawn", lambda _state, slot, **_kw: started.append(slot)
    )
    return started


def _idle_chat(tmp_path, *, tokens: int = 412_000, idle: float = 3_600.0):
    sessions = _Sessions(_Provider(tokens), idle_secs=idle)
    state, slot = _conductor(tmp_path, sessions)
    state._slots[slot.key] = slot
    return sessions, state, slot


async def _arm_and_run(state, slot, sessions) -> str:
    """A turn end over the line arms the check; its answer once it has run."""
    chat_runner._schedule_idle_context_cap(state, slot, KEY, sessions.provider)
    task = chat_runner._CONTEXT_CAP_IDLE_CHECKS[slot.key]
    return await task


# ── the trim, off the turn ──────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_an_idle_chat_over_the_line_is_trimmed_with_no_turn(tmp_path, spawns, caplog):
    sessions, state, slot = _idle_chat(tmp_path)
    caplog.set_level(logging.INFO)

    assert await _arm_and_run(state, slot, sessions) == "trimmed"

    assert sessions.discards == [(KEY, True, True)]
    assert sessions.provider is None
    # The new session starts in the background, carrying the trim's seed.
    assert spawns == [slot]
    assert chat_runner._CONTEXT_CAP_TRIMS[KEY].seed_pending is True
    lines = [r.getMessage() for r in caplog.records if "Context cap: slot" in r.getMessage()]
    assert lines and lines[-1].endswith("rule B, idle check)"), lines
    # The armed check is forgotten once it ran.
    assert slot.key not in chat_runner._CONTEXT_CAP_IDLE_CHECKS


@pytest.mark.asyncio
async def test_the_next_turn_start_has_no_trim_left_to_make(tmp_path, spawns):
    sessions, state, slot = _idle_chat(tmp_path)
    assert await _arm_and_run(state, slot, sessions) == "trimmed"

    # The background start registered a fresh session; the turn reads it, unmetered.
    sessions.provider, sessions.sid = _Provider(0), "sid-2"
    assert await _check(state, slot) == "unknown_reading"
    # Or the start has not landed: the cleared conversation is nothing to resume.
    sessions.provider, sessions.sid = None, ""
    assert await _check(state, slot) == "no_session"
    assert len(sessions.discards) == 1


@pytest.mark.parametrize(
    "tokens",
    [chat_runner.CONTEXT_CAP_IDLE_TOKENS, 150_000, None],
    ids=["at-line", "under", "unknown"],
)
@pytest.mark.asyncio
async def test_a_turn_end_at_or_under_the_line_arms_nothing(tmp_path, tokens):
    sessions, state, slot = _idle_chat(tmp_path, tokens=tokens or 412_000)
    if tokens is None:
        sessions.provider.unknown = True

    chat_runner._schedule_idle_context_cap(state, slot, KEY, sessions.provider)

    assert slot.key not in chat_runner._CONTEXT_CAP_IDLE_CHECKS


@pytest.mark.asyncio
async def test_a_worker_under_its_line_or_an_uncapped_chat_keeps_its_session(
    tmp_path, monkeypatch, spawns
):
    """The check is the turn start's: the agent's own line and switch decide."""
    sessions, state, slot = _idle_chat(tmp_path, tokens=250_000)
    slot.agent = "kirocrew-worker"
    monkeypatch.setattr(live, "snapshot", lambda: _cfg(worker=True))
    assert await _arm_and_run(state, slot, sessions) == "below_marks"

    sessions, state, slot = _idle_chat(tmp_path)
    slot.agent = "kirocrew"
    assert await _arm_and_run(state, slot, sessions) == "out_of_scope"
    assert sessions.discards == [] and spawns == []


@pytest.mark.asyncio
async def test_the_cap_switch_off_keeps_the_session(tmp_path, monkeypatch, spawns):
    sessions, state, slot = _idle_chat(tmp_path)
    monkeypatch.setattr(live, "snapshot", lambda: _cfg(on=False))

    assert await _arm_and_run(state, slot, sessions) == "cap_off"
    assert sessions.discards == [] and spawns == []


# ── the wait ────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_it_waits_the_cache_life_plus_the_buffer_from_the_latest_turn_end(
    tmp_path, monkeypatch, spawns, slept
):
    sessions, state, slot = _idle_chat(tmp_path)
    # The idle gap at each read after the first full wait: a turn ended again during
    # it (the gap went back to 40 s); one second short; then past the wait.
    gaps = iter([40.0, WAIT - 1.0])

    def scripted(_state, _key):
        return next(gaps, WAIT)

    monkeypatch.setattr(chat_runner, "_context_cap_idle_secs", scripted)  # flake-ok: scripted gap

    chat_runner._schedule_idle_context_cap(state, slot, KEY, sessions.provider)
    result = await chat_runner._CONTEXT_CAP_IDLE_CHECKS[slot.key]

    assert slept == [WAIT, WAIT - 40.0, 1.0]
    assert result == "trimmed"


@pytest.mark.asyncio
async def test_a_long_turn_that_arms_the_check_is_not_held_by_itself(tmp_path, monkeypatch, spawns):
    """The arming turn has not released yet: its ``last_used`` is its own start.

    A turn longer than the wait reads as idle at once, while the turn still holds the
    chat. The check waits a full wait from its arming first, by when the turn has
    released and stamped its end.
    """
    sessions, state, slot = _idle_chat(tmp_path, idle=2 * WAIT)
    slot._turn_admission_reserved = True  # the arming turn, still on its way out
    real_sleep = chat_runner.asyncio.sleep

    async def _release_then_sleep(secs: float) -> None:
        slot._turn_admission_reserved = False  # the turn released its session
        await real_sleep(secs)

    monkeypatch.setattr(
        chat_runner.asyncio, "sleep", _release_then_sleep
    )  # flake-ok: scripted wait

    assert await _arm_and_run(state, slot, sessions) == "trimmed"
    assert spawns == [slot]


@pytest.mark.asyncio
async def test_an_idle_trims_seed_outlives_a_restart_before_the_next_message(tmp_path, spawns):
    """The seed is owed until the next cold start, so the session map keeps a copy."""
    from kiro_crew.messaging.privacy_mode import conv_state_map
    from kiro_crew.session_map import CONTEXT_CAP_SEED_FLAG, SessionMap

    sessions, state, slot = _idle_chat(tmp_path)
    session_map = SessionMap()
    sessions._session_map = session_map
    assert conv_state_map(sessions) is session_map

    assert await _arm_and_run(state, slot, sessions) == "trimmed"
    assert session_map.get_flag(KEY, CONTEXT_CAP_SEED_FLAG) is True

    chat_runner._CONTEXT_CAP_TRIMS.clear()  # the restart drops the in-memory trim
    assert chat_runner._take_context_cap_seed(KEY, state) is True
    # A turn stopped before its provider kept the prompt, then a second restart.
    assert session_map.get_flag(KEY, CONTEXT_CAP_SEED_FLAG) is True
    chat_runner._CONTEXT_CAP_TRIMS.clear()
    assert chat_runner._take_context_cap_seed(KEY, state) is True
    # The provider kept it: spent, and the on-disk copy goes with it.
    chat_runner._spend_context_cap_seed(KEY, state)
    assert session_map.get_flag(KEY, CONTEXT_CAP_SEED_FLAG) is False
    assert chat_runner._CONTEXT_CAP_TRIMS[KEY].seed_pending is False


@pytest.mark.asyncio
async def test_the_owed_seed_is_on_disk_before_the_teardown_clears_the_session(tmp_path, spawns):
    """A restart during the teardown still finds the seed owed."""
    from kiro_crew.session_map import CONTEXT_CAP_SEED_FLAG, SessionMap

    sessions, state, slot = _idle_chat(tmp_path)
    session_map = SessionMap()
    sessions._session_map = session_map
    seen: list[bool] = []
    discard = sessions.discard_conversation

    async def _discard(key, **kw):
        seen.append(session_map.get_flag(KEY, CONTEXT_CAP_SEED_FLAG))
        return await discard(key, **kw)

    sessions.discard_conversation = _discard

    assert await _arm_and_run(state, slot, sessions) == "trimmed"
    assert seen == [True]


@pytest.mark.parametrize("ending", ["cancelled", "raised"])
@pytest.mark.asyncio
async def test_a_teardown_that_ends_badly_after_removing_the_session_keeps_the_seed_owed(
    tmp_path, spawns, ending
):
    """Cancelled or raised after the session was gone: the next cold start takes the seed."""
    from kiro_crew.session_map import CONTEXT_CAP_SEED_FLAG, SessionMap

    sessions, state, slot = _idle_chat(tmp_path)
    session_map = SessionMap()
    sessions._session_map = session_map
    discard = sessions.discard_conversation

    async def _discard(key, **kw):
        await discard(key, **kw)  # the session is gone
        if ending == "cancelled":
            raise asyncio.CancelledError
        raise RuntimeError("provider shutdown failed")

    sessions.discard_conversation = _discard

    chat_runner._schedule_idle_context_cap(state, slot, KEY, sessions.provider)
    task = chat_runner._CONTEXT_CAP_IDLE_CHECKS[slot.key]
    if ending == "cancelled":
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        assert await task == "error"

    assert session_map.get_flag(KEY, CONTEXT_CAP_SEED_FLAG) is True
    assert chat_runner._take_context_cap_seed(KEY, state) is True


@pytest.mark.asyncio
async def test_a_check_with_the_cap_off_writes_no_seed_debt(tmp_path, monkeypatch, spawns):
    from kiro_crew.session_map import CONTEXT_CAP_SEED_FLAG, SessionMap

    sessions, state, slot = _idle_chat(tmp_path)
    session_map = SessionMap()
    sessions._session_map = session_map
    writes: list[tuple[str, bool]] = []
    set_flag = session_map.set_flag
    monkeypatch.setattr(
        session_map,
        "set_flag",
        lambda key, flag, on: (writes.append((flag, on)), set_flag(key, flag, on))[1],
    )
    monkeypatch.setattr(live, "snapshot", lambda: _cfg(on=False))

    assert await _arm_and_run(state, slot, sessions) == "cap_off"
    assert (CONTEXT_CAP_SEED_FLAG, True) not in writes


@pytest.mark.asyncio
async def test_a_seed_debt_that_cannot_be_written_keeps_the_session(tmp_path, spawns):
    from kiro_crew.session_map import CONTEXT_CAP_SEED_FLAG, SessionMap

    sessions, state, slot = _idle_chat(tmp_path)
    session_map = SessionMap()
    sessions._session_map = session_map

    async def _disk_full() -> None:
        raise OSError(28, "No space left on device")

    sessions.aflush = _disk_full

    assert await _arm_and_run(state, slot, sessions) == "seed_unsaved"
    assert sessions.discards == [] and spawns == []
    assert sessions.provider is not None
    assert session_map.get_flag(KEY, CONTEXT_CAP_SEED_FLAG) is False


@pytest.mark.asyncio
async def test_a_second_trim_whose_teardown_fails_replaces_the_first_trims_spent_seed(
    tmp_path, spawns
):
    """No restart: the spent first trim must not hide the second one's owed seed."""
    from kiro_crew.session_map import SessionMap

    sessions, state, slot = _idle_chat(tmp_path)
    sessions._session_map = SessionMap()
    chat_runner._remember_context_cap_trim(KEY)
    first = chat_runner._CONTEXT_CAP_TRIMS[KEY]
    # Spent long ago, on this session, which has grown past its damping floor since.
    first.seed_pending, first.sid, first.first_tokens = False, sessions.sid, 150_000
    discard = sessions.discard_conversation

    async def _discard(key, **kw):
        await discard(key, **kw)
        raise RuntimeError("provider shutdown failed")

    sessions.discard_conversation = _discard

    assert await _arm_and_run(state, slot, sessions) == "error"
    assert chat_runner._CONTEXT_CAP_TRIMS[KEY].seed_pending is True
    assert chat_runner._take_context_cap_seed(KEY, state) is True


@pytest.mark.parametrize("owed_before", [False, True], ids=["none-owed", "earlier-owed"])
@pytest.mark.asyncio
async def test_a_check_that_trims_nothing_leaves_the_seed_flag_as_it_was(
    tmp_path, monkeypatch, spawns, owed_before
):
    from kiro_crew.session_map import CONTEXT_CAP_SEED_FLAG, SessionMap

    sessions, state, slot = _idle_chat(tmp_path)
    session_map = SessionMap()
    sessions._session_map = session_map
    session_map.set_flag(KEY, CONTEXT_CAP_SEED_FLAG, owed_before)

    async def _no_children(_state, _slot, _key, _op) -> bool:
        slot._queue.append({"message": "arrived mid-check", "id": "q-3"})
        return False

    monkeypatch.setattr(chat_runner, "subagents_attached_async", _no_children)

    assert await _arm_and_run(state, slot, sessions) == "busy"
    assert session_map.get_flag(KEY, CONTEXT_CAP_SEED_FLAG) is owed_before


@pytest.mark.asyncio
async def test_a_reset_before_the_next_message_drops_an_idle_trims_seed(tmp_path, spawns):
    from kiro_crew.session_map import CONTEXT_CAP_SEED_FLAG, SessionMap

    sessions, state, slot = _idle_chat(tmp_path)
    session_map = SessionMap()
    sessions._session_map = session_map
    assert await _arm_and_run(state, slot, sessions) == "trimmed"

    chat_runner._drop_context_cap_seed(KEY, state)

    assert session_map.get_flag(KEY, CONTEXT_CAP_SEED_FLAG) is False
    chat_runner._CONTEXT_CAP_TRIMS.clear()
    assert chat_runner._take_context_cap_seed(KEY, state) is False


@pytest.mark.asyncio
async def test_a_tab_closed_while_its_session_stays_busy_ends_the_check(
    tmp_path, monkeypatch, spawns, slept
):
    """Channel turns keep the session warm: the closed tab's check must not wait on it."""
    sessions, state, slot = _idle_chat(tmp_path)
    gaps: list[float] = []

    def busy(_state, _key):
        gaps.append(1.0)
        if len(gaps) == 2:
            state._slots.pop(slot.key)  # the tab closes; the session keeps being used
        # Bounded, so a check that ignores the close fails here instead of hanging.
        return 1.0 if len(gaps) < 10 else WAIT

    monkeypatch.setattr(chat_runner, "_context_cap_idle_secs", busy)  # flake-ok: scripted gap

    assert await _arm_and_run(state, slot, sessions) == "held"
    assert len(gaps) == 2
    assert sessions.discards == []


@pytest.mark.asyncio
async def test_a_session_gone_before_the_wait_ends_is_left_to_the_turn(tmp_path, spawns):
    sessions, state, slot = _idle_chat(tmp_path)
    sessions._sessions.clear()  # it expired; the turn start reads the stored reading

    assert await _arm_and_run(state, slot, sessions) == "no_session"
    assert sessions.discards == []


@pytest.mark.asyncio
async def test_a_later_turn_end_replaces_the_armed_check(tmp_path, spawns):
    sessions, state, slot = _idle_chat(tmp_path, idle=0.0)
    chat_runner._schedule_idle_context_cap(state, slot, KEY, sessions.provider)
    first = chat_runner._CONTEXT_CAP_IDLE_CHECKS[slot.key]
    await asyncio.sleep(0)

    chat_runner._schedule_idle_context_cap(state, slot, KEY, sessions.provider)
    second = chat_runner._CONTEXT_CAP_IDLE_CHECKS[slot.key]
    await asyncio.sleep(0)

    assert first is not second and first.cancelled()
    assert not second.done()
    second.cancel()


# ── the holds ───────────────────────────────────────────────────────────────


def _hold_turn_reserved(state, slot, sessions):
    slot._turn_admission_reserved = True


def _hold_queued_prompt(state, slot, sessions):
    slot._queue.append({"message": "next", "id": "q-1"})


def _hold_job_wake(state, slot, sessions):
    # A job's wake waits in the session; a conductor that is no Bot is held here too.
    sessions.provider.agent_turn_pending = lambda: True


def _hold_background_summary(state, slot, sessions):
    chat_runner._BG_COMPACT_SUMMARIES[KEY] = object()


def _hold_workflow_launch(state, slot, sessions):
    chat_runner._BG_COMPACT_LAUNCHES[KEY] = 1


def _hold_slot_closed(state, slot, sessions):
    state._slots.pop(slot.key)


def _hold_channel_linked(state, slot, sessions):
    # A native channel reply cold-starts on its own and does not read the seed.
    slot.linked_session_key = KEY


def _hold_sibling_tab(state, slot, sessions):
    # Another open tab on the same session can hold a question the check cannot see.
    sibling = copy.copy(slot)
    sibling.key = slot.key + "-sibling"
    sibling.linked_session_key = KEY
    state._slots[sibling.key] = sibling


@pytest.mark.parametrize(
    "arrange",
    [
        _hold_turn_reserved,
        _hold_queued_prompt,
        _hold_job_wake,
        _hold_background_summary,
        _hold_workflow_launch,
        _hold_slot_closed,
        _hold_channel_linked,
        _hold_sibling_tab,
    ],
    ids=[
        "turn",
        "queued",
        "job-wake",
        "bg-summary",
        "workflow-launch",
        "closed",
        "channel-linked",
        "sibling-tab",
    ],
)
@pytest.mark.asyncio
async def test_an_idle_chat_with_a_turn_on_its_way_keeps_its_session(tmp_path, spawns, arrange):
    sessions, state, slot = _idle_chat(tmp_path)
    arrange(state, slot, sessions)

    assert await _arm_and_run(state, slot, sessions) == "held"
    assert sessions.discards == [] and spawns == []
    assert sessions.provider is not None


@pytest.mark.asyncio
async def test_a_kiro_workflows_run_in_the_chat_keeps_its_session(tmp_path, monkeypatch, spawns):
    from kiro_crew.dashboard import slot_retention

    sessions, state, slot = _idle_chat(tmp_path)
    monkeypatch.setattr(slot_retention, "kas_run_held", lambda _state, _slot: True)

    assert await _arm_and_run(state, slot, sessions) == "held"
    assert sessions.discards == []


# ── the races ───────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_message_that_takes_the_switch_lock_first_runs_on_the_old_session(tmp_path, spawns):
    """The check waits on the lock a turn's admission holds, then finds the turn."""
    sessions, state, slot = _idle_chat(tmp_path)
    lock = chat_runner.slot_switch_session_lock(KEY)
    await lock.acquire()
    chat_runner._schedule_idle_context_cap(state, slot, KEY, sessions.provider)
    task = chat_runner._CONTEXT_CAP_IDLE_CHECKS[slot.key]
    for _ in range(3):
        await asyncio.sleep(0)
    assert not task.done()  # parked on the lock
    slot._turn_admission_reserved = True  # the message's turn holds the chat
    lock.release()

    assert await task == "held"
    assert sessions.discards == [] and spawns == []


@pytest.mark.asyncio
async def test_a_message_queued_while_the_check_runs_keeps_the_session_and_its_place(
    tmp_path, monkeypatch, spawns
):
    """A prompt queued between the checks and the teardown: the teardown refuses."""
    sessions, state, slot = _idle_chat(tmp_path)
    queued = {"message": "arrived mid-check", "id": "q-2"}

    async def _no_children(_state, _slot, _key, _op) -> bool:
        slot._queue.append(queued)  # the message lands while the check awaits
        return False

    monkeypatch.setattr(chat_runner, "subagents_attached_async", _no_children)

    assert await _arm_and_run(state, slot, sessions) == "busy"
    assert sessions.provider is not None
    assert slot._queue == [queued]
    assert spawns == []
    assert KEY not in chat_runner._CONTEXT_CAP_TRIMS


@pytest.mark.asyncio
async def test_a_message_sent_during_the_trim_waits_then_runs_on_the_trimmed_chat(
    tmp_path, monkeypatch, spawns
):
    """A turn admitted while the check holds the lock starts after it, on the new session."""
    sessions, state, slot = _idle_chat(tmp_path)
    order: list[str] = []
    released = asyncio.Event()
    discard = sessions.discard_conversation

    async def _slow_discard(key, **kw):
        order.append("trim")
        await released.wait()
        return await discard(key, **kw)

    sessions.discard_conversation = _slow_discard

    async def _turn():
        async with chat_runner.slot_switch_session_lock(KEY):
            order.append("turn")
            return await _check(state, slot)

    chat_runner._schedule_idle_context_cap(state, slot, KEY, sessions.provider)
    task = chat_runner._CONTEXT_CAP_IDLE_CHECKS[slot.key]
    for _ in range(1_000):
        if order or task.done():
            break
        await asyncio.sleep(0)
    assert order == ["trim"], task.result() if task.done() else "the check never trimmed"
    turn = asyncio.create_task(_turn())
    await asyncio.sleep(0)
    released.set()

    assert await task == "trimmed"
    assert await turn == "no_session"
    assert order == ["trim", "turn"]


# ── the call site ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_dashboard_turn_end_arms_the_idle_check(monkeypatch):
    armed: list[tuple[str, Any]] = []

    def _record(state, slot, session_key, client):
        armed.append((session_key, client))

    monkeypatch.setattr(chat_runner, "_schedule_idle_context_cap", _record, raising=False)
    monkeypatch.setattr(live, "snapshot", _LIVE_SNAPSHOT)

    record = await run_turn(
        TurnScript(
            events=[
                AcpEvent(kind=EVENT_TEXT_CHUNK, text="the reply"),
                AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
            ]
        )
    )

    assert record.stop_reason == STOP_REASON_END_TURN
    assert [key for key, _client in armed] == ["dashboard:chat-1"]
    assert armed[0][1] is not None
