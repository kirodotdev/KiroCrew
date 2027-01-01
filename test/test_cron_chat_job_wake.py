"""A script cron's own chat keeps its Trust on a background job's wake.

A cron opens the chat, sets Trust and sends the task. Under the Shared Crew preview a
job's wake takes no Trust in a chat someone else wrote in, and the creating cron is not
someone else. Anything else that writes there still is.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_test_helpers import _make_ready_kiro_prerequisite

from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, STOP_REASON_END_TURN, AcpEvent
from kiro_crew.testing.wait import await_until

_CRON = "cron:nightly"


def _state(tmp_path, monkeypatch) -> tuple[Any, Any]:
    from aiohttp import web

    from kiro_crew.dashboard import chat_handlers
    from kiro_crew.dashboard.chat import api_chat, api_chat_slot_create
    from kiro_crew.dashboard.state import DashboardState
    from kiro_crew.history import ConversationLog

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    sessions = MagicMock(count=0)
    sessions.remove = AsyncMock()
    sessions.recycle_background = AsyncMock()
    sessions.get_pid = MagicMock(return_value=None)
    state = DashboardState(
        sessions=sessions,
        crons=MagicMock(list_jobs=MagicMock(return_value=[]), status=MagicMock(return_value={})),
        lessons=MagicMock(load_all=MagicMock(return_value=[])),
        start_time=0.0,
        conversation_log=ConversationLog(base_dir=tmp_path),
    )
    state.kiro_prerequisite_service = _make_ready_kiro_prerequisite()

    async def _cron_creator(_request):
        return _CRON

    monkeypatch.setattr(chat_handlers, "cron_slot_creator", _cron_creator)
    app = web.Application()
    app["state"] = state
    app.router.add_post("/api/chat/slots", api_chat_slot_create)
    app.router.add_post("/api/chat", api_chat)
    return state, app


@pytest.fixture
def script_token(monkeypatch, tmp_path):
    from kiro_crew.cron_script_child_env import (
        _publish_script_session_token,
        retract_script_session_token,
    )

    # The route fixture already supplies the attested session key. Exercise the
    # separate, in-process run proof without writing a signed mapping here.
    monkeypatch.setattr("kiro_crew.session_token_sig.publish_session_token", lambda *_: None)
    monkeypatch.setattr("kiro_crew.session_token_sig.config_dir", lambda: tmp_path)
    token = _publish_script_session_token({}, "nightly")
    try:
        yield token
    finally:
        retract_script_session_token(token)


@pytest.mark.asyncio
@pytest.mark.parametrize("script_send", [True, False], ids=["script", "same-key-agent"])
@pytest.mark.parametrize("opened_by", ["open_session", "send"])
@pytest.mark.parametrize("busy", [False, True], ids=["idle", "queued"])
async def test_a_crons_send_hands_its_key_to_the_turn(
    tmp_path, monkeypatch, opened_by, busy, script_send, script_token
):
    """Through the routes: the chat records its minting cron, and the send carries its key."""
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard import chat_handlers
    from kiro_crew.dashboard.slot_queue_repository import batch_live_sender

    handed: list[str] = []
    ran = asyncio.Event()

    async def turn(*_args: Any, **kwargs: Any) -> None:
        handed.append(kwargs.get("_live_sender_key", ""))
        ran.set()

    monkeypatch.setattr(chat_handlers, "_run_chat", turn)
    state, app = _state(tmp_path, monkeypatch)
    script_headers = {"X-Session-Token": script_token}
    expected = _CRON if script_send else ""
    async with TestClient(TestServer(app)) as client:
        if opened_by == "open_session":
            opened = await client.post(
                "/api/chat/slots", json={"name": "nightly-task"}, headers=script_headers
            )
            assert opened.status == 200, await opened.text()
        elif busy:
            first = await client.post(
                "/api/chat?ws=1",
                json={"slot": "nightly-task", "message": "a"},
                headers=script_headers,
            )
            assert first.status == 200, await first.text()
            await await_until(ran, what="the first turn starting")
        if busy:
            state._slots["nightly-task"].task = MagicMock(**{"done.return_value": False})
        sent = await client.post(
            "/api/chat?ws=1",
            json={"slot": "nightly-task", "message": "go"},
            headers=script_headers if script_send else {},
        )
        assert sent.status == 200, await sent.text()
        slot = state._slots["nightly-task"]
        assert slot._cron_opener == (_CRON if opened_by == "open_session" or busy else expected)
        if busy:
            assert batch_live_sender([slot._queue[-1]]) == expected
            slot.task = None
            slot._queue.clear()
        else:
            await await_until(ran, what="the cron's turn starting")
            assert handed == [expected]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "opener,attested,has_script_token,marked",
    [
        (_CRON, _CRON, True, False),
        (_CRON, _CRON, False, True),
        (_CRON, "cron:other", True, True),
        (_CRON, "", True, True),
        # ``created_by`` alone, read back from disk after a restart or reopen, is no mint.
        ("", _CRON, True, True),
    ],
    ids=["own-cron", "same-key-agent", "other-cron", "no-sender", "not-minted-here"],
)
async def test_only_the_minting_crons_turn_leaves_the_wake_mark_clean(
    monkeypatch, opener, attested, has_script_token, marked, script_token
):
    from turn_harness import TurnScript, run_turn

    import kiro_crew.shared_crew.preview as shared
    from kiro_crew.cron_script_child_env import live_script_key
    from kiro_crew.dashboard import background_tasks as dash_bt

    monkeypatch.setattr(shared, "preview_enabled", lambda: True)
    seen: dict[str, Any] = {}

    def setup(ctx: Any) -> None:
        ctx.slot._cron_opener = opener
        ctx.slot._created_by = _CRON
        seen["slot"] = ctx.slot

    sender = live_script_key(script_token if has_script_token else "agent-token", attested)
    await run_turn(
        TurnScript(
            message="go",
            user_row=False,
            run_kwargs={"_turn_actor": "cron", "_live_sender_key": sender},
            events=[
                AcpEvent(kind=EVENT_TEXT_CHUNK, text="ok"),
                AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
            ],
            setup=setup,
        )
    )
    slot = seen["slot"]
    assert dash_bt.wake_withholds_grants(slot) is marked
    # Only the job-wake mark is spared: the turn is still not the owner's.
    assert slot._others_wrote is True and slot._turn_mode_opener is False
