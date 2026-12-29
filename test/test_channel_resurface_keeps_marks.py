"""A channel tab brought back from its saved line keeps the mute and colour set on it.

``channel_slots.surface_channel_session`` brings back a Slack or Discord tab the
person closed once a new message outruns the close, and any channel tab the start-up
restore did not rebuild. The tab takes its mute and colour from the line, and its
first save writes them again. The pin is the control: the surfacing read it already.
"""

from __future__ import annotations

from typing import Any

import pytest
from chat_test_helpers import _make_state

from kiro_crew.dashboard import channel_slots
from kiro_crew.dashboard.chat_persistence import _save_slot_to_history

KEY = "slack:1785370133.085471"

MARKS = [
    ("muted", True),
    ("mutes_opened", True),
    ("color_index", 3),
    ("color_hex", "#336699"),
    ("pinned", True),
]


def _surface(state: Any, meta: dict[str, Any]) -> Any:
    slot = channel_slots.surface_channel_session(
        state,
        {"key": KEY, "title": "", "modified": 0.0},
        meta,
        [{"role": "user", "content": "hello"}],
        session_key=KEY,
    )
    assert slot is not None
    return slot


@pytest.mark.parametrize(("field", "value"), MARKS, ids=[m[0] for m in MARKS])
def test_a_resurfaced_channel_tab_keeps_its_mark(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, field: str, value: Any
) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.sessions.channel_key_for_stem = lambda stem: ""
    log = state.conversation_log

    slot = _surface(state, {})
    setattr(slot, field, value)
    slot.append("assistant", "reply", "")
    assert _save_slot_to_history(state, slot, force=True)
    assert log.get_metadata(KEY).get(field) == value
    state._slots.pop(slot.key)  # the close: the tab goes, its line stays

    again = _surface(state, log.get_metadata(KEY))
    again.append("assistant", "later", "")
    assert _save_slot_to_history(state, again, force=True)
    stored = log.get_metadata(KEY).get(field)
    assert (getattr(again, field), stored) == (value, value), (
        f"re-surfaced channel tab: slot.{field}={getattr(again, field)!r}, "
        f"line {field}={stored!r} after its first save"
    )
