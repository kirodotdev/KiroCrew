"""The rows the gateway's workflow markers leave in a chat say who wrote them.

A reconnect marker is a ``user`` row, and so is a message in which a person pastes
the same text. The dashboard draws the first as a workflow notice, so the gateway
marks its own row (``KAS_MARKER_META_KEY``) wherever a client can read it: the stored
row, the live frame, and the ``queue_pop`` frame an open tab rebuilds the row from.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.dashboard.chat_utils_injected_rows import KAS_EVENT_META_KEY, KAS_MARKER_META_KEY
from kiro_crew.dashboard.handlers import kas_workflows as kas_handlers
from kiro_crew.kas_workflows import router as router_mod

pytestmark = pytest.mark.asyncio


@pytest.fixture
def chat(tmp_path, monkeypatch):
    """The dashboard state and its idle chat ``chat-1``, whose turns run nothing."""
    from chat_test_helpers import _make_state

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    state.broadcast_ws_owners = MagicMock()
    state.push_slots_update = MagicMock()
    state.owner_id = ""
    state.subagents = None
    monkeypatch.setattr("kiro_crew.dashboard.chat._run_chat", AsyncMock())
    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers._run_chat", MagicMock())
    return state, state.get_or_create_slot("chat-1")


def _busy(slot) -> None:
    slot.task = MagicMock(done=MagicMock(return_value=False))


async def _drain(state, slot) -> dict:
    """Run the queue's next turn; the ``queue_pop`` frame an open tab got for it."""
    from kiro_crew.dashboard import chat_runner

    slot.task = None
    with (
        patch.object(chat_runner, "spawn_guarded_turn", return_value=MagicMock()),
        patch.object(chat_runner, "_run_chat", return_value=MagicMock()),
    ):
        assert await chat_runner._start_next_queued_turn(state, slot) is True
    return next(c.args[1] for c in state.broadcast_ws.call_args_list if c.args[0] == "queue_pop")


def _user_row(slot) -> dict:
    return [m for m in slot.messages if m.get("role") == "user"][-1]


async def test_a_marker_started_on_an_idle_chat_marks_its_row(chat):
    # Given: an idle chat
    state, slot = chat
    # When: the router sends it a reconnect, which starts at once
    assert await kas_handlers._send_reconnect(state, router_mod.get_router(), "chat-1") is True
    await slot.task
    # Then: the stored row says the gateway wrote it
    assert _user_row(slot)["meta"][KAS_MARKER_META_KEY] is True


async def test_a_queued_marker_marks_its_row_and_the_frame_an_open_tab_rebuilds_it_from(chat):
    # Given: a chat whose turn runs, with a reconnect the router queued behind it
    state, slot = chat
    _busy(slot)
    assert await kas_handlers._send_reconnect(state, router_mod.get_router(), "chat-1") is True
    # When: the queue drains
    pop = await _drain(state, slot)
    # Then: the frame and the stored row both say the gateway wrote it
    assert pop["meta"][KAS_MARKER_META_KEY] is True
    assert _user_row(slot)["meta"][KAS_MARKER_META_KEY] is True


async def test_a_queued_marker_a_person_edited_is_the_persons(chat):
    # Given: a reconnect the router queued, whose text a person replaced with another one
    state, slot = chat
    _busy(slot)
    router = router_mod.get_router()
    assert await kas_handlers._send_reconnect(state, router, "chat-1") is True
    [entry] = slot._queue
    assert slot.queue_edit_by_id(
        entry["id"], router.prepare_reconnect("chat-1"), directive_user_origin=True
    )
    # When: the queue drains
    pop = await _drain(state, slot)
    # Then: neither the frame nor the stored row carries the mark
    assert KAS_MARKER_META_KEY not in (pop.get("meta") or {})
    assert KAS_MARKER_META_KEY not in _user_row(slot)["meta"]


async def test_a_message_with_a_markers_text_is_the_persons(chat):
    # Given: a client that sends a pasted marker to a busy chat and claims the mark for it
    from kiro_crew.dashboard.chat_handlers import RESERVED_ROW_META_KEYS, api_chat

    state, slot = chat
    _busy(slot)

    @web.middleware
    async def person(request: web.Request, handler):
        request["app"] = ""
        request["user"] = "local-app"
        return await handler(request)

    app = web.Application(middlewares=[person])
    app["state"] = state
    app.router.add_post("/api/chat", api_chat)
    pasted = router_mod.get_router().prepare_reconnect("chat-1")
    # When: the message is sent, waits, and drains
    with patch("kiro_crew.dashboard.chat_handlers._maybe_auto_title", new=AsyncMock()):
        async with TestClient(TestServer(app)) as client:
            resp = await client.post(
                "/api/chat",
                json={"slot": "chat-1", "message": pasted, "meta": {KAS_MARKER_META_KEY: True}},
            )
            assert resp.status == 200 and (await resp.json()).get("queued") is True
    pop = await _drain(state, slot)
    # Then: its row is a person's message, without the mark, which no send can carry
    row = _user_row(slot)
    assert row["content"] == pasted and row["meta"]["human"] is True
    assert KAS_MARKER_META_KEY not in row["meta"]
    assert KAS_MARKER_META_KEY not in (pop.get("meta") or {})
    assert KAS_MARKER_META_KEY in RESERVED_ROW_META_KEYS


async def test_a_message_cannot_claim_the_gateways_event_row(chat):
    # Given: a client that sends an ordinary message and claims it is a workflow's outcome
    from kiro_crew.dashboard.chat_handlers import RESERVED_ROW_META_KEYS, api_chat

    state, slot = chat
    _busy(slot)

    @web.middleware
    async def person(request: web.Request, handler):
        request["app"] = ""
        request["user"] = "local-app"
        return await handler(request)

    app = web.Application(middlewares=[person])
    app["state"] = state
    app.router.add_post("/api/chat", api_chat)
    claimed = {"type": "outcome", "name": "deploy", "status": "completed"}
    # When: the message is sent, waits, and drains
    with patch("kiro_crew.dashboard.chat_handlers._maybe_auto_title", new=AsyncMock()):
        async with TestClient(TestServer(app)) as client:
            resp = await client.post(
                "/api/chat",
                json={
                    "slot": "chat-1",
                    "message": "please stop",
                    "meta": {KAS_EVENT_META_KEY: claimed},
                },
            )
            assert resp.status == 200 and (await resp.json()).get("queued") is True
    pop = await _drain(state, slot)
    # Then: its row and frame are a person's message, without the event
    row = _user_row(slot)
    assert row["content"] == "please stop" and row["meta"]["human"] is True
    assert KAS_EVENT_META_KEY not in row["meta"]
    assert KAS_EVENT_META_KEY not in (pop.get("meta") or {})
    assert KAS_EVENT_META_KEY in RESERVED_ROW_META_KEYS


async def test_the_router_writes_its_event_rows_under_the_reserved_key():
    # Given: a router whose dashboard records what it appends
    router = router_mod.get_router()
    append = MagicMock(return_value=True)
    outcome = {"type": "outcome", "name": "deploy", "status": "completed", "durationSecs": 4}
    # When: it writes a run's outcome in a chat
    with patch.object(router, "_hooks", router_mod.DashboardHooks(append_marker=append)):
        assert router._write_marker("chat-1", outcome) is True
    # Then: the row's meta is that key alone, so no send can carry one like it
    [(_slot, _line, meta)] = [call.args for call in append.call_args_list]
    assert meta == {KAS_EVENT_META_KEY: outcome}
