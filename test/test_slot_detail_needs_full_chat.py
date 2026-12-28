"""The slot-detail read carries the slot list's ``needs_full_chat``.

ChatEmbed learns a slot's state only from this read, so without the flag it
cannot tell the person that the session waits on something only the full chat
shows or answers. The value comes from the same source the slot list reads.
"""

from __future__ import annotations

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state


async def _detail(state, slot_key: str) -> dict:
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.get(f"/api/chat/slots/{slot_key}")
        assert resp.status == 200
        return await resp.json()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answer", "expected"),
    [(True, True), (False, False), (1, False), ("yes", False), (None, False)],
    ids=["true", "false", "truthy-int", "truthy-str", "none"],
)
async def test_detail_reports_needs_full_chat(tmp_path, monkeypatch, answer, expected):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    asked: list[str] = []

    def waits(key: str):
        asked.append(key)
        return answer

    slot._full_chat_waits = waits

    body = await _detail(state, "s1")

    assert body["needs_full_chat"] is expected
    assert asked == ["s1"]


@pytest.mark.asyncio
async def test_detail_says_when_the_only_wait_is_an_open_mcp_question(tmp_path, monkeypatch):
    """ChatEmbed keeps the question's own copy only when the read says so."""
    import asyncio

    from kiro_crew.dashboard import full_chat_waits

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    fut: asyncio.Future[str] = asyncio.get_running_loop().create_future()
    assert "full_chat_question_only" not in await _detail(state, "s1")

    full_chat_waits.open_question(slot, fut)
    try:
        body = await _detail(state, "s1")
        assert body["needs_full_chat"] is True
        assert body["full_chat_question_only"] is True

        monkeypatch.setattr(full_chat_waits, "_holds_store_wait", lambda state, key: True)
        assert "full_chat_question_only" not in await _detail(state, "s1")
    finally:
        full_chat_waits.close_question(slot, fut)


@pytest.mark.asyncio
async def test_detail_reports_no_full_chat_wait_without_a_reader(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    slot._full_chat_waits = None

    body = await _detail(state, "s1")

    assert body["needs_full_chat"] is False
