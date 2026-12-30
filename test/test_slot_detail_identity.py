"""``GET /api/chat/slots/{slot}?identity=``: only the conversation the reader means.

A session's key can show another conversation later: closed and made again, or taken by a
scheduled job. A reader that names the conversation it means gets 404 for any other one.
"""

from __future__ import annotations

from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state

from kiro_crew.dashboard import chat_handlers
from kiro_crew.dashboard.chat import api_chat_slot_detail
from kiro_crew.dashboard.desktop_agent_sessions import slot_identity


async def _read(client: TestClient, identity: str | None) -> tuple[int, dict[str, Any]]:
    params = {"limit": "50", **({"identity": identity} if identity is not None else {})}
    response = await client.get("/api/chat/slots/tab", params=params)
    return response.status, await response.json()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["taken by a job", "closed", "made again"])
@pytest.mark.parametrize("when", ["before", "during"])
async def test_a_key_that_holds_another_conversation_is_not_found(
    tmp_path, monkeypatch, when, change
) -> None:
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("tab")
    slot.append("user", "the login page", "msg msg-u")
    meant = slot_identity(slot)

    def _taken() -> None:
        if change == "taken by a job":
            slot.linked_session_key = "cron:nightly"
            return
        del state._slots["tab"]
        if change == "made again":
            state.get_or_create_slot("tab").append("user", "groceries", "msg msg-u")

    focused: list[str] = []
    monkeypatch.setattr(chat_handlers, "_note_owner_focus", lambda _r, _s, key: focused.append(key))
    app = web.Application()
    app["state"] = state
    app.router.add_get("/api/chat/slots/{slot}", api_chat_slot_detail)
    async with TestClient(TestServer(app)) as client:
        status, body = await _read(client, meant)
        assert status == 200 and body["messages"][0]["content"] == "the login page"
        assert focused == ["tab"]
        if when == "before":
            _taken()
        else:
            lock = slot._detail_render_lock

            class _TakesIt:
                async def __aenter__(self) -> None:
                    await lock.acquire()
                    _taken()

                async def __aexit__(self, *_exc: object) -> None:
                    lock.release()

            monkeypatch.setattr(slot, "_detail_render_lock", _TakesIt())
        assert await _read(client, meant) == (404, {"error": "not found", "code": "slot_not_found"})
        assert focused == ["tab"], "the owner did not open the conversation that is there now"
        # A reader that names none is answered whatever the key holds.
        assert (await _read(client, None))[0] == (404 if change == "closed" else 200)
