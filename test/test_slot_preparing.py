from __future__ import annotations

import asyncio

import pytest

from kiro_crew.dashboard.slot_preparing import is_preparing, preparing_caption, preparing_message
from kiro_crew.testing.wait import async_wait_until, await_until


class _State:
    def __init__(self, slot) -> None:
        self.slot = slot
        self.pushes: list[tuple[bool, bool]] = []

    def push_slots_update(self) -> None:
        payload = self.slot.to_dict()
        self.pushes.append((payload["preparing"], payload["running"]))


def _slot():
    from kiro_crew.dashboard.state import _ChatSlot

    return _ChatSlot("thread-p")


def test_a_fresh_slot_is_not_preparing():
    slot = _slot()
    assert is_preparing(slot) is False
    assert slot.to_dict()["preparing"] is False


def test_preparing_rides_the_slots_frame_and_never_marks_a_turn():
    slot = _slot()
    state = _State(slot)
    with preparing_message(state, slot):
        assert slot.to_dict()["preparing"] is True
        assert slot.running is False
        assert slot.turn_running is False
    assert state.pushes == [(True, False), (False, False)]


def test_overlapping_producers_do_not_clear_each_other():
    slot = _slot()
    state = _State(slot)
    with preparing_message(state, slot):
        with preparing_message(state, slot):
            pass
        assert is_preparing(slot) is True
    assert is_preparing(slot) is False


def test_an_error_inside_the_span_still_clears_the_flag():
    slot = _slot()
    state = _State(slot)
    with pytest.raises(RuntimeError):
        with preparing_message(state, slot):
            raise RuntimeError("boom")
    assert is_preparing(slot) is False
    assert state.pushes[-1] == (False, False)


@pytest.mark.asyncio
async def test_cancellation_inside_the_span_clears_the_flag():
    slot = _slot()
    state = _State(slot)
    entered = asyncio.Event()

    async def work() -> None:
        with preparing_message(state, slot):
            entered.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(work())
    await asyncio.wait_for(entered.wait(), timeout=30)
    assert is_preparing(slot) is True
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=30)
    assert is_preparing(slot) is False


def test_a_new_slot_after_a_gateway_restart_reads_not_preparing():
    # The flag is memory-only: the replacement slot a restarted gateway builds
    # cannot inherit a spinner from work that died with the old process.
    slot = _slot()
    with preparing_message(_State(slot), slot):
        reborn = _slot()
        assert reborn.to_dict()["preparing"] is False


def test_the_caption_rides_the_frame_and_clears_with_the_flag():
    slot = _slot()
    state = _State(slot)
    frame = slot.to_dict()
    assert (frame["preparing_text"], frame["preparing_lang"]) == ("", "")
    with preparing_message(state, slot, "Checking 2 PRs", "en"):
        frame = slot.to_dict()
        assert (frame["preparing_text"], frame["preparing_lang"]) == ("Checking 2 PRs", "en")
        with preparing_message(state, slot):
            # A span without a caption keeps the outer one's.
            assert preparing_caption(slot) == ("Checking 2 PRs", "en")
        assert preparing_caption(slot) == ("Checking 2 PRs", "en")
    frame = slot.to_dict()
    assert (frame["preparing_text"], frame["preparing_lang"]) == ("", "")


class _Sessions:
    """Whether a process is being started for the chat; ``asked`` at each look."""

    def __init__(self, starting: bool) -> None:
        self.starting = starting
        self.asked = asyncio.Event()

    def past_spawn_door(self, _key: str) -> bool:
        self.asked.set()
        return self.starting


@pytest.mark.asyncio
async def test_a_slow_session_start_shows_while_a_process_starts(monkeypatch):
    """Not while the claim waits for another turn or a permit, and never past the claim."""
    from kiro_crew.dashboard import slot_preparing

    monkeypatch.setattr(slot_preparing, "SLOW_START_SECS", 0.01)  # flake-ok: awaits the event
    monkeypatch.setattr(slot_preparing, "_LOOK_SECS", 0.01)  # flake-ok: awaits the event
    slot = _slot()
    slot.task = asyncio.current_task()
    state = _State(slot)
    state.sessions = _Sessions(False)

    async def reads(starting: bool) -> None:
        await async_wait_until(
            lambda: slot.to_dict()["session_starting"] is starting,
            describe=lambda: f"session_starting={starting}",
        )

    with pytest.raises(RuntimeError):
        with slot_preparing.slow_start_shown(state, slot, "dashboard:thread-p"):
            await await_until(state.sessions.asked, what="the look at a slow claim")
            assert slot.to_dict()["session_starting"] is False and not state.pushes
            state.sessions.starting = True
            await reads(True)
            state.sessions.starting = False
            await reads(False)
            state.sessions.starting = True
            await reads(True)
            raise RuntimeError("the start failed")
    assert slot.to_dict()["session_starting"] is False
    assert len(state.pushes) == 4


@pytest.mark.asyncio
async def test_a_push_that_fails_leaves_the_claim_as_it_was(monkeypatch):
    """The claim holds its session by then: an error here would leave the session held."""
    from kiro_crew.dashboard import slot_preparing

    monkeypatch.setattr(slot_preparing, "SLOW_START_SECS", 0.01)  # flake-ok: awaits the event
    slot = _slot()
    pushed = asyncio.Event()

    class _Broken(_State):
        sessions = _Sessions(True)

        def push_slots_update(self) -> None:
            pushed.set()
            raise ValueError("a row that is no JSON")

    async def claim() -> str:
        with slot_preparing.slow_start_shown(_Broken(slot), slot, "dashboard:thread-p"):
            await await_until(pushed, what="the push of a slow start")
            return "claimed"

    assert await claim() == "claimed" and slot._session_starting is False


@pytest.mark.asyncio
async def test_a_healthy_session_start_shows_nothing(monkeypatch):
    from kiro_crew.dashboard import slot_preparing

    monkeypatch.setattr(slot_preparing, "SLOW_START_SECS", 3600.0)  # flake-ok: never reached
    slot = _slot()
    state = _State(slot)
    state.sessions = _Sessions(False)
    with slot_preparing.slow_start_shown(state, slot, "dashboard:thread-p"):
        await asyncio.sleep(0)
    assert state.pushes == [] and not state.sessions.asked.is_set()
