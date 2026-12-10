"""A channel tab keeps showing the channel's turns after a reply typed in the tab.

A dashboard turn on a channel-bound tab ends with a ``done`` row that stays in the
tab's window and is never written to the transcript. The test opens the tab the way
the reconciler does, puts one dashboard turn's rows in its window, saves it through
the real save path, then lets the channel write two more turns to the shared file and
moves the window after each one, by the live-step pull or by the reconcile pass. The
open tab must receive every new row, in order.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from chat_test_helpers import _make_state, move_transcript_past

from kiro_crew.dashboard import channel_slots
from kiro_crew.messaging.link import canonical_key

SESSION_KEY = canonical_key("1700000000.000300")


def _tab_after_a_dashboard_turn(tmp_path: Any) -> tuple[Any, Any]:
    state = _make_state(tmp_path)
    state.sessions.channel_key_for_stem = lambda stem: ""
    state.push_slots_update = lambda *a, **k: None
    log = state.conversation_log
    log.append(SESSION_KEY, "user", "asked in the channel")
    log.append(SESSION_KEY, "assistant", "answered in the channel")
    slot = channel_slots.surface_channel_session(
        state,
        {"key": channel_slots.channel_slot_name(SESSION_KEY), "title": "thread", "modified": 0},
        {},
        log.read_messages(SESSION_KEY),
        session_key=SESSION_KEY,
    )
    assert slot is not None and slot.linked_session_key == SESSION_KEY
    # What one dashboard turn on the tab leaves in its window: the typed message,
    # the answer, and the turn-end row the turn runner appends last.
    slot.append("user", "typed in the tab")
    slot.append("assistant", "answered in the tab")
    slot.append("done", "", "done")
    slot.drain()
    # The periodic flusher's write: the real save, then the dirty mark cleared.
    state.flush_slot_now(slot)
    on_disk = [m["content"] for m in log.read_messages(SESSION_KEY)]
    assert on_disk[-2:] == ["typed in the tab", "answered in the tab"], on_disk
    assert not slot._dirty and not slot.turn_running
    return state, slot


def _move_window(state: Any, slot: Any, path: str) -> None:
    if path == "live_step_pull":
        asyncio.run(channel_slots.refresh_linked_channel_slot(state, SESSION_KEY))
    else:
        move_transcript_past(state.conversation_log, SESSION_KEY, slot._channel_window_mtime)
        asyncio.run(channel_slots.reconcile_channel_slots(state, 0))


@pytest.mark.parametrize("path", ["live_step_pull", "reconcile_pass"])
def test_channel_turns_after_a_tab_turn_reach_the_open_tab(tmp_path: Any, path: str) -> None:
    state, slot = _tab_after_a_dashboard_turn(tmp_path)
    seen: list[dict] = []
    slot._on_message = lambda key, msg: seen.append(msg)
    slot._has_reader = False

    expected: list[tuple[str, str]] = []
    for turn in (1, 2):
        rows = [("user", f"channel ask {turn}"), ("assistant", f"channel answer {turn}")]
        for role, content in rows:
            state.conversation_log.append(SESSION_KEY, role, content)
        _move_window(state, slot, path)
        expected += rows
        got = [(m["role"], m["content"]) for m in seen]
        assert got == expected, f"after channel turn {turn} the open tab received {got}"
