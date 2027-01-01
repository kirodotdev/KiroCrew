"""The dashboard slot of a channel conversation whose turn is running now.

``channel_slot_live.surface_running`` runs the reconcile pass with that conversation
counted as active now, so a Discord conversation's first message has a slot while the
turn runs, written yet or not. The conversation's title, stored when the first turn
ends, survives the slot's later save. These tests run the real pass on a
``DashboardState`` with a real ``ConversationLog``.
"""

from __future__ import annotations

import asyncio
import os
import time
from types import SimpleNamespace
from typing import Any

import pytest
from chat_test_helpers import _make_state

from kiro_crew.dashboard import channel_slot_live, channel_slots
from kiro_crew.history import _safe_key
from kiro_crew.messaging import privacy_mode

KEY = "discord:kirocrew:direct:111000000000000001"
OTHER = "discord:kirocrew:direct:222000000000000002"


@pytest.fixture
def state(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    state = _make_state(tmp_path)
    # Only the running conversation's key is known to the session map.
    state.sessions.channel_key_for_stem = lambda stem: ""
    state.sessions.get_agent = lambda key: "reviewer" if key == KEY else ""
    monkeypatch.setattr(
        "kiro_crew.dashboard.slot_persistence.restore_inputs._load_restore_cfg",
        lambda: SimpleNamespace(
            dashboard=SimpleNamespace(surface_channel_sessions=True, restore_window_minutes=30)
        ),
    )
    return state


def test_a_live_conversation_with_no_transcript_is_listed_as_active_now() -> None:
    stem, rows = channel_slot_live.stamped_listing([{"key": "x", "modified": 1.0}], KEY, 50.0)
    assert stem == _safe_key(KEY)
    assert rows == [{"key": "x", "modified": 1.0}, {"key": stem, "modified": 50.0}]


def test_a_listed_live_conversation_is_stamped_active_now_and_never_older() -> None:
    stem = _safe_key(KEY)
    _, rows = channel_slot_live.stamped_listing([{"key": stem, "modified": 9.0}], KEY, 5.0)
    assert rows == [{"key": stem, "modified": 9.0}]
    _, rows = channel_slot_live.stamped_listing([{"key": stem, "modified": 1.0}], KEY, 5.0)
    assert rows == [{"key": stem, "modified": 5.0}]
    assert channel_slot_live.stamped_listing([{"key": stem}], "", 5.0) == ("", [{"key": stem}])


@pytest.mark.asyncio
async def test_a_conversation_whose_first_turn_runs_gets_a_bound_slot(state: Any) -> None:
    assert channel_slots.linked_channel_slot(state, KEY) is None

    assert await channel_slot_live.surface_running(state, KEY) is True

    slot = channel_slots.linked_channel_slot(state, KEY)
    assert slot is not None
    assert slot.linked_session_key == KEY
    assert slot.agent == "reviewer"
    assert slot.channel_origin is True
    assert slot.messages == []
    # Only the running conversation was claimed for; no other key got a slot.
    assert channel_slots.linked_channel_slot(state, OTHER) is None


@pytest.mark.asyncio
async def test_a_temporary_conversation_gets_no_slot(
    state: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(privacy_mode, "is_restricted", lambda key: key == KEY)

    assert await channel_slot_live.surface_running(state, KEY) is False
    assert channel_slots.linked_channel_slot(state, KEY) is None


@pytest.mark.asyncio
async def test_no_slot_when_channel_sessions_are_not_surfaced(
    state: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "kiro_crew.dashboard.slot_persistence.restore_inputs._load_restore_cfg",
        lambda: SimpleNamespace(
            dashboard=SimpleNamespace(surface_channel_sessions=False, restore_window_minutes=30)
        ),
    )

    assert await channel_slot_live.surface_running(state, KEY) is False
    assert channel_slots.linked_channel_slot(state, KEY) is None


@pytest.mark.asyncio
async def test_a_closed_tab_of_a_running_conversation_reopens(state: Any) -> None:
    log = state.conversation_log
    # Written ten minutes ago and closed five minutes ago: the close stands until
    # the conversation's next activity, which is the turn running now.
    now = time.time()

    def seed() -> None:
        log.append(KEY, "user", "earlier question", agent="reviewer")
        log.append(KEY, "assistant", "earlier answer", agent="reviewer")
        log.update_metadata(_safe_key(KEY), {"closed": True, "closed_at": now - 300})
        os.utime(log._path(_safe_key(KEY)), (now - 600, now - 600))

    await asyncio.to_thread(seed)

    assert await channel_slots.reconcile_channel_slots(state, 30) == 0
    assert channel_slots.linked_channel_slot(state, KEY) is None

    assert await channel_slot_live.surface_running(state, KEY) is True
    slot = channel_slots.linked_channel_slot(state, KEY)
    assert [m["content"] for m in slot.messages] == ["earlier question", "earlier answer"]
    assert not log.get_metadata(_safe_key(KEY)).get("closed")


def _end_first_turn(log: Any, title: str) -> None:
    """What a Discord turn's end writes for a new conversation (``_persist_turn``)."""
    log.append(KEY, "user", title, agent="reviewer")
    log.append(KEY, "assistant", "an answer", agent="reviewer")
    log.set_title(KEY, title)


async def _save_and_read_title(state: Any, slot: Any) -> str:
    from kiro_crew.dashboard.chat_persistence import _save_slot_to_history

    log = state.conversation_log
    assert await asyncio.to_thread(_save_slot_to_history, state, slot, force=True)
    return (await asyncio.to_thread(log.get_metadata, _safe_key(KEY))).get("title", "")


@pytest.mark.asyncio
async def test_the_stored_title_survives_a_later_save_when_the_first_write_was_late(
    state: Any,
) -> None:
    # The card surfaced the conversation before anything was written, so the open
    # chat has only the channel's placeholder name.
    assert await channel_slot_live.surface_running(state, KEY) is True
    slot = channel_slots.linked_channel_slot(state, KEY)
    assert slot.title == channel_slots.channel_label(KEY)

    await asyncio.to_thread(_end_first_turn, state.conversation_log, "plan the release")

    assert await _save_and_read_title(state, slot) == "plan the release"
    assert slot.title == "plan the release"


@pytest.mark.asyncio
async def test_the_stored_title_survives_a_later_save_on_the_usual_path(state: Any) -> None:
    # The message was written when the turn was admitted, before the card.
    await asyncio.to_thread(
        state.conversation_log.append, KEY, "user", "plan the release", agent="reviewer"
    )
    assert await channel_slot_live.surface_running(state, KEY) is True
    slot = channel_slots.linked_channel_slot(state, KEY)

    def end_turn() -> None:
        state.conversation_log.append(KEY, "assistant", "an answer", agent="reviewer")
        state.conversation_log.set_title(KEY, "plan the release")

    await asyncio.to_thread(end_turn)

    assert await _save_and_read_title(state, slot) == "plan the release"
    assert slot.title == "plan the release"


@pytest.mark.asyncio
async def test_only_a_tab_still_showing_its_placeholder_adopts_the_stored_title(
    state: Any,
) -> None:
    from kiro_crew.dashboard.slot_persistence.metadata_line import adopt_stored_channel_title

    assert await channel_slot_live.surface_running(state, KEY) is True
    slot = channel_slots.linked_channel_slot(state, KEY)
    stored = {"title": "plan the release"}

    slot.title, slot._titled = "named in the dashboard", True
    adopt_stored_channel_title(slot, stored)
    assert slot.title == "named in the dashboard"

    slot.title, slot._titled = "a title of its own", False
    adopt_stored_channel_title(slot, stored)
    assert slot.title == "a title of its own"

    slot.title, slot.channel_origin = channel_slots.channel_label(KEY), False
    adopt_stored_channel_title(slot, stored)
    assert slot.title == channel_slots.channel_label(KEY)

    slot.channel_origin = True
    adopt_stored_channel_title(slot, {})
    assert slot.title == channel_slots.channel_label(KEY) and not slot._titled
    adopt_stored_channel_title(slot, stored)
    assert slot.title == "plan the release" and slot._titled
