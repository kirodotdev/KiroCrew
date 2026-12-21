"""An agent switch never resets a chat whose KAS background job still runs.

The reset ends the KAS session, which stops the job, and the turn its end would
start never arrives. The switch refuses with ``background_jobs_running`` before it
commits, and the reset re-reads the job count in its pop's lock hold
(``SessionManager.reset``'s ``refuse_if``). Only the live session's jobs count. The
Crew Mode migration treats the refusal as one that clears on its own, so a conductor
root moves once its job ends.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_slot_switch_atomicity_helpers import _make_app, _mock_state
from session_helpers import _mock_provider_factory, cfg_fixture  # noqa: F401

from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.dashboard.crew_mode_migration import RETRYABLE
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.providers.acp import AcpProvider
from kiro_crew.session import SessionManager

_CODE = "background_jobs_running"
_SID = "sid-a"


def _job(session_id: str = _SID, job_id: str = "job-1") -> None:
    """One running KAS job of the ACP session *session_id*, bound as a slot binds it."""
    bt.STORE.upsert(session_id, bt.BACKEND_KAS, job_id, status=bt.STATUS_RUNNING)
    bt.STORE.bind(session_id, "dashboard:test", None)


def _provider(session_id: str = _SID) -> MagicMock:
    """The chat's live, idle KAS provider on *session_id*."""
    provider = MagicMock(spec=AcpProvider)
    provider.session_id = session_id
    provider.has_active_turn.return_value = False
    return provider


def _switch_state(provider: object) -> tuple[_ChatSlot, MagicMock]:
    slot = _ChatSlot("test")
    slot.agent = "old-agent"
    state = _mock_state(slot, provider=provider)
    state.conversation_log = MagicMock()

    async def reset(_key, *, refuse_if=None, **_kw):
        # SessionManager.reset's contract: a true refuse_if declines, changing nothing.
        return not (refuse_if is not None and refuse_if())

    state.sessions.reset = AsyncMock(side_effect=reset)
    return slot, state


async def _post(state) -> tuple[int, dict]:
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post("/api/chat/slots/test/agent", json={"agent": "new-agent"})
        return resp.status, await resp.json()


@pytest.mark.asyncio
async def test_a_running_job_refuses_the_switch_before_the_reset():
    slot, state = _switch_state(_provider())
    _job()
    status, data = await _post(state)
    assert status == 409
    assert data["code"] == _CODE
    assert data["jobs"] == 1
    assert slot.agent == "old-agent"
    state.sessions.reset.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_job_recorded_after_the_checks_declines_the_reset_and_rolls_back(monkeypatch):
    from kiro_crew.dashboard import chat_handlers

    slot, state = _switch_state(_provider())

    async def children_probe(*_a, **_k):
        # The last await before the reset: a job recorded here passed every check in
        # the handler, so only the reset's own lock-hold read can see it.
        _job()
        return None

    monkeypatch.setattr(chat_handlers, "_subagents_attached_response", children_probe)
    status, data = await _post(state)
    assert status == 409
    assert data["code"] == _CODE
    assert slot.agent == "old-agent"
    state.sessions.reset.assert_awaited()
    assert state.sessions.reset.await_args.kwargs["refuse_if"]() is True


@pytest.mark.asyncio
async def test_a_job_a_retired_session_left_does_not_refuse():
    # The chat's live session is sid-b; sid-a was retired with its record still running.
    slot, state = _switch_state(_provider("sid-b"))
    _job("sid-a")
    status, _data = await _post(state)
    assert status == 200
    assert slot.agent == "new-agent"


@pytest.mark.asyncio
async def test_with_no_job_the_switch_resets_as_before():
    slot, state = _switch_state(_provider())
    status, _data = await _post(state)
    assert status == 200
    assert slot.agent == "new-agent"
    assert state.sessions.reset.await_args.kwargs["refuse_if"]() is False


@pytest.mark.asyncio
async def test_reset_refuse_if_declines_in_the_pop_lock_hold(cfg):
    mgr = SessionManager(cfg, provider_factory=_mock_provider_factory())
    provider, _, _ = await mgr.get_or_create("k1")
    mgr.release("k1")
    still_registered: list[bool] = []

    def ask() -> bool:
        still_registered.append(mgr.has_session("k1"))
        return True

    assert await mgr.reset("k1", skip_if_busy=True, refuse_if=ask) is False
    assert still_registered == [True]
    provider.shutdown.assert_not_awaited()
    assert mgr.has_session("k1")
    assert await mgr.reset("k1", skip_if_busy=True, refuse_if=lambda: False) is True
    provider.shutdown.assert_awaited_once()


def test_the_conductor_migration_waits_for_a_running_job():
    assert _CODE in RETRYABLE
