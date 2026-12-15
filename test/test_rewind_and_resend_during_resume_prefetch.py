"""An edited message sent while a start is still loading the saved conversation
must not run in that conversation, and a refused edit changes nothing.

Focusing a chat whose saved session is not live arms a BACKGROUND resume
prefetch (``get_or_create(speculative=True, speculative_resume=True)``), which
loads the saved conversation. ``POST /api/chat/slots/{slot}/rewind`` and
``POST /api/chat/slots/{slot}/edit-resend`` pressed in that window find no
registered session, so their discard would clear the resume pointer and the
routes would cut the transcript; the start would then register the session it
loaded and map the old id again, and the edited turn runs in the conversation
the edit was meant to leave.

Driven with the real routes and the real ``SessionManager``; only the agent
process is a double whose ``start`` waits on a gate (the load in flight), and
``_run_chat`` is a stand-in, so no turn runs. The rerun's kiro-cli readiness
gate is answered "not a kiro-cli turn"; its own tests cover it.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from session_helpers import (  # noqa: F401 -- the fixture is requested by name
    _mock_provider_factory,
    cfg_fixture,
)

from kiro_crew.dashboard.chat_regenerate import api_chat_slot_edit_resend
from kiro_crew.dashboard.chat_rewind import api_chat_slot_rewind
from kiro_crew.session import SessionManager
from kiro_crew.start_priority import StartPriority
from kiro_crew.testing.wait import async_wait_until, await_until

SID = "old-conversation-sid"
NAME = "chat-1-foo"
KEY = f"dashboard:{NAME}"

#: route -> (request body, the route's busy code when its discard refuses)
ROUTES = {
    "rewind": ({"at_message_index": 0, "content": "edited question"}, "rewind_session_busy"),
    "edit-resend": ({"index": 0, "content": "edited question"}, "edit_resend_session_busy"),
}


def _saved_session_factory(tmp_path, monkeypatch, gate: asyncio.Event, entered: list):
    sessions_dir = tmp_path / "kiro-sessions"
    sessions_dir.mkdir()
    monkeypatch.setattr("kiro_crew.session_map._kiro_sessions_dir", lambda: sessions_dir)
    (sessions_dir / f"{SID}.json").write_text("{}")
    (sessions_dir / f"{SID}.jsonl").write_text("x" * 32)
    monkeypatch.setattr("kiro_crew.providers.acp.AcpProvider", object)
    base = _mock_provider_factory()

    def factory(session_key=None, agent=None, channel_id=None, **kwargs):
        m = base(session_key, agent, channel_id, **kwargs)
        m.cwd = str(tmp_path)
        m.client = MagicMock()
        m.client.resumed = False
        m.client._session_id = SID
        m.client.backend = ""

        def _set_resume(_resume_sid):
            m.client.resumed = True  # the load restores the old transcript

        m.client.set_resume_session_id = _set_resume

        async def _start():
            entered.append(m)
            await gate.wait()

        m.start = _start
        return m

    return factory


@pytest.fixture
def harness(cfg, tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    gate = asyncio.Event()
    entered: list = []
    mgr = SessionManager(
        cfg, provider_factory=_saved_session_factory(tmp_path, monkeypatch, gate, entered)
    )
    mgr._session_map.set(KEY, SID)
    state = _make_state(tmp_path)
    state.sessions = mgr
    state.subagents = None
    state.broadcast_ws = MagicMock()
    state.push_slots_update = MagicMock()
    slot = state.get_or_create_slot(NAME)
    slot.append("user", "first question")
    slot.append("assistant", "first answer")
    queue_id = slot.queue_append("a waiting prompt")
    slot.append("queued", "a waiting prompt", json.dumps({"queue_id": queue_id}))
    slot.drain()
    run_chat = AsyncMock()
    monkeypatch.setattr("kiro_crew.dashboard.chat_rewind._run_chat", run_chat)
    monkeypatch.setattr("kiro_crew.dashboard.chat_regenerate._run_chat", run_chat)

    async def _not_a_kiro_cli_turn(*_args, **_kwargs):
        return False

    for module in ("chat_rewind", "chat_regenerate"):
        monkeypatch.setattr(
            f"kiro_crew.dashboard.{module}.rerun_signs_in_via_kiro_cli", _not_a_kiro_cli_turn
        )
    return mgr, state, slot, gate, entered, run_chat


def _app(state) -> web.Application:
    app = web.Application()
    app["state"] = state
    app.router.add_post("/api/chat/slots/{slot}/rewind", api_chat_slot_rewind)
    app.router.add_post("/api/chat/slots/{slot}/edit-resend", api_chat_slot_edit_resend)
    return app


async def _press(state, slot, route: str) -> tuple[int, dict]:
    async with TestClient(TestServer(_app(state))) as client:
        resp = await client.post(f"/api/chat/slots/{NAME}/{route}", json=ROUTES[route][0])
        status, body = resp.status, await resp.json()
    if slot.task is not None:
        await await_until(asyncio.shield(slot.task), what="the route's dispatch")
    return status, body


def _old_conversation(mgr: SessionManager) -> tuple[int, int]:
    """(live sessions that loaded the old conversation, old ids mapped for the key)."""
    live = sum(
        1
        for s in mgr._sessions.values()
        if getattr(getattr(s.provider, "client", None), "resumed", False)
    )
    return live, int(mgr._session_map.get(KEY) == SID)


def _prefetch(mgr: SessionManager) -> asyncio.Task:
    return asyncio.create_task(
        mgr.get_or_create(
            KEY, speculative=True, speculative_resume=True, start_priority=StartPriority.BACKGROUND
        )
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("route", sorted(ROUTES))
async def test_an_edit_during_the_resume_prefetch_is_refused_and_changes_nothing(harness, route):
    mgr, state, slot, gate, entered, run_chat = harness
    messages = list(slot.messages)
    queue = list(slot._queue)
    persisted = state.conversation_log.read_messages(KEY)
    prefetch = _prefetch(mgr)
    try:
        await async_wait_until(lambda: len(entered) == 1, describe=lambda: len(entered))

        status, body = await _press(state, slot, route)

        # The route's existing busy answer, and nothing it guards has moved.
        assert (status, body.get("code")) == (409, ROUTES[route][1]), (status, body)
        assert slot.messages == messages
        assert slot._queue == queue
        assert state.conversation_log.read_messages(KEY) == persisted
        assert not slot.running
        run_chat.assert_not_awaited()
        gate.set()
        await await_until(prefetch, what="the prefetch")
        mgr.release(KEY)
        # The load landed in the conversation the transcript still shows.
        assert _old_conversation(mgr) == (1, 1)

        # Pressed again once the load has landed, the edit takes and the old
        # conversation is gone.
        status, body = await _press(state, slot, route)
        assert status == 200 and body["ok"] is True, (status, body)
        assert _old_conversation(mgr) == (0, 0)
        assert [m["content"] for m in slot.messages] == ["edited question"]
        run_chat.assert_awaited_once()
    finally:
        gate.set()
        await await_until(prefetch, what="the prefetch")
        await mgr.close_all()


@pytest.mark.asyncio
async def test_a_rewind_that_keeps_sub_agents_is_refused_during_the_resume_prefetch(harness):
    """With sub-agents attached the rewind first tries an in-place swap, which
    has no live session to swap during the load, and then discards."""
    mgr, state, slot, gate, entered, run_chat = harness
    state.subagents = MagicMock()
    state.subagents.running_agents_for = MagicMock(return_value=["child-1"])
    messages = list(slot.messages)
    queue = list(slot._queue)
    prefetch = _prefetch(mgr)
    try:
        await async_wait_until(lambda: len(entered) == 1, describe=lambda: len(entered))

        status, body = await _press(state, slot, "rewind")

        assert (status, body.get("code")) == (409, "rewind_session_busy"), (status, body)
        assert slot.messages == messages
        assert slot._queue == queue
        run_chat.assert_not_awaited()
        gate.set()
        await await_until(prefetch, what="the prefetch")
        mgr.release(KEY)
        assert _old_conversation(mgr) == (1, 1)
    finally:
        gate.set()
        await await_until(prefetch, what="the prefetch")
        await mgr.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize("route", sorted(ROUTES))
async def test_an_edit_with_nothing_starting_takes(harness, route):
    """The saved conversation alone is no start in flight: the edit drops it."""
    mgr, state, slot, gate, _entered, run_chat = harness
    gate.set()
    try:
        status, body = await _press(state, slot, route)

        assert status == 200 and body["ok"] is True, (status, body)
        assert _old_conversation(mgr) == (0, 0)
        run_chat.assert_awaited_once()
    finally:
        await mgr.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize("route", sorted(ROUTES))
async def test_an_edit_after_the_prefetch_registered_its_session_takes(harness, route):
    """A registered session is the discard's own to pop; nothing is loading."""
    mgr, state, slot, gate, _entered, run_chat = harness
    gate.set()
    await mgr.get_or_create(
        KEY, speculative=True, speculative_resume=True, start_priority=StartPriority.BACKGROUND
    )
    mgr.release(KEY)
    assert _old_conversation(mgr) == (1, 1)
    try:
        status, body = await _press(state, slot, route)

        assert status == 200 and body["ok"] is True, (status, body)
        assert _old_conversation(mgr) == (0, 0)
        run_chat.assert_awaited_once()
    finally:
        await mgr.close_all()
