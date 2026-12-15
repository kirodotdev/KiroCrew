"""A proactive send's ``[OPTIONS:]`` choices reach the bell note it publishes.

``api_send_message`` strips an ``[OPTIONS: a | b]`` trailer from the text before
any leg runs. The Slack leg turns the choices into buttons and both channel legs
re-attach them as a numbered list (``format_overflow``), but the bell note -- the
only surface of a bare, non-cron send, and the copy a cron's owner reads on the
dashboard -- got the stripped text alone. The note is marked as a question
(exempt from Do Not Disturb because it "asks the user to choose") while the
choices it asks about are gone.

The state is a real ``DashboardState``; the note is read back from its log, as
the bell reads it.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.dashboard.handlers import api_send_message
from kiro_crew.dashboard.state import DashboardState

_TEXT = "Release v2.4 is staged and the canary is green. Ship it now?\n\n[OPTIONS: Ship it | Hold until Monday]"


@pytest.fixture
def _quiet_sel():
    with patch("kiro_crew.sel.sel", return_value=MagicMock()):
        yield


def _state(monkeypatch, tmp_path) -> DashboardState:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.notifications.settings.config_dir", lambda: tmp_path)
    return DashboardState(
        sessions=MagicMock(count=0), crons=MagicMock(), lessons=MagicMock(), start_time=0.0
    )


async def _send(state: DashboardState, body: dict) -> tuple[int, dict]:
    app = web.Application()
    app.router.add_post("/api/send-message", api_send_message)
    app["state"] = state
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/send-message", json=body)
        data = await resp.json()
    persist = state.last_notification_persist
    if persist is not None:
        await asyncio.wait_for(persist, timeout=30)
    return resp.status, data


def _bell_body(state: DashboardState) -> str:
    notes = [n for n in state._notification_log if n.get("title") == "Agent Message"]
    assert len(notes) == 1, state._notification_log
    return notes[0]["body"]


@pytest.mark.asyncio
async def test_a_bare_send_keeps_its_choices_in_the_bell(monkeypatch, tmp_path, _quiet_sel):
    """A Bot's bare send reaches the bell only, and is answered as delivered."""
    state = _state(monkeypatch, tmp_path)
    status, data = await _send(state, {"text": _TEXT})
    assert status == 200 and data["delivered_to"] == "notification"
    body = _bell_body(state)
    assert body.startswith("Release v2.4 is staged")
    assert "[OPTIONS" not in body
    assert "1. Ship it" in body, body
    assert "2. Hold until Monday" in body, body


@pytest.mark.asyncio
async def test_a_slack_send_keeps_its_choices_in_the_bell_too(monkeypatch, tmp_path, _quiet_sel):
    """Slack draws the choices as buttons; the bell copy of the same send still lists them,
    and the Slack post itself is unchanged (the stripped text, then the buttons)."""
    state = _state(monkeypatch, tmp_path)
    slack = MagicMock()
    slack.open_dm = AsyncMock(return_value="D_OWNER")
    slack.post_message = AsyncMock(return_value="1712793600.000010")
    slack.post_blocks = AsyncMock(return_value="1712793600.000011")
    state.slack_client = slack
    state.owner_id = "U_OWNER"
    status, data = await _send(state, {"text": _TEXT, "session": "slack"})
    assert status == 200 and data["delivered_to"] == "slack"
    posted = slack.post_message.await_args[0][1]
    assert "1. Ship it" not in posted and "[OPTIONS" not in posted
    slack.post_blocks.assert_awaited_once()
    body = _bell_body(state)
    assert "1. Ship it" in body, body
    assert "2. Hold until Monday" in body, body


@pytest.mark.asyncio
async def test_a_cron_whose_origin_chat_closed_keeps_its_choices_in_the_bell(
    monkeypatch, tmp_path, _quiet_sel
):
    """``session="origin"`` on a closed chat with no Slack: the bell is the only copy.
    The choices sit under the body, ahead of the session-closed sentence."""
    state = _state(monkeypatch, tmp_path)
    job = MagicMock()
    job.id = "job1"
    job.name = "nightly release"
    job.session_key = "dashboard:chat-3-1712793600"
    state.crons.list_jobs.return_value = [job]
    with patch(
        "kiro_crew.dashboard.handlers.messaging.rehydrate_slot_from_history_async",
        AsyncMock(return_value=None),
    ):
        status, data = await _send(
            state, {"text": _TEXT, "session": "origin", "caller_session": "cron:job1"}
        )
    assert status == 200 and data["delivered_to"] == "notification"
    notes = [n for n in state._notification_log if n.get("title") == "nightly release"]
    assert len(notes) == 1, state._notification_log
    body = notes[0]["body"]
    assert "1. Ship it\n2. Hold until Monday" in body, body
    assert body.index("2. Hold until Monday") < body.index("session closed"), body
