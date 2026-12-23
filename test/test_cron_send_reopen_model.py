"""A script cron's send to its own closed chat reopens it as the chat's saved line left it.

A script cron opens a named chat with ``ctx.open_session(name, model=...)``
(``POST /api/chat/slots``) and gives it work with ``ctx.send_to_session``
(``POST /api/chat``). Once that chat is closed, a send to the same name mints a new
tab on the same transcript. The creator fence has already read and authorized the
closed chat's saved line, and the new tab takes its model, its title and its filing
from it, so the turn runs on the model and effort the line records and the save writes both
back unchanged.

Driven through the real create route, the real ``close_slot``, the real send route
and the real save on a real ``ConversationLog``.
"""

from __future__ import annotations

import pytest
from test_cron_reopen_keeps_filing import _make_route


async def _open_and_save(client, state):
    from kiro_crew.dashboard.chat_persistence import save_slot_off_loop

    r = await client.post(
        "/api/chat/slots", json={"name": "triage", "title": "Triage", "model": "small-model"}
    )
    assert r.status == 200, await r.text()
    slot = state._slots["triage"]
    slot.append("user", "work 1")
    await save_slot_off_loop(state, slot)
    return slot


async def _send_and_save(client, state, name: str = "triage"):
    from kiro_crew.dashboard.chat_persistence import save_slot_off_loop

    r = await client.post("/api/chat?ws=1", json={"slot": name, "message": "work 2"})
    assert r.status == 200, await r.text()
    slot = state._slots[name]
    live = (slot.model, slot.title, slot._titled)
    await save_slot_off_loop(state, slot)
    line = state.conversation_log.get_metadata(f"dashboard:{name}")
    return slot, live, (line.get("model"), line.get("title"))


def _route(tmp_path, monkeypatch):
    from kiro_crew.dashboard.chat import api_chat

    state, app = _make_route(tmp_path, monkeypatch)
    app.router.add_post("/api/chat", api_chat)
    return state, app


@pytest.mark.asyncio
@pytest.mark.parametrize("closed_between", [False, True])
async def test_a_chat_a_cron_opens_with_a_model_keeps_it_on_the_next_send(
    tmp_path, monkeypatch, closed_between
):
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard.chat_api.slot_lifecycle import close_slot

    state, app = _route(tmp_path, monkeypatch)
    async with TestClient(TestServer(app)) as client:
        slot = await _open_and_save(client, state)
        if closed_between:
            await close_slot(state, slot, slot.key)
            assert "triage" not in state._slots
        _, live, line = await _send_and_save(client, state)

    assert {"tab": live, "line": line} == {
        "tab": ("small-model", "Triage", True),
        "line": ("small-model", "Triage"),
    }


@pytest.mark.asyncio
async def test_the_reopen_restores_what_the_person_changed_after_the_cron_opened_it(
    tmp_path, monkeypatch
):
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard.chat_api.slot_lifecycle import close_slot
    from kiro_crew.dashboard.chat_persistence import save_slot_off_loop

    state, app = _route(tmp_path, monkeypatch)
    async with TestClient(TestServer(app)) as client:
        slot = await _open_and_save(client, state)
        slot.model = "other-model"
        slot.reasoning_effort = "high"
        slot.title, slot._titled, slot._title_origin = "Renamed", True, "user"
        slot.folder_id, slot.tags, slot.pinned = "reports", ["tag-weekly"], True
        await save_slot_off_loop(state, slot)
        await close_slot(state, slot, slot.key)
        assert "triage" not in state._slots
        slot, live, line = await _send_and_save(client, state)

    assert live == ("other-model", "Renamed", True)
    assert slot.reasoning_effort == "high"
    effort = state.conversation_log.get_metadata("dashboard:triage").get("reasoning_effort")
    assert effort == "high"
    assert line == ("other-model", "Renamed")
    assert (slot.folder_id, list(slot.tags), slot.pinned) == ("reports", ["tag-weekly"], True)


@pytest.mark.asyncio
async def test_a_send_to_a_chat_that_never_existed_starts_on_the_default_untitled(
    tmp_path, monkeypatch
):
    from aiohttp.test_utils import TestClient, TestServer

    state, app = _route(tmp_path, monkeypatch)
    async with TestClient(TestServer(app)) as client:
        _, live, line = await _send_and_save(client, state, "fresh")

    assert live == ("", "fresh", False)
    assert line == ("", None)


@pytest.mark.asyncio
async def test_a_closed_chat_another_cron_opened_is_refused_and_not_reopened(tmp_path, monkeypatch):
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard import chat_handlers
    from kiro_crew.dashboard.chat_api.slot_lifecycle import close_slot

    state, app = _route(tmp_path, monkeypatch)
    async with TestClient(TestServer(app)) as client:
        slot = await _open_and_save(client, state)
        await close_slot(state, slot, slot.key)

        async def _other_cron(_request):
            return "cron:someone-else"

        monkeypatch.setattr(chat_handlers, "cron_slot_creator", _other_cron)
        r = await client.post("/api/chat?ws=1", json={"slot": "triage", "message": "work 2"})
        assert r.status == 403, await r.text()

    assert "triage" not in state._slots
    line = state.conversation_log.get_metadata("dashboard:triage")
    assert (line.get("model"), line.get("title")) == ("small-model", "Triage")


@pytest.mark.asyncio
async def test_a_chat_the_cron_opened_muted_comes_back_muted_on_the_send(tmp_path, monkeypatch):
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard.chat_api.slot_lifecycle import close_slot
    from kiro_crew.dashboard.chat_persistence import save_slot_off_loop
    from kiro_crew.dashboard.notification_coordinator import session_is_muted

    state, app = _route(tmp_path, monkeypatch)
    async with TestClient(TestServer(app)) as client:
        r = await client.post("/api/chat/slots", json={"name": "triage", "muted": True})
        assert r.status == 200, await r.text()
        slot = state._slots["triage"]
        slot.append("user", "work 1")
        await save_slot_off_loop(state, slot)
        await close_slot(state, slot, slot.key)
        assert "triage" not in state._slots
        assert state.conversation_log.get_metadata("dashboard:triage").get("muted") is True
        slot, _, _ = await _send_and_save(client, state)

        assert {
            "tab": slot.muted,
            "server mute rule": session_is_muted(state, "dashboard:triage"),
            "line": state.conversation_log.get_metadata("dashboard:triage").get("muted"),
        } == {"tab": True, "server mute rule": True, "line": True}
