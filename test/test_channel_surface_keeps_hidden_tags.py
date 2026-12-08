"""A channel chat's tag ids the vocabulary does not list are hidden, never pruned for good.

``surface_channel_session`` (every gateway start, for each channel conversation in the
reconcile window) reads the conversation's metadata line by hand. The dashboard's own
restore hides an id ``tags.json`` does not list and writes it back on the next save
(``tag_vocabulary_read.split_tag_ids``), so a restored or stale ``tags.json`` cannot
strip a chat's tags for good. The channel path must do the same: the tags shown are the
listed ones, and the next save of the surfaced chat keeps every id the line held.
"""

from __future__ import annotations

from chat_test_helpers import _make_state

from kiro_crew.dashboard import channel_slots
from kiro_crew.dashboard.chat_persistence import _save_slot_to_history
from kiro_crew.dashboard.state import DashboardState

CHANNEL_KEY = "telegram:4242"


def _state(tmp_path, monkeypatch) -> DashboardState:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.sessions.channel_key_for_stem = lambda stem: ""
    return state


def _surface(state: DashboardState):
    log = state.conversation_log
    stem = CHANNEL_KEY.replace(":", "_")
    slot = channel_slots.surface_channel_session(
        state,
        {"key": stem, "title": "t", "modified": 0.0},
        log.get_metadata(CHANNEL_KEY),
        [{"role": "user", "content": "hello"}],
        session_key=CHANNEL_KEY,
    )
    assert slot is not None
    return slot


def test_a_surfaced_channel_chat_keeps_unlisted_tags_on_its_next_save(tmp_path, monkeypatch):
    state = _state(tmp_path, monkeypatch)
    log = state.conversation_log
    # The person tagged the Telegram chat "Customer" (t1) and "Escalated" (t2).
    state._tags = [{"id": "t1", "name": "Customer"}, {"id": "t2", "name": "Escalated"}]
    state._tags_authoritative = True
    first = _surface(state)
    first.tags = ["t1", "t2"]
    first.append("assistant", "reply", "")
    assert _save_slot_to_history(state, first, force=True)
    assert log.get_metadata(CHANNEL_KEY).get("tags") == ["t1", "t2"]
    state._slots.pop(first.key)

    # The gateway restarts on a stale tags.json (a restored backup, a half-synced
    # data home) that lists t1 but not t2. The chat is surfaced again and saves once
    # (its next message, a read mark, any setting).
    state._tags = [{"id": "t1", "name": "Customer"}]
    again = _surface(state)
    assert again.tags == ["t1"]  # t2 is hidden while the vocabulary lacks it
    again.append("assistant", "later", "")
    assert _save_slot_to_history(state, again, force=True)

    stored = log.get_metadata(CHANNEL_KEY).get("tags")
    assert stored == ["t1", "t2"], (
        f"the channel chat's save wrote tags={stored!r}: the unlisted tag t2 was pruned "
        "on surface and erased for good, where a dashboard chat keeps it hidden"
    )

    # Once the vocabulary lists t2 again, the next surface shows it.
    state._slots.pop(again.key)
    state._tags = [{"id": "t1", "name": "Customer"}, {"id": "t2", "name": "Escalated"}]
    back = _surface(state)
    assert back.tags == ["t1", "t2"]
