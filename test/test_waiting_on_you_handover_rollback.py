"""A failed private hand-over that rolls a chat back to persistent keeps its asks on disk."""

from __future__ import annotations

import pytest
from chat_test_helpers import _make_state
from slot_close_recreation_race_helpers import NAME, _publish_metadata
from waiting_on_you_helpers import ask, new_store, pin, store_path

from kiro_crew.dashboard import waiting_on_you as store_mod
from kiro_crew.dashboard.chat_utils import (
    restore_replacement_if_handover_did_not_land,
    slot_history_key,
    tighten_replacement_to_restricted_original,
)
from kiro_crew.testing.wait import async_wait_until


@pytest.mark.asyncio
async def test_a_rolled_back_handover_keeps_the_replacements_asks_on_disk(tmp_path):
    state = _make_state(tmp_path)
    original = state.get_or_create_slot(NAME, memory_mode="temporary")
    original.append("user", "PRIVATE TAIL")
    original.drain()
    state._slots.pop(NAME)
    replacement = state.get_or_create_slot(NAME)
    replacement.append("user", "REPLACEMENT ROW")
    replacement.drain()
    await _publish_metadata(state, replacement, title="REPLACEMENT", folder="f-r")
    conversation = str(replacement.created_at)

    store = new_store()
    state._waiting_on_you_store = store
    store_mod.store_for(state)
    pinned = ask()
    await pin(store, pinned, NAME, conversation=conversation)
    assert pinned["title"] in store_path().read_text(encoding="utf-8")

    tightening = tighten_replacement_to_restricted_original(state, NAME, original)
    assert tightening is not None
    await async_wait_until(lambda: not store_mod._PRIVACY_TASKS)
    assert pinned["title"] not in store_path().read_text(encoding="utf-8")

    assert await restore_replacement_if_handover_did_not_land(
        state, NAME, tightening, slot_history_key(original)
    )
    assert replacement.memory_mode == "persistent"
    await async_wait_until(lambda: not store_mod._PRIVACY_TASKS)

    restarted = new_store()
    await restarted.warm()
    assert [item["key"] for item in restarted.asks(NAME, conversation)] == [pinned["key"]]
