"""A queued knowledge send keeps only its envelope mark through the drain.

The entry holds ``meta.knowledgeEnvelope`` and never ``meta.knowledge`` (``knowledge_meta``),
the drain writes the entry meta on the row, and the ``queue_pop`` frame carries neither, so
the dashboard reads the mark from the queued card it removes.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

_MARK = {"len": 120, "hash": "1x2y3z"}
_RECORD = {"items": 1, "tokens": 9, "titles": ["Doc"], "content": [], "envelope": _MARK}


@pytest.mark.asyncio
async def test_drained_row_keeps_the_mark_and_the_pop_frame_does_not(tmp_path, monkeypatch):
    from kiro_crew.dashboard import chat_runner

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    slot = state.get_or_create_slot("busy-chat")
    slot.task = MagicMock(done=MagicMock(return_value=False))
    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers._run_chat", MagicMock())
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post(
            "/api/chat",
            json={
                "slot": "busy-chat",
                "message": "kb\n\nwhy?",
                "meta": {"knowledge": _RECORD, "sendId": "s-1"},
            },
        )
        assert (await resp.json()).get("queued") is True
    slot.task = None
    with (
        patch.object(chat_runner, "spawn_guarded_turn", return_value=MagicMock()),
        patch.object(chat_runner, "_run_chat", return_value=MagicMock()),
    ):
        assert await chat_runner._start_next_queued_turn(state, slot) is True
    row = next(m for m in slot.messages if m.get("role") == "user")
    meta = row.get("meta") or {}
    assert "knowledge" not in meta
    assert meta.get("knowledgeEnvelope") == _MARK
    pops = [c.args[1] for c in state.broadcast_ws.call_args_list if c.args[0] == "queue_pop"]
    assert "knowledgeEnvelope" not in (pops[-1].get("meta") or {})
    from kiro_crew.dashboard.chat_utils_display import _prepare_messages

    served = _prepare_messages([row], False, live_child="")[0]
    assert (served.get("meta") or {}).get("knowledgeEnvelope") == _MARK
    assert "knowledge" not in (served.get("meta") or {})
