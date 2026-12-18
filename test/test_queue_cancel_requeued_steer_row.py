"""Cancelling a requeued steer's card settles the steer's own row.

A steer the turn ended before reading is requeued as a card (``_requeue_unconsumed_steers``)
and its row is marked ``requeued`` ("runs as its own message"). The drain is the only
writer that retires that row (``superseded``). A person who dismisses the card -- the
"STOP meant discard" path the requeue docstring names -- must not leave a row that
still says the message will run.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
import steer_requeue_helpers
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state
from steer_requeue_helpers import _running_slot

from kiro_crew.dashboard.chat import api_chat_slot_queue_cancel
from kiro_crew.dashboard.chat_delivery import (
    STEER_STATE_CONSUMED,
    STEER_STATE_REQUEUED,
    STEER_STATE_RETRACTED,
)
from kiro_crew.dashboard.steer_retract import RETRACT_EDIT

_patch_sel = steer_requeue_helpers._patch_sel


def _app(state):
    app = _make_app(state)
    app.router.add_delete("/api/chat/slots/{slot}/queue/{queue_id}", api_chat_slot_queue_cancel)
    return app


async def _requeued_steer(tmp_path, monkeypatch, text):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    state.push_slots_update = MagicMock()
    slot = _running_slot(state)
    client_mock = MagicMock()
    client_mock.supports_steer = True
    client_mock.steer = AsyncMock(return_value=True)
    slot._acp_client = client_mock

    from kiro_crew.dashboard.chat_delivery import steer_into_running_turn
    from kiro_crew.dashboard.chat_runner import _requeue_unconsumed_steers

    await steer_into_running_turn(state, slot, text)
    row = next(m for m in slot.messages if (m.get("meta") or {}).get("steer"))
    _requeue_unconsumed_steers(state, slot)
    assert row["meta"]["steerState"] == STEER_STATE_REQUEUED
    # The turn is over (a soft Stop): the slot is idle and the card waits.
    slot.task = None
    (entry,) = slot._queue
    return state, slot, row, entry


@pytest.mark.asyncio
async def test_cancelled_requeued_steer_row_no_longer_says_it_runs(
    tmp_path, monkeypatch, _patch_sel
):
    text = "actually, use the staging database"
    state, slot, row, entry = await _requeued_steer(tmp_path, monkeypatch, text)

    async with TestClient(TestServer(_app(state))) as client:
        resp = await client.delete(f"/api/chat/slots/test/queue/{entry['id']}")
        assert resp.status == 200
        assert (await resp.json())["content"] == text

    assert slot._queue == []
    live = next(m for m in slot.messages if m["meta"].get("mid") == row["meta"]["mid"])
    # The message will never run: the row must not keep the "runs as its own
    # message" state, nor the words the person just took back.
    assert live["meta"]["steerState"] != STEER_STATE_REQUEUED, live["meta"]
    # Settled as taken back to the message box, where the cancel put the text.
    assert live["meta"]["steerState"] == STEER_STATE_RETRACTED, live["meta"]
    assert live["meta"]["steerRetractAction"] == RETRACT_EDIT, live["meta"]
    assert live["content"] != text
    assert sum(1 for m in slot.messages if m.get("content") == text) == 0
    # Open tabs are told, as for any other change to the row.
    updates = [
        c.args[1]
        for c in state.broadcast_ws.call_args_list
        if c.args[0] == "chat_message_update" and c.args[1].get("mid") == row["meta"]["mid"]
    ]
    assert updates and updates[-1]["meta"]["steerState"] != STEER_STATE_REQUEUED


@pytest.mark.asyncio
async def test_cancel_leaves_a_linked_row_that_is_no_longer_requeued(
    tmp_path, monkeypatch, _patch_sel
):
    text = "keep the logs for a week"
    state, slot, row, entry = await _requeued_steer(tmp_path, monkeypatch, text)
    # Something else settled the row before the card was cancelled.
    row["meta"]["steerState"] = STEER_STATE_CONSUMED
    before = (row["content"], dict(row["meta"]))
    state.broadcast_ws.reset_mock()

    async with TestClient(TestServer(_app(state))) as client:
        resp = await client.delete(f"/api/chat/slots/test/queue/{entry['id']}")
        assert resp.status == 200

    assert (row["content"], row["meta"]) == before
    assert not [c for c in state.broadcast_ws.call_args_list if c.args[0] == "chat_message_update"]


@pytest.mark.asyncio
async def test_cancel_of_an_ordinary_queued_message_touches_no_row(
    tmp_path, monkeypatch, _patch_sel
):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    state.push_slots_update = MagicMock()
    slot = state.get_or_create_slot("test")
    earlier = slot.append("user", "an earlier message", "msg msg-u")
    before = dict(earlier["meta"] or {})
    qid = slot.queue_append("queued text", directive_user_origin=True)

    async with TestClient(TestServer(_app(state))) as client:
        resp = await client.delete(f"/api/chat/slots/test/queue/{qid}")
        assert resp.status == 200

    assert earlier["meta"] == before and earlier["content"] == "an earlier message"
    assert not [c for c in state.broadcast_ws.call_args_list if c.args[0] == "chat_message_update"]
