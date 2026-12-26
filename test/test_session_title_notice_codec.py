"""The title notice record on a slot's metadata line: read back, refused, never forked.

The line is agent-writable, so the reader keeps only a record of the exact shape a
create writes. A fork copies the transcript, never the record: the child was not
created by the app's row.
"""

from __future__ import annotations

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state
from session_title_notice_helpers import META_KEY, line_of, noted_slot, record_for
from test_slot_metadata_codec import _purpose, _read_back, _state

from kiro_crew.dashboard.chat_persistence import _rehydrate_slot_from_history
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.slot_persistence import metadata_codec as codec

_RECORD = record_for("/srv/workspace")


@pytest.mark.parametrize("purpose", sorted(codec.PURPOSES))
def test_a_saved_record_reads_back_whole(tmp_path, monkeypatch, purpose):
    state = _state(tmp_path, monkeypatch)
    slot, _, _ = _read_back(state, {META_KEY: dict(_RECORD)}, purpose)
    assert slot.session_title_notice == _RECORD


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "ws-app",
        ["ws-app", "new-workspace", "/srv/workspace"],
        {**_RECORD, "extra": "x"},
        {"app": "ws-app", "item_id": "new-workspace"},
        {**_RECORD, "project_dir": ""},
        {**_RECORD, "project_dir": 3},
        {**_RECORD, "app": "Not An App"},
        {**_RECORD, "item_id": "Not A Row"},
        {**_RECORD, "item_id": "r" * 65},
        {1: "ws-app", "item_id": "new-workspace", "project_dir": "/srv/workspace"},
    ],
)
@pytest.mark.parametrize("purpose", sorted(codec.PURPOSES))
def test_a_malformed_record_reads_as_none(tmp_path, monkeypatch, purpose, raw):
    state = _state(tmp_path, monkeypatch)
    slot, _, _ = _read_back(state, {META_KEY: raw}, purpose)
    assert slot.session_title_notice is None


def test_a_tab_joining_a_live_holders_conversation_does_not_take_the_record(tmp_path, monkeypatch):
    state = _state(tmp_path, monkeypatch)
    holder = state.get_or_create_slot("holder")
    holder.session_title_notice = dict(_RECORD)
    shared = slot_history_key(holder)
    joiner = state.get_or_create_slot("joiner", linked_session_key=shared)
    assert slot_history_key(joiner) == shared
    codec.apply(
        state,
        joiner,
        {META_KEY: dict(_RECORD)},
        _purpose(codec.RESUME, name="joiner", history_key=shared),
    )
    assert joiner.session_title_notice is None
    assert holder.session_title_notice == _RECORD


@pytest.mark.asyncio
async def test_a_restart_restores_the_record_from_the_saved_line(tmp_path):
    state = _make_state(tmp_path)
    slot = await noted_slot(state, str(tmp_path))
    restored = _make_state(tmp_path)
    reopened = _rehydrate_slot_from_history(restored, slot.key)
    assert reopened is not None
    assert reopened.session_title_notice == record_for(str(tmp_path))


@pytest.mark.asyncio
async def test_a_fork_does_not_carry_the_record(tmp_path):
    state = _make_state(tmp_path)
    parent = await noted_slot(state, str(tmp_path))
    async with TestClient(TestServer(_make_app(state))) as client:
        response = await client.post(f"/api/chat/slots/{parent.key}/fork", json={})
        assert response.status == 200, await response.text()
        child = state._slots[(await response.json())["key"]]
    assert child is not parent
    assert child.session_title_notice is None
    assert (await line_of(state, child)).get(META_KEY) is None
    assert parent.session_title_notice == record_for(str(tmp_path))
