"""A paused Bot's closed thread is not loaded again by the stale-fields wake.

The wake (preview ``dashboard_stale_fields``) starts no turn for a Bot a crew pause
holds. A paused Bot writes nothing, so its fields stay due on every ten-minute
tick for the whole pause. The thread load (``goal_reminder._load_thread``, which
reopens a closed Bot thread from its transcript) must therefore not run for a
held Bot, or the chat the person closed comes back on the next tick. The goal
check-ins already read the pause before they load (``goal_reminder.fire``).

Driven through the real ``stale_wake.fire``, the real Bot listing from the crew
config and DM binding, the real pause store and the real ``_load_thread``. Only
the transcript read, the stale-field fold, the switch and the turn dispatch are
stood in for.
"""

from __future__ import annotations

import asyncio
from typing import Any

from crew_pause_store import isolate_pause_store
from guide_route_helpers import FakeState
from member_goals_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    ORDINARY,
    _owner_ok,
    _quiet_sel,
    _seed,
    _slug,
    _thread,
)

from kiro_crew import crew_pause, dashboard_agentic
from kiro_crew.dashboard import chat_persistence, goal_reminder, mate_welcome, stale_wake


def _setup(mp, tmp_path) -> tuple[FakeState, Any, list[str], list[str]]:
    from kiro_crew.dashboard import slot_queue_repository

    isolate_pause_store(mp, tmp_path / "crew-pause.json")
    _seed()
    state = FakeState()
    slot = _thread(state, ORDINARY, user_sent=False)
    slot.task = None
    assert stale_wake.bots() == [(_slug(ORDINARY), ORDINARY, slot.key)]
    mp.setattr(stale_wake, "switch_state", lambda: True)
    mp.setattr(stale_wake, "data_home", lambda: tmp_path)
    mp.setattr(
        dashboard_agentic,
        "member_stale_state",
        lambda _s, _m: ([("headline", "2027-01-04T08:00:00+00:00")], "Out of date: headline."),
    )
    mp.setattr(goal_reminder, "_monitor_loop_drives", lambda _key: False)
    mp.setattr(mate_welcome, "hidden_turn_language", lambda *a: "")
    loads: list[str] = []

    async def from_transcript(st: Any, key: str, *, adopt_closed: bool = False, **_k: Any) -> Any:
        loads.append(key)
        st._slots[key] = slot
        return slot

    mp.setattr(chat_persistence, "rehydrate_slot_from_history_async", from_transcript)

    async def no_parked(_st: Any) -> None:
        return None

    mp.setattr(slot_queue_repository, "drain_restored_parked_sends", no_parked)
    turns: list[str] = []
    mp.setattr(
        mate_welcome, "dispatch_hidden_turn", lambda _st, _sl, prompt, **_k: turns.append(prompt)
    )
    return state, slot, loads, turns


def _close(state: FakeState, key: str) -> None:
    from kiro_crew.dashboard.channel_slots import note_slot_closed

    state._slots.pop(key, None)
    note_slot_closed(state, key)  # type: ignore[arg-type]


class TestStaleWakeDuringAPause:
    """The stale-fields wake and a crew pause on the Bot's thread."""

    def test_ticks_during_a_pause_never_load_the_closed_thread(
        self, _floor_monkeypatch, tmp_path
    ) -> None:
        state, slot, loads, turns = _setup(_floor_monkeypatch, tmp_path)
        crew_pause.pause(slot.key, [], [])
        _close(state, slot.key)
        for _ in range(4):
            assert asyncio.run(stale_wake.fire(state)) == "nothing to wake"
            _close(state, slot.key)
        assert turns == []
        assert loads == [], f"paused Bot's closed thread loaded {len(loads)} time(s) in 4 ticks"

    def test_after_resume_the_next_tick_loads_and_wakes(self, _floor_monkeypatch, tmp_path) -> None:
        state, slot, loads, turns = _setup(_floor_monkeypatch, tmp_path)
        crew_pause.pause(slot.key, [], [])
        _close(state, slot.key)
        crew_pause.resume(slot.key)
        assert asyncio.run(stale_wake.fire(state)) == "asked 1 Bot(s) to update"
        assert loads == [slot.key] and len(turns) == 1
