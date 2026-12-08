"""A worker report waiting for a busy Bot is not run on the conversation Fresh start drops.

A Bot's worker that ends a turn while the Bot's own turn runs leaves ONE pending
report (``mate_thread_wakes._record_report``), whose flush waits on the Bot's turn task
and starts a hidden ``[Worker report]`` turn the moment that task ends. A person's Stop
(``POST /api/chat/slots/{slot}/stop``) holds the thread first (``hold_after_stop``), so
the report waits for the next turn that starts in the thread (crew-mode.md, "A person's
Stop holds the thread the same way").

``POST /api/members/{slug}/fresh-start`` stops the Bot's running turn with
``stop_slot_turn`` ("the Stop button's own path") and then clears the conversation. These
tests count the ``[Worker report]`` turns started, and record which conversation each ran
on (``old`` before the discard, ``fresh`` after).
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state

import kiro_crew.dashboard.chat_handlers as ch
from kiro_crew.dashboard import mate_thread_wakes as wakes
from kiro_crew.dashboard import mate_welcome
from kiro_crew.dashboard.handlers import members as m
from kiro_crew.members import DM_SLOT_MODE, member_slot_key, write_dm_binding

SLUG = "atlas"
MEMBER = "atlas"
FINDING = "PR #812 is green and ready to merge"


class _Bot:
    """The Bot's thread, its worker, the conversation it runs on and the turns started."""

    def __init__(self, state) -> None:
        self.state = state
        self.conversation = "old"
        self.reports: list[str] = []
        key = member_slot_key(SLUG)
        write_dm_binding(SLUG, member=MEMBER, slot_key=key)
        self.slot = state.get_or_create_slot(key, agent=MEMBER, mode=DM_SLOT_MODE)
        self.slot.task = asyncio.get_running_loop().create_future()
        worker = state.get_or_create_slot("chat-worker-1")
        worker._created_by = self.slot.key
        worker._lineage_minted = True
        self.worker = worker

    def dispatch(self, state, slot, prompt, **_kw):
        # The hidden turn a flush starts: it runs on whatever conversation is live now.
        if prompt.startswith(wakes.WORKER_REPORT_PREFIX):
            self.reports.append(self.conversation)
        slot.task = asyncio.get_running_loop().create_future()
        return True

    async def stop(self, state, slot, **_kw):
        """``stop_slot_turn``: the running turn ends; its end runs the thread's flush."""
        turn = slot.task
        if turn is not None and not turn.done():
            turn.set_result(None)
        flush = wakes._tasks(state).get(slot.key)
        if flush is not None:
            await flush
        return {"ok": True}

    async def discard(self, *_a, **_kw):
        self.conversation = "fresh"
        return True


def _app(state) -> web.Application:
    @web.middleware
    async def _auth(request: web.Request, handler):
        request["app"] = ""
        request["user"] = "local-app"
        return await handler(request)

    app = web.Application(middlewares=[_auth])
    app["state"] = state
    app.router.add_post("/api/members/{slug}/fresh-start", m.api_member_fresh_start)
    return app


async def _press(state):
    async with TestClient(TestServer(_app(state))) as client:
        resp = await client.post(f"/api/members/{SLUG}/fresh-start")
        return resp.status, await resp.json()


@pytest.fixture
def bot(tmp_path, monkeypatch):
    state = _make_state(tmp_path)
    monkeypatch.setattr(mate_welcome, "hidden_turn_language", lambda *_a: "")
    monkeypatch.setattr(wakes, "page_line", lambda _slug: "", raising=False)
    return state


@pytest.mark.asyncio
async def test_a_pending_worker_report_is_not_run_on_the_conversation_fresh_start_drops(
    bot, monkeypatch
):
    the_bot = _Bot(bot)
    monkeypatch.setattr(mate_welcome, "dispatch_hidden_turn", the_bot.dispatch)
    bot.sessions.discard_conversation = AsyncMock(side_effect=the_bot.discard)
    # The worker ends a turn while the Bot is busy: one pending report.
    wakes.note_turn_end(bot, the_bot.worker, FINDING)
    assert wakes._pending(bot).get(the_bot.slot.key)

    with patch.object(ch, "stop_slot_turn", the_bot.stop):
        status, body = await _press(bot)

    assert (status, body.get("outcome")) == (200, "cleared")
    assert "old" not in the_bot.reports, (
        f"Fresh start's stop let the worker's pending report start {len(the_bot.reports)} "
        f"[Worker report] turn(s) on the conversation it then cleared ({the_bot.reports}); "
        "the Bot's fresh conversation never hears the report"
    )
    # The report waits, as after a person's Stop, for the next turn in the thread.
    assert wakes._pending(bot).get(the_bot.slot.key), "the report must still be owed"


@pytest.mark.asyncio
async def test_the_held_report_reaches_the_fresh_conversation_at_the_next_turn(bot, monkeypatch):
    the_bot = _Bot(bot)
    monkeypatch.setattr(mate_welcome, "dispatch_hidden_turn", the_bot.dispatch)
    bot.sessions.discard_conversation = AsyncMock(side_effect=the_bot.discard)
    wakes.note_turn_end(bot, the_bot.worker, FINDING)

    with patch.object(ch, "stop_slot_turn", the_bot.stop):
        status, body = await _press(bot)
    assert (status, body.get("outcome")) == (200, "cleared")

    # The person's next message starts a turn (the dispatch gates release the hold);
    # its end delivers what was held.
    turn = asyncio.get_running_loop().create_future()
    the_bot.slot.task = turn
    wakes.release_stop_hold(bot, the_bot.slot.key)
    turn.set_result(None)
    flush = wakes._tasks(bot).get(the_bot.slot.key)
    if flush is not None:
        await flush

    assert the_bot.reports == ["fresh"], (
        f"the worker's report ran on {the_bot.reports}: exactly one [Worker report] turn, "
        "on the fresh conversation, is owed"
    )
