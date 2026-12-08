"""A fresh conversation asked for while the tab's resume prefetch is loading the
old one must not come back as the old one.

Focusing a chat whose saved session is not live (after a gateway restart or an
idle reap) arms a BACKGROUND resume prefetch (``dashboard/ws.py`` focus signal ->
``eager_spawn`` -> ``get_or_create(speculative=True, speculative_resume=True)``),
which ``session/load``s the saved conversation. ``POST
/api/chat/slots/{slot}/reset-conversation`` pressed in that window ("Start fresh
session" on a context-overflow card) finds no registered session, so its discard
clears the resume pointer and answers ``{"reset": true}``. The prefetch then
registers the session it loaded and maps the old id again, and the next message
runs in the conversation the person just asked to leave.

Driven with the real route and the real ``SessionManager``; only the agent process
is a double whose ``start`` waits on a gate (the load in flight).
Counted: live sessions that resumed the old conversation, and old ids mapped,
after a reset the route reported as done.
"""

from __future__ import annotations

import asyncio
import contextlib
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from session_helpers import (  # noqa: F401 -- the fixture is requested by name
    _mock_provider_factory,
    cfg_fixture,
)

from kiro_crew.dashboard.chat_handlers import api_chat_slot_reset_conversation
from kiro_crew.dashboard.state import DashboardState, _ChatSlot
from kiro_crew.session import SessionManager
from kiro_crew.start_priority import StartPriority
from kiro_crew.testing.wait import async_wait_until, await_until

SID = "old-conversation-sid"
KEY = "dashboard:chat-1-foo"


def _saved_session_factory(tmp_path, monkeypatch, gate, entered: list, backend: str = ""):
    sessions_dir = tmp_path / "kiro-sessions"
    sessions_dir.mkdir()
    monkeypatch.setattr("kiro_crew.session_map._kiro_sessions_dir", lambda: sessions_dir)
    (sessions_dir / f"{SID}.json").write_text("{}")
    (sessions_dir / f"{SID}.jsonl").write_text("x" * 32)
    monkeypatch.setattr("kiro_crew.providers.acp.AcpProvider", object)
    base = _mock_provider_factory()

    def factory(session_key=None, agent=None, channel_id=None, **kwargs):
        m = base(session_key, agent, channel_id, **kwargs)
        m.cwd = "/tmp"
        m.client = MagicMock()
        m.client.resumed = False
        m.client._session_id = SID
        m.client.backend = backend

        def _set_resume(_resume_sid):
            m.client.resumed = True  # the load restores the old transcript

        m.client.set_resume_session_id = _set_resume

        def _set_fork(_source_sid, _message_id):
            m.client.resumed = True  # a fork restores the old transcript too

        m.client.set_fork_request = _set_fork

        async def _start():
            entered.append(m)
            await gate.wait()

        m.start = _start
        return m

    return factory


def _app(state: DashboardState) -> web.Application:
    app = web.Application()
    app["state"] = state

    @web.middleware
    async def _publish_app(request: web.Request, handler):
        request["app"] = ""  # the person's own dashboard tab
        return await handler(request)

    app.middlewares.append(_publish_app)
    app.router.add_post(
        "/api/chat/slots/{slot}/reset-conversation", api_chat_slot_reset_conversation
    )
    return app


def _harness(cfg, tmp_path, monkeypatch, backend: str = ""):
    gate = asyncio.Event()
    entered: list = []
    mgr = SessionManager(
        cfg, provider_factory=_saved_session_factory(tmp_path, monkeypatch, gate, entered, backend)
    )
    slot = _ChatSlot("chat-1-foo")
    mgr._session_map.set(KEY, SID)
    state = MagicMock(spec=DashboardState)
    state._slots = {slot.key: slot}
    state.sessions = mgr
    state.subagents = None
    return mgr, state, gate, entered


async def _reset(state: DashboardState, replay: bool) -> tuple[int, dict]:
    async with TestClient(TestServer(_app(state))) as client:
        resp = await client.post(
            "/api/chat/slots/chat-1-foo/reset-conversation", json={"replay": replay}
        )
        return resp.status, await resp.json()


def _old_conversation(mgr: SessionManager) -> tuple[int, int]:
    """(live sessions that loaded the old conversation, old ids mapped for the key)."""
    live = sum(
        1
        for s in mgr._sessions.values()
        if getattr(getattr(s.provider, "client", None), "resumed", False)
    )
    return live, int(mgr._session_map.get(KEY) == SID)


@pytest.mark.asyncio
@pytest.mark.parametrize("replay", [True, False])
async def test_a_reset_during_the_resume_prefetch_does_not_keep_the_old_conversation(
    cfg, tmp_path, monkeypatch, replay
):
    mgr, state, gate, entered = _harness(cfg, tmp_path, monkeypatch)
    # The focus prefetch: loading the saved conversation, past its spawn door.
    prefetch = asyncio.create_task(
        mgr.get_or_create(
            KEY, speculative=True, speculative_resume=True, start_priority=StartPriority.BACKGROUND
        )
    )
    try:
        await async_wait_until(lambda: len(entered) == 1, describe=lambda: len(entered))

        first = await _reset(state, replay)

        gate.set()
        await await_until(prefetch, what="the prefetch")
        mgr.release(KEY)
        # The press during the load is refused with the route's busy answer: a
        # reset reported here would be undone when the load registers.
        assert (first[0], first[1].get("code")) == (
            409,
            "turn_in_flight",
        ), f"the route answered {first} while the old conversation was loading"
        # Pressed again once the load has landed, the reset takes ...
        status, body = await _reset(state, replay)
        assert status == 200 and body["reset"] is True, (status, body)
        assert _old_conversation(mgr) == (0, 0)
        # ... and the next message's claim starts a fresh conversation.
        _provider, _is_new, resumed = await mgr.get_or_create(KEY)
        mgr.release(KEY)
        # (The double reports one session id for every start, so the map is
        # read before this claim, not after.)
        assert (int(resumed), _old_conversation(mgr)[0]) == (0, 0)
    finally:
        # A failure above may leave the load waiting on its gate.
        gate.set()
        if not prefetch.done():
            prefetch.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await await_until(prefetch, what="the cancelled prefetch")
        await mgr.close_all()


@pytest.mark.asyncio
async def test_a_reset_during_a_native_fork_prefetch_is_refused(cfg, tmp_path, monkeypatch):
    """A rewind's fork restores history too, and its start drops the map's
    pointer before the load, so the refusal cannot rest on the map alone. The
    fork is the claude harness's (``set_fork_request``)."""
    mgr, state, gate, entered = _harness(cfg, tmp_path, monkeypatch, backend="claude")
    mgr._session_map.clear_sid(KEY)
    mgr._session_map.set_native_fork(KEY, SID, "message-1")
    prefetch = asyncio.create_task(
        mgr.get_or_create(
            KEY, speculative=True, speculative_resume=True, start_priority=StartPriority.BACKGROUND
        )
    )
    try:
        await async_wait_until(lambda: len(entered) == 1, describe=lambda: len(entered))
        assert mgr._session_map.get_native_fork(KEY) is None  # dropped before the load

        status, body = await _reset(state, False)

        assert (status, body.get("code")) == (409, "turn_in_flight"), (status, body)
    finally:
        gate.set()
        await await_until(prefetch, what="the fork prefetch")
        mgr.release(KEY)
        await mgr.close_all()


@pytest.mark.asyncio
async def test_a_reset_during_a_fresh_start_takes_at_once(cfg, tmp_path, monkeypatch):
    """Guard: a new chat's eager start has no saved conversation to bring back,
    so a reset pressed while it starts is not refused."""
    mgr, state, gate, entered = _harness(cfg, tmp_path, monkeypatch)
    mgr._session_map.clear_sid(KEY)
    start = asyncio.create_task(
        mgr.get_or_create(KEY, speculative=True, start_priority=StartPriority.BACKGROUND)
    )
    try:
        await async_wait_until(lambda: len(entered) == 1, describe=lambda: len(entered))

        status, body = await _reset(state, False)

        assert status == 200 and body["reset"] is True, (status, body)
    finally:
        gate.set()
        await await_until(start, what="the fresh start")
        mgr.release(KEY)
        await mgr.close_all()


@pytest.mark.asyncio
async def test_with_no_start_in_flight_the_reset_takes_at_once(cfg, tmp_path, monkeypatch):
    """Guard: an idle live session is discarded on the first press, as before."""
    mgr, state, gate, entered = _harness(cfg, tmp_path, monkeypatch)
    gate.set()
    await mgr.get_or_create(KEY)
    mgr.release(KEY)
    assert _old_conversation(mgr) == (1, 1)
    try:
        status, body = await _reset(state, True)
        assert status == 200 and body["reset"] is True
        assert _old_conversation(mgr) == (0, 0)
    finally:
        await mgr.close_all()
