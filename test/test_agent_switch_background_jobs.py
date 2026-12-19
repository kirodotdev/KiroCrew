"""An agent switch never resets a chat whose KAS background job still runs (#55343).

The reset ends the KAS session, which stops the job, and the turn its end would
start never arrives. The switch refuses with ``background_jobs_running`` before it
commits and again at the reset point, and the Crew Mode migration treats that
refusal as one that clears on its own, so a conductor root moves once its job ends.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_slot_switch_atomicity_helpers import _make_app, _mock_state

from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.dashboard.crew_mode_migration import RETRYABLE
from kiro_crew.dashboard.state import _ChatSlot

_CODE = "background_jobs_running"


def _job(session_key: str, job_id: str = "job-1") -> None:
    """One running KAS job of the session *session_key*, bound as a slot binds it."""
    bt.STORE.upsert("sid-a", bt.BACKEND_KAS, job_id, status=bt.STATUS_RUNNING)
    bt.STORE.bind("sid-a", session_key, None)


def _slot() -> _ChatSlot:
    slot = _ChatSlot("test")
    slot.agent = "old-agent"
    return slot


@pytest.mark.asyncio
async def test_a_running_job_refuses_the_switch_before_the_reset():
    slot = _slot()
    _job("dashboard:test")
    state = _mock_state(slot, provider=None)
    state.sessions.reset = AsyncMock(return_value=True)
    state.conversation_log = MagicMock()
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post("/api/chat/slots/test/agent", json={"agent": "new-agent"})
        data = await resp.json()
    assert resp.status == 409
    assert data["code"] == _CODE
    assert data["jobs"] == 1
    assert slot.agent == "old-agent"
    state.sessions.reset.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_job_started_after_the_first_check_is_seen_at_the_reset_point(monkeypatch):
    from kiro_crew.dashboard import chat_handlers

    slot = _slot()
    state = _mock_state(slot, provider=None)
    state.sessions.reset = AsyncMock(return_value=True)
    state.conversation_log = MagicMock()

    async def children_probe(*_a, **_k):
        # The last await before the reset point: a job that starts here passed the
        # pre-commit check and must still keep the session.
        _job("dashboard:test")
        return None

    monkeypatch.setattr(chat_handlers, "_subagents_attached_response", children_probe)
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post("/api/chat/slots/test/agent", json={"agent": "new-agent"})
        data = await resp.json()
    assert resp.status == 409
    assert data["code"] == _CODE
    assert slot.agent == "old-agent"
    state.sessions.reset.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_job_of_another_session_does_not_refuse():
    slot = _slot()
    _job("dashboard:other")
    state = _mock_state(slot, provider=None)
    state.sessions.reset = AsyncMock(return_value=True)
    state.conversation_log = MagicMock()
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post("/api/chat/slots/test/agent", json={"agent": "new-agent"})
    assert resp.status == 200
    assert slot.agent == "new-agent"


def test_the_conductor_migration_waits_for_a_running_job():
    assert _CODE in RETRYABLE
