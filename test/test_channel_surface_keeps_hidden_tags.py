"""A channel chat keeps a tag id the tag list does not hold across its next save.

``surface_channel_session`` puts each channel conversation back on the dashboard on
every gateway start and reads the conversation's saved ``tags`` itself. A stale or
restored ``tags.json`` can lack a tag the chat holds. The chat must show only the
listed tags, keep the other one hidden, and write it back on its next save, exactly
as a dashboard chat does (``tag_vocabulary_read.split_tag_ids``).
"""

from __future__ import annotations

from typing import Any

from chat_test_helpers import _make_state

from kiro_crew.dashboard import channel_slots
from kiro_crew.dashboard.chat_persistence import _save_slot_to_history

KEY = "telegram:4242"


def _surface(state: Any) -> Any:
    slot = channel_slots.surface_channel_session(
        state,
        {"key": KEY.replace(":", "_"), "title": "t", "modified": 0.0},
        state.conversation_log.get_metadata(KEY),
        [{"role": "user", "content": "hello"}],
        session_key=KEY,
    )
    assert slot is not None
    return slot


def _save_and_close(state: Any, slot: Any) -> list[str]:
    slot.append("assistant", "reply", "")
    assert _save_slot_to_history(state, slot, force=True)
    state._slots.pop(slot.key)
    return state.conversation_log.get_metadata(KEY).get("tags")


def test_a_channel_chat_keeps_an_unlisted_tag_through_its_next_save(
    tmp_path: Any, monkeypatch: Any
) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.sessions.channel_key_for_stem = lambda stem: ""
    state._tags_authoritative = True
    both = [{"id": "a", "name": "Alpha"}, {"id": "b", "name": "Beta"}]

    state._tags = both
    first = _surface(state)
    first.tags = ["a", "b"]
    assert _save_and_close(state, first) == ["a", "b"]

    # A stale tags.json lists "a" only.
    state._tags = both[:1]
    stale = _surface(state)
    assert stale.tags == ["a"]
    stored = _save_and_close(state, stale)
    assert stored == ["a", "b"], f"the save wrote tags={stored!r} and erased 'b' for good"

    # The current tags.json is back: the chat shows "b" again.
    state._tags = both
    assert _surface(state).tags == ["a", "b"]
