"""A channel tab re-surfaced from its line keeps the mute and colour the person set.

``channel_slots.surface_channel_session`` brings back a channel tab the person
closed once the channel outruns the close (a new message in the thread), and any
channel tab the start-up restore did not rebuild. The tab must come back with the
line's ``muted``, ``mutes_opened``, ``color_index`` and ``color_hex``, and its first
save must write them again.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from kiro_crew.dashboard.state import DashboardState

CHANNEL_KEY = "slack:1785370133.085471"


def _logged_state(tmp_path, monkeypatch) -> DashboardState:
    from kiro_crew.history import ConversationLog

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    sessions = MagicMock(count=0)
    sessions.channel_key_for_stem = lambda stem: ""
    return DashboardState(
        sessions=sessions,
        crons=MagicMock(list_jobs=MagicMock(return_value=[]), status=MagicMock(return_value={})),
        lessons=MagicMock(load_all=MagicMock(return_value=[])),
        start_time=0.0,
        conversation_log=ConversationLog(base_dir=tmp_path),
    )


def _surface(state: DashboardState, meta: dict):
    from kiro_crew.dashboard import channel_slots

    slot = channel_slots.surface_channel_session(
        state,
        {"key": CHANNEL_KEY, "title": "t", "modified": 0.0},
        meta,
        [{"role": "user", "content": "hello"}],
        session_key=CHANNEL_KEY,
    )
    assert slot is not None
    return slot


MARKS = [
    ("muted", True),
    ("mutes_opened", True),
    ("color_index", 3),
    ("color_hex", "#336699"),
    ("pinned", True),  # control: already read by the surfacing pass
]


@pytest.mark.parametrize(("field", "value"), MARKS, ids=[m[0] for m in MARKS])
def test_a_resurfaced_channel_tab_keeps_its_mark(tmp_path, monkeypatch, field, value) -> None:
    from kiro_crew.dashboard.chat_persistence import _save_slot_to_history

    state = _logged_state(tmp_path, monkeypatch)
    slot = _surface(state, {})
    setattr(slot, field, value)
    slot.append("assistant", "reply", "")
    assert _save_slot_to_history(state, slot, force=True)
    log = state.conversation_log
    assert log is not None
    assert log.get_metadata(CHANNEL_KEY).get(field) == value
    state._slots.pop(slot.key)  # the tab is closed: the slot is gone, the line stays

    again = _surface(state, log.get_metadata(CHANNEL_KEY))
    again.append("assistant", "later", "")
    assert _save_slot_to_history(state, again, force=True)
    stored = log.get_metadata(CHANNEL_KEY).get(field)
    assert (getattr(again, field), stored) == (value, value), (
        f"re-surfaced channel tab: slot.{field}={getattr(again, field)!r}, "
        f"line {field}={stored!r} after the first save (set before the close)"
    )
