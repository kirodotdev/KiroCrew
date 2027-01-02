"""A send queued behind a busy slot leaves one INFO line naming the slot and the entry.

The queue branch answers a JSON receipt, not a stream, so without the line the
gateway log shows nothing for a message a person sent into a busy chat. The line
names the slot and the queue id only, never the message text.
"""

from __future__ import annotations

import logging
from unittest.mock import MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

#: The queued-send line is the runtime fabric's: it runs only with the switch on.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_SLOT = "queued-log-chat"
_TEXT = "please carry on with the private plan"


@pytest.mark.asyncio
async def test_a_queued_send_is_logged_with_its_slot_and_queue_id_only(
    tmp_path, monkeypatch, caplog
):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    slot = state.get_or_create_slot(_SLOT)
    slot.task = MagicMock(done=MagicMock(return_value=False))  # a turn holds the slot
    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers._run_chat", MagicMock())

    with caplog.at_level(logging.INFO, logger="kiro_crew.dashboard.chat_handlers"):
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat", json={"slot": _SLOT, "message": _TEXT})
            receipt = await resp.json()
    slot.task = None

    assert receipt.get("queued") is True
    said = [r.getMessage() for r in caplog.records if r.name == "kiro_crew.dashboard.chat_handlers"]
    lines = [line for line in said if "queued a send" in line]
    assert lines == [f"chat send: queued a send on slot {_SLOT} as {receipt['queue_id']}"]
    assert all(_TEXT not in r.getMessage() for r in caplog.records)
