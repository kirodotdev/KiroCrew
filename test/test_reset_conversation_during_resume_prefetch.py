"""A fresh conversation asked for while a start is still loading the saved one
must not come back as the saved one.

Focusing a chat whose saved session is not live (after a gateway restart or an
idle reap) arms a BACKGROUND resume prefetch (``eager_spawn`` ->
``get_or_create(speculative=True, speculative_resume=True)``), which
``session/load``s the saved conversation. ``POST
/api/chat/slots/{slot}/reset-conversation`` pressed in that window ("Start fresh
session" on a context-overflow card) finds no registered session, so a discard
would clear the resume pointer and answer ``{"reset": true}``, and the start
would then register the session it loaded and map the old id again: the next
message runs in the conversation the person asked to leave.

Driven with the real route and the real ``SessionManager``; only the agent
process is a double whose ``start`` waits on a gate (the load in flight). Each
condition of ``SessionManager.restoring_start_in_flight`` has a case that goes
red when that condition is dropped: the announcement (the fork prefetch, whose
map pointer is gone), the ``sid`` (a claim that is not a prefetch), the resume
flag (a new chat's eager start, which takes), the reservation (a cold key with
nothing starting, which takes) and the registered session (a live session a
claim holds, which takes).
"""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_runner_coverage_helpers import _state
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
        m.cwd = str(tmp_path)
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
    state = _state(tmp_path / "transcripts")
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


async def _settle(task: asyncio.Task, gate: asyncio.Event, what: str) -> None:
    """Let a held start finish, so a failed assertion does not leave it waiting."""
    gate.set()
    await await_until(task, what=what)


@pytest.mark.asyncio
@pytest.mark.parametrize("replay", [True, False])
async def test_a_reset_during_the_resume_prefetch_is_refused_and_a_later_press_takes(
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
        # The press during the load gets the route's busy answer: a reset
        # reported here would be undone when the load registers.
        assert (first[0], first[1].get("code")) == (
            409,
            "turn_in_flight",
        ), f"the route answered {first} while the old conversation was loading"
        # Pressed again once the load has landed, the reset takes ...
        status, body = await _reset(state, replay)
        assert status == 200 and body["reset"] is True, (status, body)
        if not replay:
            rows = await asyncio.to_thread(state.conversation_log.read_messages, KEY)
            # The row a landed reset leaves (``clear_command``), spelled out.
            assert rows[-1]["role"] == "notice"
            assert rows[-1]["meta"]["kind"] == "conversation_reset"
            assert rows[-1]["meta"]["session"] == KEY
        assert _old_conversation(mgr) == (0, 0)
        # ... and the next message's claim starts a fresh conversation. (The
        # double reports one session id for every start, so the map is read
        # before this claim, not after.)
        _provider, _is_new, resumed = await mgr.get_or_create(KEY)
        mgr.release(KEY)
        assert (int(resumed), _old_conversation(mgr)[0]) == (0, 0)
    finally:
        await _settle(prefetch, gate, "the prefetch")
        await mgr.close_all()


@pytest.mark.asyncio
async def test_a_reset_during_a_native_fork_prefetch_is_refused(cfg, tmp_path, monkeypatch):
    """A rewind's fork restores history too, and its start drops the map's
    pointer before the load, so only the prefetch's announcement says what it
    brings back. The fork is the claude harness's (``set_fork_request``)."""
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
        assert mgr._session_map.get(KEY) is None  # and no sid to load

        status, body = await _reset(state, False)

        assert (status, body.get("code")) == (409, "turn_in_flight"), (status, body)
    finally:
        await _settle(prefetch, gate, "the fork prefetch")
        mgr.release(KEY)
        await mgr.close_all()


@pytest.mark.asyncio
async def test_a_reset_during_a_claim_loading_the_saved_conversation_is_refused(
    cfg, tmp_path, monkeypatch
):
    """A claim that is not a prefetch (a channel message for the linked session)
    announces nothing, and no slot runs it; the map's ``sid`` is what says the
    start loads the saved conversation."""
    mgr, state, gate, entered = _harness(cfg, tmp_path, monkeypatch)
    claim = asyncio.create_task(mgr.get_or_create(KEY))
    try:
        await async_wait_until(lambda: len(entered) == 1, describe=lambda: len(entered))

        status, body = await _reset(state, True)

        assert (status, body.get("code")) == (409, "turn_in_flight"), (status, body)
        gate.set()
        _provider, _is_new, resumed = await await_until(claim, what="the claim")
        mgr.release(KEY)
        assert resumed and _old_conversation(mgr) == (1, 1)
    finally:
        await _settle(claim, gate, "the claim")
        await mgr.close_all()


@pytest.mark.asyncio
async def test_a_reset_during_a_new_chat_s_eager_start_takes(cfg, tmp_path, monkeypatch):
    """A new chat's eager start is announced too, but not as a resume, and it has
    no saved conversation to bring back, so a reset pressed while it starts takes."""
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
        await _settle(start, gate, "the eager start")
        mgr.release(KEY)
        await mgr.close_all()


@pytest.mark.asyncio
async def test_a_reset_of_a_cold_key_with_nothing_starting_takes(cfg, tmp_path, monkeypatch):
    """The saved conversation alone is no start in flight: the first press drops
    it, and the next claim starts fresh."""
    mgr, state, gate, _entered = _harness(cfg, tmp_path, monkeypatch)
    gate.set()
    try:
        status, body = await _reset(state, True)

        assert status == 200 and body["reset"] is True, (status, body)
        assert _old_conversation(mgr) == (0, 0)
        _provider, _is_new, resumed = await mgr.get_or_create(KEY)
        mgr.release(KEY)
        assert not resumed
    finally:
        await mgr.close_all()


@pytest.mark.asyncio
async def test_a_reset_of_a_live_session_takes_while_a_claim_holds_the_key(
    cfg, tmp_path, monkeypatch
):
    """A registered session is the discard's own to pop, with ``skip_if_busy``
    deciding whether it is busy; a claim's reservation beside it is no reason to
    refuse."""
    mgr, state, gate, _entered = _harness(cfg, tmp_path, monkeypatch)
    gate.set()
    await mgr.get_or_create(KEY)
    mgr.release(KEY)
    assert _old_conversation(mgr) == (1, 1)
    # Stands in for a claim of the live session that has reserved the key.
    reservations = mgr._allocation_boundary()._allocation_reservations
    token = object()
    reservations.setdefault(KEY, set()).add(token)
    try:
        status, body = await _reset(state, True)

        assert status == 200 and body["reset"] is True, (status, body)
        assert _old_conversation(mgr) == (0, 0)
    finally:
        reservations.get(KEY, set()).discard(token)
        await mgr.close_all()
